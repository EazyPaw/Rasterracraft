import random

from src.server.block_class import Block
from src.server.block_collision import EMPTY
from src.server.damange_type import IN_FIRE
from src.server.game_rules import game_rule_enabled

from . import register_block
from .basic_blocks import AIR


_FACES = ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1))
_WOOD_TYPES = ("oak", "spruce", "birch", "jungle", "acacia", "dark_oak")
_FIRE_INFO = {
    f"{wood}_{suffix}": odds
    for wood in _WOOD_TYPES
    for suffix, odds in {
        "planks": (5, 20), "slab": (5, 20), "stairs": (5, 20),
        "fence": (5, 20), "fence_gate": (5, 20), "log": (5, 5), "leaves": (30, 60),
    }.items()
}
_FIRE_INFO.update({
    "tnt": (15, 100), "bookshelf": (30, 20), "coal_block": (5, 5),
    "hay_block": (60, 20), "vine": (15, 100),
    **dict.fromkeys(("short_grass", "tall_grass", "fern", "large_fern", "dead_bush",
                     "dandelion", "poppy", "sunflower", "lilac", "rose_bush", "peony",
                     "blue_orchid", "allium", "azure_bluet", "oxeye_daisy",
                     "red_tulip", "orange_tulip", "white_tulip", "pink_tulip"), (60, 100)),
})


def fire_odds(block: Block) -> tuple[int, int]:
    if block.block_id.endswith("_wool"):
        return 30, 60
    if block.block_id.endswith("_carpet"):
        return 60, 20
    return _FIRE_INFO.get(block.block_id, (0, 0))


def _adjacent(x, y, z):
    return ((x + dx, y + dy, z + dz) for dx, dy, dz in _FACES)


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
    age = 0

    def parse_nbt(self) -> dict:
        return {"age": self.age} if self.age else {}

    def write_nbt(self, nbt):
        super().write_nbt(nbt)
        self.age = max(0, min(15, self.age))

    def on_load(self) -> None:
        schedule = getattr(self.location.world.server, "register_event", None)
        if callable(schedule):
            schedule(self._tick_fire, ticks=random.randrange(30, 40))

    def _tick_fire(self) -> None:
        loc = self.location
        world = loc.world
        if world.get_block(loc) is not self:
            return
        if not game_rule_enabled(world, "doFireTick", legacy_attribute="do_fire_tick"):
            self.on_load()
            return

        x, y, z = loc.x, loc.y, loc.z
        below = world.get_block(x, y - 1, z)
        eternal = below.block_id == "netherrack" or (
            world.id_name == "end" and below.block_id == "bedrock"
        )
        neighbors = list(_adjacent(x, y, z))
        near_fuel = any(fire_odds(world.get_block(*pos))[0] for pos in neighbors)
        if not eternal and (
            self._exposed_to_rain(world, x, y, z)
            or (not near_fuel and (not below.solid or self.age > 3))
            or (not fire_odds(below)[0] and self.age == 15 and random.randrange(4) == 0)
        ):
            world.set_block(AIR(), loc)
            return

        age = self.age
        self.age = min(15, age + random.randrange(3) // 2)
        if self.age != age:
            world.mark_chunk_dirty(x // 16)
            world.regions[x // 16].invalidate_packet_cache()
        self.on_load()
        if near_fuel or eternal:
            self._spread(world, x, y, neighbors, age)

    @staticmethod
    def _exposed_to_rain(world, x, y, z):
        return any(world.is_raining_at(px, y, pz) for px, pz in
                   ((x, z), (x - 1, z), (x + 1, z), (x, z - 1), (x, z + 1)))

    def _spread(self, world, x, y, neighbors, age):
        for pos in neighbors:
            block = world.get_block(*pos)
            burn_odds = fire_odds(block)[1]
            if not burn_odds or random.randrange(250 if pos[1] != y else 300) >= burn_odds:
                continue
            if isinstance(block, TNT) and block.prime():
                continue
            if random.randrange(age + 10) < 5 and not world.is_raining_at(*pos):
                world.set_block(FIRE({"age": min(15, age + random.randrange(5) // 4)}), *pos)
            else:
                world.set_block(AIR(), *pos)

        for px in range(x - 1, x + 2):
            for py in range(y - 1, y + 5):
                for pz in range(2):
                    if not world.is_position_loaded(px, py, pz) or not isinstance(world.get_block(px, py, pz), AIR):
                        continue
                    fuel = max(fire_odds(world.get_block(*pos))[0] for pos in _adjacent(px, py, pz))
                    if not fuel:
                        continue
                    chance = (fuel + 54) // (age + 30)
                    if chance and random.randrange(100 * max(1, py - y)) <= chance and not self._exposed_to_rain(world, px, py, pz):
                        world.set_block(FIRE({"age": min(15, age + random.randrange(5) // 4)}), px, py, pz)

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
