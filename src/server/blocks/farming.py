import random
from src.server.game_rules import game_rule_enabled

import pygame

import src.server.materials as materials
from src.server.biome import get_biome_by_id, get_precipitation_type
from src.server.block_class import Block, BlockDrop
from src.server.block_collision import BlockCollisionBox, EMPTY
from src.server.materials import (
    CARROT as CARROT_ITEM,
    POISONOUS_POTATO as POISONOUS_POTATO_ITEM,
    POTATO as POTATO_ITEM,
    WHEAT as WHEAT_ITEM,
    WHEAT_SEEDS as WHEAT_SEEDS_ITEM,
)
from src.server.tags import BlockTag
from src.server.utils import client_method

from . import register_block
from .basic_blocks import AIR
from .snow import SNOW


class Crop(Block):
    solid = False
    collision_box = EMPTY
    light_attenuation = 1
    has_transparent_pixels = True
    hardness = 0.0
    break_sound = "dig.grass"
    maintains_farmland = True
    max_age = 7
    _crop_texture_cache = {}
    # 耕地表面比完整方块低 2/16 格，作物视觉上应落在其表面。
    render_offset_blocks = (0.0, -2 / 16)

    def __init__(self, nbt=None):
        self.age = 0
        super().__init__(nbt)

    @property
    def is_mature(self) -> bool:
        return self.age >= self.max_age

    def on_update(self):
        if self.location is None:
            return
        loc = self.location
        world = loc.world
        if world.get_block(loc.add(0, -1, 0)).block_id != "farmland":
            world.break_block(loc)

    def _growth_speed(self) -> float:
        loc = self.location
        world = loc.world
        speed = 1.0
        for dx in (-1, 0, 1):
            for dz in (-1, 0, 1):
                soil_z = int(loc.z) + dz
                if soil_z not in (0, 1):
                    continue
                soil = world.get_block(int(loc.x) + dx, int(loc.y) - 1, soil_z)
                fertility = 0.0
                if getattr(soil, "block_id", None) == "farmland":
                    fertility = 3.0 if getattr(soil, "moisture", 0) > 0 else 1.0
                if dx != 0 or dz != 0:
                    fertility /= 4.0
                speed += fertility

        crop_id = self.block_id
        has_x_neighbor = any(
            world.get_block(int(loc.x) + dx, int(loc.y), int(loc.z)).block_id == crop_id
            for dx in (-1, 1)
        )
        other_z = 1 - int(loc.z)
        has_z_neighbor = (
            world.get_block(int(loc.x), int(loc.y), other_z).block_id == crop_id
        )
        has_diagonal = any(
            world.get_block(int(loc.x) + dx, int(loc.y), other_z).block_id == crop_id
            for dx in (-1, 1)
        )
        if (has_x_neighbor and has_z_neighbor) or has_diagonal:
            speed /= 2.0
        return speed

    def on_random_tick(self):
        if self.location is None or self.is_mature:
            return
        loc = self.location
        world = loc.world
        if world.get_block(loc.add(0, -1, 0)).block_id != "farmland":
            world.break_block(loc)
            return
        get_light = getattr(world, "get_sum_light", None)
        light = get_light(int(loc.x), int(loc.y)) if callable(get_light) else 15
        if light < 9:
            return
        bound = int(25.0 / max(0.01, self._growth_speed())) + 1
        if random.randrange(bound) != 0:
            return
        self.age = min(self.max_age, self.age + 1)
        self.notify_state_changed()

    def get_texture_path(self) -> str:
        return f"{self._texture_path}_stage_{self.age}"

    @client_method
    def get_texture(self, size, client=None):
        texture_path = self.get_texture_path()
        size = max(1, int(round(size)))
        tex = client.resources_manager.get_texture_img(texture_path)
        if tex is None:
            return None
        if self.has_transparent_pixels is None:
            self.has_transparent_pixels = (
                client.resources_manager.has_transparent_pixels(tex)
            )
        key = (type(self), size, texture_path, tex)
        cached = self._crop_texture_cache.get(key)
        if cached is None:
            cached = pygame.transform.scale(tex, (size, size)).convert_alpha()
            self._crop_texture_cache[key] = cached
            if len(self._crop_texture_cache) > 128:
                self._crop_texture_cache.pop(next(iter(self._crop_texture_cache)))
        return cached


