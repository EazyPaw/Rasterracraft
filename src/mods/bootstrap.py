"""Read graphics backend requests before SDL creates its first window.

No mod code is imported here. The environment always takes precedence. Mods
enabled after window creation can initialize their backend on the render thread.
"""

import json
from pathlib import Path
from typing import Literal

from .manifest import INTEGRATED_MODS_PATH, ModInfo, mod_paths


def preferred_shader_mode(root: str | Path) -> Literal["auto", "always"]:
    root = Path(root)
    directory = root / "mods"
    try:
        enabled = json.loads((directory / "enabled.json").read_text(encoding="utf-8"))["enabled"]
        if not isinstance(enabled, list) or any(not isinstance(key, str) for key in enabled):
            return "auto"
        enabled = set(enabled)
        candidates = {}
        seen_paths = set()
        for source in (root / INTEGRATED_MODS_PATH, directory):
            try:
                paths = mod_paths(source)
            except OSError:
                continue
            for path in paths:
                try:
                    info = ModInfo.read(path)
                    if info.source_key not in candidates and info.path not in seen_paths:
                        candidates[info.source_key] = info
                        seen_paths.add(info.path)
                except Exception:
                    # Invalid ZIPs/manifests are diagnosed by the real loader;
                    # a backend preference must never prevent opening the game.
                    continue
        counts = {}
        for info in candidates.values():
            counts[info.namespace] = counts.get(info.namespace, 0) + 1
        for info in candidates.values():
            # Match exactly the source selected by the main-menu loader. Old
            # namespace-only preferences remain valid for a unique source;
            # duplicate versions must never select an arbitrary GPU backend.
            selected = info.source_key in enabled or (
                info.namespace in enabled and counts[info.namespace] == 1)
            if selected and info.compatible and info.supports("client") and info.render_backend == "opengl":
                return "always"
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return "auto"
