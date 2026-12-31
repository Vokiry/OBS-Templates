"""Smart scene collection synchronizer for OBS Studio.

Safely merges new SYSTEM browser sources (like SYSTEM: Goal, SYSTEM: TTS)
into an existing user OBS scene collection WITHOUT overwriting, removing,
or reordering any user-configured sources (PipeWire, ALSA, DroidCam, etc.).
"""

import argparse
import copy
import json
import logging
import os
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

# Add project root to sys.path
PROJECT_ROOT = Path(__file__).parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from obs.generate_collection import BASE_URL, build_collection  # noqa: E402

log = logging.getLogger("sync_scenes")

COLLECTION_NAME = "SYSTEM Broadcast Templates"


def _merge_overlay_url(existing_url: str, template_url: str) -> str:
    """Apply template base/path and template query keys while preserving custom user query keys."""
    if not existing_url:
        return template_url
    try:
        curr_parts = urlsplit(existing_url)
        tmpl_parts = urlsplit(template_url)
        merged_q = dict(parse_qsl(curr_parts.query, keep_blank_values=True))
        for k, v in parse_qsl(tmpl_parts.query, keep_blank_values=True):
            merged_q[k] = v
        new_query = urlencode(merged_q)
        return urlunsplit((tmpl_parts.scheme, tmpl_parts.netloc, tmpl_parts.path, new_query, ""))
    except Exception:
        return template_url


def _obs_appears_running() -> bool:
    """Best-effort check whether OBS Studio is currently running (Linux /proc)."""
    if sys.platform != "linux":
        return False
    proc = Path("/proc")
    if not proc.exists():
        return False
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            comm = (entry / "comm").read_text(encoding="utf-8", errors="ignore").strip().lower()
            if comm in ("obs", "obs-studio"):
                return True
        except OSError:
            continue
    return False


