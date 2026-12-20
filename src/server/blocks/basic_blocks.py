import random

import src.server.materials as materials
from src.server.block_class import Block, BlockDrop
from src.server.block_collision import BlockCollisionBox, EMPTY
from src.server.materials import COBBLESTONE as COBBLESTONE_ITEM
from src.server.tags import BlockTag
from src.server.utils import client_method

from . import register_block
from .barriers import FENCES, WALLS
from .gravity import GravityBlock
from .plants import Flower, Plant
from .shaped_blocks import SLABS, STAIRS
from .ores import Ore
from .trees import Leaves, Log


@register_block
class AIR(Block):
    block_id = "air"
    name = "tile.air.name"
    _texture_path = None
    solid = False
    collision_box = EMPTY
    replaceable = True
    breakable = False
    light_attenuation = 1
    has_transparent_pixels = True  # AIR 无纹理，需手动指定

    @classmethod
    @client_method
    def get_texture(cls, size, client):
        return None


@register_block
class STONE(Block):
    silk_harvest = True
    block_id = "stone"
    name = "tile.stone.stone.name"
    _texture_path = "blocks.stone"
    blast_resistance = 6.0
    preferred_tool = "pickaxe"
    requires_correct_tool = True
    drops = (BlockDrop(COBBLESTONE_ITEM),)


@register_block
class DEEPSLATE(Block):
    """Deep underground stone used by the Water World flat preset.

    The current resource pack predates deepslate, so stone is used as a safe
    visual fallback until a dedicated texture is added.
    """

    block_id = "deepslate"
    name = "Deepslate"
    _texture_path = "blocks.stone"
    blast_resistance = 6.0
    preferred_tool = "pickaxe"
    requires_correct_tool = True
    drops = (BlockDrop(COBBLESTONE_ITEM),)


@register_block
class COBBLESTONE(Block):
    block_id = "cobblestone"
    name = "tile.stonebrick.name"
    _texture_path = "blocks.cobblestone"
    blast_resistance = 6.0
    preferred_tool = "pickaxe"
    requires_correct_tool = True


@register_block
class GRANITE(Block):
    block_id = "granite"
    name = "tile.stone.granite.name"
    _texture_path = "blocks.stone_granite"
    preferred_tool = "pickaxe"
    requires_correct_tool = True


@register_block
class DIORITE(Block):
    block_id = "diorite"
    name = "tile.stone.diorite.name"
    _texture_path = "blocks.stone_diorite"
    preferred_tool = "pickaxe"
    requires_correct_tool = True


@register_block
class ANDESITE(Block):
    block_id = "andesite"
    name = "tile.stone.andesite.name"
    _texture_path = "blocks.stone_andesite"
    preferred_tool = "pickaxe"
    requires_correct_tool = True


@register_block
class BEDROCK(Block):
    block_id = "bedrock"
    name = "tile.bedrock.name"
    _texture_path = "blocks.bedrock"
    breakable = False
    hardness = -1
    blast_resistance = 3_600_000.0


@register_block
class COARSE_DIRT(Block):
    block_id = "coarse_dirt"
    name = "tile.dirt.coarse.name"
    _texture_path = "blocks.coarse_dirt"
    break_sound = "dig.gravel"
    hardness = 0.5
    preferred_tool = "shovel"


@register_block
class PODZOL(Block):
    block_id = "podzol"
    name = "tile.dirt.podzol.name"
    _texture_path = "blocks.dirt_podzol_side"
    break_sound = "dig.gravel"
    hardness = 0.5
    preferred_tool = "shovel"
    Tags = [BlockTag.GRASS_BLOCKS]


class WoodenPlank(Block):
    flame_odds = 5
    burn_odds = 20


@register_block
class OAK_PLANK(WoodenPlank):
    block_id = "oak_planks"
    name = "tile.wood.oak.name"
    _texture_path = "blocks.planks_oak"
    break_sound = "dig.wood"
    hardness = 2.0
    preferred_tool = "axe"


@register_block
class BIRCH_PLANK(WoodenPlank):
    block_id = "birch_planks"
    name = "tile.wood.birch.name"
    _texture_path = "blocks.planks_birch"
    break_sound = "dig.wood"
    hardness = 2.0
    preferred_tool = "axe"


@register_block
class SPRUCE_PLANK(WoodenPlank):
    block_id = "spruce_planks"
    name = "tile.wood.spruce.name"
    _texture_path = "blocks.planks_spruce"
    break_sound = "dig.wood"
    hardness = 2.0
    preferred_tool = "axe"


@register_block
class JUNGLE_PLANK(WoodenPlank):
    block_id = "jungle_planks"
    name = "tile.wood.jungle.name"
    _texture_path = "blocks.planks_jungle"
    break_sound = "dig.wood"
    hardness = 2.0
    preferred_tool = "axe"


