import random

import pygame

from src.server.block_class import Block
from src.server.block_collision import EMPTY
from src.server.materials import WHEAT_SEEDS as WHEAT_SEEDS_ITEM
from src.server.tags import BlockTag
from src.server.utils import client_method

from . import register_block
from .support import SupportedBlock


class Plant(Block):
    # 所有植物基类
    break_sound = "dig.grass"
    solid = False
    collision_box = EMPTY
    light_attenuation = 1

    def on_update(self):
        if (
            BlockTag.GRASS_BLOCKS
            not in self.location.world.get_block(self.location.add(0, -1, 0)).Tags
        ):
            self.location.world.break_block(self.location)


class Flower(Plant):
    flame_odds = 60
    burn_odds = 100


class GrassStain(Plant):
    # 需要更据生物群系染色的植物（草）
    flame_odds = 60
    burn_odds = 100
    _texture_cache = {}

    @client_method
    def get_texture(self, size, client):
        # 获取 biome_id 用于缓存键（不同群系染色不同）
        if self.location is not None and self.location.world is not None:
            biome_id = self.location.world.get_biome(self.location.x, self.location.y)
        else:
            biome_id = "__default__"

        cache_key = (type(self), self._texture_path, size, biome_id)
        if cache_key in self._texture_cache:
            return self._texture_cache[cache_key]

        # 1. 获取基础材质
        base_texture = client.resources_manager.get_texture_img(self._texture_path)

        if base_texture is None:
            return None

        # 首次加载纹理时自动检测是否存在透明像素
        cls = type(self)
        if cls.has_transparent_pixels is None:
            cls.has_transparent_pixels = (
                client.resources_manager.has_transparent_pixels(base_texture)
            )

        # 2. 缩放至目标尺寸
        texture_scaled = pygame.transform.scale(base_texture, (size, size))

        # 3. 染色纹理 (使用 RGB 元组 (30, 50, 70))
        stained_texture = client.resources_manager.biome_stain(
            texture_scaled, self.location
        ).convert_alpha()

        # 4. 存入缓存
        self._texture_cache[cache_key] = stained_texture

        return stained_texture


class SeedDroppingGrass:
    shears_harvest = True

    def get_drop_stacks(self, fortune=0):
        from src.server.item_class import ItemStack

        if random.randrange(8) == 0:
            return [ItemStack(WHEAT_SEEDS_ITEM(), 1 + random.randrange(2 * fortune + 1))]
        return []


@register_block
class SHORT_GRASS(SeedDroppingGrass, GrassStain):
    block_id = "short_grass"
    name = "tile.tallgrass.grass.name"
    _texture_path = "blocks.tallgrass"
    hardness = 0.0
    replaceable = True


class DoublePlantBottomMixin:
    top_block_id = None
    flame_odds = 60
    burn_odds = 100

    @staticmethod
    def _remove_double_plant_neighbor(location):
        from .basic_blocks import AIR

        world = location.world
        try:
            world.set_block(AIR(), location, send_packet=True, block_update=False)
        except TypeError:
            world.set_block(AIR(), location)

    def on_update(self):
        Plant.on_update(self)

    def on_break(self):
        if self.location is None or self.top_block_id is None:
            return
        top = self.location.world.get_block(self.location.add(0, 1, 0))
        if getattr(top, "block_id", None) == self.top_block_id:
            self._remove_double_plant_neighbor(top.location)


class DoublePlantTopMixin:
    bottom_block_id = None
    flame_odds = 60
    burn_odds = 100
    drops = ()

    def get_drop_stacks(self, fortune=0):
        return []

    def get_harvest_drops(self, tool, tool_stack):
        if self.location is not None:
            bottom = self.location.world.get_block(self.location.add(0, -1, 0))
            if bottom.block_id == self.bottom_block_id:
                return bottom.get_harvest_drops(tool, tool_stack)
        return [], 0

    def _remove_double_plant_neighbor(self, location):
        from .basic_blocks import AIR

        world = location.world
        try:
            world.set_block(AIR(), location, send_packet=True, block_update=False)
        except TypeError:
            world.set_block(AIR(), location)

    def on_update(self):
        if self.location is None or self.bottom_block_id is None:
            return
        bottom = self.location.world.get_block(self.location.add(0, -1, 0))
        if getattr(bottom, "block_id", None) != self.bottom_block_id:
            self.location.world.break_block(self.location)

    def on_break(self):
        if self.location is None or self.bottom_block_id is None:
            return
        bottom = self.location.world.get_block(self.location.add(0, -1, 0))
        if getattr(bottom, "block_id", None) == self.bottom_block_id:
            self._remove_double_plant_neighbor(bottom.location)


