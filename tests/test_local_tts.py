"""Unit and integration tests for modular TTS (Sherpa-ONNX, custom HTTP, plugins, API)."""

import asyncio
import io
import json
import tarfile
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from aiohttp import web

from core.broadcaster import Broadcaster
from server.app import build_app
from services.toml_service import serialize_toml, validate_config
from services.tts import (
    CustomHttpTTSProvider,
    SherpaTTSProvider,
    TTSAudio,
    TTSProvider,
    TTSRegistry,
    TTSService,
    YandexTTSProvider,
    detect_model_spec,
    is_valid_tts_http_url,
    pcm_float_to_wav,
    safe_extract_tar,
    sniff_audio_mime,
)


def _make_fake_vits_dir(root: Path, name: str, label: str | None = None) -> Path:
    d = root / name
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{name}.onnx").write_bytes(b"fake-onnx")
    (d / "tokens.txt").write_text("a 0\nb 1\n", encoding="utf-8")
    (d / "espeak-ng-data").mkdir(exist_ok=True)
    if label:
        (d / "manifest.json").write_text(json.dumps({"label": label, "sid": 1}), encoding="utf-8")
    return d


def test_tts_registry_discovers_plugins_and_isolates_broken_ones(tmp_path: Path):
    plugins_dir = tmp_path / "tts_plugins"
    plugins_dir.mkdir()

    # 1. Valid drop-in plugin
    (plugins_dir / "vosk_mock.py").write_text(
        """
from services.tts import TTSAudio, TTSProvider

class MockPluginTTS(TTSProvider):
    provider_id = "mock_plugin"
    label = "Mock Local Engine"
    is_local = True
    def is_available(self): return True
    def list_voices(self): return {"v1": "Voice One"}
    async def synthesize(self, text, voice, speed="1.0", emotion="neutral", cfg=None):
        return TTSAudio(data=b"RIFF0000WAVE", mime="audio/wav", provider=self.provider_id, voice=voice)

def register(registry):
    registry.register(MockPluginTTS())
""",
        encoding="utf-8",
    )
    # 2. Ignored private file
    (plugins_dir / "_helper.py").write_text("raise RuntimeError('must not run')", encoding="utf-8")
    # 3. Broken plugin (must be isolated, not crash)
    (plugins_dir / "broken_plugin.py").write_text("raise ValueError('broken engine')", encoding="utf-8")

    reg = TTSRegistry()
    loaded = reg.discover_plugins(plugins_dir)
    assert "mock_plugin" in loaded
    assert reg.get("mock_plugin") is not None
    assert "broken_plugin.py" in reg.plugin_errors
    assert "_helper.py" not in reg.plugin_errors


def test_sherpa_pcm_to_wav_and_model_autodetect(tmp_path: Path):
    wav_bytes = pcm_float_to_wav([0.0, 0.5, -0.5, 2.0, -2.0], 22050)
    assert wav_bytes[:4] == b"RIFF"
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        assert wf.getnchannels() == 1
        assert wf.getsampwidth() == 2
        assert wf.getframerate() == 22050
        assert wf.getnframes() == 5

    # VITS / Piper auto-detect with manifest
    vits_dir = _make_fake_vits_dir(tmp_path, "ru_dmitri", label="Custom Dmitri")
    spec = detect_model_spec(vits_dir)
    assert spec is not None
    assert spec["kind"] == "vits"
    assert spec["label"] == "Custom Dmitri"
    assert spec["sid"] == 1

    # Kokoro auto-detect
    kokoro_dir = tmp_path / "kokoro_ru"
    kokoro_dir.mkdir()
    (kokoro_dir / "model.onnx").write_bytes(b"onnx")
    (kokoro_dir / "voices.bin").write_bytes(b"voices")
    (kokoro_dir / "tokens.txt").write_text("x 0\n", encoding="utf-8")
    k_spec = detect_model_spec(kokoro_dir)
    assert k_spec is not None and k_spec["kind"] == "kokoro"

    # Matcha auto-detect
    matcha_dir = tmp_path / "matcha_ru"
    matcha_dir.mkdir()
    (matcha_dir / "model-steps-3.onnx").write_bytes(b"acoustic")
    (matcha_dir / "vocos-22khz.onnx").write_bytes(b"vocoder")
    (matcha_dir / "tokens.txt").write_text("x 0\n", encoding="utf-8")
    m_spec = detect_model_spec(matcha_dir)
    assert m_spec is not None and m_spec["kind"] == "matcha"