@register_block
class ACACIA_PLANK(WoodenPlank):
    block_id = "acacia_planks"
    name = "tile.wood.acacia.name"
    _texture_path = "blocks.planks_acacia"
    break_sound = "dig.wood"
    hardness = 2.0
    preferred_tool = "axe"


@register_block
class DARK_OAK_PLANK(WoodenPlank):
    block_id = "dark_oak_planks"
    name = "tile.wood.big_oak.name"
    _texture_path = "blocks.planks_big_oak"
    break_sound = "dig.wood"
    hardness = 2.0
    preferred_tool = "axe"


class WoodenFence(FENCES):
    flame_odds = 5
    burn_odds = 20
    break_sound = "dig.wood"
    hardness = 2.0
    blast_resistance = 3.0
    preferred_tool = "axe"


@register_block
class OAK_FENCE(WoodenFence):
    block_id = "oak_fence"
    name = "tile.fence.name"
    _texture_path = "blocks.planks_oak"


@register_block
class SPRUCE_FENCE(WoodenFence):
    block_id = "spruce_fence"
    name = "tile.spruceFence.name"
    _texture_path = "blocks.planks_spruce"


@register_block
class BIRCH_FENCE(WoodenFence):
    block_id = "birch_fence"
    name = "tile.birchFence.name"
    _texture_path = "blocks.planks_birch"


@register_block
class JUNGLE_FENCE(WoodenFence):
    block_id = "jungle_fence"
    name = "tile.jungleFence.name"
    _texture_path = "blocks.planks_jungle"


@register_block
class ACACIA_FENCE(WoodenFence):
    block_id = "acacia_fence"
    name = "tile.acaciaFence.name"
    _texture_path = "blocks.planks_acacia"


@register_block
class DARK_OAK_FENCE(WoodenFence):
    block_id = "dark_oak_fence"
    name = "tile.darkOakFence.name"
    _texture_path = "blocks.planks_big_oak"


@register_block
class COBBLESTONE_WALL(WALLS):
    block_id = "cobblestone_wall"
    name = "tile.cobbleWall.normal.name"
    _texture_path = "blocks.cobblestone"
    break_sound = "dig.stone"
    hardness = 2.0
    blast_resistance = 6.0
    preferred_tool = "pickaxe"
    requires_correct_tool = True


@register_block
class IRON_BARS(Block):
    block_id = "iron_bars"
    name = "tile.fenceIron.name"
    _texture_path = "blocks.iron_bars"
    hardness = 5.0
    blast_resistance = 6.0
    preferred_tool = "pickaxe"
    requires_correct_tool = True
    has_transparent_pixels = True
    light_attenuation = 1
    suffocating = redstone_conducting = False


@register_block
class GLASS(Block):
    silk_harvest = True
    block_id = "glass"
    name = "tile.glass.name"
    _texture_path = "blocks.glass"
    break_sound = "dig.glass"
    hardness = 0.3
    light_attenuation = 1
    suffocating = False
    redstone_conducting = False
    drops = ()

    def has_solid_top_surface(self) -> bool:
        return False


@register_block
class POPPY(Flower):
    block_id = "poppy"
    name = "tile.flower2.poppy.name"
    _texture_path = "blocks.flower_rose"


@register_block
class DANDELION(Flower):
    block_id = "dandelion"
    name = "tile.flower1.dandelion.name"
    _texture_path = "blocks.flower_dandelion"


@register_block
class OAK_LEAVES(Leaves):
    block_id = "oak_leaves"
    name = "tile.leaves.oak.name"
    _texture_path = "blocks.leaves_oak"


@register_block
class OAK_LOG(Log):
    block_id = "oak_log"
    name = "tile.log.oak.name"
    _texture_path = "blocks.log_oak"


@register_block
class BIRCH_LEAVES(Leaves):
    block_id = "birch_leaves"
    name = "tile.leaves.birch.name"
    _texture_path = "blocks.leaves_birch"


@register_block
class BIRCH_LOG(Log):
    block_id = "birch_log"
    name = "tile.log.birch.name"
    _texture_path = "blocks.log_birch"


@register_block
class SPRUCE_LEAVES(Leaves):
    block_id = "spruce_leaves"
    name = "tile.leaves.spruce.name"
    _texture_path = "blocks.leaves_spruce"


@register_block
class SPRUCE_LOG(Log):
    block_id = "spruce_log"
    name = "tile.log.spruce.name"
    _texture_path = "blocks.log_spruce"


@register_block
class JUNGLE_LEAVES(Leaves):
    block_id = "jungle_leaves"
    name = "tile.leaves.jungle.name"
    _texture_path = "blocks.leaves_jungle"


@register_block
class JUNGLE_LOG(Log):
    block_id = "jungle_log"
    name = "tile.log.jungle.name"
    _texture_path = "blocks.log_jungle"


@register_block
class ACACIA_LEAVES(Leaves):
    block_id = "acacia_leaves"
    name = "tile.leaves.acacia.name"
    _texture_path = "blocks.leaves_acacia"


