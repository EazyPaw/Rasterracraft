# Commented and arranged by ChatGPT
import logging
import math
import random
import threading
import time
import traceback
import zlib
from functools import lru_cache
from typing import TYPE_CHECKING, Any
from typing import cast

if TYPE_CHECKING:
    from src.server.server_main import Server
from enum import Enum

import numpy as np
import msgpack
import src.server.biome as biome

from src.server import save_manager
from src.server.game_rules import GameRules
from src.server.block_class import Block
from src.server.blocks import AIR, FIRE, SNOW, STONE
from src.server.damange_type import EXPLOSION, PLAYER_EXPLOSION, OUT_OF_WORLD
from src.server.entity import Entity
from src.server.generator import Generator
from src.server.generator.village import VillageGenerator
from src.server.location import Location, Vector, decide_x_or_loc
from src.server.particles import (
    BlockBreakParticleEffect,
    Particle,
    get_particle_by_id,
)


class Chunk:
    def __init__(
        self,
        x,
        region_array: np.ndarray[Any, np.dtype[Block]],
        biome_array: np.ndarray[Any, np.dtype[str]],
    ) -> None:
        self.x = x
        self.region_array = region_array
        self.biome_array = biome_array
        size = self.region_array.shape
        self.sky_light_array = np.zeros((size[0], size[1]), dtype=np.uint8)
        self.block_light_array = np.zeros((size[0], size[1]), dtype=np.uint8)
        self._packet_cache: dict | None = None
        self._recalculate_internal()  # 初始化时先进行区块内部光照计算

    def to_dict(self) -> dict:
        if self._packet_cache is not None:
            return self._packet_cache

        block_palette: list[dict] = []
        block_lookup: dict[tuple, int] = {}
        block_indices: list[int] = []

        def freeze(value):
            if isinstance(value, dict):
                return tuple((key, freeze(item)) for key, item in sorted(value.items()))
            if isinstance(value, list):
                return tuple(freeze(item) for item in value)
            return value

        for value in self.region_array.flat:
            block = cast(Block, cast(object, value))
            nbt = block.parse_nbt()
            key = (block.block_id, freeze(nbt))
            index = block_lookup.get(key)
            if index is None:
                index = len(block_palette)
                block_lookup[key] = index
                block_data = {"id": block.block_id}
                if nbt:
                    block_data["nbt"] = nbt
                block_palette.append(block_data)
            block_indices.append(index)

        biome_palette: list[str] = []
        biome_lookup: dict[str, int] = {}
        biome_indices: list[int] = []
        for value in self.biome_array.flat:
            biome = str(value)
            index = biome_lookup.get(biome)
            if index is None:
                index = len(biome_palette)
                biome_lookup[biome] = index
                biome_palette.append(biome)
            biome_indices.append(index)

        def pack_indices(indices: list[int]) -> tuple[int, bytes]:
            width = 1 if max(indices, default=0) < 256 else 2
            dtype = np.uint8 if width == 1 else "<u2"
            return width, np.asarray(indices, dtype=dtype).tobytes()

        block_width, packed_blocks = pack_indices(block_indices)
        biome_width, packed_biomes = pack_indices(biome_indices)
        payload = {
            "height": int(self.region_array.shape[1]),
            "depth": int(self.region_array.shape[2]),
            "block_palette": block_palette,
            "block_indices": packed_blocks,
            "block_index_width": block_width,
            "biome_palette": biome_palette,
            "biome_indices": packed_biomes,
            "biome_index_width": biome_width,
            "sky_light": self.sky_light_array.tobytes(),
            "block_light": self.block_light_array.tobytes(),
        }
        packet = {
            "__class__": "Chunk",
            "format": 2,
            "x": int(self.x),
            "payload": zlib.compress(
                msgpack.packb(payload, use_bin_type=True), level=1
            ),
        }
        self._packet_cache = packet
        return packet

    def invalidate_packet_cache(self) -> None:
        self._packet_cache = None

    def get_light_update_packet(self) -> dict:
        return {
            "rx": int(self.x),
            "format": 2,
            "height": int(self.sky_light_array.shape[1]),
            "sky_light": self.sky_light_array.tobytes(),
            "block_light": self.block_light_array.tobytes(),
        }

    def get_full_light_dict(self) -> dict:
        """返回整个区块的光照字典（x,y -> max(sky, block)）"""
        light_dict = {}
        for x in range(self.region_array.shape[0]):
            for y in range(self.region_array.shape[1]):
                sky = int(self.sky_light_array[x, y])
                block = int(self.block_light_array[x, y])
                light_dict[f"{x},{y}"] = max(sky, block)
        return light_dict

    def get_full_sky_light_dict(self) -> dict:
        light_dict = {}
        for x in range(self.region_array.shape[0]):
            for y in range(self.region_array.shape[1]):
                light_dict[f"{x},{y}"] = int(self.sky_light_array[x, y])
        return light_dict

    def get_full_block_light_dict(self) -> dict:
        light_dict = {}
        for x in range(self.region_array.shape[0]):
            for y in range(self.region_array.shape[1]):
                light_dict[f"{x},{y}"] = int(self.block_light_array[x, y])
        return light_dict

    def get_full_biome_dict(self) -> dict:
        """返回整个区块的生物群系字典（x,y -> biome_id）"""
        biome_dict = {}
        for x in range(self.biome_array.shape[0]):
            for y in range(self.biome_array.shape[1]):
                biome_dict[f"{x},{y}"] = str(self.biome_array[x, y])
        return biome_dict

    def get_light_update_dict(
        self, start_x: int, end_x: int, start_y: int, end_y: int
    ) -> dict:
        """获取局部区域的光照字典（保留，用于可能的高效局部更新，但已不使用）"""
        # 当前实现直接重算整个区块，故本方法暂时保留但不再被调用
        light_dict = {}
        for x in range(max(0, start_x), min(self.region_array.shape[0], end_x + 1)):
            for y in range(max(0, start_y), min(self.region_array.shape[1], end_y + 1)):
                sky = int(self.sky_light_array[x, y])
                block = int(self.block_light_array[x, y])
                light_dict[f"{x},{y}"] = max(sky, block)
        return light_dict

    def _recalculate_internal(self):
        """仅基于本区块数据重新计算光照（不跨区块传播）"""
        from src.server.light_manager import calculate_light_layers_2d

        self.sky_light_array, self.block_light_array = calculate_light_layers_2d(
            self.region_array
        )

    def recalculate_all_light(self, world=None):
        """
        重新计算整个区块的天空光和方块光，支持跨区块光照传播。

        当提供 world 参数时，会构建扩展缓冲区，包含相邻区块的边缘列，
        使光照能够自然跨越区块边界传播。同时会更新相邻区块边缘列的光照值。

        :param world: World 实例，用于访问相邻区块
        :return: set[int] — 光照被修改的区块索引集合
        """
        SX, SY = self.region_array.shape[0], self.region_array.shape[1]

        # 如果没有世界引用，退化为内部计算
        if world is None:
            self._recalculate_internal()
            return {self.x}

        return world.recalculate_light_for_chunks({self.x})


class WorldAttribute:
    def __init__(self, environment=0, max_build_height=256):
        self.ENVIRONMENT = environment
        self.MAX_BUILD_HEIGHT = max_build_height
        self.HAS_SKY = environment == 0


class Weather(Enum):
    CLEAR = "clear"
    RAIN = "rain"
    THUNDER = "thunder"