class TillableBlockMixin:
    def may_handle_right_click(self, material) -> bool:
        return self.accepts_item_use(material)

    till_sound = "item.hoe.till"

    @staticmethod
    def accepts_item_use(material) -> bool:
        return getattr(material, "tool_type", None) == "hoe"

    def on_right_click(self, player) -> bool:
        material = player.get_held_item().material
        if not self.accepts_item_use(material) or self.location is None:
            return False
        world = self.location.world
        if not isinstance(world.get_block(self.location.add(0, 1, 0)), AIR):
            return False
        location = self.location
        farmland = FARMLAND()
        world.set_block(farmland, location)
        if world.get_block(location) is not farmland:
            return False
        server = getattr(world, "server", None)
        broadcast_sound = getattr(server, "broadcast_sound", None)
        if callable(broadcast_sound):
            broadcast_sound(
                self.till_sound,
                float(location.x) + 0.5,
                float(location.y) + 0.5,
                int(location.z),
                world=self.location.world,
            )
        return True


@register_block
class DIRT(TillableBlockMixin, Block):
    block_id = "dirt"
    name = "tile.dirt.name"
    _texture_path = "blocks.dirt"
    break_sound = "dig.gravel"
    hardness = 0.5
    preferred_tool = "shovel"


@register_block
class GRASS_BLOCK(TillableBlockMixin, Block):
    step_sound = "step.grass"
    silk_harvest = True
    block_id = "grass_block"
    name = "tile.grass.name"
    light_attenuation = 5
    break_sound = "dig.gravel"
    hardness = 0.6
    preferred_tool = "shovel"
    _side_texture_cache = {}  # 缓存不同尺寸的侧面纹理
    Tags = [BlockTag.GRASS_BLOCKS, BlockTag.ANIMALS_SPAWNABLE_ON]
    drops = (BlockDrop(materials.DIRT),)

    def __init__(self, snowed=False):
        super().__init__()
        self.snowed = snowed

    @client_method
    def get_texture(self, size, client):
        """
        获取草方块侧面纹理：将染色后的 grass_side_overlay 组合到 grass_side 上。
        (client 由 @client_only 自动注入)
        """
        x = self.location.x
        y = self.location.y
        biome_id = self.location.world.get_biome(x, y)
        biome = get_biome_by_id(biome_id)
        cache_key = (size, bool(self.snowed), biome_id, biome.grass_color)

        # 检查缓存
        if cache_key in self._side_texture_cache:
            return self._side_texture_cache[cache_key]

        if self.snowed:
            tex = client.resources_manager.get_texture_img("blocks.grass_side_snowed")
            final_texture = pygame.transform.scale(tex, (size, size))
            self._side_texture_cache[cache_key] = final_texture.convert_alpha()
            return self._side_texture_cache[cache_key]

        # 1. 获取基础材质
        base_side = client.resources_manager.get_texture_img("blocks.grass_side")
        overlay_raw = client.resources_manager.get_texture_img(
            "blocks.grass_side_overlay"
        )

        if base_side is None or overlay_raw is None:
            # 如果缺少任一材质，返回默认纹理或基础纹理
            return base_side or overlay_raw

        # 2. 缩放至目标尺寸
        base_side_scaled = pygame.transform.scale(base_side, (size, size))
        overlay_scaled = pygame.transform.scale(overlay_raw, (size, size))

        # 3. 染色 overlay (使用 RGB 元组 (30, 50, 70))
        # 注意：grass_side_overlay 通常是灰度图或带有透明度变化的图
        stained_overlay = client.resources_manager.biome_stain(
            overlay_scaled, self.location
        ).convert_alpha()

        # 4. 组合图层
        # 使用 stain.py 中的 overlay_surfaces 逻辑，或者直接使用 pygame 的 blit
        final_texture = base_side_scaled.convert_alpha()
        final_texture.blit(stained_overlay, (0, 0))

        # 5. 存入缓存
        self._side_texture_cache[cache_key] = final_texture.convert_alpha()

        return final_texture

    def on_update(self):
        self.snowed = isinstance(
            self.location.world.get_block(self.location.add(0, 1, 0)), SNOW
        )