@register_block
class ACACIA_LOG(Log):
    block_id = "acacia_log"
    name = "tile.log.acacia.name"
    _texture_path = "blocks.log_acacia"


@register_block
class DARK_OAK_LEAVES(Leaves):
    block_id = "dark_oak_leaves"
    name = "tile.leaves.big_oak.name"
    _texture_path = "blocks.leaves_big_oak"


@register_block
class DARK_OAK_LOG(Log):
    block_id = "dark_oak_log"
    name = "tile.log.big_oak.name"
    _texture_path = "blocks.log_big_oak"


@register_block
class SAND(GravityBlock):
    block_id = "sand"
    name = "tile.sand.name"
    _texture_path = "blocks.sand"
    break_sound = "dig.sand"
    hardness = 0.5
    preferred_tool = "shovel"


@register_block
class RED_SAND(GravityBlock):
    block_id = "red_sand"
    name = "tile.sand.red.name"
    _texture_path = "blocks.red_sand"
    break_sound = "dig.sand"
    hardness = 0.5
    preferred_tool = "shovel"


@register_block
class SANDSTONE(Block):
    block_id = "sandstone"
    name = "tile.sandStone.name"
    _texture_path = "blocks.sandstone_normal"
    hardness = 0.8
    preferred_tool = "pickaxe"
    requires_correct_tool = True


@register_block
class RED_SANDSTONE(Block):
    block_id = "red_sandstone"
    name = "tile.redSandStone.name"
    _texture_path = "blocks.red_sandstone_normal"
    hardness = 0.8
    preferred_tool = "pickaxe"
    requires_correct_tool = True


@register_block
class GRAVEL(GravityBlock):
    silk_harvest = True
    block_id = "gravel"

    def get_drop_stacks(self, fortune=0):
        from src.server.item_class import ItemStack

        if random.randrange(10 - min(fortune, 3) * 3) == 0:
            return [ItemStack(materials.FLINT())]
        return super().get_drop_stacks()

    name = "tile.gravel.name"
    _texture_path = "blocks.gravel"
    break_sound = "dig.gravel"
    hardness = 0.6
    preferred_tool = "shovel"


@register_block
class CLAY(Block):
    drops = (BlockDrop(materials.CLAY_BALL, 4),)
    silk_harvest = True
    block_id = "clay"
    name = "tile.clay.name"
    _texture_path = "blocks.clay"
    break_sound = "dig.gravel"
    hardness = 0.6
    preferred_tool = "shovel"


@register_block
class HARDENED_CLAY(Block):
    block_id = "hardened_clay"
    name = "tile.clayHardened.name"
    _texture_path = "blocks.hardened_clay"
    hardness = 1.25
    preferred_tool = "pickaxe"
    requires_correct_tool = True


@register_block
class CHISELED_SANDSTONE(SANDSTONE):
    block_id = "chiseled_sandstone"
    name = "tile.sandStone.chiseled.name"
    _texture_path = "blocks.sandstone_carved"


@register_block
class SMOOTH_SANDSTONE(SANDSTONE):
    block_id = "smooth_sandstone"
    name = "tile.sandStone.smooth.name"
    _texture_path = "blocks.sandstone_smooth"


@register_block
class ORANGE_STAINED_HARDENED_CLAY(HARDENED_CLAY):
    block_id = "orange_stained_hardened_clay"
    name = "tile.clayHardenedStained.orange.name"
    _texture_path = "blocks.hardened_clay_stained_orange"


@register_block
class BLUE_STAINED_HARDENED_CLAY(HARDENED_CLAY):
    block_id = "blue_stained_hardened_clay"
    name = "tile.clayHardenedStained.blue.name"
    _texture_path = "blocks.hardened_clay_stained_blue"


@register_block
class SNOW_BLOCK(Block):
    requires_correct_tool = True
    silk_harvest = True
    drops = (BlockDrop(materials.SNOWBALL, 4),)
    block_id = "snow_block"
    name = "tile.snow.name"
    _texture_path = "blocks.snow"
    break_sound = "dig.snow"
    hardness = 0.2
    preferred_tool = "shovel"


@register_block
class ICE(Block):
    silk_harvest = True
    block_id = "ice"
    drops = ()
    name = "tile.ice.name"
    _texture_path = "blocks.ice"
    break_sound = "dig.glass"
    friction = 0.98
    hardness = 0.5
    preferred_tool = "pickaxe"

    def has_solid_top_surface(self) -> bool:
        return False


@register_block
class DEAD_BUSH(Plant):
    flame_odds = 60
    burn_odds = 100
    shears_harvest = True
    drops = ()
    block_id = "dead_bush"
    name = "tile.deadbush.name"
    _texture_path = "blocks.deadbush"


@register_block
class BROWN_MUSHROOM(Plant):
    block_id = "brown_mushroom"
    name = "tile.mushroom.name"
    _texture_path = "blocks.mushroom_brown"

    def on_update(self):
        pass


