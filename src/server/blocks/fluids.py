import random

import pygame

from src.server.block_class import Block
from src.server.block_collision import EMPTY
from src.server.game_rules import game_rule_enabled
from src.server.utils import client_method

from . import register_block
from ..block_collision import BlockCollisionBox


class FluidBlock(Block):
    solid = False
    collision_box = EMPTY
    replaceable = True
    light_attenuation = 1
    has_transparent_pixels = True
    is_fluid = True

    # Minecraft 1.8 living-entity travel constants.  Individual fluids may
    # override these without adding fluid-specific branches to Entity.
    entity_move_acceleration = 0.02
    entity_horizontal_drag = 0.8
    entity_vertical_drag = 0.8
    entity_gravity = 0.02
    entity_current_push = 0.014

    _flow_texture_path = None

    flow_texture_tile_span = 2
    _texture_cache = {}
    _scaled_atlas_cache = {}
    _precomposed_texture_cache = {}
    max_level = 7
    source_level = 0
    flow_speed_ticks = 5
    can_create_source = True

    source_surface_pixels = 128.0 / 9.0
    flowing_surface_step_pixels = 16.0 / 9.0

    flow_level_step = 1
    horizontal_flow_range = 5

    supported_horizontal_flow_range = 1
    flowing_sound = None
    source_sound = None
    blast_resistance = 100

    def __init__(
        self, level: int = 0, falling: bool = False, flow_direction: int = 0, nbt=None
    ):
        self.level = max(0, min(self.max_level, int(level)))
        self.falling = bool(falling)
        self.flow_direction = (
            -1 if flow_direction < 0 else (1 if flow_direction > 0 else 0)
        )
        super().__init__(nbt)

    @property
    def is_source(self) -> bool:
        return self.level == self.source_level and not self.falling

    def is_same_fluid(self, block: Block) -> bool:
        return type(block) is type(self)

    def make_fluid(self, level: int, falling: bool = False, flow_direction: int = 0):
        return type(self)(level, falling, flow_direction)

    def get_texture_path(self) -> str:
        if self.falling or self.level > self.source_level or self.flow_direction != 0:
            return self._flow_texture_path or self._texture_path
        if self.location is not None and not self._has_same_fluid_above():
            left_ratio, right_ratio = self.get_surface_edge_ratios()
            if abs(left_ratio - right_ratio) > 0.001:
                return self._flow_texture_path or self._texture_path
        return self._texture_path

    def _has_same_fluid_above(self) -> bool:
        if self.location is None:
            return False
        above = self.location.world.get_block(self.location.add(0, 1, 0))
        return self.is_same_fluid(above)

    def fluid_height_ratio(self) -> float:
        if self.location is None:
            return 1.0

        if self._has_same_fluid_above():
            return 1.0
        amount = 8 if self.is_source or self.falling else max(1, 8 - self.level)
        return max(1.0 / 16.0, min(1.0, amount / 9.0))

    def water_height_ratio(self) -> float:
        return self.fluid_height_ratio()

    def get_selection_box(self) -> BlockCollisionBox:
        return EMPTY

    def get_surface_edge_ratios(self) -> tuple[float, float]:
        own = self.fluid_height_ratio()
        if self.location is None or self._has_same_fluid_above() or self.falling:
            return own, own

        world = self.location.world
        x = int(self.location.x)
        y = int(self.location.y)
        z = int(self.location.z)
        edges = []
        for direction in (-1, 1):
            neighbor = world.get_block(x + direction, y, z)
            if self.is_same_fluid(neighbor):
                neighbor_height = neighbor.fluid_height_ratio()
                own_weight = 10.0 if own >= 0.8 else 1.0
                neighbor_weight = 10.0 if neighbor_height >= 0.8 else 1.0
                edges.append(
                    (own * own_weight + neighbor_height * neighbor_weight)
                    / (own_weight + neighbor_weight)
                )
            else:
                edges.append(own)
        return edges[0], edges[1]

    def can_precompose_with(self, rear_block: Block) -> bool:

        return type(rear_block) is type(self)

    @client_method
    def get_precomposed_texture(self, size, rear_block: Block, client=None):
        if not self.can_precompose_with(rear_block):
            return None

        front = self.get_texture(size, client=client)
        rear = rear_block.get_texture(size, client=client)
        if front is None or rear is None:
            return None

        block_type = type(self)
        cache = block_type.__dict__.get("_precomposed_texture_cache")
        if cache is None:
            cache = {}
            block_type._precomposed_texture_cache = cache
        cache_key = (front, rear)
        cached = cache.get(cache_key)
        if cached is not None:
            return cached

        width = max(front.get_width(), rear.get_width())
        height = max(front.get_height(), rear.get_height())
        texture = pygame.Surface((width, height), pygame.SRCALPHA).convert_alpha()
        texture.blit(rear, (0, height - rear.get_height()))
        texture.blit(front, (0, height - front.get_height()))
        cache[cache_key] = texture
        if len(cache) > 256:
            cache.pop(next(iter(cache)))
        return texture

    @client_method
    def get_texture(self, size, client=None):
        size = max(1, int(round(size)))
        texture_path = self.get_texture_path()
        base_texture = client.resources_manager.get_texture_img(texture_path)
        if base_texture is None:
            return None

        left_ratio, right_ratio = self.get_surface_edge_ratios()
        left_h = max(1, min(size, int(round(size * left_ratio))))
        right_h = max(1, min(size, int(round(size * right_ratio))))
        tex_h = max(left_h, right_h)

        is_flow_texture = bool(
            self._flow_texture_path and texture_path == self._flow_texture_path
        )
        tile_span = self.flow_texture_tile_span if is_flow_texture else 1
        tile_span = max(1, int(tile_span))
        if self.location is None or tile_span == 1:
            phase_x = phase_y = 0
        else:
            world_x = int(self.location.x)
            world_y = int(self.location.y)
            phase_x = world_x % tile_span

            phase_y = (-world_y - 1) % tile_span

        cache_key = (
            texture_path,
            base_texture,
            size,
            left_h,
            right_h,
            self.flow_direction,
            tile_span,
            phase_x,
            phase_y,
        )
        if cache_key in self._texture_cache:
            return self._texture_cache[cache_key]

        atlas_size = size * tile_span
        block_type = type(self)
        atlas_cache = block_type.__dict__.get("_scaled_atlas_cache")
        if atlas_cache is None:
            atlas_cache = {}
            block_type._scaled_atlas_cache = atlas_cache
        atlas_key = (base_texture, atlas_size, self.flow_direction < 0)
        scaled = atlas_cache.get(atlas_key)
        if scaled is None:
            scaled = pygame.transform.scale(
                base_texture, (atlas_size, atlas_size)
            ).convert_alpha()
            if self.flow_direction < 0:
                scaled = pygame.transform.flip(scaled, True, False)
            atlas_cache[atlas_key] = scaled
            if len(atlas_cache) > 128:
                atlas_cache.pop(next(iter(atlas_cache)))

        tile = scaled.subsurface(
            pygame.Rect(phase_x * size, phase_y * size, size, size)
        )
        texture = tile.subsurface(pygame.Rect(0, size - tex_h, size, tex_h)).copy()
        if left_h != right_h:
            denom = max(1, size - 1)
            for px in range(size):
                t = px / denom
                column_h = int(round(left_h + (right_h - left_h) * t))
                clear_h = tex_h - max(1, min(tex_h, column_h))
                if clear_h > 0:
                    texture.fill((0, 0, 0, 0), (px, 0, 1, clear_h))

        self._texture_cache[cache_key] = texture
        if len(self._texture_cache) > 512:
            self._texture_cache.pop(next(iter(self._texture_cache)))
        return texture

    def on_update(self):
        if self.location is None:
            return

        world = self.location.world
        x = int(self.location.x)
        y = int(self.location.y)
        z = int(self.location.z)

        if getattr(self, "block_id", None) == "lava":
            if self._react_with_adjacent_fluid(world, x, y, z):
                return
        elif getattr(self, "block_id", None) == "water":
            lava_positions = [(x, y - 1, z)]
            lava_positions.extend(
                (x + dx, y, z + dz) for dx, dz, _ in self._iter_horizontal_neighbors(z)
            )
            for lx, ly, lz in lava_positions:
                lava = world.get_block(lx, ly, lz)
                if getattr(lava, "block_id", None) != "lava":
                    continue
                if lava._react_with_adjacent_fluid(world, lx, ly, lz):
                    return

        if hasattr(world, "schedule_fluid_tick"):
            world.schedule_fluid_tick(self.location)

    def tick_fluid(self):
        if self.location is None:
            return

        world = self.location.world
        x = int(self.location.x)
        y = int(self.location.y)
        z = int(self.location.z)

        if self._react_with_adjacent_fluid(world, x, y, z):
            return

        if not self.is_source:
            source_level = self._get_new_source_level(world, x, y, z)
            if source_level is not None:
                updated = self.make_fluid(source_level, False, 0)
                self._replace_self(updated)

                updated.tick_fluid()
                return

            support = self._get_supporting_flow(world, x, y, z)
            if support is None:
                from src.server.blocks import AIR

                world.set_block(
                    AIR(), self.location, send_packet=True, block_update=True
                )
                return

            target_level, target_falling, target_direction = support
            if (
                target_level != self.level
                or target_falling != self.falling
                or target_direction != self.flow_direction
            ):
                updated = self.make_fluid(
                    target_level, target_falling, target_direction
                )
                self._replace_self(updated)

                updated.tick_fluid()
                return

        flowed_down = self._try_flow_to(world, x, y - 1, z, self.source_level, True, 0)
        if flowed_down:
            self._set_own_direction(0)
            if not self.is_source:
                return
        if self.falling and self.is_same_fluid(world.get_block(x, y - 1, z)):
            self._set_own_direction(0)
            return
        below = world.get_block(x, y - 1, z)
        if (
            not self.is_source
            and not self.falling
            and self.is_same_fluid(below)
            and below.falling
        ):
            self._set_own_direction(0)
            return

        if self.level >= self.max_level:
            return

        flow_step = max(1, int(getattr(self, "flow_level_step", 1)))
        next_level = self.level + flow_step
        flow_dirs = self._get_horizontal_flow_directions(world, x, y, z, next_level)
        visible_dirs = [direction for _, _, direction in flow_dirs if direction != 0]
        self._set_own_direction(
            visible_dirs[0] if len(visible_dirs) == 1 and len(flow_dirs) == 1 else 0
        )
        for dx, dz, direction in flow_dirs:
            self._try_flow_to(world, x + dx, y, z + dz, next_level, False, direction)

    def get_flow_vector(self) -> tuple[float, float]:
        horizontal = float(self.flow_direction)
        vertical = -1.0 if self.falling else 0.0
        if horizontal == 0.0 and vertical == 0.0 and self.location is not None:
            left_ratio, right_ratio = self.get_surface_edge_ratios()
            if left_ratio > right_ratio + 0.001:
                horizontal = 1.0
            elif right_ratio > left_ratio + 0.001:
                horizontal = -1.0

        if horizontal == 0.0 and vertical == 0.0 and self.location is not None:
            x = int(self.location.x)
            y = int(self.location.y)
            z = int(self.location.z)
            for dx, dz, direction in self._iter_horizontal_neighbors(z):
                if direction == 0:
                    continue
                neighbor = self.location.world.get_block(x + dx, y, z + dz)
                if self.is_same_fluid(neighbor) and neighbor.level < self.level:
                    horizontal -= direction
        return horizontal, vertical

    def _replace_self(self, fluid: "FluidBlock"):
        self.location.world.set_block(
            fluid, self.location, send_packet=True, block_update=True
        )

    def _set_own_direction(self, direction: int):
        direction = -1 if direction < 0 else (1 if direction > 0 else 0)
        if self.flow_direction == direction:
            return
        self.flow_direction = direction
        world = self.location.world
        world.mark_chunk_dirty(int(self.location.x) // 16)
        for player in world.server.players:
            if player.world is world and player.is_loading_position(
                self.location.x, self.location.y, self.location.z
            ):
                world.server.send_client_socket(player, self, "BlockUpdate")

    def _can_destroy_with_fluid(self, block: Block) -> bool:
        if getattr(block, "block_id", None) == "air" or self.is_same_fluid(block):
            return False
        if getattr(block, "is_fluid", False):
            return False
        return bool(
            getattr(block, "breakable", False) and not getattr(block, "solid", True)
        )

    def _can_flow_into(self, block: Block) -> bool:
        if self.is_same_fluid(block):
            return True
        if getattr(block, "is_fluid", False):
            return False
        return (
            getattr(block, "block_id", None) == "air"
            or getattr(block, "replaceable", False)
            or self._can_destroy_with_fluid(block)
        )

    @staticmethod
    def _iter_horizontal_neighbors(z: int):
        for dx, dz, direction in ((-1, 0, -1), (1, 0, 1), (0, -1, 0), (0, 1, 0)):
            nz = z + dz
            if nz in (0, 1):
                yield dx, dz, direction

    def _try_flow_to(
        self,
        world,
        x: int,
        y: int,
        z: int,
        level: int,
        falling: bool,
        direction: int,
    ) -> bool:
        if y < 0 or y >= world.attribute.MAX_BUILD_HEIGHT or z not in (0, 1):
            return False
        if not world.is_position_loaded(x, y, z):
            return False

        level = int(level)
        if level > self.max_level:
            return False
        level = max(self.source_level, level)
        target = world.get_block(x, y, z)

        if (
            getattr(self, "block_id", None) == "lava"
            and getattr(target, "block_id", None) == "water"
            and not falling
        ):
            return False
        interaction_result = self._interaction_result_for_target(target, falling)
        if interaction_result is not None:
            world.set_block(
                interaction_result, x, y, z, send_packet=True, block_update=True
            )
            self._emit_lava_fizz(world, x, y, z)
            return True
        if self.is_same_fluid(target):
            should_replace = False
            if falling and not target.falling:
                should_replace = not target.is_source
            elif target.falling == falling and target.level > level:
                should_replace = True
            elif target.falling and not falling and target.level >= level:
                should_replace = True
            if not should_replace:
                return False
        elif not self._can_flow_into(target):
            return False
        elif self._can_destroy_with_fluid(target):
            target.on_break()

        world.set_block(
            self.make_fluid(level, falling, direction),
            x,
            y,
            z,
            send_packet=True,
            block_update=True,
        )
        return True

    def _get_new_source_level(self, world, x: int, y: int, z: int) -> int | None:
        if not self.can_create_source:
            return None
        below = world.get_block(x, y - 1, z)
        if not (getattr(below, "solid", False) or self.is_same_fluid(below)):
            return None
        source_neighbors = 0
        for dx, dz, _ in self._iter_horizontal_neighbors(z):
            neighbor = world.get_block(x + dx, y, z + dz)
            if self.is_same_fluid(neighbor) and neighbor.is_source:
                source_neighbors += 1
        if source_neighbors >= 2:
            return self.source_level
        return None

    def _get_supporting_flow(
        self, world, x: int, y: int, z: int
    ) -> tuple[int, bool, int] | None:
        above = world.get_block(x, y + 1, z)
        if self.is_same_fluid(above):
            return self.source_level, True, 0

        best: tuple[int, bool, int] | None = None
        for dx, dz, _ in self._iter_horizontal_neighbors(z):
            neighbor = world.get_block(x + dx, y, z + dz)
            if not self.is_same_fluid(neighbor):
                continue
            candidate_level = neighbor.level + max(
                1, int(getattr(self, "flow_level_step", 1))
            )
            if candidate_level > self.max_level:
                continue
            candidate_direction = -dx if dx != 0 else 0
            candidate = (candidate_level, False, candidate_direction)
            if best is None or candidate_level < best[0]:
                best = candidate
        return best

    def _get_horizontal_flow_directions(
        self, world, x: int, y: int, z: int, next_level: int | None = None
    ) -> list[tuple[int, int, int]]:
        if next_level is None:
            next_level = self.level + max(1, int(getattr(self, "flow_level_step", 1)))
        candidates = [
            (dx, dz, direction)
            for dx, dz, direction in self._iter_horizontal_neighbors(z)
            if self._can_flow_horizontally(world, x + dx, y, z + dz, next_level)
        ]
        if len(candidates) <= 1:
            return candidates

        drop_distances = {
            candidate: self._distance_to_drop(
                world, x, y, z, candidate[0], candidate[1]
            )
            for candidate in candidates
        }
        best_distance = min(drop_distances.values())
        if best_distance < 999:
            return [
                candidate
                for candidate in candidates
                if drop_distances[candidate] == best_distance
            ]
        return candidates

    def _react_with_adjacent_fluid(self, world, x: int, y: int, z: int) -> bool:
        block_id = getattr(self, "block_id", None)
        if block_id != "lava":
            return False

        from src.server.blocks import COBBLESTONE, OBSIDIAN

        neighbors = [(x, y + 1, z)]
        neighbors.extend(
            (x + dx, y, z + dz) for dx, dz, _ in self._iter_horizontal_neighbors(z)
        )
        for nx, ny, nz in neighbors:
            neighbor = world.get_block(nx, ny, nz)
            if getattr(neighbor, "block_id", None) != "water":
                continue
            result_type = OBSIDIAN if self.is_source else COBBLESTONE
            world.set_block(
                result_type(), self.location, send_packet=True, block_update=True
            )
            self._emit_lava_fizz(world, x, y, z)
            return True
        return False

    @staticmethod
    def _emit_lava_fizz(world, x: int, y: int, z: int) -> None:
        play_particle = getattr(world, "play_particle", None)
        if callable(play_particle):
            play_particle(
                "minecraft:smoke",
                x + 0.5,
                y + 0.5,
                z,
                count=1,
                motion=(0.0, 0.01),
            )

    def _interaction_result_for_target(self, target: Block, falling: bool):
        block_id = getattr(self, "block_id", None)
        target_id = getattr(target, "block_id", None)
        if {block_id, target_id} != {"water", "lava"}:
            return None

        if block_id == "water":
            return None
        if not falling:
            return None
        from src.server.blocks import STONE

        return STONE()

    def _can_flow_horizontally(self, world, x: int, y: int, z: int, level: int) -> bool:
        if level > self.max_level:
            return False
        if z not in (0, 1):
            return False
        if not world.is_position_loaded(x, y, z):
            return False
        target = world.get_block(x, y, z)
        if self.is_same_fluid(target):
            return target.falling or target.level > level
        return self._can_flow_into(target)

    def _distance_to_drop(self, world, x: int, y: int, z: int, dx: int, dz: int) -> int:
        below = world.get_block(x, y - 1, z)
        flow_range = (
            self.supported_horizontal_flow_range
            if self.is_same_fluid(below)
            else self.horizontal_flow_range
        )
        for distance in range(1, flow_range + 1):
            nx = x + dx * distance
            nz = z + dz * distance
            if nz not in (0, 1):
                break
            if not world.is_position_loaded(nx, y, nz):
                break
            target = world.get_block(nx, y, nz)
            if not (self.is_same_fluid(target) or self._can_flow_into(target)):
                break
            below = world.get_block(nx, y - 1, nz)
            if self._can_flow_into(below) and not self.is_same_fluid(below):
                return distance
        return 999


@register_block
class WATER(FluidBlock):
    # Java 1.13 bubble columns are disabled.
    # bubble_direction = 0
    block_id = "water"
    name = "tile.water.name"
    _texture_path = "blocks.water_still"
    _flow_texture_path = "blocks.water_flow"
    _texture_cache = {}
    _scaled_atlas_cache = {}
    _precomposed_texture_cache = {}
    horizontal_flow_range = 4
    flowing_sound = "liquid.water"
    source_sound = "liquid.water"

    # def on_entity_inside(self, entity):
    #     if not self.bubble_direction or not self.is_source:
    #         return
    #     loc = self.location
    #     open_top = loc.world.get_block(loc.x, loc.y + 1, loc.z).block_id == "air"
    #     velocity = entity.motion.y
    #     if self.bubble_direction < 0:
    #         entity.motion.y = max(-0.9 if open_top else -0.3, velocity - 0.03)
    #     else:
    #         entity.motion.y = min(1.8, velocity + 0.1) if open_top else min(0.7, velocity + 0.06)
    #     if not open_top and hasattr(entity, "fall_distance"):
    #         entity.fall_distance = 0.0

    def place_at(self, location):
        if getattr(getattr(location.world, "attribute", None), "ENVIRONMENT", 0) == -1:
            location.world.server.broadcast_sound("random.fizz", location.x, location.y, location.z, world=location.world)
            return True
        return super().place_at(location)


@register_block
class LAVA(FluidBlock):
    block_id = "lava"
    name = "tile.lava.name"
    _texture_path = "blocks.lava_still"
    _flow_texture_path = "blocks.lava_flow"
    _texture_cache = {}
    _scaled_atlas_cache = {}
    _precomposed_texture_cache = {}

    max_level = 7

    light_source = 15
    can_create_source = False
    flowing_sound = "liquid.lava"
    source_sound = "liquid.lavapop"
    entity_horizontal_drag = 0.5
    entity_vertical_drag = 0.5
    # 1.8.9 applies water currents through handleMaterialAcceleration, while
    # lava travel only uses its movement acceleration, drag and gravity.
    entity_current_push = 0.0

    def on_random_tick(self):
        if not self.is_source or self.location is None:
            return
        world = self.location.world
        if not game_rule_enabled(world, "doFireTick", legacy_attribute="do_fire_tick"):
            return
        from .fire import FIRE, _adjacent

        x, y, z = self.location.x, self.location.y, self.location.z
        rise = random.randrange(3)
        if rise:
            for _ in range(rise):
                x += random.randrange(-1, 2)
                y += 1
                z += random.randrange(-1, 2)
                if not world.is_position_loaded(x, y, z):
                    return
                block = world.get_block(x, y, z)
                if block.block_id == "air" and any(
                    world.get_block(*pos).flame_odds > 0 for pos in _adjacent(x, y, z)
                ):
                    world.set_block(FIRE(), x, y, z)
                    return
                if block.solid:
                    return
        else:
            for _ in range(3):
                px = x + random.randrange(-1, 2)
                pz = z + random.randrange(-1, 2)
                if (world.is_position_loaded(px, y + 1, pz)
                        and world.get_block(px, y, pz).flame_odds > 0
                        and world.get_block(px, y + 1, pz).block_id == "air"):
                    world.set_block(FIRE(), px, y + 1, pz)

    def _in_nether(self):
        world = getattr(self.location, "world", None)
        return getattr(getattr(world, "attribute", None), "ENVIRONMENT",
                       getattr(world, "environment", 0)) == -1

    @property
    def flow_level_step(self):
        return 1 if self._in_nether() else 2

    @property
    def flow_speed_ticks(self):
        return 10 if self._in_nether() else 30

    @property
    def horizontal_flow_range(self):
        return 4 if self._in_nether() else 2
