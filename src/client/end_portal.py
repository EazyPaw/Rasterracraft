"""Bounded, shared CPU surfaces for the End portal's layered star field.

Sixteen additive depth layers follow the vanilla renderer's seed and palette.
Compose at 192x64, animate at 6.7 Hz and share three seamless tile phases;
neither per-pixel Python work nor per-portal textures are needed each frame.
"""
from functools import lru_cache
from collections import OrderedDict
import random

import pygame

_scaled_cache = OrderedDict()
_scaled_bytes = 0
_MAX_SCALED_BYTES = 8 * 1024 * 1024


def _scaled(key, build):
    global _scaled_bytes
    if key in _scaled_cache:
        _scaled_cache.move_to_end(key)
        return _scaled_cache[key]
    surface = build()
    byte_size = surface.get_pitch() * surface.get_height()
    while _scaled_cache and (_scaled_bytes + byte_size > _MAX_SCALED_BYTES or len(_scaled_cache) >= 128):
        _, old = _scaled_cache.popitem(last=False)
        _scaled_bytes -= old.get_pitch() * old.get_height()
    if byte_size <= _MAX_SCALED_BYTES:
        _scaled_cache[key] = surface
        _scaled_bytes += byte_size
    return surface


@lru_cache(maxsize=96)
def _star_field(frame):
    rng = random.Random(31100)
    surface = pygame.Surface((192, 64), pygame.SRCALPHA)
    surface.fill((2, 8, 12, 255), (0, 16, 192, 48))
    for layer in range(16):
        strength = 1 / (17 - layer)
        color = (int((rng.random() * .5 + .1) * strength * 255),
                 int((rng.random() * .5 + .4) * strength * 255),
                 int((rng.random() * .5 + .5) * strength * 255), 255)
        stars = pygame.Surface((192, 48))
        for _ in range(18):
            # Integer periods make the animation wrap continuously.
            x = (rng.randrange(192) + frame * (1 + layer % 3) * 2) % 192
            y = (rng.randrange(48) + frame * (1 + layer % 2)) % 48
            pygame.draw.rect(stars, color, (x, y, 2 + layer // 7, 2 + layer // 10))
        surface.blit(stars, (0, 16), special_flags=pygame.BLEND_RGB_ADD)
    return surface


def portal_texture(size, phase, frame):
    def build():
        native = _star_field(frame).subsurface((phase * 64, 0, 64, 64))
        return pygame.transform.scale(native, (max(1, size), max(1, size)))
    return _scaled(("portal", size, phase, frame), build)


def frame_texture(resources, size, eye, facing):
    return _scaled(("frame", resources, size, eye, facing),
                   lambda: _build_frame(resources, size, eye, facing))


def _build_frame(resources, size, eye, facing):
    size = max(1, size)
    frame = pygame.Surface((size, size), pygame.SRCALPHA)

    # Model UVs are in sixteenths even for high-resolution resource packs.
    # Round shared edges once so fractional zoom cannot open a seam.
    def face(texture, uv, bounds, fallback, rotation=0):
        x0, y0, x1, y1 = (round(v * size / 16) for v in bounds)
        dest = pygame.Rect(x0, y0, x1 - x0, y1 - y0)
        if not dest:
            return
        if texture is None:
            frame.fill(fallback, dest)
            return
        w, h = texture.get_size()
        u, v, right, bottom = uv
        left, top = int(u * w / 16), int(v * h / 16)
        crop = texture.subsurface(left, top, max(1, round(right * w / 16) - left),
                                  max(1, round(bottom * h / 16) - top))
        if rotation:
            crop = pygame.transform.rotate(crop, rotation)
        frame.blit(pygame.transform.scale(crop, dest.size), dest)

    side = resources.get_texture_img("blocks.endframe_side")
    top = resources.get_texture_img("blocks.endframe_top")
    # Reserve four rows of the 13-high base for the foreshortened socket.
    face(side, (0, 3, 16, 16), (0, 7, 16, 16), (71, 100, 77))
    face(top, (0, 0, 16, 16), (0, 3, 16, 7), (42, 82, 68), 90 * facing)
    if facing:
        # The socket is almost symmetric. Mark its inward lip for placement.
        x = 13 if facing > 0 else 2
        face(top, (3, 3, 4, 4), (x, 4, x + 1, 6), (215, 224, 151))
    if eye:
        texture = resources.get_texture_img("blocks.endframe_eye")
        # The iris and the raised rim occupy separate islands on the atlas.
        face(texture, (4, 0, 12, 3), (4, 6, 12, 7), (12, 51, 43))
        face(texture, (4, 4, 12, 12), (4, 0, 12, 6), (58, 181, 146))
    return frame
