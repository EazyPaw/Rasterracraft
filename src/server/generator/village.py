"""Deterministic village layouts, shared by chunk generation and /locate.

Templates describe buildings; this planner owns spacing, terrain adaptation,
roads and decorations. It only reads original terrain, never loaded chunks or
player edits. Each chunk applies its own slice before block initialization.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from functools import cached_property, lru_cache

from src.server.blocks import get_block_by_id
from src.server.blocks.trees import Leaves
from src.server.generator.classic_flat import ClassicFlat
from src.server.generator.minecraft_like import MinecraftLike2D
from src.server.location import Location
from src.server.structure import iter_structure_blocks, load_structure_data


MATERIALS = {
    "desert": {
        "cobblestone": "sandstone", "gravel": "sandstone",
        "cobblestone_stairs": "sandstone_stairs", "cobblestone_slab": "sandstone_slab",
        "oak_planks": "sandstone", "oak_stairs": "sandstone_stairs", "oak_slab": "sandstone_slab",
    },
    "savanna": {f"oak_{part}": f"acacia_{part}"
                for part in ("door", "fence", "planks", "stairs", "log", "slab")},
}

# The library and church have fixed professions in 1.8.9. The field worker
# starts on the road beside the rear-layer crops, which are reachable from it.
RESIDENTS = {
    "house1": ((2, None),),
    "house2": ((6, 2),),
    "library": ((4, 1),),
    "field": ((3, 0),),
}


@dataclass(frozen=True)
class VillagePiece:
    template: str
    x: int
    y: int
    width: int
    mirror_x: bool = False


@dataclass(frozen=True)
class VillagePlan:
    center_x: int
    x_min: int
    ground: tuple[int, ...]
    houses: tuple[VillagePiece, ...]
    lamps: tuple[VillagePiece, ...]
    hay: tuple[tuple[int, int, int], ...]
    flowers: tuple[tuple[int, int, str], ...]
    background: tuple[int, ...]
    cleared: frozenset[int]
    biome: str

    @property
    def x_max(self) -> int:
        return self.x_min + len(self.ground) - 1

    @property
    def location(self) -> tuple[int, int]:
        return self.center_x, self.ground[self.center_x - self.x_min] + 1

    def stair_facing(self, i: int) -> int:
        if i and self.ground[i - 1] < self.ground[i]:
            return 1
        if i + 1 < len(self.ground) and self.ground[i + 1] < self.ground[i]:
            return -1
        return 0


class VillageGenerator:
    # One village per 32 chunks, with an eight-chunk margin on either side.
    # The full village remains in its region, so adjacent starts cannot collide.
    SPACING = 512
    MARGIN = 128
    MAX_RADIUS = 96
    GARDEN_WIDTH = 10
    BIOMES = frozenset({"plains", "desert", "savanna"})

    def __init__(self, generator, max_height=256, enabled=True):
        self.generator = generator
        self.max_height = max_height
        self.enabled = bool(enabled) and isinstance(generator, (MinecraftLike2D, ClassicFlat))
        if isinstance(generator, ClassicFlat):
            self.enabled = self.enabled and "village" in generator.settings.structures
        # Bound memory even when /locate searches a long stretch of the world.
        self.plan_for_region = lru_cache(maxsize=256)(self._build_plan)
        if isinstance(generator, MinecraftLike2D):
            generator.set_tree_filter(self._allows_tree if self.enabled else None)

    @cached_property
    def templates(self):
        names = ("house1", "house2", "light", "library", "well", "stable", "field")
        return {name: load_structure_data(f"village/{name}.json")[1] for name in names}

    def _random(self, region: int) -> random.Random:
        # Explicit integer mixing is stable across processes, including x < 0.
        value = (int(self.generator.seed) ^ (region * 341873128712) ^ 10387312) & ((1 << 64) - 1)
        value = ((value ^ (value >> 30)) * 0xBF58476D1CE4E5B9) & ((1 << 64) - 1)
        return random.Random(value ^ (value >> 27))

    def _surface(self, x, z=0):
        layered = getattr(self.generator, "get_layer_surface_height", None)
        return layered(x, z) if callable(layered) else self.generator.get_surface_height(x)

    def _allows_tree(self, x: int, radius: int) -> bool:
        # Plans are inset from region boundaries by more than a tree crown.
        plan = self.plan_for_region(x // self.SPACING)
        if plan is None:
            return True
        if plan.x_min <= x <= plan.x_max:
            i = x - plan.x_min
            if plan.stair_facing(i) or plan.background[i] != self._surface(x, 1):
                return False
        return not any(column in plan.cleared for column in range(x - radius, x + radius + 1))

    def _build_plan(self, region: int) -> VillagePlan | None:
        if not self.enabled:
            return None
        rng = self._random(region)
        first = region * self.SPACING + self.MARGIN
        usable = self.SPACING - 2 * self.MARGIN
        start = rng.randrange(usable)
        centers = [first + (start + offset) % usable for offset in range(0, usable, 12)]
        centers = [x for x in centers if self.generator.get_original_biome(x, 0) in self.BIOMES]
        if not centers:
            return None

        # The tower marks one end, with the well near the middle of the street.
        middle = ["stable", "field", "library"]
        if rng.random() < 0.4:
            middle.append("house1")
        rng.shuffle(middle)
        middle.insert(len(middle) // 2, "well")
        names = ["house2", *middle, "house1"]
        if rng.getrandbits(1):
            names.reverse()
        # Leave a wider garden between two lots for intact tree crowns.
        garden = rng.choice([i for i in range(1, len(names)) if "stable" not in names[i - 1:i + 1]])
        lots = []
        cursor = 4
        for i, name in enumerate(names):
            if i:
                cursor += self.GARDEN_WIDTH if i == garden else rng.randint(4, 5)
            width = self.templates[name]["size"][0]
            lots.append((name, cursor, width))
            if name == "well":
                # /locate points at a clear spot next to the stone lip.
                anchor = cursor + 1
            cursor += width
        span = cursor + 4
        if max(anchor, span - anchor - 1) > self.MAX_RADIUS:
            return None

        # Try nearby sites across the region. Sample the biome before doing
        # expensive height work, but validate every column of a viable site.
        best = None
        for center in centers:
            x_min = center - anchor
            site = self._grade(x_min, span, lots)
            if site is None:
                continue
            score, ground = site
            if best is None or score < best[0]:
                best = score, center, x_min, ground
            if score == 0:
                break
        if best is None and isinstance(self.generator, MinecraftLike2D):
            # Let villages extend into neighboring land biomes and grade
            # moderately uneven sites when no original placement fits.
            for offset in range(0, usable, 6):
                center = first + (start + offset) % usable
                if self.generator.get_original_biome(center, 0) not in self.BIOMES:
                    continue
                x_min = center - anchor
                site = self._grade(x_min, span, lots, relaxed=True)
                if site is None:
                    continue
                score, ground = site
                if best is None or score < best[0]:
                    best = score, center, x_min, ground
        if best is None:
            return None

        _, center, x_min, ground = best
        houses = []
        for i, (name, dx, width) in enumerate(lots):
            mirror = i == 0 if name == "house2" else bool(rng.getrandbits(1))
            houses.append(VillagePiece(name, x_min + dx, ground[dx], width, mirror))
        return self._decorate(rng, center, x_min, ground, houses)

    def _grade(self, x_min, span, lots, *, relaxed=False):
        eligible = (self.generator.get_original_biome(x, 0) in self.BIOMES
                    for x in range(x_min, x_min + span))
        if not (sum(eligible) > span // 2 if relaxed else all(eligible)):
            return None
        natural = [self._surface(x) for x in range(x_min, x_min + span)]
        if min(natural) < max(1, getattr(self.generator, "sea_level", 0)):
            return None
        if max(natural) - min(natural) > (12 if relaxed else 8) or max(natural) + 5 >= self.max_height:
            return None
        if (abs(natural[0] - self._surface(x_min - 1)) > 1
                or abs(natural[-1] - self._surface(x_min + span)) > 1):
            return None
        if isinstance(self.generator, ClassicFlat):
            top = self.generator.get_original_block(x_min, natural[0], 0)
            if not top.solid or getattr(top, "is_fluid", False):
                return None

        # Join level lots with short, evenly spaced steps. Anchor both outer
        # edges to the untouched terrain and reject steep cuttings or fills.
        links = [(0, natural[0])]
        for name, dx, width in lots:
            floor = sorted(natural[dx:dx + width])[width // 2]
            if floor + self.templates[name]["size"][1] > self.max_height:
                return None
            links.extend(((dx, floor), (dx + width - 1, floor)))
        links.append((span - 1, natural[-1]))
        ground = list(natural)
        for (a, ay), (b, by) in zip(links, links[1:]):
            if 2 * abs(by - ay) > b - a:
                return None
            if ay == by:
                ground[a:b + 1] = [ay] * (b - a + 1)
                continue
            # Reserve a full block of level ground at both thresholds.
            ground[a], ground[b] = ay, by
            for i in range(a + 1, b):
                ground[i] = ay + round((by - ay) * (i - a - 1) / (b - a - 2))
        changes = [abs(a - b) for a, b in zip(ground, natural)]
        if max(changes) > (4 if relaxed else 2):
            return None
        steps = sum(a != b for a, b in zip(ground, ground[1:]))
        return sum(changes) + 3 * steps, tuple(ground)

    def _decorate(self, rng, center, x_min, ground, houses):
        # Keep natural raised verges where they fit. Level both layers under
        # buildings and at thresholds. Avoid two-block jumps on a road step.
        cleared = {x for h in houses for x in range(h.x, h.x + h.width)}
        background = []
        for i, road in enumerate(ground):
            x = x_min + i
            native = self._surface(x, 1)
            low = min(ground[max(0, i - 1):i + 2])
            y = road if x in cleared else max(road, min(native, low + 1))
            background.append(y)
        for i in range(1, len(background) - 1):
            if background[i] > max(background[i - 1], background[i + 1]):
                background[i] = ground[i]

        lamps, hay, flowers = [], [], []
        lamp_width = self.templates["light"]["size"][0]
        for i, (left, right) in enumerate(zip(houses, houses[1:])):
            start = left.x + left.width
            gap = right.x - start
            if gap == self.GARDEN_WIDTH:
                for x in rng.sample(range(start, right.x), 4):
                    flower = rng.choice(("poppy", "dandelion", "oxeye_daisy"))
                    flowers.append((x, background[x - x_min] + 1, flower))
            elif "stable" in (left.template, right.template) and not hay:
                # Keep the entire stack together on one level.
                for x in range(start + 1, right.x - 2):
                    base = background[x - x_min]
                    if background[x + 1 - x_min] == base:
                        hay.extend(((x, base + 1, 1), (x + 1, base + 1, 1),
                                    (x + rng.randrange(2), base + 2, 1)))
                        cleared.update((x, x + 1))
                        break
            elif gap >= lamp_width and (not lamps or i % 2 == 0 or rng.random() < 0.4):
                x = start + (gap - lamp_width) // 2
                base = background[x + lamp_width // 2 - x_min]
                lamps.append(VillagePiece("light", x, base + 1, lamp_width))
                cleared.update(range(x, x + lamp_width))

        biome = self.generator.get_original_biome(center, 0)
        return VillagePlan(
            center_x=center, x_min=x_min, ground=ground, background=tuple(background),
            houses=tuple(houses), lamps=tuple(lamps), hay=tuple(hay), flowers=tuple(flowers),
            cleared=frozenset(cleared), biome=biome,
        )

    def entities_for_chunk(self, world, plan, rx):
        from src.server.entity_registry import create_entity_from_save
        from src.server.entities.villager import Villager

        for piece in (*plan.houses, *plan.lamps):
            if piece.x // 16 > rx or (piece.x + piece.width - 1) // 16 < rx:
                continue
            for source in self.templates[piece.template].get("entities", []):
                if not isinstance(source, dict):
                    continue
                record = dict(source)
                record.pop("uuid", None)
                entity = create_entity_from_save(record, world)
                if entity is None or entity.health <= 0:
                    continue
                if piece.mirror_x:
                    entity.x = piece.width - entity.x - entity.width
                    entity.facing = 1 - entity.facing
                entity.x += piece.x
                entity.y += piece.y
                if (entity.x // 16 == rx and getattr(entity, "z", 0) in (0, 1)
                        and 0 <= entity.y <= self.max_height - entity.height):
                    yield entity
            for offset, profession in RESIDENTS.get(piece.template, ()):
                local_x = piece.width - 1 - offset if piece.mirror_x else offset
                x = piece.x + local_x
                if x // 16 == rx:
                    if profession is None:
                        rng = random.Random(f"{world.seed}:{piece.x}:villager")
                        profession = rng.randrange(5)
                    yield Villager(x + 0.2, piece.y + 1, world, profession=profession)

    def plans_for_chunk(self, rx: int):
        if not self.enabled:
            return
        first, last = rx * 16, rx * 16 + 15
        first_region = (first - self.MAX_RADIUS) // self.SPACING
        last_region = (last + self.MAX_RADIUS) // self.SPACING
        for region in range(first_region, last_region + 1):
            plan = self.plan_for_region(region)
            if plan is not None and plan.x_min <= last and plan.x_max >= first:
                yield plan

    def locate(self, origin_x: int, max_radius=524288) -> tuple[int, int] | None:
        """Find the nearest valid start without generating or loading chunks."""
        if not self.enabled:
            return None

        def distance_to_region(region):
            first = region * self.SPACING + self.MARGIN
            last = (region + 1) * self.SPACING - self.MARGIN - 1
            return max(first - origin_x, origin_x - last, 0)

        first_region = (origin_x - max_radius) // self.SPACING
        last_region = (origin_x + max_radius) // self.SPACING
        regions = range(first_region, last_region + 1)
        nearest = None
        distance = max_radius + 1
        for region in sorted(regions, key=lambda r: (distance_to_region(r), r)):
            if distance_to_region(region) > min(distance, max_radius):
                break
            plan = self.plan_for_region(region)
            if plan is None:
                continue
            candidate_distance = abs(plan.center_x - origin_x)
            if candidate_distance <= max_radius and candidate_distance < distance:
                nearest, distance = plan.location, candidate_distance
        return nearest

    def apply_chunk(self, world, rx: int, blocks) -> None:
        """Apply only to the new chunk array, before hooks, light and fluids."""
        first, last = rx * 16, rx * 16 + 15

        def write(x, y, z, block_id, nbt=None):
            block = get_block_by_id(block_id)
            if nbt:
                block.write_nbt(nbt)
            block.location = Location(world, x, y, z)
            blocks[x - first, y, z] = block

        for plan in self.plans_for_chunk(rx):
            palette = MATERIALS.get(plan.biome, {})
            stone = palette.get("cobblestone", "cobblestone")
            for x in range(max(first, plan.x_min), min(last, plan.x_max) + 1):
                i = x - plan.x_min
                road, rear = plan.ground[i], plan.background[i]
                facing = plan.stair_facing(i)
                for z, target in enumerate((road, rear)):
                    natural = self._surface(x, z)
                    if z == 0:
                        # As in the Java village path, gravel rests on stone.
                        for y in range(max(1, min(natural, target - 1)), target):
                            write(x, y, z, stone)
                        if facing:
                            write(x, target, z, stone + "_stairs", {"facing": facing})
                        else:
                            write(x, target, z, palette.get("gravel", "gravel"))
                    elif target != natural or facing:
                        # Back each step with masonry so dirt does not show
                        # through the cutout and lamps retain a full support.
                        surface = stone if facing else blocks[x - first, natural, z].block_id
                        for y in range(natural, target):
                            write(x, y, z, "sandstone" if surface == "sand" else "dirt")
                        write(x, target, z, surface)

                    # Clear cut banks, old plants and building envelopes. Where
                    # trees are allowed, leave their crowns above the street.
                    if x in plan.cleared:
                        top = max(natural, target) + 16
                    elif z == 0 or target != natural or facing:
                        top = max(target, natural) + 3
                    else:
                        continue
                    for y in range(target + 1, min(top + 1, blocks.shape[1])):
                        block = blocks[x - first, y, z]
                        if block.block_id != "air" and (x in plan.cleared or not isinstance(block, Leaves)):
                            write(x, y, z, "air")

            for piece in (*plan.houses, *plan.lamps):
                if piece.x > last or piece.x + piece.width <= first:
                    continue
                data = self.templates[piece.template]
                for x, y, z, entry in iter_structure_blocks(
                    data, (piece.x, piece.y, 0), x_bounds=(first, last), mirror_x=piece.mirror_x
                ):
                    block_id = entry["id"]
                    write(x, y, z, palette.get(block_id, block_id), entry.get("nbt"))
            for x, y, z in plan.hay:
                if first <= x <= last:
                    write(x, y, z, "hay_block")
            for x, y, flower in plan.flowers:
                if (first <= x <= last and blocks[x - first, y, 1].block_id == "air"
                        and blocks[x - first, y - 1, 1].block_id == "grass_block"):
                    write(x, y, 1, flower)
