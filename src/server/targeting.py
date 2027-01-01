"""Shared block and entity picking for client previews and server actions."""

import math
from src.server.block_class import PlacementContext
from src.server.dragon_geometry import damage_targets

INTERACTION_REACH_GRACE = 2.0


def player_eye(player):
    return (player.x + player.width * 0.5,
            player.y + getattr(player, "eye_height", player.height * 0.85))


def pick_hovered_block(world, cursor, fore_place=False):
    """Pick at the cursor's projected position, in the current layer order."""
    x, y = map(math.floor, cursor)
    foreground = world.get_block(x, y, 0)
    background = world.get_block(x, y, 1)
    local_x, local_y = cursor[0] - x, cursor[1] - y

    def contains(block):
        return block.block_id != "air" and any(
            box.min_x <= local_x <= box.max_x and box.min_y <= local_y <= box.max_y
            for box in block.get_selection_box()
        )

    if fore_place:
        if foreground.solid and contains(foreground):
            return foreground, 0
        if background.solid and contains(background):
            return background, 1
        if foreground.block_id in ("air", "water") or contains(foreground):
            return foreground, 0
    else:
        if contains(foreground):
            return foreground, 0
        if background.block_id in ("air", "water") or contains(background):
            return background, 1
    return None


def block_placement_context(block, position, player, cursor, fore_place):
    """Compute the entry face of the selected shape and preserve the click point."""
    x, y, z = position
    eye = player_eye(player)
    direction = cursor[0] - eye[0], cursor[1] - eye[1]
    shape = tuple(box.translated(x, y) for box in block.get_selection_box())
    if any(
        box.min_x < eye[0] < box.max_x and box.min_y < eye[1] < box.max_y
        for box in shape
    ):
        return PlacementContext(None, eye, direction, z, fore_place)

    hits = []
    for box in shape:
        for axis, low, high, low_face, high_face, other_low, other_high in (
            (0, box.min_x, box.max_x, "left", "right", box.min_y, box.max_y),
            (1, box.min_y, box.max_y, "bottom", "top", box.min_x, box.max_x),
        ):
            delta = direction[axis]
            if abs(delta) < 1e-8:
                continue
            boundary, face = (low, low_face) if delta > 0 else (high, high_face)
            t = (boundary - eye[axis]) / delta
            other = eye[1 - axis] + t * direction[1 - axis]
            if 0 <= t <= 1 and other_low - 1e-8 <= other <= other_high + 1e-8:
                hits.append((t, face))
    return PlacementContext(min(hits)[1] if hits else None, eye, direction, z, fore_place)


def ray_box_distance(origin, direction, bounds, reach):
    entry, exit_ = 0.0, reach
    for start, delta, low, high in zip(origin, direction, bounds[:2], bounds[2:]):
        if abs(delta) < 1e-12:
            if start < low or start > high:
                return None
            continue
        near, far = sorted(((low - start) / delta, (high - start) / delta))
        entry, exit_ = max(entry, near), min(exit_, far)
        if entry > exit_:
            return None
    return entry


def pick_source_water(player, context, *, include_lava=False):
    """Resolve the first water source or obstructing block along the use ray."""
    direction = context.ray_direction if context else (0.0, 0.0)
    length = math.hypot(*direction)
    if length < 1e-12:
        angle = math.radians(player.look_angle)
        horizontal = 1 if player.facing == 1 else -1
        direction = horizontal * math.cos(angle), math.sin(angle)
    else:
        direction = direction[0] / length, direction[1] / length
    origin = player_eye(player)
    reach = float(player.block_interaction_range)
    end_x = origin[0] + direction[0] * reach
    end_y = origin[1] + direction[1] * reach
    z = context.target_z if context else getattr(player, "z", 0)
    world = player.world
    nearest_water = None
    nearest_solid = reach + 1
    for x in range(math.floor(min(origin[0], end_x)), math.floor(max(origin[0], end_x)) + 1):
        if x // 16 not in player.client_loaded_regions or not world.is_chunk_loaded(x // 16):
            continue
        for y in range(max(0, math.floor(min(origin[1], end_y))),
                       min(world.attribute.MAX_BUILD_HEIGHT, math.floor(max(origin[1], end_y)) + 1)):
            block = world.get_block(x, y, z)
            if (block.block_id == "water" or include_lava and block.block_id == "lava") and block.is_source:
                hit = ray_box_distance(origin, direction, (x, y, x + 1, y + 1), reach)
                if hit is not None and (nearest_water is None or hit < nearest_water[0]):
                    nearest_water = hit, block
            for box in block.get_collision_box():
                hit = ray_box_distance(origin, direction, (
                    x + box.min_x, y + box.min_y, x + box.max_x, y + box.max_y,
                ), reach)
                if hit is not None:
                    nearest_solid = min(nearest_solid, hit)
    if nearest_water is not None and nearest_water[0] < nearest_solid:
        return nearest_water[1]
    return None


def pick_entity(player, world, entities, direction, *, include_non_attackable=False):
    """Return the first eligible live entity before any blocking geometry."""
    try:
        dx, dy = map(float, direction)
        length = math.hypot(dx, dy)
        reach = max(0.0, float(player.interact_range))
    except (TypeError, ValueError, OverflowError):
        return None
    if not all(math.isfinite(v) for v in (dx, dy, length, reach)) or length < 1e-12:
        return None
    direction = dx / length, dy / length
    origin = player_eye(player)
    best, distance = None, reach
    for entity in (part for parent in entities for part in damage_targets(parent)):
        if (entity is player or getattr(entity, "removed", False)
                or getattr(entity, "health", 0) <= 0
                or not (include_non_attackable or getattr(entity, "attackable", True))
                or int(getattr(entity, "z", 0)) != int(getattr(player, "z", 0))
                or getattr(entity, "world", world) is not world):
            continue
        hit = ray_box_distance(origin, direction, (
            entity.x, entity.y, entity.x + entity.width, entity.y + entity.height,
        ), distance)
        if hit is not None and (best is None or hit < distance):
            best, distance = entity, hit
    if best is None:
        return None
    end = origin[0] + direction[0] * distance, origin[1] + direction[1] * distance
    for x in range(math.floor(min(origin[0], end[0])) - 1,
                   math.floor(max(origin[0], end[0])) + 2):
        for y in range(math.floor(min(origin[1], end[1])) - 1,
                       math.floor(max(origin[1], end[1])) + 2):
            block = world.get_block(x, y, int(getattr(player, "z", 0)))
            for box in block.get_collision_box():
                hit = ray_box_distance(origin, direction, (
                    x + box.min_x, y + box.min_y, x + box.max_x, y + box.max_y,
                ), distance)
                if hit is not None:
                    return None
    return best