@register_block
class RED_MUSHROOM(Plant):
    block_id = "red_mushroom"
    name = "tile.mushroom.name"
    _texture_path = "blocks.mushroom_red"

    def on_update(self):
        pass


@register_block
class COAL_ORE(Ore):
    block_id = "coal_ore"
    name = "tile.oreCoal.name"
    _texture_path = "blocks.coal_ore"
    hardness = 3.0
    preferred_tool = "pickaxe"
    requires_correct_tool = True
    drops = (BlockDrop(materials.COAL),)


@register_block
class IRON_ORE(Ore):
    block_id = "iron_ore"
    name = "tile.oreIron.name"
    _texture_path = "blocks.iron_ore"
    hardness = 3.0
    preferred_tool = "pickaxe"
    requires_correct_tool = True
    required_tool_tier = "stone"


@register_block
class GOLD_ORE(Ore):
    block_id = "gold_ore"
    name = "tile.oreGold.name"
    _texture_path = "blocks.gold_ore"
    hardness = 3.0
    preferred_tool = "pickaxe"
    requires_correct_tool = True
    required_tool_tier = "iron"


@register_block
class DIAMOND_ORE(Ore):
    block_id = "diamond_ore"
    name = "tile.oreDiamond.name"
    _texture_path = "blocks.diamond_ore"
    hardness = 3.0
    preferred_tool = "pickaxe"
    requires_correct_tool = True
    required_tool_tier = "iron"
    drops = (BlockDrop(materials.DIAMOND),)


@register_block
class EMERALD_ORE(Ore):
    drops = (BlockDrop(materials.EMERALD),)
    block_id = "emerald_ore"
    name = "tile.oreEmerald.name"
    _texture_path = "blocks.emerald_ore"
    hardness = 3.0
    preferred_tool = "pickaxe"
    requires_correct_tool = True
    required_tool_tier = "iron"


@register_block
class MELON(Block):
    silk_harvest = True
    block_id = "melon"
    name = "tile.melon.name"
    _texture_path = "blocks.melon_side"
    hardness = 1.0
    break_sound = "dig.wood"
    preferred_tool = "axe"

    def get_drop_stacks(self, fortune=0):
        from src.server.item_class import ItemStack

        return [ItemStack(materials.MELON_SLICE(), min(9, random.randint(3, 7) + random.randint(0, fortune)))]


@register_block
class BLUE_ORCHID(Flower):
    block_id = "blue_orchid"
    name = "tile.flower2.blueOrchid.name"
    _texture_path = "blocks.flower_blue_orchid"


@register_block
class ALLIUM(Flower):
    block_id = "allium"
    name = "tile.flower2.allium.name"
    _texture_path = "blocks.flower_allium"


@register_block
class AZURE_BLUET(Flower):
    block_id = "azure_bluet"
    name = "tile.flower2.houstonia.name"
    _texture_path = "blocks.flower_houstonia"


@register_block
class OXEYE_DAISY(Flower):
    block_id = "oxeye_daisy"
    name = "tile.flower2.oxeyeDaisy.name"
    _texture_path = "blocks.flower_oxeye_daisy"


@register_block
class DIAMOND_BLOCK(Block):
    step_sound_pitch = 1.5
    block_id = "diamond_block"
    name = "tile.blockDiamond.name"
    _texture_path = "blocks.diamond_block"
    hardness = 5.0
    preferred_tool = "pickaxe"
    requires_correct_tool = True
    required_tool_tier = "iron"


class WoodenSlab(SLABS):
    flame_odds = 5
    burn_odds = 20
    break_sound = "dig.wood"
    hardness = 2.0
    preferred_tool = "axe"


class StoneSlab(SLABS):
    preferred_tool = "pickaxe"
    requires_correct_tool = True


@register_block
class OAK_SLAB(WoodenSlab):
    block_id = "oak_slab"
    name = "tile.woodSlab.oak.name"
    _texture_path = "blocks.planks_oak"


@register_block
class SPRUCE_SLAB(WoodenSlab):
    block_id = "spruce_slab"
    name = "tile.woodSlab.spruce.name"
    _texture_path = "blocks.planks_spruce"


@register_block
class BIRCH_SLAB(WoodenSlab):
    block_id = "birch_slab"
    name = "tile.woodSlab.birch.name"
    _texture_path = "blocks.planks_birch"


@register_block
class JUNGLE_SLAB(WoodenSlab):
    block_id = "jungle_slab"
    name = "tile.woodSlab.jungle.name"
    _texture_path = "blocks.planks_jungle"


@register_block
class ACACIA_SLAB(WoodenSlab):
    block_id = "acacia_slab"
    name = "tile.woodSlab.acacia.name"
    _texture_path = "blocks.planks_acacia"


@register_block
class DARK_OAK_SLAB(WoodenSlab):
    block_id = "dark_oak_slab"
    name = "tile.woodSlab.big_oak.name"
    _texture_path = "blocks.planks_big_oak"