def sync_collection(
    target_path: Path,
    dry_run: bool = False,
    backup: bool = True,
    compact_layout: bool = False,
    template_data: dict | None = None,
    base_url: str | None = None,
) -> dict:
    """Safely inject missing SYSTEM sources into an existing OBS collection.

    When compact_layout=True, migrates existing SYSTEM browser sources to their
    exact bounding-box sizes (?fit=1), optimal FPS/shutdown settings, merged URL
    query parameters, and coordinates without touching user-created sources.
    """
    if not target_path.exists():
        log.warning("target collection does not exist: %s", target_path)
        return {"status": "not_found", "added_sources": [], "scenes_updated": [], "settings_updated": []}

    try:
        target_data = json.loads(target_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        log.warning("failed to read/parse target collection %s: %s", target_path, exc)
        return {"status": "invalid", "added_sources": [], "scenes_updated": [], "settings_updated": []}

    if not isinstance(target_data, dict) or not isinstance(target_data.get("sources"), list):
        log.warning("invalid collection structure in %s", target_path)
        return {"status": "invalid", "added_sources": [], "scenes_updated": [], "settings_updated": []}

    if not dry_run and _obs_appears_running():
        log.warning("OBS Studio appears to be running; close OBS before editing %s or reload the collection.", target_path)

    tmpl = (
        copy.deepcopy(template_data)
        if template_data is not None
        else build_collection(base_url=base_url or BASE_URL)
    )

    existing_sources_by_name = {s.get("name"): s for s in target_data["sources"] if isinstance(s, dict)}
    template_sources_by_name = {s.get("name"): s for s in tmpl.get("sources", []) if isinstance(s, dict)}

    added_sources = []
    scenes_updated = set()
    settings_updated = []

    # 1. Identify missing SYSTEM browser sources & sync safe settings
    for name, tmpl_source in template_sources_by_name.items():
        if not name or not str(name).startswith("SYSTEM: "):
            continue
        if tmpl_source.get("id") == "scene":
            continue

        if name not in existing_sources_by_name:
            new_source = copy.deepcopy(tmpl_source)
            target_data["sources"].append(new_source)
            existing_sources_by_name[name] = new_source
            added_sources.append(name)
        else:
            curr = existing_sources_by_name[name]
            if curr.get("id") != "browser_source":
                continue
            curr_settings = curr.setdefault("settings", {})
            tmpl_settings = tmpl_source.get("settings", {})

            keys_to_sync = ["restart_when_active", "shutdown", "fps"]
            if compact_layout:
                keys_to_sync.extend(["width", "height"])

            changed = False
            for key in keys_to_sync:
                if key in tmpl_settings and curr_settings.get(key) != tmpl_settings[key]:
                    curr_settings[key] = copy.deepcopy(tmpl_settings[key])
                    changed = True

            if compact_layout and "url" in tmpl_settings:
                merged_url = _merge_overlay_url(str(curr_settings.get("url", "")), str(tmpl_settings["url"]))
                if curr_settings.get("url") != merged_url:
                    curr_settings["url"] = merged_url
                    changed = True

            if changed:
                settings_updated.append(name)

    # 2. Inject missing items into existing scenes
    template_scenes = {
        s.get("name"): s for s in tmpl.get("sources", []) if isinstance(s, dict) and s.get("id") == "scene"
    }

    for target_source in target_data["sources"]:
        if not isinstance(target_source, dict) or target_source.get("id") != "scene":
            continue
        scene_name = target_source.get("name")
        tmpl_scene = template_scenes.get(scene_name)
        if not tmpl_scene:
            continue

        scene_settings = target_source.setdefault("settings", {})
        scene_items = scene_settings.setdefault("items", [])

        tmpl_items_by_name = {
            it.get("name"): it for it in tmpl_scene.get("settings", {}).get("items", [])
        }

        if compact_layout and "SYSTEM: State" in tmpl_items_by_name:
            unified_src = existing_sources_by_name.get("SYSTEM: State")
            tmpl_state_item = tmpl_items_by_name["SYSTEM: State"]
            has_unified_state = any(it.get("name") == "SYSTEM: State" for it in scene_items)
            deduped_items = []
            for it in scene_items:
                it_name = str(it.get("name", ""))
                if it_name.startswith("SYSTEM: State ["):
                    if has_unified_state:
                        scenes_updated.add(scene_name)
                        continue
                    it["name"] = "SYSTEM: State"
                    if unified_src:
                        it["source_uuid"] = unified_src.get("uuid", tmpl_state_item["source_uuid"])
                    it["pos"] = dict(tmpl_state_item.get("pos", {"x": 32.0, "y": 32.0}))
                    if "pos_rel" in tmpl_state_item:
                        it["pos_rel"] = dict(tmpl_state_item["pos_rel"])
                    has_unified_state = True
                    scenes_updated.add(scene_name)
                deduped_items.append(it)
            if len(deduped_items) != len(scene_items):
                scene_items[:] = deduped_items

        existing_item_names = {it.get("name") for it in scene_items}
        has_legacy_state = any(str(n).startswith("SYSTEM: State [") for n in existing_item_names)

        if compact_layout:
            for it in scene_items:
                it_name = it.get("name")
                if it_name in tmpl_items_by_name and str(it_name).startswith("SYSTEM: "):
                    tmpl_it = tmpl_items_by_name[it_name]
                    desired_pos = tmpl_it.get("pos")
                    desired_pos_rel = tmpl_it.get("pos_rel")
                    if desired_pos and it.get("pos") != desired_pos:
                        it["pos"] = dict(desired_pos)
                        scenes_updated.add(scene_name)
                    if desired_pos_rel and it.get("pos_rel") != desired_pos_rel:
                        it["pos_rel"] = dict(desired_pos_rel)
                        scenes_updated.add(scene_name)

        max_id = max((int(it.get("id", 0)) for it in scene_items), default=0)

        for tmpl_item in tmpl_scene.get("settings", {}).get("items", []):
            item_name = tmpl_item.get("name")
            if item_name == "SYSTEM: State" and has_legacy_state and not compact_layout:
                continue
            if item_name not in existing_item_names:
                max_id += 1
                new_item = copy.deepcopy(tmpl_item)
                new_item["id"] = max_id
                actual_source = existing_sources_by_name.get(item_name)
                if actual_source:
                    new_item["source_uuid"] = actual_source.get("uuid", new_item.get("source_uuid"))
                if item_name == "SYSTEM: Background":
                    scene_items.insert(0, new_item)
                else:
                    scene_items.append(new_item)
                existing_item_names.add(item_name)
                scenes_updated.add(scene_name)

        scene_settings["id_counter"] = max(int(scene_settings.get("id_counter", 0)), max_id + 1)

    if compact_layout:
        referenced_names = {
            it.get("name")
            for s in target_data["sources"]
            if isinstance(s, dict) and s.get("id") == "scene"
            for it in s.get("settings", {}).get("items", [])
        }
        before_len = len(target_data["sources"])
        target_data["sources"] = [
            s
            for s in target_data["sources"]
            if not (
                isinstance(s, dict)
                and str(s.get("name", "")).startswith("SYSTEM: State [")
                and s.get("name") not in referenced_names
            )
        ]
        if len(target_data["sources"]) != before_len:
            settings_updated.append("SYSTEM: State (consolidated)")

    has_changes = bool(added_sources or scenes_updated or settings_updated)
    if has_changes and not dry_run:
        target_mode = target_path.stat().st_mode & 0o777
        if backup:
            ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
            bak_path = target_path.with_name(f"{target_path.name}.bak.{ts}")
            shutil.copy2(target_path, bak_path)
            log.info("created safety backup: %s", bak_path)
            existing_baks = sorted(
                target_path.parent.glob(f"{target_path.name}.bak.*"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            for stale_bak in existing_baks[5:]:
                stale_bak.unlink(missing_ok=True)

        payload = json.dumps(target_data, indent=4, ensure_ascii=False) + "\n"
        fd, tmp_name = tempfile.mkstemp(prefix=f".{target_path.name}.", dir=target_path.parent)
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(tmp_path, target_mode or 0o644)
            os.replace(tmp_path, target_path)
        finally:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
        log.info(
            "synchronized collection: %s (added %d sources, updated %d scenes, synced %d source settings)",
            target_path,
            len(added_sources),
            len(scenes_updated),
            len(settings_updated),
        )

    return {
        "status": "updated" if has_changes else "in_sync",
        "added_sources": added_sources,
        "scenes_updated": sorted(list(scenes_updated)),
        "settings_updated": sorted(settings_updated),
    }


def _candidate_obs_scene_dirs() -> list[Path]:
    dirs: list[Path] = []
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        if appdata:
            dirs.append(Path(appdata) / "obs-studio" / "basic" / "scenes")
        dirs.append(Path.home() / "AppData" / "Roaming" / "obs-studio" / "basic" / "scenes")
    elif sys.platform == "darwin":
        dirs.append(Path.home() / "Library" / "Application Support" / "obs-studio" / "basic" / "scenes")
    else:
        xdg = os.environ.get("XDG_CONFIG_HOME")
        if xdg:
            dirs.append(Path(xdg) / "obs-studio" / "basic" / "scenes")
        dirs.append(Path.home() / ".config" / "obs-studio" / "basic" / "scenes")
        dirs.append(
            Path.home() / ".var" / "app" / "com.obsproject.Studio" / "config" / "obs-studio" / "basic" / "scenes"
        )
    deduped: list[Path] = []
    for d in dirs:
        if d not in deduped:
            deduped.append(d)
    return deduped


def get_default_obs_path() -> Path:
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        if appdata:
            return Path(appdata) / "obs-studio" / "basic" / "scenes" / "SYSTEM.json"
        return Path.home() / "AppData" / "Roaming" / "obs-studio" / "basic" / "scenes" / "SYSTEM.json"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "obs-studio" / "basic" / "scenes" / "SYSTEM.json"
    return Path.home() / ".config" / "obs-studio" / "basic" / "scenes" / "SYSTEM.json"


def discover_obs_collection_path() -> Path:
    """Locate an existing SYSTEM Broadcast Templates collection across native/Flatpak/OS paths."""
    for scenes_dir in _candidate_obs_scene_dirs():
        if not scenes_dir.is_dir():
            continue
        preferred = [scenes_dir / "SYSTEM.json", scenes_dir / "SYSTEM_Broadcast_Templates.json"]
        others = sorted(
            p for p in scenes_dir.glob("*.json") if p not in preferred
        )
        for candidate in [*preferred, *others]:
            if not candidate.is_file():
                continue
            try:
                parsed = json.loads(candidate.read_text(encoding="utf-8"))
                if isinstance(parsed, dict) and parsed.get("name") == COLLECTION_NAME:
                    return candidate
            except (OSError, json.JSONDecodeError):
                continue
    return get_default_obs_path()


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    default_obs_path = discover_obs_collection_path()

    parser = argparse.ArgumentParser(description="Safely sync SYSTEM sources into active OBS collection")
    parser.add_argument("--target", default=str(default_obs_path), help="Path to SYSTEM.json")
    parser.add_argument("--dry-run", action="store_true", help="Inspect changes without writing")
    parser.add_argument("--port", type=int, default=None, help="Override bridge port (http://localhost:<port>)")
    parser.add_argument("--base-url", default=None, help="Override base URL for overlay sources")
    parser.add_argument(
        "--compact-layout",
        action="store_true",
        help="Migrate SYSTEM sources to exact bounding-box sizes (?fit=1) and optimal coordinates",
    )
    args = parser.parse_args()

    base_url = args.base_url or (f"http://localhost:{args.port}" if args.port is not None else None)
    target = Path(args.target)
    res = sync_collection(target, dry_run=args.dry_run, compact_layout=args.compact_layout, base_url=base_url)
    print(f"Sync result: {res['status']}")
    if res["added_sources"]:
        print(f"Added sources: {', '.join(res['added_sources'])}")
    if res["scenes_updated"]:
        print(f"Updated scenes: {', '.join(res['scenes_updated'])}")
    if res.get("settings_updated"):
        print(f"Synced settings: {', '.join(res['settings_updated'])}")
    if res["status"] == "in_sync":
        print("All SYSTEM sources are already up to date!")


if __name__ == "__main__":
    main()
