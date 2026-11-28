import math
import random

from src.server.block_class import Block

from . import register_block


@register_block
class MOB_SPAWNER(Block):
    block_id = "mob_spawner"
    name = "tile.mobSpawner.name"
    _texture_path = "blocks.mob_spawner"
    hardness = 5.0
    preferred_tool = "pickaxe"
    requires_correct_tool = True
    has_transparent_pixels = True
    light_attenuation = 1
    drops = ()

    def __init__(self, nbt=None):
        self.spawn_delay = 20
        self.spawn_entity_id = "blaze"
        super().__init__(nbt)

    def on_load(self):
        if self.location is not None and getattr(self.location.world, "server", None) is not None:
            self.location.world.register_ticking_block(self)

    def on_unload(self):
        if self.location is not None and getattr(self.location.world, "server", None) is not None:
            self.location.world.unregister_ticking_block(self)

    def get_experience(self, material):
        return 15 + random.randrange(15) + random.randrange(15) if self.can_harvest(material) else 0

    def tick_server(self):
        loc = self.location
        world = loc.world
        if not any(p.world is world and p.health > 0
                   and getattr(p.gamemode, "name_id", "survival") != "spectator"
                   and (p.x - loc.x) ** 2 + (p.y - loc.y) ** 2 <= 256
                   for p in tuple(world.server.players)):
            return
        self.spawn_delay -= 1
        if self.spawn_delay > 0:
            return
        self.spawn_delay = random.randint(200, 799)
        world.mark_chunk_dirty(int(loc.x) // 16)
        from src.server.entity_registry import create_entity
        from src.server.entity_spawning import _can_fit
        nearby = sum(1 for e in tuple(world.entities.values())
                     if e.entity_id == self.spawn_entity_id and abs(e.x - loc.x) < 8 and abs(e.y - loc.y) < 4)
        for _ in range(min(4, max(0, 6 - nearby))):
            entity = create_entity(self.spawn_entity_id, loc.x + random.uniform(-4, 4),
                                   loc.y + random.randint(0, 1), world, int(loc.z))
            if not (world.is_position_loaded(math.floor(entity.x), math.floor(entity.y), entity.z)
                    and world.is_position_loaded(math.floor(entity.x + entity.width), math.floor(entity.y + entity.height), entity.z)):
                continue
            if (self.spawn_entity_id == "blaze" and world.get_sum_light(
                    int(entity.x), int(entity.y)) > 11):
                continue
            if world.is_chunk_loaded(int(entity.x // 16)) and _can_fit(world, entity):
                world.spawn_entity(entity)
