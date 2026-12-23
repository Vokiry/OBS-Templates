# Drop-in TTS Engine Plugins (`bridge/tts_plugins/`)

Положите сюда любой `.py`-файл (имя не должно начинаться с `_`), реализующий `TTSProvider` и функцию `register(registry)` — мост автоматически подхватит новый синтезатор при старте, и его можно будет выбрать в `config.toml` (`provider = "my_engine"` или `local_engine = "my_engine"`) и в `/settings`.

## Минимальный пример (например, для `vosk-tts`, `silero`, `piper-tts` или `RHVoice`)

```python
from services.tts import TTSAudio, TTSProvider, TTSRegistry


class MyCustomTTS(TTSProvider):
    provider_id = "my_engine"
    label = "My Local TTS"
    is_local = True

    def is_available(self) -> bool:
        return True  # проверьте наличие нужного пакета / модели

    def list_voices(self) -> dict[str, str]:
        return {"default": "Default Voice"}

    async def synthesize(self, text, voice, speed="1.0", emotion="neutral", cfg=None):
        wav_bytes = b""  # сгенерируйте WAV/OGG через asyncio.to_thread(...)
        if not wav_bytes:
            return None
        return TTSAudio(data=wav_bytes, mime="audio/wav", provider=self.provider_id, voice=voice)

    def unload(self) -> None:
        pass  # освободите модель из RAM при отключении TTS


def register(registry: TTSRegistry) -> None:
    registry.register(MyCustomTTS())
```
