"""Smart scene collection synchronizer for OBS Studio.

Safely merges new SYSTEM browser sources (like SYSTEM: Goal, SYSTEM: TTS)
into an existing user OBS scene collection WITHOUT overwriting, removing,
or reordering any user-configured sources (PipeWire, ALSA, DroidCam, etc.).
"""

import json
import logging
import os
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path

# Add project root to sys.path
PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from obs.generate_collection import build_collection  # noqa: E402

log = logging.getLogger("sync_scenes")


def sync_collection(
    target_path: Path,
    dry_run: bool = False,
    backup: bool = True,
    compact_layout: bool = False,
) -> dict:
    """Safely inject missing SYSTEM sources into an existing OBS collection.

    When compact_layout=True, migrates existing SYSTEM browser sources to their
    exact bounding-box sizes (?fit=1), optimal FPS/shutdown settings, and
    coordinates without touching any user-created sources or audio routing.

    Returns a summary dict with added sources, updated scenes, and synced settings.
    """
    if not target_path.exists():
        log.warning("target collection does not exist: %s", target_path)
        return {"status": "not_found", "added_sources": [], "scenes_updated": [], "settings_updated": []}

    target_data = json.loads(target_path.read_text(encoding="utf-8"))
    template_data = build_collection()

    existing_sources_by_name = {s.get("name"): s for s in target_data.get("sources", [])}
    template_sources_by_name = {s.get("name"): s for s in template_data.get("sources", [])}

    added_sources = []
    scenes_updated = set()
    settings_updated = []

    # 1. Identify missing SYSTEM browser sources & sync safe settings
    for name, tmpl_source in template_sources_by_name.items():
        if not name.startswith("SYSTEM: "):
            continue
        if tmpl_source.get("id") == "scene":
            continue

        if name not in existing_sources_by_name:
            target_data["sources"].append(tmpl_source)
            existing_sources_by_name[name] = tmpl_source
            added_sources.append(name)
        else:
            # Sync critical visual/performance settings without touching user audio routing
            curr = existing_sources_by_name[name]
            curr_settings = curr.setdefault("settings", {})
            tmpl_settings = tmpl_source.get("settings", {})
            curr_url = str(curr_settings.get("url", ""))
            is_already_fit = "fit=1" in curr_url or "fit=true" in curr_url

            keys_to_sync = ["restart_when_active", "shutdown", "fps"]
            if compact_layout or is_already_fit:
                keys_to_sync.extend(["width", "height"])
            if compact_layout:
                keys_to_sync.append("url")

            changed = False
            for key in keys_to_sync:
                if key in tmpl_settings and curr_settings.get(key) != tmpl_settings[key]:
                    curr_settings[key] = tmpl_settings[key]
                    changed = True
            if changed:
                settings_updated.append(name)

    # 2. Inject missing items into existing scenes (and optionally migrate coordinates/legacy state sources)
    template_scenes = {s.get("name"): s for s in template_data.get("sources", []) if s.get("id") == "scene"}

    for target_source in target_data.get("sources", []):
        if target_source.get("id") != "scene":
            continue
        scene_name = target_source.get("name")
        tmpl_scene = template_scenes.get(scene_name)
        if not tmpl_scene:
            continue  # User-created scene (e.g. 'camera') — DO NOT TOUCH!

        scene_settings = target_source.setdefault("settings", {})
        scene_items = scene_settings.setdefault("items", [])

        tmpl_items_by_name = {
            it.get("name"): it for it in tmpl_scene.get("settings", {}).get("items", [])
        }

        # When migrating to compact_layout, consolidate legacy "SYSTEM: State [*]" into unified "SYSTEM: State"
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

        # In compact_layout mode, also update positions (both pos and OBS 30+ pos_rel) of existing SYSTEM items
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

        # Find highest ID currently in use
        max_id = max((it.get("id", 0) for it in scene_items), default=0)

        # Check which template items are missing in this scene
        for tmpl_item in tmpl_scene.get("settings", {}).get("items", []):
            item_name = tmpl_item.get("name")
            if item_name == "SYSTEM: State" and has_legacy_state and not compact_layout:
                continue
            if item_name not in existing_item_names:
                max_id += 1
                new_item = dict(tmpl_item)
                new_item["id"] = max_id
                actual_source = existing_sources_by_name.get(item_name)
                if actual_source:
                    new_item["source_uuid"] = actual_source.get("uuid", new_item["source_uuid"])
                scene_items.append(new_item)
                existing_item_names.add(item_name)
                scenes_updated.add(scene_name)

        scene_settings["id_counter"] = max_id + 1

    # Remove orphaned legacy "SYSTEM: State [*]" sources when compact_layout migrated all references
    if compact_layout:
        referenced_names = {
            it.get("name")
            for s in target_data.get("sources", [])
            if s.get("id") == "scene"
            for it in s.get("settings", {}).get("items", [])
        }
        before_len = len(target_data.get("sources", []))
        target_data["sources"] = [
            s
            for s in target_data.get("sources", [])
            if not (str(s.get("name", "")).startswith("SYSTEM: State [") and s.get("name") not in referenced_names)
        ]
        if len(target_data["sources"]) != before_len:
            settings_updated.append("SYSTEM: State (consolidated)")

    has_changes = bool(added_sources or scenes_updated or settings_updated)
    if has_changes and not dry_run:
        # Create timestamped backup and retain at most 5 most recent backups
        if backup:
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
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

        # Atomically write merged collection
        payload = json.dumps(target_data, indent=4, ensure_ascii=False)
        fd, tmp_name = tempfile.mkstemp(prefix=f".{target_path.name}.", dir=target_path.parent)
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
            os.replace(tmp_path, target_path)
        finally:
            tmp_path.unlink(missing_ok=True)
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


def get_default_obs_path() -> Path:
    import os

    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        if appdata:
            return Path(appdata) / "obs-studio" / "basic" / "scenes" / "SYSTEM.json"
        return Path.home() / "AppData" / "Roaming" / "obs-studio" / "basic" / "scenes" / "SYSTEM.json"
    return Path.home() / ".config" / "obs-studio" / "basic" / "scenes" / "SYSTEM.json"


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    default_obs_path = get_default_obs_path()

    import argparse

    parser = argparse.ArgumentParser(description="Safely sync SYSTEM sources into active OBS collection")
    parser.add_argument("--target", default=str(default_obs_path), help="Path to SYSTEM.json")
    parser.add_argument("--dry-run", action="store_true", help="Inspect changes without writing")
    parser.add_argument(
        "--compact-layout",
        action="store_true",
        help="Migrate SYSTEM sources to exact bounding-box sizes (?fit=1) and optimal coordinates",
    )
    args = parser.parse_args()

    target = Path(args.target)
    res = sync_collection(target, dry_run=args.dry_run, compact_layout=args.compact_layout)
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
