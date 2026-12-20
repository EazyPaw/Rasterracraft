"""Two-layer desert pyramids with a sealed shaft and four treasure alcoves."""

import random
from functools import cache, lru_cache

from src.server.blocks import get_block_by_id
from src.server.generator.chest_loot import fill_loot_chest
from src.server.generator.classic_flat import ClassicFlat
from src.server.generator.minecraft_like import MinecraftLike2D
from src.server.location import Location
from src.server.structure import iter_structure_blocks


LOOT = (
    ("diamond", 1, 3, 3), ("iron_ingot", 1, 5, 10), ("gold_ingot", 2, 7, 15),
    ("emerald", 1, 3, 2), ("bone", 4, 6, 20), ("rotten_flesh", 3, 7, 16),
    ("saddle", 1, 1, 3), ("iron_horse_armor", 1, 1, 1),
    ("golden_horse_armor", 1, 1, 1), ("diamond_horse_armor", 1, 1, 1),
)
RADIUS, DEPTH, TOP = 15, 14, 15


@cache
def pyramid_template():
    # Coordinates are relative to the blue floor tile. Each column is
    # reflected about the shaft, including the rear wall behind the arcade.
    void, air, stone, trim, glyph, orange, blue, slab, chest, tnt, torch, plate = range(12)
    palette = [{"id": name} for name in (
        "structure_void", "air", "sandstone", "smooth_sandstone",
        "chiseled_sandstone", "orange_stained_hardened_clay",
        "blue_stained_hardened_clay", "sandstone_slab", "chest", "tnt", "torch",
        "stone_pressure_plate",
    )]
    width, height = 2 * RADIUS + 1, DEPTH + TOP + 1
    blocks = [void] * (width * height * 2)
    for x in range(width):
        d = abs(x - RADIUS)

        def put(y, front, back=None):
            i = (x * height + y + DEPTH) * 2
            blocks[i:i + 2] = front, front if back is None else back

        # Recess the hall behind a stepped roof, leaving both ends walkable.
        for y in range(-3, 1):
            put(y, stone)
        for y in range(1, TOP + 1):
            put(y, air)
        roof = min(14, 15 - d)
        if d <= 9:
            for y in range(1, roof):
                wall = trim if d in (2, 7) else stone
                if d in (4, 5) and 3 <= y <= 5:
                    wall = air
                if (d == 0 and y in (4, 6)) or (d == 1 and y == 5):
                    wall = orange
                if d == 0 and y == 5:
                    wall = glyph
                put(y, air, wall)
            if d >= 2:
                put(roof - 1, glyph if d in (2, 7) else stone)
            put(roof, trim)
            put(roof + 1, slab)
        if 10 <= d <= 14:
            # Twin towers with a vertical orange ankh and projecting cornice.
            for y in range(1, 4):
                put(y, air, trim if d in (10, 14) else stone)
            for y, row in enumerate(("=***=", "=.*.=", "=***=", "=*.*=", "=.*.="), 4):
                put(y, {"=": trim, "*": orange, ".": stone}[row[d - 10]], stone)
            put(9, glyph if d == 12 else trim)
        if d >= 9:
            put(10, slab if d in (9, 15) else trim)
        if d in (10, 14):
            put(11, slab)
        if d == 7:
            put(1, torch, glyph)
        if d <= 3:
            put(0, (blue, orange, trim, orange)[d], trim)

        # Preserve surrounding terrain outside the shaft and vault.
        if d <= 2:
            for y in range(-7, 0):
                put(y, trim if d == 2 else air, glyph if y == -4 and d == 0 else stone)
        if d <= 6:
            put(-14, stone)
            put(-13, tnt if d <= 4 else stone, stone)
            put(-12, trim)
            for y in range(-11, -8):
                put(y, trim if d == 6 else air, glyph if d in (2, 4) and y == -10 else stone)
            put(-8, air if d < 2 else trim, stone)
            if d in (2, 4):
                put(-11, chest, stone)
            elif d == 0:
                put(-11, plate, stone)
            if d == 5:
                put(-11, torch, trim)
    return {"size": [width, height, 2], "palette": palette, "blocks": blocks}


class DesertPyramids:
    SPACING = 512

    def __init__(self, generator, villages, max_height, enabled):
        self.generator = generator
        self.villages = villages
        self.max_height = max_height
        self.enabled = enabled and (
            isinstance(generator, MinecraftLike2D) or
            isinstance(generator, ClassicFlat) and "desert_pyramid" in generator.settings.structures
        )
        self.plan_for_region = lru_cache(maxsize=256)(self._plan)

    def _plan(self, region):
        if not self.enabled:
            return None
        rng = random.Random(int(self.generator.seed) ^ (region * 341873128712) ^ 14357617)
        # Keep the whole footprint inside one region, as villages do.
        candidates = list(range(4, 28))
        rng.shuffle(candidates)
        for chunk in candidates:
            x = region * self.SPACING + chunk * 16 + 8
            plan = self._site(region, x)
            if plan:
                return plan
        return None

    def _site(self, region, x):
        if any(self.generator.get_original_biome(i, 0) != "desert"
               for i in (x, x - RADIUS, x + RADIUS)):
            return None
        village = self.villages.plan_for_region(region)
        if village and village.x_min - RADIUS - 5 <= x <= village.x_max + RADIUS + 5:
            return None
        heights = [self.generator.get_surface_height(i) for i in range(x - RADIUS, x + RADIUS + 1)]
        sea = getattr(self.generator, "sea_level", 0)
        if min(heights) < sea - 2 or max(heights) - min(heights) > 4:
            return None
        floor = max(sea, (heights[0] + heights[-1]) // 2)
        if floor - min(heights) > 3 or max(abs(heights[0] - floor), abs(heights[-1] - floor)) > 1:
            return None
        if floor <= DEPTH or floor + TOP >= self.max_height:
            return None
        return x, floor

    def locate(self, origin_x, max_radius=524288):
        if not self.enabled:
            return None
        regions = range((origin_x - max_radius) // self.SPACING,
                        (origin_x + max_radius) // self.SPACING + 1)
        best = None
        distance = max_radius
        for region in sorted(regions, key=lambda r: abs(r * self.SPACING + self.SPACING // 2 - origin_x)):
            if abs(region * self.SPACING + self.SPACING // 2 - origin_x) > distance + self.SPACING // 2:
                break
            plan = self.plan_for_region(region)
            if plan and abs(plan[0] - origin_x) <= distance:
                distance = abs(plan[0] - origin_x)
                best = plan[0], plan[1] + 1
        return best

    def apply_chunk(self, world, rx, blocks):
        first = rx * 16
        plan = self.plan_for_region(first // self.SPACING)
        if not plan:
            return
        center, floor = plan
        origin = (center - RADIUS, floor - DEPTH, 0)
        for x, y, z, entry in iter_structure_blocks(
                pyramid_template(), origin, x_bounds=(first, first + 15)):
            block = get_block_by_id(entry["id"])
            block.location = Location(world, x, y, z)
            if block.block_id == "chest":
                rng = random.Random(f"{self.generator.seed}:desert_pyramid:{x}:{y}:{z}")
                fill_loot_chest(block.inventory, rng, LOOT, (2, 6), enchanted_book=(1, 1, 1))
            blocks[x - first, y, z] = block