def test_sherpa_safe_extract_tar_blocks_traversal_and_symlinks(tmp_path: Path):
    # 1. Valid archive with single wrapper folder strips wrapper cleanly
    good_tar = tmp_path / "good.tar.bz2"
    with tarfile.open(good_tar, "w:bz2") as tf:
        for rel, content in [
            ("vits-piper-ru/model.onnx", b"abc"),
            ("vits-piper-ru/tokens.txt", b"a 0\n"),
        ]:
            info = tarfile.TarInfo(rel)
            info.size = len(content)
            tf.addfile(info, io.BytesIO(content))

    dest = tmp_path / "out"
    safe_extract_tar(good_tar, dest)
    assert (dest / "model.onnx").read_bytes() == b"abc"
    assert (dest / "tokens.txt").read_bytes() == b"a 0\n"

    # 2. Traversal member rejected
    evil_tar = tmp_path / "evil.tar"
    with tarfile.open(evil_tar, "w") as tf:
        info = tarfile.TarInfo("../escape.txt")
        info.size = 4
        tf.addfile(info, io.BytesIO(b"nope"))

    with pytest.raises(ValueError, match="unsafe path"):
        safe_extract_tar(evil_tar, tmp_path / "out_evil")
    assert not (tmp_path / "escape.txt").exists()

    # 3. Symlink member rejected
    sym_tar = tmp_path / "sym.tar"
    with tarfile.open(sym_tar, "w") as tf:
        info = tarfile.TarInfo("wrapper/link")
        info.type = tarfile.SYMTYPE
        info.linkname = "/etc/passwd"
        tf.addfile(info)

    with pytest.raises(ValueError, match="unsupported archive member"):
        safe_extract_tar(sym_tar, tmp_path / "out_sym")


@pytest.mark.asyncio
async def test_sherpa_lazy_lru_and_unload_on_disable(tmp_path: Path, monkeypatch):
    models_dir = tmp_path / "models"
    _make_fake_vits_dir(models_dir, "ru_dmitri")
    _make_fake_vits_dir(models_dir, "ru_irina")

    sherpa = SherpaTTSProvider(models_dir=models_dir, max_loaded_models=1)
    monkeypatch.setattr(sherpa, "is_available", lambda: True)

    class FakeEngine:
        def __init__(self, vid):
            self.vid = vid

        def generate(self, text, sid=0, speed=1.0):
            return SimpleNamespace(samples=[0.0, 0.25, -0.25], sample_rate=22050)

    build_calls: list[str] = []

    def fake_build(spec, num_threads):
        build_calls.append(spec["id"])
        return FakeEngine(spec["id"])

    monkeypatch.setattr(sherpa, "_build_offline_tts", fake_build)

    reg = TTSRegistry()
    reg.register(YandexTTSProvider())
    reg.register(sherpa)
    svc = TTSService(registry=reg, models_dir=models_dir)
    svc.configure({"mode": "all", "provider": "local", "local_engine": "sherpa", "local_voice": "ru_dmitri"})

    res1 = await svc.synthesize("Привет мир", voice="ru_dmitri", speed="1.1")
    assert res1 is not None
    assert res1.mime == "audio/wav"
    assert res1.provider == "sherpa"
    assert res1.voice == "ru_dmitri"
    assert res1.data[:4] == b"RIFF"
    assert len(sherpa._cache) == 1

    # Second voice evicts first (max_loaded_models=1)
    res2 = await svc.synthesize("Второй голос", voice="ru_irina", speed="1.0")
    assert res2 is not None and res2.voice == "ru_irina"
    assert len(sherpa._cache) == 1
    assert build_calls == ["ru_dmitri", "ru_irina"]

    # Switching TTS off immediately unloads models (0 MB idle RAM)
    svc.configure({"mode": "off", "provider": "local"})
    assert len(sherpa._cache) == 0


