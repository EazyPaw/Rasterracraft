"""Deterministic, chunk-independent cross section of an ocean monument."""

import random
from functools import lru_cache

from src.server import save_manager
from src.server.blocks import (
    DARK_PRISMARINE,
    GOLD_BLOCK,
    PRISMARINE,
    PRISMARINE_BRICKS,
    SEA_LANTERN,
    WATER,
    WET_SPONGE,
)
from src.server.generator.minecraft_like import MinecraftLike2D
from src.server.location import Location


class OceanMonuments:
    spacing = 32 * 16
    width = 58
    # Local coordinates of the two wing bosses and the penthouse boss.
    elders = ((7, 3), (49, 3), (28, 16))

    def __init__(self, terrain, enabled, max_height=256):
        self.terrain = terrain
        self.oceans = isinstance(terrain, MinecraftLike2D)
        self.enabled = enabled and self.oceans and max_height > terrain.sea_level
        self.candidate_plan = lru_cache(maxsize=256)(self._candidate_plan)
        self.plan = lru_cache(maxsize=256)(self._plan)
        self.layout = lru_cache(maxsize=16)(self._layout)

    def _plan(self, region):
        if not self.enabled or random.Random(
            f"{self.terrain.seed}:monument_frequency:{region}"
        ).randrange(3) != 0:
            return None
        return self.candidate_plan(region)

    def _candidate_plan(self, region):
        if not self.enabled:
            return None
        g = self.terrain
        rng = random.Random(f"{g.seed}:10387313:{region}")
        # Search the interior of a 32-chunk region. Keep neighboring starts
        # separated even on the one-dimensional continental noise field.
        candidates = list(range(4, 28))
        rng.shuffle(candidates)
        for i in candidates:
            x = region * self.spacing + i * 16 + 8
            biome = g.get_column_biome(x)
            if not (biome.startswith("deep_") and biome.endswith("ocean")):
                continue
            if all(
                "ocean" in g.get_column_biome(t) and g.get_surface_height(t) <= g.sea_level - 20
                for t in range(x - 32, x + 33, 4)
            ):
                return x - 29, g.sea_level - 25
        return None

    def locate(self, x, radius, *, world=None):
        if not self.enabled:
            return None
        start = x // self.spacing
        nearest = None
        for i in range(radius // self.spacing + 2):
            # Beyond this ring even the nearest region edge is too far.
            if (i - 1) * self.spacing > radius:
                break
            for region in (start,) if not i else (start - i, start + i):
                plan = self.plan(region)
                candidate = self.candidate_plan(region) if world is not None else plan
                if candidate is None:
                    continue
                left, base = candidate
                center = left + 29
                distance = abs(center - x)
                if distance > radius:
                    continue
                if world is not None:
                    # Existing chunks may contain a monument from before the
                    # frequency change. Check the foundation at the same site.
                    rx = center // 16
                    chunk = world.regions.get(rx)
                    if chunk is None and (save_id := getattr(world.server, "save_id", None)):
                        chunk = save_manager.load_chunk(save_id, world.id_name, rx, world)
                    if chunk is not None:
                        if (base >= chunk.region_array.shape[1]
                                or chunk.region_array[center % 16, base, 0].block_id != "prismarine"):
                            continue
                    elif plan is None:
                        continue
                # The central flooded hall has a clear arrival space.
                nearest = center, base + 3
                radius = distance
        return nearest

    def _layout(self, left):
        rng = random.Random(f"{self.terrain.seed}:monument_rooms:{left}")
        rough, brick, dark, lamp = PRISMARINE, PRISMARINE_BRICKS, DARK_PRISMARINE, SEA_LANTERN
        cells = {}

        def fill(x1, x2, y1, y2, front, back=None):
            for x in range(x1, x2 + 1):
                for y in range(y1, y2 + 1):
                    cells[x, y] = front, back or front

        # Flooded halls, recessed masonry, concentric stepped cornices.
        insets = (0,) * 7 + (1, 2, 3, 8, 8, 8, 10, 12, 14) + (21,) * 5
        for y, inset in enumerate(insets):
            for x in range(inset, 58 - inset):
                d = min(x, 57 - x)
                back = rough
                if y in (2, 7, 9, 13, 15, 19) or d % 7 in (1, 2):
                    back = brick
                if d in (4, 11, 18, 24) and y % 6 in (3, 4, 5):
                    back = lamp if y % 6 == 4 else dark
                if abs(28.5 - x) + abs(y - 4) in (2.5, 3.5):
                    back = dark if y != 4 else lamp
                cells[x, y] = WATER, back
        fill(0, 57, 0, 0, rough)
        fill(0, 57, 1, 1, brick)
        fill(21, 36, 20, 20, brick)
        sponge_wing = rng.choice((False, True))
        for mirror in (False, True):

            def side(a, b, low, high, material, mirror=mirror):
                fill(57 - b if mirror else a, 57 - a if mirror else b, low, high, material)

            # Arched water entrances at either end of the ground floor.
            for i in range(4):
                side(i, i, 5 + i, 6 + i, brick if i % 2 else rough)
                side(i + 8, i + 8, 10 + i, 10 + i, brick)
            side(3, 8, 8, 8, brick)
            side(4, 7, 9, 9, rough)
            side(5, 6, 10, 10, lamp)
            side(8, 9, 9, 10, brick)
            side(9, 10, 11, 11, rough)
            side(10, 11, 12, 12, brick)
            side(16, 17, 14, 14, brick)
            side(11, 18, 13, 13, brick)
            side(13, 16, 14, 14, rough)
            side(14, 15, 15, 15, lamp)
            side(18, 21, 14, 14, brick)
            side(20, 21, 15, 15, lamp)
            side(21, 21, 16, 19, brick)
            side(22, 23, 20, 21, brick)
            side(23, 24, 22, 22, lamp)
            side(24, 25, 20, 21, brick)
            side(25, 28, 21, 21, dark)
            side(26, 26, 22, 22, brick)
            # Side galleries, open vertical shafts and hanging sponges.
            side(10, 12, 7, 7, brick)
            side(13, 13, 5, 7, dark)
            side(13, 13, 5, 5, lamp)
            side(13, 13, 8, 12, brick)
            side(17, 23, 7, 7, brick)
            side(19, 19, 8, 9, dark)
            side(19, 19, 10, 10, lamp)
            side(22, 22, 11, 13, brick)
            side(24, 26, 14, 14, brick)
            side(22, 23, 14, 14, brick)
            side(18, 19, 2, 3, brick)
            side(18, 18, 4, 4, lamp)
            side(23, 23, 5, 7, brick)
            side(23, 23, 5, 5, lamp)
            side(24, 26, 7, 7, brick)
            side(25, 26, 6, 6, dark)
            side(26, 26, 5, 5, brick)
            side(25, 25, 10, 11, brick)
            if mirror == sponge_wing or rng.randrange(2):
                # Leave column 18 open so a two-block swimmer can climb
                # above the lamp at 19 even when both rooms have sponges.
                for i in range(14, 18):
                    depth = rng.choice((1, 1, 2, 2, 3)) if i == 16 else rng.randrange(4)
                    side(i, i, 13 - depth, 12, WET_SPONGE)
        # Dark prismarine casing around eight gold blocks.
        fill(26, 31, 8, 11, dark)
        fill(27, 30, 9, 10, GOLD_BLOCK)
        for x in (26, 31):
            for y in (8, 11):
                cells[x, y] = lamp, dark
        return cells

    def apply_chunk(self, world, rx, blocks):
        if not self.enabled or blocks.shape[1] <= self.terrain.sea_level:
            return []
        g = self.terrain
        plan = self.plan(rx // 32)
        elders = []

        def put(x, y, z, kind):
            block = kind()
            block.location = Location(world, x, y, z)
            blocks[x % 16, y, z] = block

        for x in range(rx * 16, rx * 16 + 16):
            floor = g.get_surface_height(x)
            if plan and 0 <= x - plan[0] < self.width:
                left, base = plan
                u = x - left
                layout = self.layout(left)
                for y in range(min(base, floor + 1), base + 23):
                    pair = layout.get((u, y - base))
                    if y < base and min(u, 57 - u) % 9 < 3:
                        pair = PRISMARINE_BRICKS, PRISMARINE_BRICKS
                    if pair or y <= floor:
                        for z, kind in enumerate(pair or (WATER, WATER)):
                            put(x, y, z, kind)
                for dx, dy in self.elders:
                    if u == dx:
                        elders.append((x, base + dy))
                continue
            if plan:
                left, base = plan
                approach = max(left - x, x - (left + self.width - 1))
                if approach <= 5:
                    # Cut a short channel up to both gates in uneven seabeds.
                    for y in range(base + 2, floor + 2):
                        for z in (0, 1):
                            put(x, y, z, WATER)
                    continue
        return elders
