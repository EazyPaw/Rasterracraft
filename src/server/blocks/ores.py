import random

import src.server.materials as materials
from src.server.block_class import Block, BlockDrop

from . import register_block


@register_block
class LAPIS_ORE(Block):
    block_id = "lapis_ore"
    name = "tile.oreLapis.name"
    _texture_path = "blocks.lapis_ore"
    hardness = 3.0
    preferred_tool = "pickaxe"
    requires_correct_tool = True
    required_tool_tier = "stone"

    def get_drops(self, material):
        if not self.can_harvest(material):
            return []
        from src.server.item_class import ItemStack
        return [ItemStack(materials.LAPIS_LAZULI(), random.randint(4, 8))]


@register_block
class REDSTONE_ORE(Block):
    block_id = "redstone_ore"
    name = "tile.oreRedstone.name"
    _texture_path = "blocks.redstone_ore"
    hardness = 3.0
    preferred_tool = "pickaxe"
    requires_correct_tool = True
    required_tool_tier = "iron"

    def get_drops(self, material):
        if not self.can_harvest(material):
            return []
        from src.server.item_class import ItemStack
        return [ItemStack(materials.REDSTONE(), random.randint(4, 5))]


@register_block
class NETHER_QUARTZ_ORE(Block):
    block_id = "nether_quartz_ore"
    name = "tile.netherquartz.name"
    _texture_path = "blocks.quartz_ore"
    hardness = 3.0
    preferred_tool = "pickaxe"
    requires_correct_tool = True
    drops = (BlockDrop(materials.QUARTZ),)

    def get_experience(self, material):
        return random.randint(2, 5) if self.can_harvest(material) else 0
