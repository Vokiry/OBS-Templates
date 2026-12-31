import argparse
import json
import sys
import uuid
from pathlib import Path

BASE_URL = "http://localhost:8787"


def make_uuid(key: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_DNS, f"SYSTEM:{key}"))


def make_browser_source(
    name: str,
    path: str,
    query: str = "",
    width: int = 1920,
    height: int = 1080,
    fps: int = 60,
    shutdown: bool = False,
    restart_when_active: bool | None = None,
    audio_monitor: bool = False,
    base_url: str = BASE_URL,
) -> dict:
    url = f"{base_url.rstrip('/')}/src/overlays/{path}"
    if query:
        url += f"?{query}"
    # Keep restart_when_active=True by default: on Linux software CEF OSR, obs-browser
    # destroys GL textures when a source becomes inactive (active refcount 1->0) and
    # frequently fails to repaint on 0->1 without a reload. Sources shared across both
    # scenes keep active>=1 and are NOT reloaded during live scene switches.
    restart_flag = True if restart_when_active is None else restart_when_active
    return {
        "prev_ver": 537001985,
        "name": name,
        "uuid": make_uuid(f"source:{name}"),
        "id": "browser_source",
        "versioned_id": "browser_source",
        "settings": {
            "url": url,
            "width": width,
            "height": height,
            "fps": fps,
            "reroute_audio": False,
            "restart_when_active": restart_flag,
            "shutdown": shutdown,
        },
        "mixers": 255,
        "sync": 0,
        "flags": 0,
        "volume": 1.0,
        "balance": 0.5,
        "enabled": True,
        "muted": False,
        "push-to-mute": False,
        "push-to-mute-delay": 0,
        "push-to-talk": False,
        "push-to-talk-delay": 0,
        "hotkeys": {
            "ObsBrowser.Refresh": [],
        },
        "deinterlace_mode": 0,
        "deinterlace_field_order": 0,
        "monitoring_type": 2 if audio_monitor else 0,  # 2 = OBS_MONITORING_TYPE_MONITOR_AND_OUTPUT
        "private_settings": {},
    }


def pos_to_obs_rel(x: float, y: float, canvas_w: float = 1920.0, canvas_h: float = 1080.0) -> dict[str, float]:
    """Convert pixel coordinates to OBS 30+ normalized pos_rel coordinates."""
    half_h = canvas_h / 2.0
    return {
        "x": (float(x) - (canvas_w / 2.0)) / half_h,
        "y": (float(y) - half_h) / half_h,
    }


def make_scene(name: str, scene_sources: list) -> dict:
    scene_uuid = make_uuid(f"scene:{name}")
    items = []
    for idx, item in enumerate(scene_sources):
        pos = (0.0, 0.0)
        visible = True
        if isinstance(item, tuple):
            s = item[0]
            if len(item) == 2:
                if isinstance(item[1], tuple):
                    pos = item[1]
                else:
                    visible = bool(item[1])
            elif len(item) >= 3:
                pos = item[1]
                visible = bool(item[2])
        else:
            s = item
        px, py = float(pos[0]), float(pos[1])
        items.append(
            {
                "name": s["name"],
                "source_uuid": s["uuid"],
                "visible": visible,
                "locked": True,
                "rot": 0.0,
                "pos": {"x": px, "y": py},
                "pos_rel": pos_to_obs_rel(px, py),
                "scale": {"x": 1.0, "y": 1.0},
                "scale_rel": {"x": 1.0, "y": 1.0},
                "scale_filter": "disable",
                "blend_method": "default",
                "blend_type": "normal",
                "id": idx + 1,
            }
        )

    return {
        "prev_ver": 537001985,
        "name": name,
        "uuid": scene_uuid,
        "id": "scene",
        "versioned_id": "scene",
        "settings": {
            "id_counter": len(items) + 1,
            "custom_size": False,
            "items": items,
        },
        "mixers": 0,
        "sync": 0,
        "flags": 0,
        "volume": 1.0,
        "balance": 0.5,
        "enabled": True,
        "muted": False,
        "hotkeys": {},
        "private_settings": {},
    }