@register_block
class STONE_SLAB(StoneSlab):
    block_id = "stone_slab"
    name = "tile.stoneSlab.stone.name"
    _texture_path = "blocks.stone"
    blast_resistance = 6.0


@register_block
class COBBLESTONE_SLAB(StoneSlab):
    block_id = "cobblestone_slab"
    name = "tile.stoneSlab.cobble.name"
    _texture_path = "blocks.cobblestone"
    blast_resistance = 6.0


@register_block
class SANDSTONE_SLAB(StoneSlab):
    block_id = "sandstone_slab"
    name = "tile.stoneSlab.sand.name"
    _texture_path = "blocks.sandstone_normal"
    hardness = 0.8


@register_block
class RED_SANDSTONE_SLAB(SANDSTONE_SLAB):
    block_id = "red_sandstone_slab"
    name = "tile.stoneSlab2.red_sandstone.name"
    _texture_path = "blocks.red_sandstone_normal"


class WoodenStairs(STAIRS):
    flame_odds = 5
    burn_odds = 20
    break_sound = "dig.wood"
    hardness = 2.0
    preferred_tool = "axe"


class StoneStairs(STAIRS):
    preferred_tool = "pickaxe"
    requires_correct_tool = True


@register_block
class OAK_STAIRS(WoodenStairs):
    block_id = "oak_stairs"
    name = "tile.stairsWood.name"
    _texture_path = "blocks.planks_oak"


@register_block
class SPRUCE_STAIRS(WoodenStairs):
    block_id = "spruce_stairs"
    name = "tile.stairsWoodSpruce.name"
    _texture_path = "blocks.planks_spruce"


@register_block
class BIRCH_STAIRS(WoodenStairs):
    block_id = "birch_stairs"
    name = "tile.stairsWoodBirch.name"
    _texture_path = "blocks.planks_birch"


@register_block
class JUNGLE_STAIRS(WoodenStairs):
    block_id = "jungle_stairs"
    name = "tile.stairsWoodJungle.name"
    _texture_path = "blocks.planks_jungle"


@register_block
class ACACIA_STAIRS(WoodenStairs):
    block_id = "acacia_stairs"
    name = "tile.stairsWoodAcacia.name"
    _texture_path = "blocks.planks_acacia"


@register_block
class DARK_OAK_STAIRS(WoodenStairs):
    block_id = "dark_oak_stairs"
    name = "tile.stairsWoodDarkOak.name"
    _texture_path = "blocks.planks_big_oak"


@register_block
class STONE_BRICK_STAIRS(StoneStairs):
    block_id = "stone_brick_stairs"
    name = "tile.stairsStoneBrickSmooth.name"
    _texture_path = "blocks.stonebrick"
    hardness = 1.5
    blast_resistance = 6.0


@register_block
class STONE_STAIRS(StoneStairs):
    block_id = "stone_stairs"
    name = "tile.stairsStone.name"
    _texture_path = "blocks.stone"
    blast_resistance = 6.0


@register_block
class COBBLESTONE_STAIRS(StoneStairs):
    block_id = "cobblestone_stairs"
    name = "tile.stairsStone.name"
    _texture_path = "blocks.cobblestone"
    blast_resistance = 6.0


@register_block
class SANDSTONE_STAIRS(StoneStairs):
    block_id = "sandstone_stairs"
    name = "tile.stairsSandStone.name"
    _texture_path = "blocks.sandstone_normal"
    hardness = 0.8


@register_block
class RED_SANDSTONE_STAIRS(SANDSTONE_STAIRS):
    block_id = "red_sandstone_stairs"
    name = "tile.stairsRedSandStone.name"
    _texture_path = "blocks.red_sandstone_normal"


@register_block
class MYCELIUM(Block):
    step_sound = "step.grass"
    drops = (BlockDrop(materials.DIRT),)
    silk_harvest = True
    block_id = "mycelium"
    name = "tile.mycel.name"
    _texture_path = "blocks.mycelium_side"


@register_block
class MUSHROOM_STEM(Block):
    step_sound = "step.wood"
    silk_harvest = True

    def get_drop_stacks(self, fortune=0):
        amount = max(0, random.randrange(10) - 7)
        return [BlockDrop(materials.BROWN_MUSHROOM, amount).create_stack()] if amount else []

    block_id = "mushroom_stem"
    name = "tile.mushroom.name"
    _texture_path = "blocks.mushroom_block_skin_stem"


@register_block
class RED_MUSHROOM_BLOCK(Block):
    step_sound = "step.wood"
    silk_harvest = True

    def get_drop_stacks(self, fortune=0):
        amount = max(0, random.randrange(10) - 7)
        return [BlockDrop(materials.RED_MUSHROOM, amount).create_stack()] if amount else []

    block_id = "red_mushroom_block"
    name = "tile.mushroom.name"
    _texture_path = "blocks.mushroom_block_skin_red"