@pytest.mark.asyncio
async def test_custom_http_provider_openai_contract_and_mime_sniffing(aiohttp_client):
    captured: dict = {}
    wav_payload = pcm_float_to_wav([0.0, 0.1, -0.1], 16000)

    async def speech_handler(request: web.Request) -> web.Response:
        captured["auth"] = request.headers.get("Authorization")
        captured["body"] = await request.json()
        return web.Response(body=wav_payload, content_type="audio/wav")

    mock_app = web.Application()
    mock_app.router.add_post("/v1/audio/speech", speech_handler)
    client = await aiohttp_client(mock_app)
    url = str(client.make_url("/v1/audio/speech"))

    assert is_valid_tts_http_url(url)
    assert not is_valid_tts_http_url("ftp://127.0.0.1/tts")
    assert sniff_audio_mime("application/octet-stream", b"OggS1234") == "audio/ogg"
    assert sniff_audio_mime("application/octet-stream", wav_payload) == "audio/wav"

    cfg = {
        "custom_http_url": url,
        "custom_http_model": "kokoro-v1",
        "custom_http_voice": "ru_alice",
        "custom_http_api_key": "secret-local-key",
    }
    prov = CustomHttpTTSProvider(get_config=lambda: cfg)
    assert prov.is_available()

    audio = await prov.synthesize("Проверка HTTP", voice="ignored", speed="1.2")
    assert audio is not None
    assert audio.mime == "audio/wav"
    assert audio.provider == "custom_http"
    assert audio.voice == "ru_alice"
    assert captured["auth"] == "Bearer secret-local-key"
    assert captured["body"]["model"] == "kokoro-v1"
    assert captured["body"]["voice"] == "ru_alice"
    assert captured["body"]["input"] == "Проверка HTTP"
    assert captured["body"]["speed"] == 1.2


@pytest.mark.asyncio
async def test_tts_service_auto_fallback_and_broadcaster_audio_mime(aiohttp_client):
    class StubLocal(TTSProvider):
        provider_id = "sherpa"
        label = "Stub Sherpa"
        is_local = True

        def is_available(self) -> bool:
            return True

        def list_voices(self) -> dict[str, str]:
            return {"ru_dmitri": "Dmitri"}

        async def synthesize(self, text, voice, speed="1.0", emotion="neutral", cfg=None):
            return TTSAudio(data=b"RIFF0000WAVEfake", mime="audio/wav", provider="sherpa", voice="ru_dmitri")

    b = Broadcaster()
    b.tts_service.registry.register(StubLocal())
    b.init_tts({"mode": "all", "provider": "auto", "local_engine": "sherpa", "local_voice": "ru_dmitri", "volume": 0.75})

    app = web.Application()
    app.router.add_get("/events", b.attach)
    client = await aiohttp_client(app)

    async with client.ws_connect("/events") as ws:
        # Force Yandex to fail -> auto mode must transparently fall back to sherpa WAV
        with patch("services.yandex_tts.generate", AsyncMock(return_value=None)):
            b.enqueue_tts("viewer1", "Проверка фоллбека")
            got = None
            for _ in range(5):
                msg = json.loads(await asyncio.wait_for(ws.receive_str(), timeout=2.0))
                if msg.get("type") == "tts_speak":
                    got = msg
                    break

            assert got is not None
            assert got["provider"] == "sherpa"
            assert got["audio_mime"] == "audio/wav"
            assert got["voice"] == "ru_dmitri"
            assert got["volume"] == 0.75


