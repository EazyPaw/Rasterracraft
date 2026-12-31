"""Small, validated, atomically persisted client preferences."""

import json
import math
import os
from pathlib import Path
import tempfile
from typing import NamedTuple


class RenderBudget(NamedTuple):
    sky_divisor: int
    shaft_divisor: int
    shaft_samples: int
    bloom_divisor: int
    bloom_levels: int
    detail: int


BUDGETS = {
    "performance": RenderBudget(4, 8, 12, 6, 3, 0),
    "high": RenderBudget(3, 6, 24, 4, 4, 1),
    "ultra": RenderBudget(2, 4, 48, 2, 5, 2),
}


PRESETS = {
    "off": (0, 0),
    "performance": (2, 4),
    "high": (3, 6),
    "ultra": (4, 8),
}
DEFAULTS = {
    "quality": "ultra",
    "bloom": 0.75,
    "screen_bloom": True,
    "bloom_threshold": 0.75,
    "silver_rim": True,
    "shadows": 0.70,
    "parallax": 1.0,
    "volumetric_light": True,
    "shaft_strength": 0.75,
    "bloom_radius": 1.0,
    "caustics": True,
    "water_reflections": True,
    "vignette": 0.12,
    "world_seed": None,
    "rim_width": 1.0,
    "cloud_style": "reference",
    "scenery_enabled": True,
    "scenery_brightness": 0.80,
    "scenery_twilight_brightness": 0.40,
    "saturation": 1.0,
    "contrast": 1.0,
    "exposure": 0.0,
    "temperature": 0.0,
    "tint": 0.0,
    "tone_mapping": 0.0,
    "bloom_texture_color": True,
    "bloom_temperature": 6500,
    "bloom_temperature_strength": 0.35,
    "rain_water_reflections": False,
    "player_occlusion": False,
    "shaft_style": "smooth",
    "storm_effects": True,
    "rainbow": True,
}

NUMERIC_RANGES = {
    "bloom_threshold": (.4,1), "shaft_strength": (0,1.5), "bloom_radius": (.5,2),
    "bloom": (0,1), "shadows": (0,1), "parallax": (0,2), "vignette": (0,1), "rim_width": (0,4),
    "scenery_brightness": (0,1.5), "scenery_twilight_brightness": (0,1),
    "saturation": (0,2), "contrast": (.5,1.5), "exposure": (-2,2),
    "temperature": (-1,1), "tint": (-1,1), "tone_mapping": (0,1),
    "bloom_temperature": (2000,12000), "bloom_temperature_strength": (0,1),
}


def numeric_value(key, number):
    if isinstance(number, bool) or not isinstance(number, (float,int)) or not math.isfinite(number):
        raise ValueError(f"{key} must be a finite number")
    low, high = NUMERIC_RANGES[key]
    return max(low, min(high, number))


def read(path):
    values = dict(DEFAULTS)
    if Path(path).exists():
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("settings.json must contain an object")
        values.update({key: raw[key] for key in DEFAULTS if key in raw})
    if not isinstance(values["quality"], str) or values["quality"] not in PRESETS:
        raise ValueError("quality must be off, performance, high, or ultra")
    if values["cloud_style"] not in ("reference", "voxel"):
        raise ValueError("cloud_style must be reference or voxel")
    if values["shaft_style"] not in ("smooth", "voxel"):
        raise ValueError("shaft_style must be smooth or voxel")
    for key in NUMERIC_RANGES:
        values[key] = numeric_value(key, values[key])
    for key in ("screen_bloom", "silver_rim", "caustics", "volumetric_light", "water_reflections", "scenery_enabled", "bloom_texture_color",
                "rain_water_reflections", "player_occlusion", "storm_effects", "rainbow"):
        if type(values[key]) is not bool:
            raise ValueError(f"{key} must be true or false")
    seed = values["world_seed"]
    if seed is not None and (isinstance(seed, bool) or not isinstance(seed, (int, str))):
        raise ValueError("world_seed must be null, an integer, or a seed string")
    if isinstance(seed, str) and not seed.strip():
        values["world_seed"] = None
    return values


def write(path, values):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     suffix=".tmp", delete=False) as stream:
        temporary = Path(stream.name)
        json.dump(values, stream, indent=2, ensure_ascii=False)
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
