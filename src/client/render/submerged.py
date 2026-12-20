"""Composite swimming animals between cached background and foreground tiles."""

import math

import pygame


def _in_water(world, entity):
    for x in range(math.floor(entity.x), math.ceil(entity.x + entity.width)):
        for y in range(math.floor(entity.y), math.ceil(entity.y + entity.height)):
            block = world.get_block(x, y, 0)
            if block.block_id == "water" and entity.y < y + block.fluid_height_ratio():
                return True
    return False


def draw_swimming_animals(render, entities):
    from src.client.aquatic import AquaticSkeleton
    from src.server.entities.animal import AnimalSkeleton

    world = render.client_world
    swimmers, remaining = [], []
    for entity in entities:
        if isinstance(entity.skeleton, (AquaticSkeleton, AnimalSkeleton)) and _in_water(world, entity):
            swimmers.append(entity)
        else:
            remaining.append(entity)
    if not swimmers:
        return entities

    screen = render.screen
    layer = getattr(render, "_swimmer_layer", None)
    if layer is None or layer.get_size() != screen.get_size():
        layer = render._swimmer_layer = pygame.Surface(screen.get_size(), pygame.SRCALPHA)
    bs = int(render.block_size)
    # Record the actual projected parts, including the squid's offset arms.
    # The guardian beam is drawn directly to the effects surface.
    dirty = []

    def draw_part(*args, **kwargs):
        rect = layer.blit(*args, **kwargs)
        if rect:
            dirty.append(rect)
        return rect

    original_blit = render.blit
    render.blit = draw_part
    try:
        render.draw_entities(z_filter=0, entities=swimmers)
    finally:
        render.blit = original_blit

    # Each cell is composited once even where animals overlap.
    ox, oy = map(round, render.trans_world_location((0, 0)))
    cells = set()
    for part in dirty:
        for x in range((part.left - ox) // bs, (part.right - 1 - ox) // bs + 1):
            for y in range((oy - part.bottom) // bs, (oy - part.top - 1) // bs + 1):
                cells.add((x, y))

    # The cached terrain already contains both layers. Replace only pixels
    # covered by a model, retaining the model's alpha through the water blend.
    screen_rect = screen.get_rect()
    for x, y in cells:
        left, top = ox + x * bs, oy - (y + 1) * bs
        rect = pygame.Rect(left, top, bs, bs).clip(screen_rect)
        if not rect:
            continue
        tile = layer.subsurface(rect)
        bounds = tile.get_bounding_rect()
        if not bounds:
            continue
        block = world.get_block(x, y, 0)
        if block.block_id == "water":
            water = render.get_tinted_surface(block.get_texture(bs), render.get_world_light_tint(x, y))
            alpha = pygame.surfarray.array_alpha(tile)
            tile.blit(water, (left - rect.x, top + bs - water.get_height() - rect.y))
            pygame.surfarray.pixels_alpha(tile)[:] = alpha
        if not block.solid or block.has_transparent_pixels:
            screen.blit(tile, (rect.x + bounds.x, rect.y + bounds.y), bounds)
        tile.fill((0, 0, 0, 0))
    return remaining
