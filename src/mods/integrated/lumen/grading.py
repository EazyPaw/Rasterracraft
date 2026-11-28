"""Pixel color transforms for the software fallback; no spatial filtering."""

import numpy as np
import pygame


KEYS = ("saturation", "contrast", "exposure", "temperature", "tint", "tone_mapping")
NEUTRAL = (1, 1, 0, 0, 0, 0)


def grade_rgb(rgb, settings):
    color = np.asarray(rgb, dtype=np.float32) / 255
    gain = 1 + settings["temperature"] * np.asarray((.12,.015,-.14),dtype=np.float32) + settings["tint"] * np.asarray((.065,-.09,.065),dtype=np.float32)
    color = np.maximum(0, color * gain * 2 ** settings["exposure"])
    if settings["tone_mapping"]:
        tone = np.clip(color * (2.51*color+.03) / (color*(2.43*color+.59)+.14), 0, 1)
        color += (tone-color) * settings["tone_mapping"]
    if settings["saturation"] != 1:
        luma = color @ np.asarray((.2126,.7152,.0722),dtype=np.float32)
        color = luma[...,None] + (color-luma[...,None]) * settings["saturation"]
    if settings["contrast"] != 1:
        color = (color-.5) * settings["contrast"] + .5
    return np.clip(np.rint(color * 255), 0, 255).astype(np.uint8)


def apply(surface, settings):
    if tuple(settings[k] for k in KEYS) == NEUTRAL:
        return
    pixels = pygame.surfarray.pixels3d(surface)
    pixels[:] = grade_rgb(pixels, settings)
    del pixels
