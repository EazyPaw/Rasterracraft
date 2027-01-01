import random

import pygame

from src.server.block_class import Block
from src.server.utils import client_method

from . import register_block
from .plants import Plant


class Leaves(Block):
    flame_odds = 30
    burn_odds = 60
    shears_harvest = True
    silk_harvest = True
    solid = True
    _texture_cache = {}
    _effect_cache = {}
    break_sound = "dig.grass"
    hardness = 0.2
    preferred_tool = "hoe"

    def __init__(self):
        super().__init__()
        self.distance = 0
        self.persistent = False

    def get_state_for_placement(self, location, **kwargs):
        self.persistent = True
        return self

    def on_random_tick(self):
        if self.persistent or self.location is None:
            return
        world = self.location.world
        start = (self.location.x, self.location.y, self.location.z)
        frontier = {start}
        visited = {start}
        unloaded = False
        # In 1.8.9, a log can support leaves up to four face-connected steps away.
        for _ in range(4):
            next_frontier = set()
            for x, y, z in frontier:
                for pos in ((x - 1, y, z), (x + 1, y, z), (x, y - 1, z),
                            (x, y + 1, z), (x, y, 1 - z)):
                    if pos in visited or not 0 <= pos[1] < world.attribute.MAX_BUILD_HEIGHT:
                        continue
                    visited.add(pos)
                    if not world.is_chunk_loaded(pos[0] // 16):
                        unloaded = True
                        continue
                    block = world.get_block(*pos)
                    if isinstance(block, Log):
                        return
                    if isinstance(block, Leaves):
                        next_frontier.add(pos)
            if not next_frontier:
                break
            frontier = next_frontier
        if not unloaded and world.get_block(*start) is self:
            world.break_block(*start, spawn_particles=False)

    def filter_explosion_drops(self, drops, chance):
        return drops

    def get_drop_stacks(self, fortune=0):
        from src.server.item_class import ItemStack
        from src.server.materials import APPLE, get_material_by_id

        wood = self.block_id.removesuffix("_leaves")
        sapling_chance = 40 if wood == "jungle" else 20
        apple_chance = 200
        if fortune:
            sapling_chance = max(10, sapling_chance - (2 << min(fortune, 7)))
            apple_chance = max(40, apple_chance - (10 << min(fortune, 7)))
        drops = []
        if random.randrange(sapling_chance) == 0:
            drops.append(ItemStack(get_material_by_id(f"{wood}_sapling")))
        if wood in {"oak", "dark_oak"} and random.randrange(apple_chance) == 0:
            drops.append(ItemStack(APPLE()))
        return drops

    @client_method
    def get_texture(self, size, client):
        # 获取 biome_id 用于缓存键（不同群系染色不同）
        if self.location is not None and self.location.world is not None:
            biome_id = self.location.world.get_biome(self.location.x, self.location.y)
        else:
            biome_id = "__default__"

        # 检测前后层树叶状态
        z = self.location.z if self.location is not None else -1
        front_same = False
        behind_leaf = False
        if self.location is not None and self.location.world is not None:
            if z == 0:
                front = self.location.world.get_block(
                    self.location.x, self.location.y, 1
                )
                front_same = type(front) is type(self)
            elif z == 1:
                behind = self.location.world.get_block(
                    self.location.x, self.location.y, 0
                )
                behind_leaf = isinstance(behind, Leaves)

        # 效果缓存键（含世界状态，状态变化时自动失效）
        effect_key = (size, biome_id, z, front_same, behind_leaf, type(self))
        if effect_key in self._effect_cache:
            return self._effect_cache[effect_key]

        # 获取/生成染色纹理
        tex_key = (size, biome_id, type(self))
        if tex_key in self._texture_cache:
            stained = self._texture_cache[tex_key]
        else:
            base_texture = client.resources_manager.get_texture_img(self._texture_path)
            if base_texture is None:
                return None

            # 首次加载纹理时自动检测是否存在透明像素
            cls = type(self)
            if cls.has_transparent_pixels is None:
                cls.has_transparent_pixels = (
                    client.resources_manager.has_transparent_pixels(base_texture)
                )

            scaled = pygame.transform.scale(base_texture, (size, size))
            stained = client.resources_manager.biome_stain(
                scaled, self.location, "foliage"
            ).convert_alpha()
            self._texture_cache[tex_key] = stained

        result = stained

        if front_same:
            half = size // 2
            top = stained.subsurface((0, 0, size, half)).copy()
            bottom = stained.subsurface((0, half, size, half)).copy()
            result = pygame.Surface((size, size), pygame.SRCALPHA)
            result.blit(bottom, (0, 0))  # 下半 → 上半
            result.blit(top, (0, half))  # 上半 → 下半

        if behind_leaf:
            if result is stained:
                result = stained.copy()
            mask = pygame.Surface((size, size))
            mask.fill((50, 50, 50))
            result.blit(mask, (0, 0), special_flags=pygame.BLEND_RGB_MULT)

        self._effect_cache[effect_key] = result
        return result


class Log(Block):
    flame_odds = 5
    burn_odds = 5
    break_sound = "dig.wood"
    hardness = 2.0
    preferred_tool = "axe"


class Sapling(Plant):
    hardness = 0
    suffocating = False


@register_block
class OAK_SAPLING(Sapling):
    block_id = "oak_sapling"
    name = "tile.sapling.oak.name"
    _texture_path = "blocks.sapling_oak"


@register_block
class SPRUCE_SAPLING(Sapling):
    block_id = "spruce_sapling"
    name = "tile.sapling.spruce.name"
    _texture_path = "blocks.sapling_spruce"


@register_block
class BIRCH_SAPLING(Sapling):
    block_id = "birch_sapling"
    name = "tile.sapling.birch.name"
    _texture_path = "blocks.sapling_birch"


@register_block
class JUNGLE_SAPLING(Sapling):
    block_id = "jungle_sapling"
    name = "tile.sapling.jungle.name"
    _texture_path = "blocks.sapling_jungle"


@register_block
class ACACIA_SAPLING(Sapling):
    block_id = "acacia_sapling"
    name = "tile.sapling.acacia.name"
    _texture_path = "blocks.sapling_acacia"


@register_block
class DARK_OAK_SAPLING(Sapling):
    block_id = "dark_oak_sapling"
    name = "tile.sapling.dark_oak.name"
    _texture_path = "blocks.sapling_roofed_oak"