@register_block
class BROWN_MUSHROOM_BLOCK(Block):
    step_sound = "step.wood"
    silk_harvest = True

    def get_drop_stacks(self, fortune=0):
        amount = max(0, random.randrange(10) - 7)
        return [BlockDrop(materials.BROWN_MUSHROOM, amount).create_stack()] if amount else []

    block_id = "brown_mushroom_block"
    name = "tile.mushroom.name"
    _texture_path = "blocks.mushroom_block_skin_brown"


class ColoredWool(Block):
    flame_odds = 30
    burn_odds = 60
    break_sound = "dig.cloth"


@register_block
class WHITE_WOOL(ColoredWool):
    block_id = "white_wool"
    name = "tile.cloth.white.name"
    _texture_path = "blocks.wool_colored_white"


class ColoredStainedGlass(Block):
    silk_harvest = True
    break_sound = "dig.glass"
    hardness = 0.3
    light_attenuation = 1
    suffocating = False
    redstone_conducting = False
    drops = ()


    def has_solid_top_surface(self) -> bool:
        return False


@register_block
class WHITE_STAINED_GLASS(ColoredStainedGlass):
    block_id = "white_stained_glass"
    name = "tile.stainedGlass.white.name"
    _texture_path = "blocks.glass_white"


@register_block
class ORANGE_WOOL(ColoredWool):
    block_id = "orange_wool"
    name = "tile.cloth.orange.name"
    _texture_path = "blocks.wool_colored_orange"


@register_block
class ORANGE_STAINED_GLASS(ColoredStainedGlass):
    block_id = "orange_stained_glass"
    name = "tile.stainedGlass.orange.name"
    _texture_path = "blocks.glass_orange"


@register_block
class MAGENTA_WOOL(ColoredWool):
    block_id = "magenta_wool"
    name = "tile.cloth.magenta.name"
    _texture_path = "blocks.wool_colored_magenta"


@register_block
class MAGENTA_STAINED_GLASS(ColoredStainedGlass):
    block_id = "magenta_stained_glass"
    name = "tile.stainedGlass.magenta.name"
    _texture_path = "blocks.glass_magenta"


@register_block
class LIGHT_BLUE_WOOL(ColoredWool):
    block_id = "light_blue_wool"
    name = "tile.cloth.light_blue.name"
    _texture_path = "blocks.wool_colored_light_blue"


@register_block
class LIGHT_BLUE_STAINED_GLASS(ColoredStainedGlass):
    block_id = "light_blue_stained_glass"
    name = "tile.stainedGlass.light_blue.name"
    _texture_path = "blocks.glass_light_blue"


@register_block
class YELLOW_WOOL(ColoredWool):
    block_id = "yellow_wool"
    name = "tile.cloth.yellow.name"
    _texture_path = "blocks.wool_colored_yellow"


@register_block
class YELLOW_STAINED_GLASS(ColoredStainedGlass):
    block_id = "yellow_stained_glass"
    name = "tile.stainedGlass.yellow.name"
    _texture_path = "blocks.glass_yellow"


@register_block
class LIME_WOOL(ColoredWool):
    block_id = "lime_wool"
    name = "tile.cloth.lime.name"
    _texture_path = "blocks.wool_colored_lime"


@register_block
class LIME_STAINED_GLASS(ColoredStainedGlass):
    block_id = "lime_stained_glass"
    name = "tile.stainedGlass.lime.name"
    _texture_path = "blocks.glass_lime"


@register_block
class PINK_WOOL(ColoredWool):
    block_id = "pink_wool"
    name = "tile.cloth.pink.name"
    _texture_path = "blocks.wool_colored_pink"


@register_block
class PINK_STAINED_GLASS(ColoredStainedGlass):
    block_id = "pink_stained_glass"
    name = "tile.stainedGlass.pink.name"
    _texture_path = "blocks.glass_pink"


@register_block
class GRAY_WOOL(ColoredWool):
    block_id = "gray_wool"
    name = "tile.cloth.gray.name"
    _texture_path = "blocks.wool_colored_gray"


@register_block
class GRAY_STAINED_GLASS(ColoredStainedGlass):
    block_id = "gray_stained_glass"
    name = "tile.stainedGlass.gray.name"
    _texture_path = "blocks.glass_gray"


@register_block
class LIGHT_GRAY_WOOL(ColoredWool):
    block_id = "light_gray_wool"
    name = "tile.cloth.silver.name"
    _texture_path = "blocks.wool_colored_silver"


@register_block
class LIGHT_GRAY_STAINED_GLASS(ColoredStainedGlass):
    block_id = "light_gray_stained_glass"
    name = "tile.stainedGlass.silver.name"
    _texture_path = "blocks.glass_silver"


@register_block
class CYAN_WOOL(ColoredWool):
    block_id = "cyan_wool"
    name = "tile.cloth.cyan.name"
    _texture_path = "blocks.wool_colored_cyan"


