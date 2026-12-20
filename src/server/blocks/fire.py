import random

from src.server.biome import get_biome_by_id
from src.server.block_class import Block
from src.server.block_collision import EMPTY
from src.server.damange_type import IN_FIRE
from src.server.game_rules import game_rule_enabled

from . import register_block
from .basic_blocks import AIR


_FACES = ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1))


def _adjacent(x, y, z):
    return ((x + dx, y + dy, z + dz) for dx, dy, dz in _FACES)


def _difficulty_id(world) -> int:
    """Return the 1.8 difficulty id used by ``BlockFire`` spread odds."""
    difficulty = getattr(world, "difficulty", None)
    if difficulty is None:
        difficulty = getattr(getattr(world, "server", None), "difficulty", "normal")
    value = getattr(difficulty, "name_id", getattr(difficulty, "value", difficulty))
    if isinstance(value, str):
        return {"peaceful": 0, "easy": 1, "normal": 2, "hard": 3}.get(
            value.lower(), 2
        )
    try:
        return max(0, min(3, int(value)))
    except (TypeError, ValueError):
        return 2


@register_block
class TNT(Block):
    circuit = True
    block_id = "tnt"
    name = "tile.tnt.name"
    _texture_path = "blocks.tnt_side"
    hardness = 0.0
    blast_resistance = 0.0
    break_sound = "dig.grass"
    flame_odds = 15
    burn_odds = 100

    def has_solid_top_surface(self) -> bool:
        return False

    def accepts_item_use(self, material) -> bool:
        return bool(getattr(material, "ignites_blocks", False))

    def prime(
        self, *, fuse: int = 80, igniter=None, play_sound: bool = True,
        replacement: Block | None = None,
    ) -> bool:
        if self.location is None:
            return False
        world = self.location.world

        if world.get_block(self.location) is not self:
            return False
        from src.server.entities.primed_tnt import PrimedTNT

        x, y, z = self.location.x, self.location.y, self.location.z
        world.set_block(AIR() if replacement is None else replacement, self.location)
        primed = PrimedTNT(x + 0.01, y, z, world, fuse=fuse, owner=igniter)
        world.spawn_entity(primed)
        server = getattr(world, "server", None)
        if server is not None and play_sound:
            server.broadcast_sound("game.tnt.primed", x + 0.5, y + 0.5, z, world=world)
        return True

    def on_use(self, player, material) -> bool:
        if not getattr(material, "ignites_blocks", False):
            return False
        return self.prime(fuse=80, igniter=player)

    def on_exploded(self, power: float, source=None) -> bool:

        self.prime(
            fuse=random.randrange(10, 30), igniter=source, play_sound=False
        )
        return False


