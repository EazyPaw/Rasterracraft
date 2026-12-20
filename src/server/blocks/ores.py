import random

import src.server.materials as materials
from src.server.block_class import Block, BlockDrop

from . import register_block


class Ore(Block):
    silk_harvest = True

    def get_drop_stacks(self, fortune=0):
        stacks = super().get_drop_stacks()
        if fortune and self.drops:
            multiplier = max(1, random.randrange(fortune + 2))
            for stack in stacks:
                stack.amount *= multiplier
        return stacks


@register_block
class LAPIS_ORE(Ore):
    block_id = "lapis_ore"
    name = "tile.oreLapis.name"
    _texture_path = "blocks.lapis_ore"
    hardness = 3.0
    preferred_tool = "pickaxe"
    requires_correct_tool = True
    required_tool_tier = "stone"

    def get_drop_stacks(self, fortune=0):
        from src.server.item_class import ItemStack

        multiplier = max(1, random.randrange(fortune + 2)) if fortune else 1
        return [ItemStack(materials.LAPIS_LAZULI(), random.randint(4, 8) * multiplier)]


@register_block
class REDSTONE_ORE(Ore):
    ticks = 0
    pending = 0

    @property
    def circuit(self):
        return self.ticks > 0

    def _activate(self):
        from .redstone import update
        loc = self.location
        if loc is not None and hasattr(loc.world, "redstone"):
            update(self, light_source=9)
            self.ticks = 30
            loc.world.redstone.replace((loc.x, loc.y, loc.z), self)

    def on_left_click(self, player):
        self._activate()
        return False

    def on_right_click(self, player):
        self._activate()
        return False

    def on_fallen_on(self, entity, fall_distance):
        self._activate()
        return super().on_fallen_on(entity, fall_distance)

    block_id = "redstone_ore"
    name = "tile.oreRedstone.name"
    _texture_path = "blocks.redstone_ore"
    hardness = 3.0
    preferred_tool = "pickaxe"
    requires_correct_tool = True
    required_tool_tier = "iron"

    def get_drop_stacks(self, fortune=0):
        from src.server.item_class import ItemStack
        return [ItemStack(materials.REDSTONE(), random.randint(4, 5) + (random.randrange(fortune + 1) if fortune else 0))]


@register_block
class NETHER_QUARTZ_ORE(Ore):
    block_id = "nether_quartz_ore"
    name = "tile.netherquartz.name"
    _texture_path = "blocks.quartz_ore"
    hardness = 3.0
    preferred_tool = "pickaxe"
    requires_correct_tool = True
    drops = (BlockDrop(materials.QUARTZ),)

    def get_explosion_experience(self):
        return random.randint(2, 5)