@register_block
class CYAN_STAINED_GLASS(ColoredStainedGlass):
    block_id = "cyan_stained_glass"
    name = "tile.stainedGlass.cyan.name"
    _texture_path = "blocks.glass_cyan"


@register_block
class PURPLE_WOOL(ColoredWool):
    block_id = "purple_wool"
    name = "tile.cloth.purple.name"
    _texture_path = "blocks.wool_colored_purple"


@register_block
class PURPLE_STAINED_GLASS(ColoredStainedGlass):
    block_id = "purple_stained_glass"
    name = "tile.stainedGlass.purple.name"
    _texture_path = "blocks.glass_purple"


@register_block
class BLUE_WOOL(ColoredWool):
    block_id = "blue_wool"
    name = "tile.cloth.blue.name"
    _texture_path = "blocks.wool_colored_blue"


@register_block
class BLUE_STAINED_GLASS(ColoredStainedGlass):
    block_id = "blue_stained_glass"
    name = "tile.stainedGlass.blue.name"
    _texture_path = "blocks.glass_blue"


@register_block
class BROWN_WOOL(ColoredWool):
    block_id = "brown_wool"
    name = "tile.cloth.brown.name"
    _texture_path = "blocks.wool_colored_brown"


@register_block
class BROWN_STAINED_GLASS(ColoredStainedGlass):
    block_id = "brown_stained_glass"
    name = "tile.stainedGlass.brown.name"
    _texture_path = "blocks.glass_brown"


@register_block
class GREEN_WOOL(ColoredWool):
    block_id = "green_wool"
    name = "tile.cloth.green.name"
    _texture_path = "blocks.wool_colored_green"


@register_block
class GREEN_STAINED_GLASS(ColoredStainedGlass):
    block_id = "green_stained_glass"
    name = "tile.stainedGlass.green.name"
    _texture_path = "blocks.glass_green"


@register_block
class RED_WOOL(ColoredWool):
    block_id = "red_wool"
    name = "tile.cloth.red.name"
    _texture_path = "blocks.wool_colored_red"


@register_block
class RED_STAINED_GLASS(ColoredStainedGlass):
    block_id = "red_stained_glass"
    name = "tile.stainedGlass.red.name"
    _texture_path = "blocks.glass_red"


@register_block
class BLACK_WOOL(ColoredWool):
    block_id = "black_wool"
    name = "tile.cloth.black.name"
    _texture_path = "blocks.wool_colored_black"


@register_block
class BLACK_STAINED_GLASS(ColoredStainedGlass):
    block_id = "black_stained_glass"
    name = "tile.stainedGlass.black.name"
    _texture_path = "blocks.glass_black"


@register_block
class BRICKS(Block):
    block_id = "bricks"
    name = "tile.bricks.name"
    _texture_path = "blocks.brick"
    preferred_tool = "pickaxe"
    requires_correct_tool = True


@register_block
class BOOKSHELF(Block):
    flame_odds = 30
    burn_odds = 20
    step_sound = "step.wood"
    silk_harvest = True
    block_id = "bookshelf"
    name = "tile.bookshelf.name"
    _texture_path = "blocks.bookshelf"
    preferred_tool = "axe"
    requires_correct_tool = False
    drops = (BlockDrop(materials.BOOK, 3),)


@register_block
class IRON_BLOCK(Block):
    step_sound_pitch = 1.5
    block_id = "iron_block"
    name = "tile.blockIron.name"
    _texture_path = "blocks.iron_block"
    hardness = 5.0
    blast_resistance = 6.0
    preferred_tool = "pickaxe"
    requires_correct_tool = True
    required_tool_tier = "stone"


@register_block
class END_STONE(Block):
    block_id = "end_stone"
    name = "tile.whiteStone.name"
    _texture_path = "blocks.end_stone"
    preferred_tool = "pickaxe"
    requires_correct_tool = True


@register_block
class HAY_BLOCK(Block):
    flame_odds = 60
    burn_odds = 20
    step_sound = "step.grass"
    block_id = "hay_block"
    name = "tile.hayBlock.name"
    _texture_path = "blocks.hay_block_side"
    preferred_tool = "pickaxe"
    requires_correct_tool = True


@register_block
class NETHER_BRICKS(Block):
    block_id = "nether_bricks"
    name = "tile.netherBrick.name"
    _texture_path = "blocks.nether_brick"
    preferred_tool = "pickaxe"
    requires_correct_tool = True
    hardness = 2.0
    blast_resistance = 6.0


@register_block
class NETHERRACK(Block):
    block_id = "netherrack"
    name = "tile.netherrack.name"
    _texture_path = "blocks.netherrack"
    preferred_tool = "pickaxe"
    requires_correct_tool = True
    hardness = 0.4
    blast_resistance = 0.4


@register_block
class PRISMARINE(Block):
    block_id = "prismarine"
    name = "tile.prismarine.rough.name"
    _texture_path = "blocks.prismarine_rough"
    preferred_tool = "pickaxe"
    requires_correct_tool = True