@register_block
class FARMLAND(Block):
    def may_handle_right_click(self, material) -> bool:
        return self.accepts_item_use(material)

    block_id = "farmland"
    name = "tile.farmland.name"
    _texture_path = "blocks.farmland_dry"
    _texture_cache = {}
    solid = True
    has_transparent_pixels = True
    MAX_MOISTURE = 7

    def __init__(self, moisture=0, nbt=None):
        self.moisture = max(0, min(self.MAX_MOISTURE, int(moisture)))
        super().__init__(nbt)

    def accepts_item_use(self, material) -> bool:
        return callable(getattr(material, "create_crop", None))

    def on_right_click(self, player) -> bool:
        stack = player.get_held_item()
        create_crop = getattr(stack.material, "create_crop", None)
        if stack.is_empty() or not callable(create_crop) or self.location is None:
            return False
        world = self.location.world
        crop_location = self.location.add(0, 1, 0)
        if not isinstance(world.get_block(crop_location), AIR):
            return False
        crop = create_crop()
        if not isinstance(crop, Crop):
            return False
        world.set_block(crop, crop_location)
        if world.get_block(crop_location) is not crop:
            return False
        if getattr(player.gamemode, "name_id", "survival") != "creative":
            stack.reduce_amount(1)
            player.sync_inventory()
        return True

    @client_method
    def get_texture(self, size, client):
        wet = self.moisture == self.MAX_MOISTURE
        if wet:
            base_texture = client.resources_manager.get_texture_img(
                "blocks.farmland_wet"
            )
        else:
            base_texture = client.resources_manager.get_texture_img(
                "blocks.farmland_dry"
            )
        cache_key = (int(size), wet, base_texture)
        if cache_key in self._texture_cache:
            return self._texture_cache[cache_key]
        width, height = base_texture.size
        layer_height = height * 7 // 8
        rect = pygame.Rect(0, height - layer_height, width, layer_height)
        tex = base_texture.subsurface(rect).copy()
        tex_h = size * 7 // 8
        final_texture = pygame.transform.scale(tex, (size, tex_h))
        self._texture_cache[cache_key] = final_texture.convert_alpha()
        return self._texture_cache[cache_key]

    def get_collision_box(self) -> BlockCollisionBox:
        return BlockCollisionBox.from_box(0, 0, 1, 7 / 8)

    def _has_nearby_water(self) -> bool:
        loc = self.location
        world = loc.world
        for x in range(int(loc.x) - 4, int(loc.x) + 5):
            for y in (int(loc.y), int(loc.y) + 1):
                for z in (0, 1):
                    if world.get_block(x, y, z).block_id == "water":
                        return True
        return False

    def _is_rained_on(self) -> bool:
        loc = self.location
        world = loc.world
        weather = getattr(getattr(world, "weather", None), "value", None)
        if weather not in ("rain", "thunder"):
            return False
        if (
            get_precipitation_type(
                world.get_biome(int(loc.x), int(loc.y) + 1), int(loc.y) + 1
            )
            != "rain"
        ):
            return False
        max_height = int(world.attribute.MAX_BUILD_HEIGHT)
        return not any(
            world.get_block(int(loc.x), y, int(loc.z)).solid
            for y in range(int(loc.y) + 1, max_height)
        )

    def _set_moisture(self, moisture: int) -> None:
        moisture = max(0, min(self.MAX_MOISTURE, int(moisture)))
        if moisture == self.moisture:
            return
        self.moisture = moisture
        self.notify_state_changed()

    def on_update(self):
        if self.location is None:
            return
        above = self.location.world.get_block(self.location.add(0, 1, 0))
        if above.solid:
            self.location.world.set_block(DIRT(), self.location)

    def on_random_tick(self):
        if self.location is None:
            return
        world = self.location.world
        if self._has_nearby_water() or self._is_rained_on():
            self._set_moisture(self.MAX_MOISTURE)
            return
        if self.moisture > 0:
            self._set_moisture(self.moisture - 1)
            return
        above = world.get_block(self.location.add(0, 1, 0))
        if not getattr(above, "maintains_farmland", False):
            world.set_block(DIRT(), self.location)

    def on_fallen_on(self, entity, fall_distance: float) -> bool:
        super().on_fallen_on(entity, fall_distance)
        volume = float(getattr(entity, "width", 0.0)) ** 2 * float(
            getattr(entity, "height", 0.0)
        )
        if (
            self.location is not None
            and (getattr(entity, "entity_id", None) == "player"
                 or game_rule_enabled(self.location.world, "mobGriefing"))
            and volume > 0.512
            and random.random() < max(0.0, float(fall_distance) - 0.5)
        ):
            self.location.world.set_block(DIRT(), self.location)
            return True
        return False


