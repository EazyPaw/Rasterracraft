"""Minecraft 1.8.9 skin alpha rules and independent player textures."""

import io
import pygame
from .profiles import ProfileError, validate_png


def decode_skin(data):
    validate_png(data)
    try:
        source = pygame.image.load(io.BytesIO(data), "skin.png")
    except pygame.error as error:
        raise ProfileError("decodeSkin") from error
    image = pygame.Surface((64, 64), pygame.SRCALPHA)
    image.blit(source, (0, 0))
    if source.get_height() == 32:
        # ImageBufferDownload.parseUserSkin: mirror all six faces of each limb.
        for offset, destination in ((0, 16), (40, 32)):
            for sx, sy, dx, dy, height in ((4, 16, 4, 48, 4), (8, 16, 8, 48, 4),
                                          (8, 20, 0, 52, 12), (4, 20, 4, 52, 12),
                                          (0, 20, 8, 52, 12), (12, 20, 12, 52, 12)):
                crop = source.subsurface((sx + offset, sy, 4, height))
                image.blit(pygame.transform.flip(crop, True, False), (destination + dx, dy))
    for rect in ((0, 0, 32, 16), (0, 16, 64, 16), (16, 48, 32, 16)):
        image.fill((0, 0, 0, 255), rect, special_flags=pygame.BLEND_RGBA_MAX)
    for rect in ((32, 0, 32, 32), (0, 32, 16, 16), (16, 32, 24, 16),
                 (40, 32, 16, 16), (0, 48, 16, 16), (48, 48, 16, 16)):
        region = image.subsurface(rect)
        if all(region.get_at((x, y)).a >= 128
               for x in range(region.get_width()) for y in range(region.get_height())):
            region.fill((255, 255, 255, 0), special_flags=pygame.BLEND_RGBA_MULT)
    return image


def avatar(texture, size=108):
    result = pygame.Surface((size, size), pygame.SRCALPHA)
    # ModelPlayer: 8px head, inflated by 0.5px on each side for the hat.
    inner = round(size * 8 / 9)
    result.blit(pygame.transform.scale(texture.subsurface((8, 8, 8, 8)), (inner, inner)),
                ((size - inner) // 2, (size - inner) // 2))
    result.blit(pygame.transform.scale(texture.subsurface((40, 8, 8, 8)), (size, size)), (0, 0))
    return result


def replace_skin(model, texture, skin_model="default"):
    from src.client.entity_skeleton import BodyPart
    model.texture = texture
    model.skin_model = skin_model
    model._part_textures = model._biped_textures(player=True)
    model._part_textures[model.FRONT] = model._front_player_textures()
    if skin_model == "slim":
        for facing, parts in model._part_textures.items():
            for position in ("front", "back"):
                front_view = facing == model.FRONT
                left = position == "back" if front_view else (position == "front") == (facing == model.LEFT)
                for wear in (False, True):
                    uv = ((48, 48) if left else (40, 32)) if wear else ((32, 48) if left else (40, 16))
                    name = position + "_arm" + ("_overlay" if wear else "")
                    parts[name] = (model._box_front(uv, (3, 12, 4)) if front_view
                                   else model._box_side(uv, (3, 12, 4), positive=facing == model.LEFT))
    for overlay, source_name in model.SKIN_OVERLAY_PARTS.items():
        if overlay not in model.body:
            source = model.body[source_name]
            model.body[overlay] = BodyPart(overlay, model._part_textures[model.RIGHT][overlay],
                                           source.anchor, source.pivot, layer=source.layer + .1)
        model.body[overlay].inflate = .5 if source_name == "head" else .25
    model._current_texture_side = None
    model._profile_patch_texture = texture