@register_block
class PRISMARINE_BRICKS(Block):
    block_id = "prismarine_bricks"
    name = "tile.prismarine.bricks.name"
    _texture_path = "blocks.prismarine_bricks"
    preferred_tool = "pickaxe"
    requires_correct_tool = True


@register_block
class DARK_PRISMARINE(Block):
    block_id = "dark_prismarine"
    name = "tile.prismarine.dark.name"
    _texture_path = "blocks.prismarine_dark"
    preferred_tool = "pickaxe"
    requires_correct_tool = True


@register_block
class QUARTZ_BLOCK(Block):
    block_id = "quartz_block"
    name = "tile.quartz_block.name"
    _texture_path = "blocks.quartz_block_side"
    preferred_tool = "pickaxe"
    requires_correct_tool = True


@register_block
class QUARTZ_COLUMN(Block):
    block_id = "quartz_column"
    name = "tile.quartz_block_lines.name"
    _texture_path = "blocks.quartz_block_lines"
    preferred_tool = "pickaxe"
    requires_correct_tool = True


@register_block
class CHISELED_QUARTZ_BLOCK(Block):
    block_id = "chiseled_quartz_block"
    name = "tile.quartz_block_chiseled.name"
    _texture_path = "blocks.quartz_block_chiseled"
    preferred_tool = "pickaxe"
    requires_correct_tool = True


@register_block
class STONE_BRICKS(Block):
    block_id = "stone_bricks"
    name = "tile.stonebrick.name"
    _texture_path = "blocks.stonebrick"
    preferred_tool = "pickaxe"
    requires_correct_tool = True


@register_block
class MOSSY_STONE_BRICKS(Block):
    block_id = "mossy_stone_bricks"
    name = "tile.stonebrick.mossy.name"
    _texture_path = "blocks.stonebrick_mossy"
    preferred_tool = "pickaxe"
    requires_correct_tool = True


@register_block
class CRACKED_STONE_BRICKS(Block):
    block_id = "cracked_stone_bricks"
    name = "tile.stonebrick.cracked.name"
    _texture_path = "blocks.stonebrick_cracked"
    preferred_tool = "pickaxe"
    requires_correct_tool = True


@register_block
class CHISELED_STONE_BRICKS(Block):
    block_id = "chiseled_stone_bricks"
    name = "tile.stonebrick.chiseled.name"
    _texture_path = "blocks.stonebrick_carved"
    preferred_tool = "pickaxe"
    requires_correct_tool = True


@register_block
class LADDER(Block):
    step_sound = "step.ladder"
    block_id = "ladder"
    name = "tile.ladder.name"
    _texture_path = "blocks.ladder"
    solid = False
    collision_box = EMPTY
    climbable = True
    suffocating = False
    redstone_conducting = False
    light_attenuation = 1


@register_block
class SOUL_SAND(Block):
    step_sound = "step.sand"
    block_id = "soul_sand"
    name = "tile.hellsand.name"
    _texture_path = "blocks.soul_sand"
    hardness = blast_resistance = 0.5
    preferred_tool = "shovel"
    speed_factor = 0.4
    collision_box = BlockCollisionBox.from_box(0, 0, 1, 14 / 16)

    def has_solid_top_surface(self) -> bool:
        return True


@register_block
class NETHER_BRICK_FENCE(FENCES):
    block_id = "nether_brick_fence"
    name = "tile.netherFence.name"
    _texture_path = "blocks.nether_brick"
    preferred_tool = "pickaxe"
    requires_correct_tool = True
    hardness = 2.0
    blast_resistance = 6.0


@register_block
class NETHER_BRICK_STAIRS(STAIRS):
    block_id = "nether_brick_stairs"
    name = "tile.stairsNetherBrick.name"
    _texture_path = "blocks.nether_brick"
    preferred_tool = "pickaxe"
    requires_correct_tool = True
    hardness = 2.0
    blast_resistance = 6.0


@register_block
class NETHER_BRICK_SLAB(SLABS):
    block_id = "nether_brick_slab"
    name = "tile.stoneSlab.netherBrick.name"
    _texture_path = "blocks.nether_brick"
    preferred_tool = "pickaxe"
    requires_correct_tool = True
    hardness = 2.0
    blast_resistance = 6.0


@register_block
class QUARTZ_SLAB(SLABS):
    block_id = "quartz_slab"
    name = "tile.stoneSlab.quartz.name"
    _texture_path = "blocks.quartz_block_side"
    preferred_tool = "pickaxe"
    requires_correct_tool = True
    hardness = 2.0
    blast_resistance = 6.0


@register_block
class QUARTZ_STAIRS(STAIRS):
    block_id = "quartz_stairs"
    name = "tile.stairsQuartz.name"
    _texture_path = "blocks.quartz_block_side"
    preferred_tool = "pickaxe"
    requires_correct_tool = True
    hardness = 0.8
    blast_resistance = 0.8