class World:
    def __init__(self, server: "Server", id_name: str, generator: type[Generator],
                 attribute: WorldAttribute, seed: int, *, generate_structures: bool = True,
                 game_rules: GameRules | None = None) -> None:
        self.server = server
        self.id_name = id_name
        self.generator: Generator = generator(seed)
        self.attribute = attribute
        self.seed = seed
        self.regions: dict[int, Chunk] = {}
        self._regions_lock = threading.Lock()  # 保护 regions 字典的并发写入
        self.dirty_chunks: set[int] = set()
        self._dirty_lock = threading.Lock()
        self.world_time = 0
        from src.server.redstone import Redstone
        self.redstone = Redstone(self)
        self.game_rules = game_rules if game_rules is not None else GameRules()
        self.entities: dict[str, Entity] = {}
        self.hopper_carts = set()
        self._entities_lock = threading.RLock()
        self._legacy_saved_entities_by_chunk: dict[int, list[dict]] = {}
        self._unresolved_entities_by_chunk: dict[int, list[dict]] = {}
        self.last_entity_timings_ms: list[tuple[str, float, float, float]] = []
        self.structure_build_mode = type(self.generator).__name__ == "StructureBuild"
        self.generate_structures = bool(generate_structures) and not self.structure_build_mode
        self.structure_generator = VillageGenerator(
            self.generator, attribute.MAX_BUILD_HEIGHT,
            enabled=self.generate_structures and id_name == "overworld",
        )
        if attribute.ENVIRONMENT == -1:
            from src.server.generator.nether import NetherFortressGenerator
            self.structure_generator = NetherFortressGenerator(
                self.generator, attribute.MAX_BUILD_HEIGHT, enabled=self.generate_structures)
        from src.server.generator.desert_pyramid import DesertPyramids
        self.desert_pyramids = DesertPyramids(
            self.generator, self.structure_generator, attribute.MAX_BUILD_HEIGHT,
            enabled=self.generate_structures and id_name == "overworld")
        self.disable_mob_generation = self.structure_build_mode
        from src.server.generator.stronghold import StrongholdGenerator
        self.stronghold_generator = StrongholdGenerator(
            self.generator, attribute.MAX_BUILD_HEIGHT,
            enabled=self.generate_structures and id_name == "overworld")
        from src.server.generator.monument import OceanMonuments
        self.monuments = OceanMonuments(
            self.generator, self.generate_structures and id_name == "overworld",
            attribute.MAX_BUILD_HEIGHT,
        )
        self.end_fight = None
        if attribute.ENVIRONMENT == 1:
            from src.server.generator.end import EndStructures
            from src.server.end_fight import EndFight
            self.structure_generator = EndStructures()
            self.end_fight = EndFight(self)
        self.structure_bounds: tuple[int, int, int, int] | None = None
        self.structure_void_positions: set[tuple[int, int, int]] = set()
        self.structure_air_positions: set[tuple[int, int, int]] = set()
        self.structure_content_positions: set[tuple[int, int, int]] = set()
        self.structure_edit = {}
        self._structure_lock = threading.RLock()
        # 每次方块变动都会影响整区块光照。把同一 tick 的变动合并处理，
        # 避免重力/流体连锁时反复重算并发送相同的大型光照包。
        self._pending_light_recalc_chunks: set[int] = set()
        self._pending_light_sync_chunks: set[int] = set()
        self._light_recalc_lock = threading.RLock()
        # Java 1.13 bubble columns are disabled.
        # self._bubble_ticks = {}
        self._scheduled_fluid_ticks: set[tuple[int, int, int]] = set()
        self._fluid_lock = threading.RLock()
        # Explosions can change thousands of cells in one server tick. While an
        # explosion is active, set_block records those changes instead of
        # publishing one packet and one neighbor-update cascade per cell.
        self._explosion_block_changes: set[tuple[int, int, int]] | None = None
        self._ticking_blocks: set[Block] = set()
        self._ticking_blocks_lock = threading.RLock()
        self.weather: Weather = Weather.CLEAR
        self.weather_tick = self._random_weather_duration(self.weather)
        self.thundering = False
        self.thunder_tick = random.randrange(12000, 180000)
        self.spawn_point = 0
        self.spawn_height = None
        self.spawn_angle = None
        self.difficulty = getattr(server, "difficulty", "normal")
        self.forced_chunks: set[int] = set()
        for i in range(self.spawn_point - self.server.view_distance, self.spawn_point + self.server.view_distance):
            self.generate_chunk(i)
        self.apply_void_damage()

    @staticmethod
    def _random_weather_duration(weather: Weather) -> int:

        if weather is not Weather.CLEAR:
            return random.randrange(12000, 24000)
        return random.randrange(12000, 180000)

    def apply_void_damage(self):
        for player in tuple(self.server.players):
            if player.world is self and player.y < -64:
                player.apply_damage(4, OUT_OF_WORLD)
        self.server.register_event(self.apply_void_damage, ticks=10)

    def get_weather_packet(self) -> dict:
        return {
            "__class__": "WeatherUpdate",
            "weather": self.weather.value,
            "remaining_ticks": int(self.weather_tick),
        }

    def get_time_packet(self) -> dict:
        return {
            "__class__": "TimeUpdate",
            "time": int(self.world_time),
            "daylight_cycle": self.game_rules.get_boolean("doDaylightCycle"),
            "reduced_debug_info": self.game_rules.get_boolean("reducedDebugInfo"),
            "wall_jump_max": self.wall_jump_max,
        }

    @property
    def wall_jump_max(self) -> int:
        return max(0, self.game_rules.get_int("wallJumpMax"))

    def set_weather(
        self, weather: Weather | str, duration_ticks: int | None = None
    ) -> None:
        if isinstance(weather, str):
            weather = Weather(weather.lower())
        if not self.attribute.HAS_SKY:
            weather = Weather.CLEAR
        self.weather = weather
        self.weather_tick = (
            max(1, int(duration_ticks))
            if duration_ticks is not None
            else self._random_weather_duration(weather)
        )
        self.thundering = weather is Weather.THUNDER
        self.thunder_tick = self.weather_tick
        self._broadcast_weather()

    def _broadcast_weather(self) -> None:
        packet = self.get_weather_packet()
        for player in list(self.server.players):
            if player.world is self:
                self.server.send_client_socket(player, packet, "Forward")

    def tick_weather(self) -> None:
        if not self.attribute.HAS_SKY:
            return
        previous = self.weather
        raining = previous is not Weather.CLEAR
        self.weather_tick -= 1
        if self.weather_tick <= 0:
            raining = not raining
            self.weather_tick = self._random_weather_duration(
                Weather.RAIN if raining else Weather.CLEAR)
        self.thunder_tick = getattr(self, "thunder_tick", 1) - 1
        if self.thunder_tick <= 0:
            self.thundering = not getattr(self, "thundering", False)
            self.thunder_tick = (random.randrange(3600, 15600) if self.thundering
                                 else random.randrange(12000, 180000))
        self.weather = (Weather.THUNDER if self.thundering else Weather.RAIN
                        ) if raining else Weather.CLEAR
        if self.weather is not previous:
            self._broadcast_weather()
        if self.weather is Weather.THUNDER and not self.structure_build_mode:
            self.tick_lightning()
        if self.weather is not Weather.CLEAR and not self.structure_build_mode:
            for rx in tuple(self.regions):
                if random.randrange(16) == 0:
                    x, z = rx * 16 + random.randrange(16), random.randrange(2)
                    height = self.get_precipitation_height(x, z)
                    if height is not None and height > 0 and self.get_block(x, height - 1, z).solid:
                        self._try_accumulate_snow(x, height - 1, z)

    def get_precipitation_height(self, x: int, z: int = 0) -> int | None:
        chunk = self.regions.get(x // 16)
        if chunk is None or not 0 <= z < chunk.region_array.shape[2]:
            return None
        for y in range(chunk.region_array.shape[1] - 1, -1, -1):
            block = chunk.region_array[x % 16, y, z]
            if block.solid or getattr(block, "is_fluid", False):
                return y + 1
        return 0

    def is_raining_at(self, x: int, y: int, z: int = 0) -> bool:
        if not self.attribute.HAS_SKY or self.weather is Weather.CLEAR:
            return False
        height = self.get_precipitation_height(x, z)
        return (height is not None and height <= y < self.attribute.MAX_BUILD_HEIGHT
                and biome.get_precipitation_type(self.get_biome(x, y), y) == "rain")

    def tick_lightning(self) -> None:
        """1.8.9 WorldServer: one 1/100000 attempt per active chunk/tick."""
        from src.server.entities.lightning_bolt import LightningBolt

        players = [p for p in self.server.players if p.world is self and p.health > 0]
        for rx, chunk in tuple(self.regions.items()):
            if not any(abs(math.floor(p.x) // 16 - rx) <= 7 for p in players):
                continue
            if random.randrange(100000) != 0:
                continue
            x = rx * 16 + random.randrange(16)
            z = random.randrange(min(2, chunk.region_array.shape[2]))
            y = self.get_precipitation_height(x, z)
            if y is None:
                continue
            candidates = [e for e in (*tuple(self.entities.values()), *players)
                          if e.health > 0 and not e.removed and e.attackable
                          and abs(e.x - x) <= 3 and abs(getattr(e, "z", 0) - z) <= 3
                          and e.y >= y - 3
                          and (self.get_precipitation_height(math.floor(e.x), e.z)
                               or 0) <= math.floor(e.y)]
            if candidates:
                target = random.choice(candidates)
                x, y, z = math.floor(target.x), math.floor(target.y), target.z
            if self.is_raining_at(x, y, z):
                self.spawn_entity(LightningBolt(x, y, self, z))

    def tick_random_blocks(self) -> None:
        speed = self.game_rules.get_int("randomTickSpeed")
        if self.structure_build_mode or speed <= 0:
            return
        section_count = (self.attribute.MAX_BUILD_HEIGHT + 15) // 16
        for rx, chunk in list(self.regions.items()):
            for section in range(section_count):
                y_start = section * 16
                y_end = min(self.attribute.MAX_BUILD_HEIGHT, y_start + 16)
                if y_start >= y_end:
                    continue
                for _ in range(speed):
                    x = rx * 16 + random.randrange(16)
                    y = random.randrange(y_start, y_end)

                    z = random.randrange(16)
                    if z >= chunk.region_array.shape[2]:
                        continue
                    block = self.get_block(x, y, z)
                    block.on_random_tick()

    def register_ticking_block(self, block: Block) -> None:
        with self._ticking_blocks_lock:
            self._ticking_blocks.add(block)

    def unregister_ticking_block(self, block: Block) -> None:
        with self._ticking_blocks_lock:
            self._ticking_blocks.discard(block)

    def tick_block_entities(self) -> None:
        if self.structure_build_mode:
            return
        self.redstone.tick()
        with self._ticking_blocks_lock:
            ticking = tuple(self._ticking_blocks)
        for block in ticking:
            location = getattr(block, "location", None)
            if (
                location is None
                or location.world is not self
                or self.get_block(location) is not block
            ):
                self.unregister_ticking_block(block)
                continue
            tick = getattr(block, "tick_server", None)
            if callable(tick):
                tick()

    def _try_accumulate_snow(self, x: int, y: int, z: int) -> bool:
        if y + 1 >= self.attribute.MAX_BUILD_HEIGHT:
            return False
        above = self.get_block(x, y + 1, z)
        if not isinstance(above, AIR):
            return False

        if any(
            self.get_block(x, cover_y, z).solid
            for cover_y in range(y + 2, self.attribute.MAX_BUILD_HEIGHT)
        ):
            return False
        biome_id = self.get_biome(x, y + 1)
        if biome.get_precipitation_type(biome_id, y + 1) != "snow":
            return False

        self.set_block(SNOW(layer=1), x, y + 1, z)
        return True

    def mark_chunk_dirty(self, rx: int):
        if getattr(self.server, "save_id", None):
            with self._dirty_lock:
                self.dirty_chunks.add(int(rx))

    def clear_chunk_dirty(self, rx: int):
        with self._dirty_lock:
            self.dirty_chunks.discard(int(rx))

    def take_dirty_chunks(self) -> list[int]:
        with self._dirty_lock:
            dirty_chunks = list(self.dirty_chunks)
            self.dirty_chunks.clear()
        return dirty_chunks

    def recalculate_light_for_chunks(
        self, chunk_rxs: set[int], padding: int = 1
    ) -> set[int]:
        from src.server.light_manager import light_chunk_spans

        changed_chunks: set[int] = set()
        for span in light_chunk_spans(self.regions, map(int, chunk_rxs), padding):
            changed_chunks.update(self._recalculate_light_span(span))
        return changed_chunks

    def schedule_light_recalculation(self, rx: int, *, block_synced: bool = False) -> None:
        """记录一次方块变动，留待当前 tick 末尾合并更新光照。"""
        rx = int(rx)
        with self._light_recalc_lock:
            self._pending_light_recalc_chunks.add(rx)
            if not block_synced:
                self._pending_light_sync_chunks.add(rx)

    def flush_light_updates(self) -> set[int]:
        """Update gameplay light and sync clients missing the inputs to predict it."""
        from src.server.light_manager import light_chunk_spans

        with self._light_recalc_lock:
            if not self._pending_light_recalc_chunks:
                return set()
            pending_chunks = self._pending_light_recalc_chunks
            sync_chunks = self._pending_light_sync_chunks
            self._pending_light_recalc_chunks = set()
            self._pending_light_sync_chunks = set()

        changed_chunks: set[int] = set()
        for span in light_chunk_spans(self.regions, pending_chunks):
            changed = self._recalculate_light_span(span)
            changed_chunks.update(changed)
            inputs = {
                rx for rx in range(span[0] - 1, span[-1] + 2) if rx in self.regions
            }
            needs_sync = sync_chunks.intersection(span)
            edits = pending_chunks.intersection(span)
            for player in tuple(self.server.players):
                if player.world is not self:
                    continue
                loaded = set(player.loading_regions)
                if inputs.issubset(loaded):
                    if needs_sync and changed:
                        self.send_light_updates(changed, (player,))
                    continue
                corrections = changed & loaded
                # At a streaming edge a client may relight cells whose
                # unchanged light still depends on an unseen chunk.
                for rx in edits & loaded:
                    corrections.update({rx - 1, rx, rx + 1} & loaded & inputs)
                if corrections:
                    self.send_light_updates(corrections, (player,))
        return changed_chunks

    def _recalculate_light_span(self, chunk_rxs: list[int]) -> set[int]:
        from src.server.light_manager import calculate_chunk_light_span

        regions = {
            rx: chunk.region_array
            for rx in range(chunk_rxs[0] - 1, chunk_rxs[-1] + 2)
            if (chunk := self.regions.get(rx)) is not None
        }
        changed_chunks: set[int] = set()
        for rx, (new_sky, new_block) in calculate_chunk_light_span(
            regions, chunk_rxs, has_sky=self.attribute.HAS_SKY
        ).items():
            chunk = self.regions[rx]
            if not np.array_equal(chunk.sky_light_array, new_sky) or not np.array_equal(
                chunk.block_light_array, new_block
            ):
                changed_chunks.add(chunk.x)
                chunk.sky_light_array = new_sky
                chunk.block_light_array = new_block
                chunk.invalidate_packet_cache()

        return changed_chunks

    def send_light_updates(self, chunk_rxs: set[int], players=None):
        if players is None:
            players = self.server.players

        players = tuple(players)
        for rx in sorted(chunk_rxs):
            chunk = self.regions.get(rx)
            if chunk is None:
                continue
            recipients = [player for player in players if player.world is self and rx in player.loading_regions]
            send_many = getattr(self.server, "send_client_sockets", None)
            if callable(send_many):
                send_many(recipients, chunk.get_light_update_packet(), "LightUpdate")
            else:
                for player in recipients:
                    self.server.send_client_socket(
                        player, chunk.get_light_update_packet(), "LightUpdate"
                    )

    def is_position_loaded(self, x: int, y: int, z: int = 0) -> bool:
        if y < 0 or y >= self.attribute.MAX_BUILD_HEIGHT or z not in (0, 1):
            return False
        return int(x) // 16 in self.regions

    def schedule_fluid_tick(self, x_loc: int | Location, y: int = None, z: int = None):
        if self.structure_build_mode:
            return
        x, y, z = decide_x_or_loc(x_loc, y, z)
        x, y, z = int(x), int(y), int(z)
        if not self.is_position_loaded(x, y, z):
            return
        with self._fluid_lock:
            self._scheduled_fluid_ticks.add((x, y, z))

    def schedule_fluid_around(
        self, x_loc: int | Location, y: int = None, z: int = None
    ):
        x, y, z = decide_x_or_loc(x_loc, y, z)
        x, y, z = int(x), int(y), int(z)
        # self._schedule_column(x, y, z)
        # self._schedule_column(x, y + 1, z)
        for nx, ny, nz in (
            (x, y, z),
            (x + 1, y, z),
            (x - 1, y, z),
            (x, y + 1, z),
            (x, y - 1, z),
            (x, y, 1 - z),
        ):
            self.schedule_fluid_tick(nx, ny, nz)

    def schedule_chunk_fluids(self, rx: int):
        from src.server.blocks.fluids import FluidBlock

        if self.structure_build_mode:
            return
        chunk = self.regions.get(rx)
        if chunk is None:
            return
        for local_x in range(chunk.region_array.shape[0]):
            world_x = rx * 16 + local_x
            for y in range(chunk.region_array.shape[1]):
                for z in range(chunk.region_array.shape[2]):
                    if isinstance(chunk.region_array[local_x, y, z], FluidBlock):
                        self.schedule_fluid_tick(world_x, y, z)
                        # if y and (getattr(chunk.region_array[local_x, y, z], "bubble_direction", 0)
                        #           or chunk.region_array[local_x, y-1, z].block_id in ("soul_sand", "magma_block")
                        #           or getattr(chunk.region_array[local_x, y-1, z], "bubble_direction", 0)):
                        #     self._schedule_column(world_x, y, z)

    def schedule_chunk_and_boundary_fluids(self, rx: int):
        for chunk_rx in (rx - 1, rx, rx + 1):
            self.schedule_chunk_fluids(chunk_rx)

    # def _column_direction(self, x, y, z):
    #     base = self.get_block(x, y - 1, z)
    #     if base.block_id == "soul_sand":
    #         return 1, 20
    #     if base.block_id == "magma_block":
    #         return -1, 20
    #     return getattr(base, "bubble_direction", 0), 5

    # def _schedule_column(self, x, y, z):
    #     water = self.get_block(x, y, z)
    #     pos = (x, y, z)
    #     if water.block_id == "water" and water.is_source:
    #         direction, delay = self._column_direction(x, y, z)
    #         if direction != water.bubble_direction:
    #             due = getattr(self.server, "server_ticks", 0) + delay
    #             with self._fluid_lock:
    #                 self._bubble_ticks.setdefault(pos, due)
    #             return
    #     if self._bubble_ticks:
    #         with self._fluid_lock:
    #             self._bubble_ticks.pop(pos, None)

    # def _tick_columns(self):
    #     now = getattr(self.server, "server_ticks", 0)
    #     with self._fluid_lock:
    #         ready = [pos for pos, due in self._bubble_ticks.items() if due <= now]
    #         for pos in ready:
    #             del self._bubble_ticks[pos]
    #     for pos in sorted(ready):
    #         x, y, z = pos
    #         direction, _ = self._column_direction(x, y, z)
    #         # Write through set_block so observers, chunk palettes, light
    #         # caches and subsequent fluid ticks see the same water state.
    #         while self.is_position_loaded(x, y, z):
    #             water = self.get_block(x, y, z)
    #             if water.block_id != "water" or not water.is_source:
    #                 break
    #             if water.bubble_direction == direction:
    #                 break
    #             water.bubble_direction = direction
    #             self.set_block(water, x, y, z, block_update=False)
    #             y += 1

    def tick_fluids(self, max_updates: int = 4096):
        from src.server.blocks.fluids import FluidBlock

        if self.structure_build_mode:
            return

        # if self._bubble_ticks:
        #     self._tick_columns()
        with self._fluid_lock:
            if not self._scheduled_fluid_ticks:
                return
            positions = sorted(self._scheduled_fluid_ticks)
            self._scheduled_fluid_ticks.clear()
            if len(positions) > max_updates:
                overflow = positions[max_updates:]
                self._scheduled_fluid_ticks.update(overflow)
                positions = positions[:max_updates]

        for x, y, z in positions:
            if not self.is_position_loaded(x, y, z):
                continue
            block = self.get_block(x, y, z)
            if isinstance(block, FluidBlock):
                speed = max(1, int(getattr(block, "flow_speed_ticks", 1)))
                server_tick = int(getattr(self.server, "server_ticks", 0))
                if speed > 1 and server_tick % speed != 0:
                    self.schedule_fluid_tick(x, y, z)
                    continue
                block.tick_fluid()

    def spawn_particle(self, particle: Particle, players=None):
        if players is None:
            players = self.server.players

        for player in players:
            if player.world is self and player.is_loading_position(int(particle.x), int(particle.y), particle.z):
                self.server.send_client_socket(player, particle, "Particle")

    def play_particle(
        self,
        particle_id: str | type[Particle],
        x_loc: float | Location,
        y: float = None,
        z: int = None,
        *,
        count: int = 1,
        motion: tuple[float, float] = (0.0, 0.0),
        data: dict | None = None,
        players=None,
    ):
        x, y, z = decide_x_or_loc(x_loc, y, z)
        try:
            particle_cls = (
                get_particle_by_id(particle_id)
                if isinstance(particle_id, str)
                else particle_id
            )
        except ValueError:
            logging.warning(f"Unknown particle ID: {particle_id}")
            return
        self.spawn_particle(
            particle_cls(
                float(x),
                float(y),
                int(z),
                count=count,
                motion=motion,
                data=data or {},
            ),
            players=players,
        )

    def spawn_entity(self, entity: Entity):
        entity.world = self
        entity.removed = False
        entity_uuid = str(entity.uuid)
        with self._entities_lock:
            self.entities[entity_uuid] = entity
            if entity.entity_id == "hopper_minecart":
                self.hopper_carts.add(entity_uuid)
            elif entity.entity_id == "item_frame":
                self.redstone.frames[entity.cell] = entity
                self.redstone.dirty.add(entity.cell)
        for player in self.server.players:
            if entity.is_tracked_by(player):
                self.server.send_client_socket(player, entity, "EntitySpawn")
                if entity.tracking_range:
                    tracked = getattr(entity, "_tracking_players", set())
                    tracked.add(str(player.uuid))
                    entity._tracking_players = tracked

    def spawn_experience(self, x: float, y: float, z: int, amount: int):
        from src.server.entities.experience_orb import ExperienceOrb

        return ExperienceOrb.award(self, x, y, z, amount)

    def queue_saved_entities(self, records) -> None:
        self._legacy_saved_entities_by_chunk.clear()
        for record in records or ():
            if not isinstance(record, dict):
                continue
            try:
                x = float(record.get("x", 0.0))
                if not math.isfinite(x):
                    continue
                rx = math.floor(x) // 16
            except (TypeError, ValueError):
                continue
            self._legacy_saved_entities_by_chunk.setdefault(rx, []).append(dict(record))

    def _restore_entities_for_chunk(self, rx: int) -> None:
        rx = int(rx)
        self._unresolved_entities_by_chunk.pop(rx, None)
        records: list[dict] = []
        save_id = getattr(self.server, "save_id", None)
        if save_id:
            try:
                records.extend(
                    save_manager.load_entity_chunk(save_id, self.id_name, rx)
                )
            except Exception as exc:
                logging.error(
                    f"Failed to load saved entities for {self.id_name}:{rx}: {exc}"
                )
                logging.error(traceback.format_exc())
        records.extend(self._legacy_saved_entities_by_chunk.pop(rx, ()))
        if not records:
            return
        from src.server.entity_registry import create_entity_from_save

        seen_uuids: set[str] = set()
        for record in records:
            entity_uuid = str(record.get("uuid", ""))
            if entity_uuid and (
                entity_uuid in seen_uuids or entity_uuid in self.entities
            ):
                continue
            if entity_uuid:
                seen_uuids.add(entity_uuid)
            entity = create_entity_from_save(record, self)
            if entity is not None and (entity.health > 0 or
                    (entity.persists_while_dying and getattr(entity, "dying", False))):
                self.spawn_entity(entity)
            elif entity is None:
                self._unresolved_entities_by_chunk.setdefault(rx, []).append(
                    dict(record)
                )

    def serialize_entities_in_chunks(self, chunk_rxs) -> dict[int, list[dict]]:
        from src.server.entity_registry import is_entity_persistent

        result = {int(rx): [] for rx in chunk_rxs}
        if not result:
            return result
        with self._entities_lock:
            entities = tuple(self.entities.values())
        for entity in entities:
            if (
                entity.entity_id == "player"
                or entity.removed
                or (entity.health <= 0 and not (entity.persists_while_dying and getattr(entity, "dying", False)))
                or not is_entity_persistent(entity)
            ):
                continue
            entity_rx = math.floor(float(entity.x)) // 16
            if entity_rx in result:
                result[entity_rx].append(entity.to_save_data())
        for rx in result:
            result[rx].extend(
                dict(record)
                for record in self._unresolved_entities_by_chunk.get(rx, ())
            )
        return result

    def get_active_entity_chunks(self) -> set[int]:
        with self._entities_lock:
            return {
                math.floor(float(entity.x)) // 16
                for entity in self.entities.values()
                if entity.entity_id != "player" and not entity.removed
            }

    def serialize_pending_legacy_entities(self) -> list[dict]:
        return [
            dict(record)
            for records in self._legacy_saved_entities_by_chunk.values()
            for record in records
        ]

    def serialize_persistent_entities(self) -> list[dict]:
        loaded = self.serialize_entities_in_chunks(set(self.regions) | self.get_active_entity_chunks())
        records = [record for chunk in loaded.values() for record in chunk]
        records.extend(self.serialize_pending_legacy_entities())
        return records

    def unload_entities_in_chunks(self, chunk_rxs) -> None:
        chunk_rxs = {int(rx) for rx in chunk_rxs}
        for rx in chunk_rxs:
            self._unresolved_entities_by_chunk.pop(rx, None)
        with self._entities_lock:
            removed = [
                entity
                for entity in self.entities.values()
                if entity.entity_id != "player"
                and math.floor(float(entity.x)) // 16 in chunk_rxs
            ]
            for entity in removed:
                self.entities.pop(str(entity.uuid), None)
                self.hopper_carts.discard(str(entity.uuid))
                if entity.entity_id == "item_frame":
                    self.redstone.frames.pop(entity.cell, None)
                    self.redstone.dirty.add(entity.cell)
                entity.removed = True
        for entity in removed:
            entity_uuid = str(entity.uuid)
            for player in self.server.players:
                if entity.is_tracked_by(player):
                    self.server.send_client_socket(
                        player, {"uuid": entity_uuid}, "EntityRemove"
                    )

    def remove_entity(self, entity: Entity | str):
        entity_uuid = str(entity.uuid) if isinstance(entity, Entity) else str(entity)
        with self._entities_lock:
            removed = self.entities.pop(entity_uuid, None)
            self.hopper_carts.discard(entity_uuid)
        if removed is not None:
            if removed.entity_id == "item_frame":
                self.redstone.frames.pop(removed.cell, None)
                self.redstone.dirty.add(removed.cell)
            removed.removed = True
            for player in self.server.players:
                if player.world is not self:
                    continue
                self.server.send_client_socket(
                    player, {"uuid": entity_uuid}, "EntityRemove"
                )

    def update_entities(self):
        with self._entities_lock:
            entities = list(self.entities.values())
        players = {
            str(player.uuid): player for player in tuple(self.server.players)
            if player.world is self
        }
        send_many = getattr(self.server, "send_client_sockets", None)
        timings: list[tuple[str, float, float, float]] = []
        for entity in entities:
            if entity.removed or entity.world is not self:
                continue
            started = time.perf_counter()
            if entity.entity_id == "item_frame":
                entity.update()
                if entity.removed or getattr(entity, "_sent_revision", None) == entity.revision:
                    continue
                entity._sent_revision = entity.revision
                for player in players.values():
                    if entity.is_tracked_by(player):
                        self.server.send_client_socket(player, entity, "EntityUpdate")
                continue
            if (getattr(entity, "_pending_end_entry", None) is not None
                    or entity.tick_entity_portal()
                    or getattr(entity, "_pending_end_entry", None) is not None):
                continue
            entity.update()
            updated = time.perf_counter()
            if entity.removed:
                timings.append(
                    (
                        f"{entity.entity_id}:{str(entity.uuid)[:8]}",
                        (updated - started) * 1000.0,
                        0.0,
                        0.0,
                    )
                )
                continue
            # EntityTracker in 1.8.9 tracks living mobs every three ticks.
            # Keep simulation at 20 Hz and send hurt/attack/fuse/view transitions
            # immediately; stagger ordinary movement to avoid bursty ticks.
            tracking_ticks = getattr(entity, "_tracking_ticks", 0) + 1
            entity._tracking_ticks = tracking_ticks
            urgent_state = (
                entity.health, entity.hurt_time > 0,
                entity.attack_animation_ticks > 0, entity.fire_ticks > 0,
                getattr(entity, "swell_state", None),
                getattr(entity, "beam_active", False),
                getattr(entity, "powered", None),
                getattr(entity, "climbing", None),
                getattr(entity, "teleport_revision", None),
                entity.front_view,
                entity.on_ground if entity.entity_id == "slime" else None,
            )
            send_update = (
                not hasattr(entity, "ai")
                or (tracking_ticks + entity.uuid.int) % 3 == 0
                or urgent_state != getattr(entity, "_last_tracking_state", None)
            )
            recipients = {
                player_id: player for player_id, player in players.items()
                if entity.is_tracked_by(player)
            } if send_update else {}
            if send_update and entity.tracking_range:
                current = set(recipients)
                previous = getattr(entity, "_tracking_players", set())
                for player_id in previous - current:
                    if (player := players.get(player_id)) is not None:
                        self.server.send_client_socket(player, {"uuid": str(entity.uuid)}, "EntityRemove")
                for player_id in current - previous:
                    # A remove suppresses updates until the next explicit spawn.
                    self.server.send_client_socket(recipients.pop(player_id), entity, "EntitySpawn")
                entity._tracking_players = current
            tracked = time.perf_counter()
            if send_update:
                entity._last_tracking_state = urgent_state
            if recipients:
                if callable(send_many):
                    send_many(recipients.values(), entity, "EntityUpdate")
                else:
                    for player in recipients.values():
                        self.server.send_client_socket(player, entity, "EntityUpdate")
            finished = time.perf_counter()
            timings.append(
                (
                    f"{entity.entity_id}:{str(entity.uuid)[:8]}",
                    (updated - started) * 1000.0,
                    (tracked - updated) * 1000.0,
                    (finished - tracked) * 1000.0,
                )
            )
        self.last_entity_timings_ms = sorted(
            timings, key=lambda item: sum(item[1:]), reverse=True
        )[:3]

    def send_entities_in_chunk_to_player(self, player, rx: int):
        with self._entities_lock:
            entities = list(self.entities.values())
        for entity in entities:
            # Range-tracked entities are sent by update_entities on entry.
            if not entity.tracking_range and math.floor(entity.x) // 16 == rx:
                self.server.send_client_socket(player, entity, "EntitySpawn")

    def get_block(self, x_loc: int | Location, y: int = None, z: int = None) -> Block:
        """
        获取在某位置的方块
        支持传入 Location 或者 xyz 坐标
        """
        x, y, z = decide_x_or_loc(x_loc, y, z)
        x, y, z = int(x), int(y), int(z)
        chunk = self.regions.get(x // 16)
        if (
            0 <= y < self.attribute.MAX_BUILD_HEIGHT
            and z in (0, 1)
            and chunk is not None
        ):
            rela_x = x % 16
            block = cast(
                Block, chunk.region_array[rela_x, y, z]
            )  # 强迫症写法，为了避免烦人的IDE警报
            return block
        return AIR()

    def get_biome(self, x: int, y: int) -> str:
        if y < 0 or y >= self.attribute.MAX_BUILD_HEIGHT:
            return biome.Void.biome_id
        chunk = self.regions.get(x // 16)
        if chunk is None:
            return biome.Void.biome_id
        rela_x = x % 16
        return str(chunk.biome_array[rela_x, y])

    def get_sky_light(self, x: int, y: int) -> int:
        """
        获取在某位置的天空亮度
        接受 xy 二维坐标
        """
        chunk = self.regions.get(x // 16)
        if chunk is None or not 0 <= y < chunk.sky_light_array.shape[1]:
            return 0
        rela_x = x % 16
        light = cast(int, chunk.sky_light_array[rela_x, y])
        return light

    def get_block_light(self, x: int, y: int) -> int:
        """
        获取在某位置的方块亮度
        接受 xy 二维坐标
        """
        chunk = self.regions.get(x // 16)
        if chunk is None or not 0 <= y < chunk.block_light_array.shape[1]:
            return 0
        rela_x = x % 16
        light = cast(int, chunk.block_light_array[rela_x, y])
        return light

    def set_block_light(self, x: int, y: int, light: int):
        chunk = self.regions.get(x // 16)
        rela_x = x % 16
        chunk.block_light_array[rela_x, y] = light
        chunk.invalidate_packet_cache()

    def invalidate_chunk_packet(self, rx: int) -> None:
        chunk = self.regions.get(int(rx))
        if chunk is not None:
            chunk.invalidate_packet_cache()

    def get_sum_light(self, x: int, y: int) -> int:
        chunk = self.regions.get(x // 16)
        if chunk is None or not 0 <= y < chunk.sky_light_array.shape[1]:
            return 0
        rela_x = x % 16
        sky_light = cast(int, chunk.sky_light_array[rela_x, y])
        block_light = cast(int, chunk.block_light_array[rela_x, y])
        return max(sky_light, block_light)

    def set_block(
        self,
        block: Block,
        x_loc: int | Location,
        y: int = None,
        z: int = None,
        send_packet: bool = True,
        block_update: bool = True,
        *,
        block_sync_pending: bool = False,
    ):
        """
        设置某位置的方块
        :param block_update: 是否触发方块更新，默认为 True
        :param block: 指定的方块对象
        :param x_loc: 可传入 x 或 Location
        :param y: 传入Location 无需填写
        :param z: 传入Location 无需填写
        :param send_packet: 是否发送数据包，默认为 True
        :param block_sync_pending: 调用方通过独立的方块数据包同步变更
        :return:
        """
        x, y, z = decide_x_or_loc(x_loc, y, z)
        x, y, z = int(x), int(y), int(z)
        if y < 0 or y >= self.attribute.MAX_BUILD_HEIGHT or z not in (0, 1):
            return set()
        placed_block = block
        block.location = Location(self, x, y, z)
        chunk = self.regions.get(x // 16)
        if chunk is None:
            return set()
        rela_x = x % 16
        old_block = cast(Block, chunk.region_array[rela_x][y][z])
        on_unload = getattr(old_block, "on_unload", None)
        if callable(on_unload):
            on_unload()
        chunk.region_array[rela_x][y][z] = block
        if not self.structure_build_mode:
            self.redstone.replace((x, y, z), block)
        chunk.invalidate_packet_cache()
        explosion_changes = self._explosion_block_changes
        if explosion_changes is not None:
            explosion_changes.add((x, y, z))
        else:
            self.mark_chunk_dirty(chunk.x)
        if not self.structure_build_mode and explosion_changes is None:
            self.schedule_fluid_around(x, y, z)
        if explosion_changes is None and old_block.get_light_state() != block.get_light_state():
            self.schedule_light_recalculation(
                chunk.x, block_synced=send_packet or block_sync_pending
            )
        if send_packet and explosion_changes is None:
            for player in self.server.players:
                if player.world is self and player.is_loading_position(x, y, z):
                    self.server.send_client_socket(player, block, "BlockUpdate")
        if (
            block_update
            and explosion_changes is None
            and not self.structure_build_mode
        ):
            # 收集需要触发 on_update 的邻居坐标
            neighbors = [
                (x, y + 1, z),
                (x, y - 1, z),
                (x + 1, y, z),
                (x - 1, y, z),
            ]
            if z == 0:
                neighbors.append((x, y, 1))
            elif z == 1:
                neighbors.append((x, y, 0))

            for nx, ny, nz in neighbors:
                neighbor_block = self.get_block(nx, ny, nz)
                old_nbt = neighbor_block.parse_nbt()  # 更新前快照
                neighbor_block.on_update()
                new_nbt = neighbor_block.parse_nbt()  # 更新后快照

                # 若方块属性确实发生了变化，向加载了该位置的客户端发送单方块更新
                if old_nbt != new_nbt:
                    self.mark_chunk_dirty(nx // 16)
                    for player in self.server.players:
                        if player.world is self and player.is_loading_position(nx, ny, nz):
                            self.server.send_client_socket(
                                player, neighbor_block, "BlockUpdate"
                            )
        if explosion_changes is None and not self.structure_build_mode and (
            getattr(old_block, "is_fluid", False)
            or getattr(placed_block, "is_fluid", False)
        ):
            self.schedule_fluid_around(x, y, z)
        on_load = getattr(block, "on_load", None)
        if callable(on_load) and not self.structure_build_mode:
            on_load()

        if self.structure_build_mode:
            from src.server.blocks.barriers import ConnectableBarrier
            for nx in (x - 1, x, x + 1):
                neighbor = self.get_block(nx, y, z)
                if isinstance(neighbor, ConnectableBarrier):
                    neighbor.on_load()
            self.note_structure_block_change(x, y, z, block)

        return set()

    def load_structure_build_state(self, data) -> None:
        """Restore editor-only template semantics from level metadata."""
        if not self.structure_build_mode or not isinstance(data, dict):
            return

        def read_positions(key):
            result = set()
            for value in data.get(key, ()):
                try:
                    x, y, z = (int(part) for part in value)
                except (TypeError, ValueError):
                    continue
                if 0 <= y < self.attribute.MAX_BUILD_HEIGHT and z in (0, 1):
                    result.add((x, y, z))
            return result

        with self._structure_lock:
            self.structure_edit = dict(data.get("edit", {}))
            self.structure_void_positions = read_positions("void")
            self.structure_air_positions = read_positions("air")
            self.structure_content_positions = read_positions("content")
            self._refresh_structure_bounds()

    def structure_build_state_data(self) -> dict:
        with self._structure_lock:
            return {
                "edit": self.structure_edit,
                "bounds": list(self.structure_bounds) if self.structure_bounds else None,
                "void": [list(value) for value in sorted(self.structure_void_positions)],
                "air": [list(value) for value in sorted(self.structure_air_positions)],
                "content": [
                    list(value) for value in sorted(self.structure_content_positions)
                ],
            }

    def structure_build_packet(self) -> dict:
        with self._structure_lock:
            return {
                "__class__": "StructureBuildState",
                "mode": bool(self.structure_build_mode),
                "bounds": list(self.structure_bounds) if self.structure_bounds else None,
                "full": True,
                "void_cells": [
                    list(value) for value in sorted(self.structure_void_positions)
                ],
            }

    def send_structure_build_state(self, players=None) -> None:
        packet = self.structure_build_packet()
        recipients = players if players is not None else self.server.players
        for player in tuple(recipients):
            if getattr(player, "world", None) is self:
                self.server.send_client_socket(player, packet, "Forward")

    def send_structure_build_delta(
        self, *, void_add=(), void_remove=(), players=None
    ) -> None:
        with self._structure_lock:
            packet = {
                "__class__": "StructureBuildState",
                "mode": True,
                "bounds": list(self.structure_bounds) if self.structure_bounds else None,
                "full": False,
                "void_add": [list(value) for value in void_add],
                "void_remove": [list(value) for value in void_remove],
            }
        recipients = players if players is not None else self.server.players
        for player in tuple(recipients):
            if getattr(player, "world", None) is self:
                self.server.send_client_socket(player, packet, "Forward")

    def _refresh_structure_bounds(self) -> None:
        positions = (
            self.structure_content_positions
            | self.structure_void_positions
            | self.structure_air_positions
        )
        if not positions:
            self.structure_bounds = None
            return
        xs = [position[0] for position in positions]
        ys = [position[1] for position in positions]
        self.structure_bounds = (min(xs), min(ys), max(xs), max(ys))

    def note_structure_block_change(self, x: int, y: int, z: int, block) -> None:
        if not self.structure_build_mode:
            return
        position = (int(x), int(y), int(z))
        with self._structure_lock:
            was_void = position in self.structure_void_positions
            if getattr(block, "block_id", "air") == "air":
                self.structure_content_positions.discard(position)
                self.structure_void_positions.discard(position)
                self.structure_air_positions.discard(position)
            else:
                self.structure_content_positions.add(position)
                self.structure_void_positions.discard(position)
                self.structure_air_positions.discard(position)
            self._refresh_structure_bounds()
        self.send_structure_build_delta(
            void_remove=(position,) if was_void else ()
        )

    def note_structure_region_change(
        self,
        origin_x: int,
        origin_y: int,
        origin_z: int,
        width: int,
        height: int,
        depth: int,
    ) -> None:
        if not self.structure_build_mode:
            return
        with self._structure_lock:
            for x in range(origin_x, origin_x + width):
                for y in range(origin_y, origin_y + height):
                    for z in range(origin_z, min(2, origin_z + depth)):
                        position = (x, y, z)
                        block = self.get_block(x, y, z)
                        if getattr(block, "block_id", "air") == "air":
                            self.structure_content_positions.discard(position)
                        else:
                            self.structure_content_positions.add(position)
                            self.structure_void_positions.discard(position)
                            self.structure_air_positions.discard(position)
            for z in range(origin_z, min(2, origin_z + depth)):
                self.structure_air_positions.update(
                    {
                        (origin_x, origin_y, z),
                        (origin_x, origin_y + height - 1, z),
                        (origin_x + width - 1, origin_y, z),
                        (origin_x + width - 1, origin_y + height - 1, z),
                    }
                )
            self._refresh_structure_bounds()
        self.send_structure_build_state()

    def generate_chunk(self, rx: int):
        save_id = getattr(self.server, "save_id", None)
        if save_manager.chunk_exists(save_id, self.id_name, rx):
            logging.debug(f"Loading saved {self.id_name} chunk {rx}")
            try:
                saved_chunk = save_manager.load_chunk(save_id, self.id_name, rx, self)
            except Exception as e:
                logging.error(f"Failed to load saved chunk {self.id_name}:{rx}: {e}")
                logging.error(traceback.format_exc())
                saved_chunk = None
            if saved_chunk is not None:
                with self._regions_lock:
                    if rx in self.regions:
                        return {rx}
                    self.regions[rx] = saved_chunk
                    self._initialize_chunk_blocks(saved_chunk)
                    for record in getattr(saved_chunk, "legacy_frames", ()):
                        self._legacy_saved_entities_by_chunk.setdefault(rx, []).append(record)
                    self.mark_chunk_dirty(rx)
                    changed = self.recalculate_light_for_chunks({rx})
                    if not self.structure_build_mode:
                        self.schedule_chunk_and_boundary_fluids(rx)
                    self._restore_entities_for_chunk(rx)
                    return changed

        logging.debug(f"Generating {self.id_name} chunk {rx}")
        y_max = self.attribute.MAX_BUILD_HEIGHT
        chunk = np.full((16, y_max, 2), AIR(), dtype=Block)
        biome_array = np.full((16, y_max), biome.Void.biome_id, dtype="<U32")
        # 第一阶段（可并行）：噪声计算生成方块和生物群系数据
        for x in range(0, 16):
            sx = x + rx * 16
            for y in range(0, y_max):
                biome_id = self.generator.get_original_biome(sx, y)
                biome_array[x, y] = biome_id
                for z in range(0, 2):
                    d_x = rx * 16 + x
                    block = self.generator.get_original_block(sx, y, z)
                    chunk[x][y][z] = block
                    block.location = Location(self, d_x, y, z)
        self.structure_generator.apply_chunk(self, rx, chunk)
        self.desert_pyramids.apply_chunk(self, rx, chunk)
        self.stronghold_generator.apply_chunk(self, rx, chunk)
        elder_positions = self.monuments.apply_chunk(self, rx, chunk)
        new_chunk = Chunk(rx, chunk, biome_array)
        # 第二阶段（临界区）：写入 regions 字典并做跨区块光照计算
        # 光照计算需要读取相邻区块，因此需要串行化以保证一致性
        with self._regions_lock:
            if rx in self.regions:
                return {rx}
            self.regions[rx] = new_chunk
            self._initialize_chunk_blocks(new_chunk)
            self.mark_chunk_dirty(rx)
            # 使用世界上下文重新计算光照以支持跨区块传播
            changed = self.recalculate_light_for_chunks({rx})
            if not self.structure_build_mode:
                self.schedule_chunk_and_boundary_fluids(rx)
            self._restore_entities_for_chunk(rx)
            from src.server.entity_spawning import spawn_animals_for_chunk

            villages = ()
            if isinstance(self.structure_generator, VillageGenerator):
                villages = tuple(self.structure_generator.plans_for_chunk(rx))
            spawn_animals_for_chunk(self, rx, villages=villages)
            if elder_positions and not self.disable_mob_generation:
                from src.server.entities.aquatic import ElderGuardian
                from src.server.mob_rules import peaceful
                if not peaceful(self):
                    for x, y in elder_positions:
                        self.spawn_entity(ElderGuardian(x, y, self))
            return changed

    def _initialize_chunk_blocks(self, chunk: Chunk) -> None:
        """运行区块恢复后的方块初始化钩子。

        普通方块没有这个钩子，因此不会增加加载成本；需要持续效果的
        方块（例如火把）可以在这里恢复定时器，而不依赖玩家重新放置。
        """
        from src.server.blocks.barriers import ConnectableBarrier

        circuits = []
        for block in chunk.region_array.flat:
            if self.structure_build_mode and not isinstance(block, ConnectableBarrier):
                continue
            if getattr(block, "circuit", False):
                circuits.append(block)
            on_load = getattr(block, "on_load", None)
            if callable(on_load):
                on_load()
        if not self.structure_build_mode:
            self.redstone.loaded.put((chunk, circuits))
        # A newly loaded full wall can connect to a fence in the old chunk
        # without having its own on_load hook. Revisit both adjacent edges.
        for rx, local_x in ((chunk.x - 1, 15), (chunk.x + 1, 0)):
            neighbor = self.regions.get(rx)
            if neighbor is None:
                continue
            for block in neighbor.region_array[local_x, :, :].flat:
                if isinstance(block, ConnectableBarrier):
                    block.on_load()

    def break_block(
        self,
        x_loc: int | Location,
        y: int = None,
        z: int = None,
        tool=None,
        *,
        explosion_power: float | None = None,
        creative: bool = False,
        spawn_particles: bool = True,
        notify_clients: bool = True,
        block_update: bool = True,
        drop_collector: list | None = None,
        spawn_experience: bool = True,
    ):
        x, y, z = decide_x_or_loc(x_loc, y, z)
        block = self.get_block(x, y, z)
        if isinstance(block, AIR):
            return 0
        location = Location(self, x, y, z)
        batching_explosion = self._explosion_block_changes is not None
        if spawn_particles and not batching_explosion:
            self.spawn_particle(BlockBreakParticleEffect(block, location, count=18))
        tool_stack = tool if hasattr(tool, "get_enchantment_level") else None
        if tool_stack is not None:
            tool = tool_stack.material
        if block.block_id == "tripwire" and getattr(tool, "name_id", None) == "shears":
            self.redstone.disarm((x, y, z))

        if creative:
            drops, experience = (), 0
        elif explosion_power is None:
            drops, experience = block.get_harvest_drops(tool, tool_stack)
        else:
            drops = block.get_explosion_drops()
            experience = block.get_explosion_experience()
            if explosion_power > 1:
                drops = block.filter_explosion_drops(drops, 1 / explosion_power)

        block.on_break()
        if not self.game_rules.get_boolean("doTileDrops"):
            drops = ()
        for stack in drops:
            if stack.is_empty():
                continue
            if drop_collector is not None:
                for collected, _position in drop_collector:
                    if collected.is_stackable_with(stack):
                        collected.amount += stack.amount
                        stack.amount = 0
                        break
                if stack.amount > 0:
                    drop_collector.append((stack, (x + 0.5, y + 0.45, z)))
            else:
                from src.server.entities.item import Item

                self.spawn_entity(Item(x + 0.5, y + 0.45, self, stack, z))
        if experience > 0 and spawn_experience:
            self.spawn_experience(x + 0.5, y + 0.5, z, experience)
        if notify_clients and not batching_explosion:
            for player in self.server.players:
                if player.world is self and player.is_loading_position(x, y, z):
                    self.server.send_client_socket(player, location, "BreakBlock")
        self.set_block(
            AIR(), x, y, z, send_packet=False, block_update=block_update,
            block_sync_pending=notify_clients,
        )
        return experience

    def is_chunk_loaded(self, x):
        return x in self.regions

    def find_player_spawn(self) -> tuple[float, float]:
        """Find a dry standing position in the actual foreground terrain."""
        origin = int(self.spawn_point)
        height = getattr(self, "spawn_height", None)
        if type(height) is int and 0 <= height < self.attribute.MAX_BUILD_HEIGHT:
            return origin + 0.5, height
        if self.structure_build_mode:
            return float(origin), self.generator.get_spawn_height(origin)

        max_height = self.attribute.MAX_BUILD_HEIGHT
        hazards = {"cactus", "fire", "nether_portal", "end_portal"}
        surface_height = getattr(self.generator, "get_layer_surface_height", None)
        sea_level = getattr(self.generator, "sea_level", None)
        radius = 512 if callable(surface_height) and sea_level is not None else 32

        for distance in range(radius + 1):
            for x in (origin - distance, origin + distance) if distance else (origin,):
                if not self.is_chunk_loaded(x // 16):
                    if (sea_level is not None and callable(surface_height)
                            and surface_height(x, 0) < sea_level):
                        continue
                    self.generate_chunk(x // 16)
                for y in range(max_height - 1, -1, -1):
                    block = self.get_block(x, y, 0)
                    if getattr(block, "is_fluid", False) or block.block_id in hazards:
                        break
                    tops = [box.max_y for box in block.get_collision_box()
                            if box.min_x < 0.8 and box.max_x > 0.2]
                    if not tops:
                        continue
                    feet_y = y + max(tops)
                    if feet_y + 1.8 <= max_height:
                        return x + 0.2, feet_y
                    # Look for another column when the surface is obstructed.
                    break

        # A void or all-water preset still needs a place to stand.
        if not self.is_chunk_loaded(origin // 16):
            self.generate_chunk(origin // 16)
        top = self.find_top_block(origin, 0)
        floor = min(max_height - 3, top.location.y + 1) if top is not None else 0
        self.set_block(STONE(), origin, floor, 0)
        for y in (floor + 1, floor + 2):
            if self.get_block(origin, y, 0).block_id != "air":
                self.set_block(AIR(), origin, y, 0)
        return origin + 0.2, float(floor + 1)

    def find_top_block(self, x, z) -> Block | None:
        if self.is_position_loaded(x, 0, z):
            for y in range(self.attribute.MAX_BUILD_HEIGHT - 1, -1, -1):
                if (block := self.get_block(x, y, z)).block_id != "air":
                    return block
        else:
            save_id = getattr(self.server, "save_id", None)
            saved_chunk = save_manager.load_chunk(save_id, self.id_name, x // 16, self)
            crx = x % 16
            for y in range(self.attribute.MAX_BUILD_HEIGHT - 1, -1, -1):
                if (block := saved_chunk.region_array[crx, y, z]).block_id != "air":
                    return block
        return None

    @staticmethod
    @lru_cache(maxsize=32)
    def _explosion_directions(ray_count: int) -> tuple[tuple[float, float], ...]:
        """Return evenly spaced rays in the visible X/Y plane.

        Vanilla samples the surface of a 16-cube because it has an unbounded
        three-dimensional world. PyCraft2D only has two Z layers: most of those
        rays immediately left the world, and the surviving cube-edge rays
        capped large craters to a rectangle. A circle is the equivalent shell
        for this world.
        """
        ray_count = max(1, int(ray_count))
        angle_step = math.tau / ray_count
        return tuple(
            (
                math.cos((index + 0.5) * angle_step),
                math.sin((index + 0.5) * angle_step),
            )
            for index in range(ray_count)
        )

    def _collect_explosion_blocks(
        self, x: float, y: float, z: int, power: float
    ) -> set[tuple[int, int, int]]:
        affected: set[tuple[int, int, int]] = set()
        power = max(0.0, float(power))
        if power <= 0.0:
            return affected

        # One ray per outer-edge cell prevents spoke-shaped gaps without doing
        # work proportional to a fictitious third dimension.
        maximum_radius = power * 1.3 / 0.75
        ray_count = max(64, math.ceil(math.tau * maximum_radius))
        directions = self._explosion_directions(ray_count)
        resistance_cache: dict[tuple[int, int, int], float | None] = {}

        for bz in (0, 1):
            # Crossing into the other depth layer costs the same energy as one
            # block of unobstructed travel, producing a slightly smaller but
            # still circular cross-section there.
            depth_cost = abs(bz - int(z)) * 0.75
            for dx, dy in directions:
                strength = power * random.uniform(0.7, 1.3) - depth_cost
                px, py = x, y
                while strength > 0.0:
                    bx, by = math.floor(px), math.floor(py)
                    if not 0 <= by < self.attribute.MAX_BUILD_HEIGHT:
                        break
                    if not self.is_chunk_loaded(bx // 16):
                        break

                    position = (bx, by, bz)
                    resistance = resistance_cache.get(position, -1.0)
                    if resistance == -1.0:
                        block = self.get_block(bx, by, bz)
                        resistance = (
                            None
                            if isinstance(block, AIR)
                            else max(
                                0.0,
                                float(getattr(block, "blast_resistance", 0.0)),
                            )
                        )
                        resistance_cache[position] = resistance

                    resistance_step = (
                        0.0 if resistance is None else (resistance + 0.3) * 0.3
                    )
                    if strength - resistance_step > 0.0:
                        affected.add(position)

                    # Jump directly to the next grid cell. Vanilla advances by
                    # 0.3 each iteration, often visiting the same cell 3-5
                    # times; integrating the equivalent energy loss over the
                    # traversed distance removes that duplicate work.
                    if dx > 0.0:
                        distance_x = (bx + 1.0 - px) / dx
                    elif dx < 0.0:
                        distance_x = (bx - px) / dx
                    else:
                        distance_x = math.inf
                    if dy > 0.0:
                        distance_y = (by + 1.0 - py) / dy
                    elif dy < 0.0:
                        distance_y = (by - py) / dy
                    else:
                        distance_y = math.inf
                    cell_distance = max(1.0e-7, min(distance_x, distance_y))
                    strength -= cell_distance * 0.75
                    if resistance is not None:
                        strength -= (resistance + 0.3) * max(cell_distance, 0.3)
                    travel = cell_distance + 1.0e-7
                    px += dx * travel
                    py += dy * travel
        return affected

    def _explosion_ray_clear(
        self, start: tuple[float, float, float], end: tuple[float, float, float]
    ) -> bool:
        dx, dy, dz = (end[index] - start[index] for index in range(3))
        distance = math.sqrt(dx * dx + dy * dy + dz * dz)
        steps = max(1, math.ceil(distance / 0.2))
        for step in range(1, steps):
            amount = step / steps
            px = start[0] + dx * amount
            py = start[1] + dy * amount
            pz = start[2] + dz * amount
            bx, by, bz = math.floor(px), math.floor(py), math.floor(pz)
            if bz not in (0, 1) or not (0 <= by < self.attribute.MAX_BUILD_HEIGHT):
                continue
            block = self.get_block(bx, by, bz)
            shape = block.get_collision_box()
            local_x, local_y = px - bx, py - by
            if any(
                box.min_x <= local_x <= box.max_x and box.min_y <= local_y <= box.max_y
                for box in shape
            ):
                return False
        return True

    def _explosion_exposure(self, entity, center: tuple[float, float, float]) -> float:
        width = max(0.01, float(getattr(entity, "width", 1.0)))
        height = max(0.01, float(getattr(entity, "height", 1.0)))
        x_samples = max(2, math.floor(width * 2.0) + 1)
        y_samples = max(2, math.floor(height * 2.0) + 1)
        visible = 0
        total = x_samples * y_samples
        for ix in range(x_samples):
            sample_x = entity.x + width * ((ix + 0.5) / x_samples)
            for iy in range(y_samples):
                sample_y = entity.y + height * ((iy + 0.5) / y_samples)
                sample = (sample_x, sample_y, int(getattr(entity, "z", 0)) + 0.5)
                if self._explosion_ray_clear(center, sample):
                    visible += 1
        return visible / total

    def _damage_entities_from_explosion(
        self, center: tuple[float, float, float], power: float, source=None
    ) -> None:
        radius = power * 2.0
        if radius <= 0:
            return
        candidates = list(self.entities.values())
        candidates.extend(getattr(self.server, "players", ()))
        from src.server.dragon_geometry import damage_targets

        seen: set[str] = set()
        parts = []
        for entity in candidates:
            if getattr(entity, "world", None) is not self:
                continue
            entity_key = str(getattr(entity, "uuid", id(entity)))
            if entity_key in seen or getattr(entity, "removed", False):
                continue
            seen.add(entity_key)
            parts.extend(damage_targets(entity))
        for entity in parts:
            if getattr(entity, "removed", False):
                continue
            entity_x = float(entity.x) + float(getattr(entity, "width", 1.0)) * 0.5
            entity_y = float(entity.y) + float(getattr(entity, "height", 1.0)) * 0.5
            entity_z = int(getattr(entity, "z", 0)) + 0.5
            delta_x = entity_x - center[0]
            delta_y = entity_y - center[1]
            delta_z = entity_z - center[2]
            distance = math.sqrt(
                delta_x * delta_x + delta_y * delta_y + delta_z * delta_z
            )
            if distance > radius:
                continue
            exposure = self._explosion_exposure(entity, center)
            impact = (1.0 - distance / radius) * exposure
            if impact <= 0.0:
                continue
            damage = math.floor(7.0 * (impact * impact + impact) * power + 1.0)
            horizontal_length = math.hypot(delta_x, delta_y)
            if horizontal_length < 1.0e-8:
                knockback = Vector(0.0, impact)
            else:
                knockback = Vector(
                    delta_x / horizontal_length * impact,
                    delta_y / horizontal_length * impact,
                )
            get_attribute_value = getattr(entity, "get_attribute_value", None)
            if callable(get_attribute_value):
                explosion_resistance = max(
                    0.0,
                    min(1.0, get_attribute_value("explosion_knockback_resistance")),
                )
                knockback *= 1.0 - explosion_resistance

            damage_type = (
                PLAYER_EXPLOSION
                if getattr(source, "entity_id", None) == "player"
                else EXPLOSION
            )
            apply_damage = getattr(entity, "apply_damage", None)
            actual_damage = 0.0
            if callable(apply_damage):
                actual_damage = apply_damage(
                    damage,
                    damage_type,
                    source=source,
                    knockback=knockback,
                )
            if actual_damage <= 0.0:
                apply_knockback = getattr(entity, "apply_knockback", None)
                if callable(apply_knockback):
                    apply_knockback(knockback)
                if entity in getattr(self.server, "players", ()):
                    self.server.send_client_socket(
                        entity,
                        {
                            "__class__": "PlayerVelocity",
                            "motion": {
                                "x": float(entity.motion.x),
                                "y": float(entity.motion.y),
                            },
                        },
                        "Forward",
                    )

    def _ignite_explosion_fires(self, affected: set[tuple[int, int, int]]) -> None:
        positions = list(affected)
        random.shuffle(positions)
        for x, y, z in positions:
            if random.randrange(3) != 0 or y <= 0:
                continue
            if not isinstance(self.get_block(x, y, z), AIR):
                continue
            support = self.get_block(x, y - 1, z)
            if support.has_collision_box():
                self.set_block(FIRE(), x, y, z)

    @staticmethod
    def _neighbor_positions(
        x: int, y: int, z: int
    ) -> tuple[tuple[int, int, int], ...]:
        return (
            (x, y + 1, z),
            (x, y - 1, z),
            (x + 1, y, z),
            (x - 1, y, z),
            (x, y, 1 - z),
        )

    def _update_explosion_neighbors(
        self, changed: set[tuple[int, int, int]]
    ) -> None:
        """Run each surviving boundary block update once after bulk removal."""
        boundary: set[tuple[int, int, int]] = set()
        for position in tuple(changed):
            boundary.update(self._neighbor_positions(*position))
        boundary.difference_update(changed)

        for x, y, z in boundary:
            if not self.is_position_loaded(x, y, z):
                continue
            block = self.get_block(x, y, z)
            if isinstance(block, AIR):
                continue
            before = (block.block_id, block.parse_nbt())
            block.on_update()
            after = self.get_block(x, y, z)
            if before != (after.block_id, after.parse_nbt()):
                changed.add((x, y, z))

    def _schedule_explosion_followups(
        self, changed: set[tuple[int, int, int]]
    ) -> None:
        """Coalesce persistence, lighting and fluid work for a bulk change."""
        if not changed:
            return
        changed_chunks = {x // 16 for x, _y, _z in changed}
        for chunk_rx in changed_chunks:
            self.mark_chunk_dirty(chunk_rx)
        if not self.structure_build_mode:
            with self._light_recalc_lock:
                self._pending_light_recalc_chunks.update(changed_chunks)

            fluid_boundary: set[tuple[int, int, int]] = set()
            for position in changed:
                fluid_boundary.update(self._neighbor_positions(*position))
            fluid_boundary.difference_update(changed)
            # for x, y, z in changed:
            #     if (x, y+1, z) in fluid_boundary:
            #         self._schedule_column(x, y+1, z)
            with self._fluid_lock:
                self._scheduled_fluid_ticks.update(
                    position
                    for position in fluid_boundary
                    if self.is_position_loaded(*position)
                )

    def _broadcast_explosion(
        self,
        center: tuple[float, float, float],
        power: float,
        changed: set[tuple[int, int, int]],
        debris: list[tuple[int, int, int]],
        break_block: bool,
    ) -> None:
        destroyed = []
        updates = []
        changed_chunks = set()
        for x, y, z in sorted(changed):
            changed_chunks.add(x // 16)
            block = self.get_block(x, y, z)
            if isinstance(block, AIR):
                destroyed.append([x, y, z])
            else:
                updates.append([x, y, z, block.to_dict()])

        packet = {
            "__class__": "BlockUpdate",
            # Required legacy fields keep the packet backward-compatible with
            # the existing BlockUpdate wire contract. Batch-aware clients use
            # the fields below and do not apply this placeholder cell.
            "x": math.floor(center[0]),
            "y": math.floor(center[1]),
            "z": int(center[2]),
            "block_data": {"id": "air"},
            "blocks": destroyed,
            "updates": updates,
            "explosion": {
                "x": float(center[0]),
                "y": float(center[1]),
                "z": int(center[2]),
                "power": float(power),
                "debris": [list(position) for position in debris],
                "particle_id": (
                    "minecraft:explosion_emitter"
                    if power >= 2.0 and break_block
                    else "minecraft:explosion"
                ),
            },
        }
        center_chunk = math.floor(center[0]) // 16
        recipients = [
            player
            for player in tuple(self.server.players)
            if getattr(player, "world", None) is self
            and (
                center_chunk in getattr(player, "loading_regions", ())
                or bool(
                    changed_chunks.intersection(
                        getattr(player, "loading_regions", ())
                    )
                )
            )
        ]
        send_many = getattr(self.server, "send_client_sockets", None)
        if callable(send_many):
            send_many(recipients, packet, "Forward")
        else:
            for player in recipients:
                self.server.send_client_socket(player, packet, "Forward")

    def spawn_explosion(
        self, loc, power=4, break_block=True, catch_fire=False, source=None
    ):
        x, y, z = decide_x_or_loc(loc)
        power = max(0.0, float(power))
        z = int(z)
        if power <= 0.0 or z not in (0, 1):
            return set()

        affected = self._collect_explosion_blocks(float(x), float(y), z, power)
        center = (float(x), float(y), z + 0.5)
        self._damage_entities_from_explosion(center, power, source=source)

        changed: set[tuple[int, int, int]] = set()
        debris_candidates: list[tuple[int, int, int]] = []
        drops: list = []
        experience = 0
        previous_batch = self._explosion_block_changes
        self._explosion_block_changes = changed
        try:
            if break_block:
                positions = list(affected)
                random.shuffle(positions)
                for bx, by, bz in positions:
                    block = self.get_block(bx, by, bz)
                    if isinstance(block, AIR):
                        continue
                    if block.on_exploded(power, source=source):
                        debris_candidates.append((bx, by, bz))
                        experience += self.break_block(
                            bx,
                            by,
                            bz,
                            explosion_power=power,
                            spawn_particles=False,
                            notify_clients=False,
                            block_update=False,
                            drop_collector=drops,
                            spawn_experience=False,
                        )

            if catch_fire:
                self._ignite_explosion_fires(affected)
            self._update_explosion_neighbors(changed)
            self._schedule_explosion_followups(changed)
        finally:
            self._explosion_block_changes = previous_batch

        from src.server.entities.item import Item

        for stack, (drop_x, drop_y, drop_z) in drops:
            self.spawn_entity(Item(drop_x, drop_y, self, stack, drop_z))
        if experience > 0:
            self.spawn_experience(float(x), float(y), z, experience)

        debris_limit = min(
            len(debris_candidates), max(12, min(64, round(power * 6)))
        )
        debris = debris_candidates[:debris_limit]
        self._broadcast_explosion(center, power, changed, debris, break_block)
        return affected