@pytest.mark.asyncio
async def test_tts_toml_validation_secret_masking_and_routes(aiohttp_client, tmp_path: Path):
    # 1. Validation & TOML roundtrip
    cfg = {
        "server": {"host": "127.0.0.1", "port": 8787},
        "tts": {
            "mode": "all",
            "provider": "auto",
            "local_engine": "sherpa",
            "local_voice": "ru_dmitri",
            "local_threads": 2,
            "custom_http_url": "http://127.0.0.1:8880/v1/audio/speech",
            "custom_http_model": "tts-1",
            "custom_http_voice": "default",
            "custom_http_api_key": "top-secret-tts-key",
        },
    }
    toml_txt = serialize_toml(cfg)
    assert 'provider = "auto"' in toml_txt
    assert 'local_engine = "sherpa"' in toml_txt
    assert 'local_voice = "ru_dmitri"' in toml_txt
    assert "local_threads = 2" in toml_txt
    assert 'custom_http_api_key = "top-secret-tts-key"' in toml_txt

    with pytest.raises(ValueError, match="local_threads"):
        validate_config({"tts": {"local_threads": 16}})
    with pytest.raises(ValueError, match="custom_http_url"):
        validate_config({"tts": {"custom_http_url": "javascript:alert(1)"}})

    # 2. Config Mode API routes + secret masking + model delete
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text(toml_txt, encoding="utf-8")

    b = Broadcaster()
    models_dir = tmp_path / "models" / "tts"
    _make_fake_vits_dir(models_dir, "ru_dmitri")
    b.tts_service.registry.register(SherpaTTSProvider(models_dir=models_dir))

    app = build_app(b, cfg, enable_settings=True, config_path=cfg_path)
    client = await aiohttp_client(app)
    headers = {"Referer": str(client.make_url("/settings"))}

    # GET /api/config masks custom_http_api_key and exposes tts_providers
    res_cfg = await client.get("/api/config", headers=headers)
    assert res_cfg.status == 200
    body_cfg = await res_cfg.json()
    assert body_cfg["config"]["tts"]["custom_http_api_key"] == "********"
    assert "tts_providers" in body_cfg

    # GET /api/tts/providers lists built-in providers + installed model
    res_prov = await client.get("/api/tts/providers", headers=headers)
    assert res_prov.status == 200
    prov_body = await res_prov.json()
    ids = {p["id"] for p in prov_body["providers"]}
    assert {"yandex", "sherpa", "custom_http"} <= ids

    # GET /api/doctor exposes extended TTS status
    res_doc = await client.get("/api/doctor", headers=headers)
    assert res_doc.status == 200
    doc_tts = (await res_doc.json())["tts"]
    assert doc_tts["provider"] == "auto"
    assert doc_tts["installed_models"] == 1

    # DELETE /api/tts/models/ru_dmitri removes the local model cleanly
    res_del = await client.delete("/api/tts/models/ru_dmitri", headers=headers)
    assert res_del.status == 200
    assert not (models_dir / "ru_dmitri").exists()

    # Path traversal rejected
    res_bad = await client.delete("/api/tts/models/..evil", headers=headers)
    assert res_bad.status == 400

    # Stream Mode (enable_settings=False) must gate /api/tts/providers (401 unauth, 404 when auth)
    app_stream = build_app(Broadcaster(), cfg, enable_settings=False, config_path=cfg_path)
    client_stream = await aiohttp_client(app_stream)
    res_stream_unauth = await client_stream.get("/api/tts/providers")
    assert res_stream_unauth.status == 401
    res_stream = await client_stream.get(
        "/api/tts/providers",
        headers={"Referer": str(client_stream.make_url("/dock"))},
    )
    assert res_stream.status == 404


def test_sherpa_v2_compat_warning_and_local_voice_selection(tmp_path: Path, monkeypatch):
    from services.tts import sherpa_provider as sp

    models_dir = tmp_path / "models"
    _make_fake_vits_dir(models_dir, "ru_dmitri")
    _make_fake_vits_dir(models_dir, "ru_irina")
    sherpa = SherpaTTSProvider(models_dir=models_dir)
    monkeypatch.setattr(sp, "has_sherpa_onnx", lambda: True)

    # sherpa-onnx 2.x triggers compat_warning and marks ready=False
    monkeypatch.setattr(sp, "get_sherpa_version", lambda: "2.0.4")
    st_v2 = sherpa.get_status()
    assert st_v2["compat_warning"] is not None
    assert st_v2["ready"] is False

    # sherpa-onnx 1.13.x is clean and ready=True
    monkeypatch.setattr(sp, "get_sherpa_version", lambda: "1.13.8")
    st_v1 = sherpa.get_status()
    assert st_v1["compat_warning"] is None
    assert st_v1["ready"] is True

    # voice_for_user honors configured local_voice + VIP overrides
    reg = TTSRegistry()
    reg.register(sherpa)
    svc = TTSService(registry=reg, models_dir=models_dir)
    svc.configure(
        {
            "mode": "all",
            "provider": "local",
            "local_engine": "sherpa",
            "local_voice": "ru_irina",
            "vip_voices": {"vip_viewer": "ru_dmitri"},
        }
    )
    assert svc.voice_for_user("random_chatter") == "ru_irina"
    assert svc.voice_for_user("VIP_Viewer") == "ru_dmitri"
