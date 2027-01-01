"""Persistent preferences for the game client."""

import json
import logging
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path

from src.client.camera import CameraMode


CLIENT_SETTINGS_PATH = Path("client_config.json")
FRAME_RATE_LIMITS = (30, 60, 120, 144, 165, 240, 250, 0)
LANGUAGES = ("zh_CN", "en_US")


@dataclass(frozen=True)
class ClientSettings:
    master_volume: int = 100
    max_fps: int = 250
    camera_mode: CameraMode = CameraMode.MOUSE_LEAD
    language: str = "zh_CN"
    pixelate_capes: bool = True

    @classmethod
    def load(cls, path: Path) -> "ClientSettings":
        defaults = cls()
        try:
            values = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return defaults
        except (OSError, ValueError) as error:
            logging.warning("Could not read client settings from %s: %s", path, error)
            return defaults
        if not isinstance(values, dict):
            logging.warning("Expected an object in client settings at %s", path)
            return defaults

        volume = values.get("master_volume")
        fps = values.get("max_fps")
        language = values.get("language")
        pixelate = values.get("pixelate_capes")
        try:
            camera = CameraMode(values.get("camera_mode"))
        except ValueError:
            camera = defaults.camera_mode
        return cls(
            master_volume=volume if type(volume) is int and 0 <= volume <= 100
            else defaults.master_volume,
            max_fps=fps if type(fps) is int and fps in FRAME_RATE_LIMITS else defaults.max_fps,
            camera_mode=camera,
            language=language if language in LANGUAGES else defaults.language,
            pixelate_capes=pixelate if isinstance(pixelate, bool) else defaults.pixelate_capes,
        )

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        stream = tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, suffix=".tmp", delete=False
        )
        temporary = Path(stream.name)
        try:
            with stream:
                json.dump(asdict(self), stream, indent=2)
                stream.write("\n")
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