@register_block
class WHEAT(Crop):
    block_id = "wheat"
    _texture_path = "blocks.wheat"
    name = "tile.crops.name"
    max_age = 7

    def filter_explosion_drops(self, drops, chance):
        # Java applies blast chance only to the primary crop or seed.
        return super().filter_explosion_drops(drops[:1], chance) + drops[1:]

    def get_drop_stacks(self, fortune=0):
        from src.server.item_class import ItemStack

        if not self.is_mature:
            return [ItemStack(WHEAT_SEEDS_ITEM(), 1)]
        drops = [ItemStack(WHEAT_ITEM(), 1)]
        seed_count = sum(random.randrange(15) <= self.age for _ in range(3 + fortune))
        if seed_count:
            drops.append(ItemStack(WHEAT_SEEDS_ITEM(), seed_count))
        return drops


class RootCrop(Crop):
    produce_material_type = None
    max_age = 3

    def get_drop_stacks(self, fortune=0):
        from src.server.item_class import ItemStack

        drops = [ItemStack(self.produce_material_type())]
        if self.is_mature:
            extra = sum(random.randrange(15) <= 7 for _ in range(3 + fortune))
            if extra:
                drops.append(ItemStack(self.produce_material_type(), extra))
        return drops

    def filter_explosion_drops(self, drops, chance):
        return super().filter_explosion_drops(drops[:1], chance) + drops[1:]


@register_block
class CARROTS(RootCrop):
    block_id = "carrots"
    _texture_path = "blocks.carrots"
    name = "tile.carrots.name"
    produce_material_type = CARROT_ITEM


@register_block
class POTATOES(RootCrop):
    block_id = "potatoes"
    _texture_path = "blocks.potatoes"
    name = "tile.potatoes.name"
    produce_material_type = POTATO_ITEM

    def get_drop_stacks(self, fortune=0):
        from src.server.item_class import ItemStack

        drops = super().get_drop_stacks(fortune)
        if self.is_mature and random.random() < 0.02:
            drops.append(ItemStack(POISONOUS_POTATO_ITEM(), 1))
        return drops


@register_block
class NETHER_WART(Crop):
    block_id = "nether_wart"
    name = "tile.netherStalk.name"
    _texture_path = "blocks.nether_wart"
    max_age = 3
    maintains_farmland = False
    render_offset_blocks = (0.0, 0.0)

    def __init__(self, nbt=None, *, age=0):
        super().__init__(nbt)
        self.age = max(0, min(3, int(age if nbt is None else self.age)))

    def on_update(self):
        if self.location is not None and self.location.world.get_block(
            self.location.add(0, -1, 0)).block_id != "soul_sand":
            self.location.world.break_block(self.location)

    def get_state_for_placement(self, location, **kwargs):
        if location.world.get_block(location.add(0, -1, 0)).block_id != "soul_sand":
            return None
        return self

    def place_at(self, location):
        return self.get_state_for_placement(location) is not None and super().place_at(location)

    def on_random_tick(self):
        if self.location is None:
            return
        self.on_update()
        if self.location.world.get_block(self.location) is self and self.age < 3 and random.randrange(10) == 0:
            self.age += 1
            self.notify_state_changed()

    def get_texture_path(self):
        return f"blocks.nether_wart_stage_{0 if self.age == 0 else 2 if self.age == 3 else 1}"

    def filter_explosion_drops(self, drops, chance):
        return drops

    def get_drop_stacks(self, fortune=0):
        from src.server.item_class import ItemStack
        return [ItemStack(materials.NETHER_WART(), random.randint(2, 4) + random.randint(0, fortune) if self.age == 3 else 1)]