@register_block
class FIRE(Block):
    block_id = "fire"
    name = "tile.fire.name"
    _texture_path = "blocks.fire_layer_0"
    hardness = 0.0
    light_source = 15
    solid = False
    collision_box = EMPTY
    replaceable = True
    suffocating = False
    redstone_conducting = False
    blast_resistance = 0.0
    drops = ()
    age = 0
    debug_nbt_defaults = ("age",)
    _scheduled_tick = None

    def parse_nbt(self) -> dict:
        return {"age": self.age} if self.age else {}

    def write_nbt(self, nbt):
        super().write_nbt(nbt)
        self.age = max(0, min(15, self.age))

    def on_load(self) -> None:
        loc = self.location
        if loc is None or loc.world.get_block(loc) is not self:
            return
        self.on_update()
        if loc.world.get_block(loc) is self:
            self._schedule_tick()

    def on_unload(self) -> None:
        self._scheduled_tick = None

    def _schedule_tick(self) -> None:
        schedule = getattr(self.get_server(), "register_event", None)
        if not callable(schedule) or self._scheduled_tick is not None:
            return
        token = self._scheduled_tick = object()
        schedule(self._run_scheduled_tick, token, ticks=random.randrange(30, 40))

    def _run_scheduled_tick(self, token) -> None:
        if token is self._scheduled_tick:
            self._scheduled_tick = None
            self._tick_fire()

    @staticmethod
    def can_survive_at(world, x, y, z) -> bool:
        return world.get_block(x, y - 1, z).has_solid_top_surface() or any(
            world.get_block(*pos).flame_odds > 0
            for pos in _adjacent(x, y, z)
        )

    def on_update(self) -> None:
        loc = self.location
        if loc is not None and not self.can_survive_at(loc.world, loc.x, loc.y, loc.z):
            loc.world.set_block(AIR(), loc)

    def _tick_fire(self) -> None:
        loc = self.location
        if loc is None or loc.world.get_block(loc) is not self:
            return
        world = loc.world
        if not game_rule_enabled(world, "doFireTick", legacy_attribute="do_fire_tick"):
            self._schedule_tick()
            return

        x, y, z = loc.x, loc.y, loc.z
        below = world.get_block(x, y - 1, z)
        eternal = below.block_id == "netherrack" or (
            world.attribute.ENVIRONMENT == 1 and below.block_id == "bedrock"
        )
        if not eternal and self._exposed_to_rain(world, x, y, z):
            world.set_block(AIR(), loc)
            return

        age = self.age
        if age < 15:
            self.age = age + random.randrange(3) // 2
        if self.age != age:
            world.mark_chunk_dirty(x // 16)
            world.invalidate_chunk_packet(x // 16)
        self._schedule_tick()

        neighbors = tuple(_adjacent(x, y, z))
        if not eternal:
            if not any(world.get_block(*pos).flame_odds > 0 for pos in neighbors):
                if age > 3 or not below.has_solid_top_surface():
                    world.set_block(AIR(), loc)
                return
            if not below.flame_odds and age == 15 and random.randrange(4) == 0:
                world.set_block(AIR(), loc)
                return
        self._spread(world, x, y, z, neighbors, age)

    @staticmethod
    def _exposed_to_rain(world, x, y, z):
        return any(world.is_raining_at(px, y, pz) for px, pz in
                   ((x, z), (x - 1, z), (x + 1, z), (x, z - 1), (x, z + 1)))

    def _spread(self, world, x, y, z, neighbors, age):
        humid = get_biome_by_id(world.get_biome(x, y)).downfall > 0.85
        for pos in neighbors:
            block = world.get_block(*pos)
            chance = (250 if pos[1] != y else 300) - (50 if humid else 0)
            if not block.burn_odds or random.randrange(chance) >= block.burn_odds:
                continue
            replacement = AIR()
            if random.randrange(age + 10) < 5 and not world.is_raining_at(*pos):
                replacement = FIRE({"age": min(15, age + random.randrange(5) // 4)})
            if isinstance(block, TNT):
                block.prime(replacement=replacement)
            else:
                world.set_block(replacement, *pos)

        difficulty = _difficulty_id(world)
        for px in range(x - 1, x + 2):
            for pz in range(z - 1, z + 2):
                if pz not in (0, 1):
                    continue
                for py in range(y - 1, y + 5):
                    if (px, py, pz) == (x, y, z):
                        continue
                    if not world.is_position_loaded(px, py, pz) or not isinstance(world.get_block(px, py, pz), AIR):
                        continue
                    fuel = max(world.get_block(*pos).flame_odds for pos in _adjacent(px, py, pz))
                    if not fuel:
                        continue
                    chance = (fuel + 40 + difficulty * 7) // (age + 30)
                    if humid:
                        chance //= 2
                    vertical_penalty = 100 + max(0, py - y - 1) * 100
                    if (chance and random.randrange(vertical_penalty) <= chance
                            and not self._exposed_to_rain(world, px, py, pz)):
                        world.set_block(FIRE({"age": min(15, age + random.randrange(5) // 4)}), px, py, pz)

    def on_left_click(self, player) -> bool:
        loc = self.location
        server = self.get_server()
        if server is None or loc.world.get_block(loc) is not self:
            return False
        loc.world.set_block(AIR(), loc)
        server.broadcast_sound("random.fizz", loc.x + 0.5, loc.y + 0.5, loc.z, world=loc.world)
        return True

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