class DoubleGrass(DoublePlantBottomMixin, GrassStain):
    sheared_item = "short_grass"

    def get_harvest_drops(self, tool, tool_stack):
        if getattr(tool, "name_id", None) == "shears":
            from src.server.item_class import ItemStack
            from src.server.materials import get_material_by_id

            return [ItemStack(get_material_by_id(self.sheared_item), 2)], 0
        return super().get_harvest_drops(tool, tool_stack)


@register_block
class TALL_GRASS(DoubleGrass):
    def get_drop_stacks(self, fortune=0):
        return SeedDroppingGrass.get_drop_stacks(self)

    block_id = "tall_grass"
    name = "tile.doublePlant.grass.name"
    _texture_path = "blocks.double_plant_grass_bottom"
    top_block_id = "tall_grass_top"


@register_block
class TALL_GRASS_TOP(DoublePlantTopMixin, GrassStain):
    block_id = "tall_grass_top"
    name = "tile.doublePlant.grass.name"
    _texture_path = "blocks.double_plant_grass_top"
    bottom_block_id = "tall_grass"


@register_block
class LARGE_FERN(DoubleGrass):
    drops = ()
    sheared_item = "fern"

    block_id = "large_fern"
    name = "tile.doublePlant.fern.name"
    _texture_path = "blocks.double_plant_fern_bottom"
    top_block_id = "large_fern_top"


@register_block
class LARGE_FERN_TOP(DoublePlantTopMixin, GrassStain):
    block_id = "large_fern_top"
    name = "tile.doublePlant.fern.name"
    _texture_path = "blocks.double_plant_fern_top"
    bottom_block_id = "large_fern"


@register_block
class SUNFLOWER(DoublePlantBottomMixin, Plant):
    block_id = "sunflower"
    name = "tile.doublePlant.sunflower.name"
    _texture_path = "blocks.double_plant_sunflower_bottom"
    top_block_id = "sunflower_top"


@register_block
class SUNFLOWER_TOP(DoublePlantTopMixin, Plant):
    block_id = "sunflower_top"
    name = "tile.doublePlant.sunflower.name"
    _texture_path = "blocks.double_plant_sunflower_top"
    _front_texture_path = "blocks.double_plant_sunflower_front"
    bottom_block_id = "sunflower"
    _texture_cache = {}

    @client_method
    def get_texture(self, size, client=None):
        top = client.resources_manager.get_texture_img(self._texture_path)
        front = client.resources_manager.get_texture_img(self._front_texture_path)
        if top is None:
            return super().get_texture(size, client)

        cache_key = (size, id(top), id(front) if front is not None else 0)
        if cache_key in self._texture_cache:
            return self._texture_cache[cache_key]

        final = pygame.transform.scale(top, (size, size)).convert_alpha()
        if front is not None:
            front_scaled = pygame.transform.scale(front, (size, size)).convert_alpha()
            final.blit(front_scaled, (0, 0))

        cls = type(self)
        if cls.has_transparent_pixels is None:
            cls.has_transparent_pixels = (
                client.resources_manager.has_transparent_pixels(final)
            )
        self._texture_cache[cache_key] = final
        return final


@register_block
class ROSE_BUSH(DoublePlantBottomMixin, Plant):
    block_id = "rose_bush"
    name = "tile.doublePlant.rose.name"
    _texture_path = "blocks.double_plant_rose_bottom"
    top_block_id = "rose_bush_top"


@register_block
class ROSE_BUSH_TOP(DoublePlantTopMixin, Plant):
    block_id = "rose_bush_top"
    name = "tile.doublePlant.rose.name"
    _texture_path = "blocks.double_plant_rose_top"
    bottom_block_id = "rose_bush"


@register_block
class PEONY(DoublePlantBottomMixin, Plant):
    block_id = "peony"
    name = "tile.doublePlant.paeonia.name"
    _texture_path = "blocks.double_plant_paeonia_bottom"
    top_block_id = "peony_top"


@register_block
class PEONY_TOP(DoublePlantTopMixin, Plant):
    block_id = "peony_top"
    name = "tile.doublePlant.paeonia.name"
    _texture_path = "blocks.double_plant_paeonia_top"
    bottom_block_id = "peony"


