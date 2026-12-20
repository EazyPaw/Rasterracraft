"""Ocean building blocks."""

import random
from collections import deque

from src.server.block_class import Block

from . import register_block


# Java 1.10 magma block.
# @register_block
# class MAGMA_BLOCK(Block):
#     block_id = "magma_block"
#     name = "tile.magma.name"
#     _texture_path = "blocks.magma"
#     hardness = 0.5
#     light_source = 3
#     preferred_tool = "pickaxe"
#     requires_correct_tool = True


@register_block
class GOLD_BLOCK(Block):
    block_id = "gold_block"
    name = "tile.blockGold.name"
    _texture_path = "blocks.gold_block"
    hardness = 3
    preferred_tool = "pickaxe"
    requires_correct_tool = True
    required_tool_tier = "iron"


@register_block
class SEA_LANTERN(Block):
    block_id = "sea_lantern"
    name = "tile.seaLantern.name"
    _texture_path = "blocks.sea_lantern"
    light_source = 15
    light_attenuation = 0
    silk_harvest = True
    break_sound = "dig.glass"
    hardness = 0.3

    def get_drop_stacks(self, fortune=0):
        from src.server.item_class import ItemStack
        from src.server.materials import PRISMARINE_CRYSTALS

        count = min(5, random.randint(2, 3) + random.randint(0, fortune))
        return [ItemStack(PRISMARINE_CRYSTALS(), count)]


@register_block
class WET_SPONGE(Block):
    block_id = "wet_sponge"
    name = "tile.sponge.wet.name"
    _texture_path = "blocks.sponge_wet"
    hardness = 0.6
    break_sound = "dig.grass"


@register_block
class SPONGE(WET_SPONGE):
    block_id = "sponge"
    name = "tile.sponge.dry.name"
    _texture_path = "blocks.sponge"

    def on_load(self):
        self.on_update()

    def on_update(self):
        from . import AIR

        loc = self.location
        world = loc.world
        origin = (loc.x, loc.y, loc.z)
        if world.get_block(*origin) is not self:
            return
        # Collect first, then replace the sponge before notifying neighbors.
        queue = deque([(origin, 0)])
        seen = {origin}
        absorbed = []
        while queue and len(absorbed) < 64:
            (x, y, z), depth = queue.popleft()
            for pos in ((x + 1, y, z), (x - 1, y, z), (x, y + 1, z), (x, y - 1, z), (x, y, 1 - z)):
                if pos in seen:
                    continue
                seen.add(pos)
                block = world.get_block(*pos)
                if block.block_id != "water":
                    continue
                absorbed.append(pos)
                if len(absorbed) == 64:
                    break
                if depth < 6:
                    queue.append((pos, depth + 1))
        if absorbed:
            world.set_block(WET_SPONGE(), *origin)
            for pos in absorbed:
                world.set_block(AIR(), *pos)
            world.server.broadcast_sound("game.neutral.swim.splash", *origin, world=world)
