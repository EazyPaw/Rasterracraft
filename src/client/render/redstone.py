"""Small cached projections assembled from the bundled block atlas."""
from functools import lru_cache

import pygame


def texture(b, size, manager):
    return _render(manager, max(1, round(size)), b.block_id, b._texture_path,
                   b.facing, b.mount, b.power, b.mask, b.delay, b.locked,
                   b.inverted, b.extended, b.open, b.powered, b.light_source)


@lru_cache(maxsize=512)
def _render(manager, size, key, path, face, mount, power, mask, delay, locked,
            inverted, extended, opened, powered, light):
    def tile(label):
        return manager.get_texture_img("blocks." + label)

    src = manager.get_texture_img(path)
    out = pygame.Surface((16, 16), pygame.SRCALPHA)
    if key == "redstone_wire":
        arms = mask & 15
        if arms in (1, 4, 5):
            out.blit(tile("redstone_dust_line"), (0, 0))
        elif arms in (2, 8, 10):
            out.blit(pygame.transform.rotate(tile("redstone_dust_line"), 90), (0, 0))
        else:
            out.blit(src, (0, 0))
            for i, rect in enumerate(((11, 0, 5, 16), (0, 0, 16, 5),
                                      (0, 0, 5, 16), (0, 11, 16, 5))):
                if not arms & (1 << i):
                    out.fill((0, 0, 0, 0), rect)
        f = power / 15
        color = (round(102+153*f) if power else 77,
                 max(0, round(255*(f*f*.7-.5))), 0)
        out.fill(color, special_flags=pygame.BLEND_RGB_MULT)
        if mask & 48:
            out.blit(tile("redstone_block"), (6, 6), (6, 6, 4, 4))
    elif key in ("repeater", "comparator"):
        out.blit(tile(key + ("_on" if power else "_off")), (0, 0))
        def pin(x, y, lit):
            out.blit(tile("redstone_torch_on" if lit else "redstone_torch_off"),
                     (x-2, y-2), (6, 5, 4, 4))
        pin(8, 4, power if key == "repeater" else inverted)
        if key == "comparator":
            pin(5, 12, power)
            pin(11, 12, power)
        elif locked:
            out.blit(tile("bedrock"), (2, 6+delay), (0, 0, 12, 3))
        else:
            pin(8, 6+2*delay, power)
        out = pygame.transform.rotate(out, 90*(face-1))
    elif key == "lever":
        out.blit(tile("cobblestone"), (4, 11), (0, 0, 8, 5))
        handle = pygame.transform.rotate(src.subsurface((7, 6, 2, 10)), -28 if power else 28)
        out.blit(handle, handle.get_rect(center=(10 if power else 6, 8)))
    elif key.endswith("_button"):
        h = 2 if power else 4
        out.blit(src, (4, 16-h), (4, 6, 8, h))
        if mount >= 4:
            out.scroll(dy=-6)
            out.fill((0, 0, 0, 0), (0, 10, 16, 6))
    elif key.endswith("_pressure_plate"):
        h = 1 if power else 2
        out.blit(src, (1, 16-h), (1, 6, 14, h))
    elif key == "redstone_lamp":
        out = tile("redstone_lamp_on") if light else src
    elif key == "daylight_detector":
        out.blit(tile("daylight_detector_side"), (0, 10), (0, 10, 16, 6))
        out.blit(tile("daylight_detector_inverted_top") if inverted else src, (0, 10), (0, 0, 16, 2))
    elif key in ("piston", "sticky_piston", "piston_head"):
        if extended:
            out.blit(src, (0, 4), (0, 4, 16, 12))
            out.blit(tile("piston_inner"), (6, 0), (0, 0, 4, 4))
        elif key == "piston_head":
            out.blit(src, (0, 0), (0, 0, 16, 4))
            out.blit(src, (6, 4), (0, 0, 4, 12))
        else:
            out.blit(src, (0, 0))
        if (key == "sticky_piston" and not extended) or inverted:
            out.blit(tile("piston_top_sticky"), (0, 0), (0, 4, 16, 2))
        out = pygame.transform.rotate(out, 90*(face-1))
    elif key in ("dispenser", "dropper"):
        out.blit(src, (0, 0))
        out.blit(tile("piston_side"), (5, 0), (4, 0, 6, 3))
        out = pygame.transform.rotate(out, 90*(face-1))
    elif key == "hopper":
        for y, width in ((0, 16), (4, 12), (7, 8), (10, 4)):
            out.blit(src, (8-width//2, y), (0, y, width, 4))
        if face == 3:
            out.blit(src, (6, 14), (0, 0, 4, 2))
        else:
            out.blit(src, (8 if face == 0 else 0, 10), (0, 0, 8, 4))
    elif key.endswith("trapdoor"):
        if opened and mount >= 4:
            out = src
        elif opened:
            out.blit(src, (13 if mount == 0 else 0, 0), (0, 0, 3, 16))
        else:
            out.blit(src, (0, 0 if inverted else 13), (0, 0, 16, 3))
    elif key.endswith("_fence_gate"):
        for x in (0, 13):
            out.blit(src, (x, 2), (x, 2, 3, 14))
        if not opened:
            for y in (4, 10):
                out.blit(src, (2, y), (2, y, 12, 3))
    elif key == "tripwire":
        for row in range(4):
            out.blit(src, (0, 11), (0, row, 16, 1), special_flags=pygame.BLEND_RGBA_MAX)
    elif key == "tripwire_hook":
        out.blit(tile("planks_oak"), (5, 13), (5, 0, 6, 3))
        out.blit(src, (0, -2))
    elif key.endswith("rail"):
        if powered or power:
            src = manager.get_texture_img(path + "_powered")
        strip = pygame.transform.scale(pygame.transform.rotate(src, 90), (16, 5))
        if mask:
            for x in range(16):
                y = round(11 * (15-x if mask > 0 else x) / 15)
                out.blit(strip, (x, y), (x, 0, 1, 5))
        else:
            out.blit(strip, (0, 11))
    else:
        out = src
    if (key in ("lever", "tripwire_hook") or key.endswith("_button")) and mount < 4:
        out = pygame.transform.rotate(out, 90*(mount-3))
    return pygame.transform.scale(out, (size, size))