@register_block
class LILAC(DoublePlantBottomMixin, Plant):
    block_id = "lilac"
    name = "tile.doublePlant.syringa.name"
    _texture_path = "blocks.double_plant_syringa_bottom"
    top_block_id = "lilac_top"


@register_block
class LILAC_TOP(DoublePlantTopMixin, Plant):
    block_id = "lilac_top"
    name = "tile.doublePlant.syringa.name"
    _texture_path = "blocks.double_plant_syringa_top"
    bottom_block_id = "lilac"


@register_block
class SUGAR_CANE(Plant):
    block_id = "sugar_cane"
    name = "tile.reeds.name"
    _texture_path = "blocks.reeds"

    def on_update(self):
        from .basic_blocks import ICE, RED_SAND, SAND
        from .farming import DIRT, GRASS_BLOCK
        from .fluids import WATER

        below = self.location.world.get_block(self.location.add(0, -1, 0))
        if getattr(below, "block_id", None) == self.block_id:
            return
        if not isinstance(below, (DIRT, SAND, RED_SAND, GRASS_BLOCK)):
            self.location.world.break_block(self.location)
            return
        for dx in (-1, 1):
            neighbor = self.location.world.get_block(
                self.location.x + dx, self.location.y - 1, self.location.z
            )
            if isinstance(neighbor, (WATER, ICE)):
                return
        self.location.world.break_block(self.location)


@register_block
class FERN(SeedDroppingGrass, GrassStain):
    block_id = "fern"
    name = "tile.tallgrass.fern.name"
    _texture_path = "blocks.fern"


@register_block
class CACTUS(Block):
    block_id = "cactus"
    name = "tile.cactus.name"
    _texture_path = "blocks.cactus_side"
    break_sound = "dig.cloth"
    hardness = 0.4
    preferred_tool = "axe"

    def on_update(self):
        from .basic_blocks import RED_SAND, SAND

        below = self.location.world.get_block(self.location.add(0, -1, 0))
        if not isinstance(below, (CACTUS, SAND, RED_SAND)):
            self.location.world.break_block(self.location)


@register_block
class VINE(GrassStain):
    flame_odds = 15
    shears_harvest = True
    drops = ()
    block_id = "vine"
    name = "tile.vine.name"
    _texture_path = "blocks.vine"
    light_attenuation = 1
    climbable = True
    suffocating = False
    redstone_conducting = False
    hardness = 0.2
    drops = ()
    # Depth faces represent Minecraft's north/south wall attachments.
    faces = ("left", "right", "back", "front", "up")

    def supported_faces(self, location):
        world = location.world
        max_height = world.y_max if hasattr(world, "y_max") else world.attribute.MAX_BUILD_HEIGHT
        allowed = set(self.faces)
        supported = set()
        offsets = {"left": (-1, 0, 0), "right": (1, 0, 0),
                   "back": (0, 0, 1), "front": (0, 0, -1), "up": (0, 1, 0)}
        # A vine may hang from another vine with the same attached face.
        # Walk upward iteratively so a long hanging chain cannot recurse.
        for y in range(int(location.y), max_height):
            for face in allowed:
                dx, dy, dz = offsets[face]
                z = int(location.z) + dz
                if not 0 <= z <= 1:
                    continue
                if not world.is_chunk_loaded((int(location.x) + dx) // 16):
                    supported.add(face)
                elif SupportedBlock.is_full_block(world.get_block(location.x + dx, y + dy, z)):
                    supported.add(face)
            above = world.get_block(location.x, y + 1, location.z)
            if not isinstance(above, VINE):
                break
            allowed.intersection_update(above.faces)
            if not allowed:
                break
        return supported

    def get_state_for_placement(self, location, **kwargs):
        faces = self.supported_faces(location)
        if not faces and not getattr(location.world, "structure_build_mode", False):
            return None
        if faces:
            self.faces = tuple(sorted(faces))
        return self

    def place_at(self, location):
        if self.get_state_for_placement(location) is None:
            return False
        return super().place_at(location)

    def on_update(self):
        if self.location is None or getattr(self.location.world, "structure_build_mode", False):
            return
        faces = self.supported_faces(self.location)
        if not faces:
            self.location.world.break_block(self.location)
        elif set(self.faces) != faces:
            self.faces = tuple(sorted(faces))
            self.location.world.set_block(self, self.location)
