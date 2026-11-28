import random

from src.server.block_class import Block
from src.server.block_collision import EMPTY
from src.server.damange_type import IN_FIRE

from . import register_block
from .basic_blocks import AIR


@register_block
class TNT(Block):
    block_id = "tnt"
    name = "tile.tnt.name"
    _texture_path = "blocks.tnt_side"
    hardness = 0.0
    blast_resistance = 0.0
    break_sound = "dig.grass"

    def accepts_item_use(self, material) -> bool:
        return bool(getattr(material, "ignites_blocks", False))

    def prime(
        self, *, fuse: int = 80, igniter=None, play_sound: bool = True
    ) -> bool:
        if self.location is None:
            return False
        world = self.location.world

        if world.get_block(self.location) is not self:
            return False
        from src.server.entities.primed_tnt import PrimedTNT

        x, y, z = self.location.x, self.location.y, self.location.z
        world.set_block(AIR(), self.location)
        primed = PrimedTNT(x + 0.01, y, z, world, fuse=fuse, owner=igniter)
        world.spawn_entity(primed)
        server = getattr(world, "server", None)
        if server is not None and play_sound:
            server.broadcast_sound("game.tnt.primed", x + 0.5, y + 0.5, z, world=self.location.world)
        return True

    def on_use(self, player, material) -> bool:
        if not getattr(material, "ignites_blocks", False):
            return False
        return self.prime(fuse=80, igniter=player)

    def on_exploded(self, power: float, source=None) -> bool:

        self.prime(
            fuse=random.randint(10, 30), igniter=source, play_sound=False
        )
        return False


@register_block
class FIRE(Block):
    block_id = "fire"
    name = "tile.fire.name"
    _texture_path = "blocks.fire_layer_0"
    light_source = 15
    solid = False
    collision_box = EMPTY
    replaceable = True
    suffocating = False
    redstone_conducting = False
    blast_resistance = 0.0
    drops = ()

    def get_collision_box(self):
        return EMPTY

    def on_entity_inside(self, entity) -> None:
        # Client movement prediction also invokes block hooks. Health and fire
        # state remain server-authoritative and arrive through entity packets.
        if getattr(getattr(entity, "world", None), "server", None) is None:
            return
        ignite = getattr(entity, "set_seconds_on_fire", None)
        if callable(ignite):
            ignite(8.0)
        damage = getattr(entity, "apply_damage", None)
        if callable(damage):
            damage(1.0, IN_FIRE, source=None)