def build_collection(base_url: str = BASE_URL) -> dict:
    def _src(*args, **kwargs):
        return make_browser_source(*args, base_url=base_url, **kwargs)

    # 1. Define atomic browser sources with compact bounding-box sizes, optimal FPS, and shutdown policies
    bg = _src("SYSTEM: Background", "background.html", width=1920, height=1080, fps=15, shutdown=True)
    alerts = _src(
        "SYSTEM: Alerts",
        "alerts.html",
        "pos=top-center&fit=1",
        width=480,
        height=320,
        fps=60,
        shutdown=False,
        audio_monitor=True,
    )

    # Single unified state indicator (stateless badge; server caches last_status)
    state_ind = _src(
        "SYSTEM: State", "scene-indicator.html", "state=main&fit=1", width=320, height=44, fps=15, shutdown=True
    )

    chat_half = _src(
        "SYSTEM: Chat (Starting Soon)",
        "chat.html",
        "layout=half&fit=1",
        width=908,
        height=1016,
        fps=30,
        shutdown=True,
    )
    chat_main = _src(
        "SYSTEM: Chat (Main Sidebar)",
        "chat.html",
        "pos=main-right&fit=1",
        width=400,
        height=680,
        fps=30,
        shutdown=False,
    )
    chat_standard = _src(
        "SYSTEM: Chat",
        "chat.html",
        "pos=bottom-right&fit=1",
        width=400,
        height=540,
        fps=30,
        shutdown=True,
    )

    countdown = _src(
        "SYSTEM: Countdown",
        "countdown.html",
        "minutes=10&pos=top-left&fit=1",
        width=560,
        height=156,
        fps=15,
        shutdown=True,
    )
    ending_card = _src(
        "SYSTEM: Ending Card",
        "ending-card.html",
        "pos=center&fit=1",
        width=760,
        height=420,
        fps=15,
        shutdown=True,
    )
    media_request = _src(
        "SYSTEM: Media Request",
        "media-request.html",
        "pos=bottom-left&fit=1",
        width=480,
        height=396,
        fps=30,
        shutdown=False,
        audio_monitor=True,
    )
    goal = _src(
        "SYSTEM: Goal",
        "goal.html",
        "pos=bottom-center&fit=1",
        width=440,
        height=112,
        fps=20,
        shutdown=False,
    )
    tts = _src(
        "SYSTEM: TTS",
        "tts.html",
        "fit=1",
        width=640,
        height=160,
        fps=30,
        shutdown=False,
        audio_monitor=True,
    )
    now_playing = _src(
        "SYSTEM: Now Playing",
        "now-playing.html",
        "variant=compact&fit=1",
        width=420,
        height=108,
        fps=30,
        shutdown=False,
    )
    now_playing_starting = _src(
        "SYSTEM: Now Playing (Starting Soon)",
        "now-playing.html",
        "variant=starting-soon&fit=1",
        width=660,
        height=456,
        fps=30,
        shutdown=True,
    )
    now_playing_brb = _src(
        "SYSTEM: Now Playing (Center)",
        "now-playing.html",
        "variant=full&fit=1",
        width=540,
        height=420,
        fps=30,
        shutdown=True,
    )

    all_browser_sources = [
        bg,
        alerts,
        state_ind,
        chat_half,
        chat_main,
        chat_standard,
        countdown,
        ending_card,
        media_request,
        goal,
        tts,
        now_playing,
        now_playing_starting,
        now_playing_brb,
    ]

    # 2. Build Scenes (ordered layers from bottom to top, with exact non-overlapping (x, y) on 1920x1080)
    scene_starting = make_scene(
        "SYSTEM: Starting Soon",
        [
            (bg, (0, 0)),
            (state_ind, (48, 40)),
            (countdown, (48, 100)),
            (now_playing_starting, (48, 280)),
            (chat_half, (980, 32)),
            (alerts, (460, 40)),
            (media_request, (48, 512)),
            (tts, (48, 756)),
            (goal, (48, 928)),
        ],
    )
    scene_main = make_scene(
        "SYSTEM: Main (Gameplay)",
        [
            (bg, (0, 0)),
            (state_ind, (32, 32)),
            (now_playing, (32, 88)),
            (chat_main, (1488, 32)),
            (alerts, (720, 32)),
            (media_request, (32, 652)),
            (goal, (740, 936)),
            (tts, (640, 760)),
        ],
    )
    scene_chatting = make_scene(
        "SYSTEM: Chatting",
        [
            (bg, (0, 0)),
            (state_ind, (800, 32)),
            (now_playing, (32, 32)),
            (chat_standard, (1488, 508)),
            (alerts, (720, 88)),
            (media_request, (32, 652)),
            (goal, (740, 936)),
            (tts, (640, 760)),
        ],
    )
    scene_focus = make_scene(
        "SYSTEM: Focus",
        [
            (state_ind, (32, 32)),
            (alerts, (720, 32)),
            (tts, (640, 888)),
        ],
    )
    scene_break = make_scene(
        "SYSTEM: Break (BRB)",
        [
            (bg, (0, 0)),
            (state_ind, (32, 32)),
            (now_playing_brb, (690, 310)),
            (chat_standard, (1488, 508)),
            (alerts, (720, 32)),
            (media_request, (32, 652)),
            (goal, (740, 936)),
            (tts, (640, 760)),
        ],
    )
    scene_ending = make_scene(
        "SYSTEM: Ending",
        [
            (bg, (0, 0)),
            (state_ind, (48, 40)),
            (ending_card, (580, 330)),
        ],
    )

    all_scenes = [
        scene_starting,
        scene_main,
        scene_chatting,
        scene_focus,
        scene_break,
        scene_ending,
    ]

    return {
        "name": "SYSTEM Broadcast Templates",
        "current_scene": "SYSTEM: Main (Gameplay)",
        "current_program_scene": "SYSTEM: Main (Gameplay)",
        "scene_order": [{"name": s["name"]} for s in all_scenes],
        "sources": all_browser_sources + all_scenes,
        "version": 537001985,
        "resolution": {"x": 1920, "y": 1080},
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate OBS SYSTEM scene collection JSON")
    parser.add_argument("--base-url", default=None, help=f"Base server URL (default: {BASE_URL})")
    parser.add_argument("--port", type=int, default=None, help="Shortcut to set http://localhost:<port>")
    parser.add_argument(
        "--out",
        type=Path,
        default=Path(__file__).parent / "SYSTEM_Scene_Collection.json",
        help="Output JSON path",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify that --out matches generated collection JSON without modifying it",
    )
    args = parser.parse_args()

    if args.base_url:
        base_url = args.base_url
    elif args.port is not None:
        base_url = f"http://localhost:{args.port}"
    else:
        base_url = BASE_URL

    collection = build_collection(base_url=base_url)
    expected = json.dumps(collection, indent=4, ensure_ascii=False) + "\n"
    out_path = args.out

    if args.check:
        if not out_path.exists():
            print(f"[FAIL] {out_path} does not exist", file=sys.stderr)
            return 1
        actual = out_path.read_text(encoding="utf-8")
        if actual != expected:
            print(f"[FAIL] {out_path} differs from build_collection() output", file=sys.stderr)
            return 1
        print(f"[OK] {out_path} matches build_collection()")
        return 0

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(expected, encoding="utf-8")
    print(
        f"Generated {out_path} with {len(collection['scene_order'])} scenes and {len(collection['sources'])} sources."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
