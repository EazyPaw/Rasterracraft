"""Redstone blocks. Direction indices run counterclockwise from east."""
from src.server import materials
from src.server.block_class import Block
from src.server.block_collision import BlockCollisionBox, EMPTY
from src.server.utils import client_method
from . import register_block
from .chest import CHEST
from .paired_blocks import DoorBlock
from .support import SupportedBlock

OFFSETS = ((1, 0, 0), (0, 1, 0), (-1, 0, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1))
OPPOSITE = (2, 3, 0, 1, 5, 4)
FACES = {"right": 0, "top": 1, "left": 2, "bottom": 3}


def sound(block, key="random.click", pitch=1.0):
    loc = block.location
    broadcast = getattr(loc.world.server, "broadcast_sound", None)
    if broadcast:
        broadcast(key, loc.x + .5, loc.y + .5, loc.z, pitch=pitch, world=loc.world)


def update(block, **values):
    """Publish a single state change, including light and cached chunk data."""
    if all(getattr(block, k) == v for k, v in values.items()):
        return False
    light = block.light_source
    for k, v in values.items():
        setattr(block, k, v)
    world = block.location.world
    if block.light_source != light:
        world.schedule_light_recalculation(int(block.location.x) // 16)
    block.notify_state_changed()
    return True


class Component(Block):
    debug_nbt_defaults = (
        "power", "facing", "mount", "ticks", "pending", "mask", "delay",
        "locked", "inverted", "extended", "open", "powered", "note", "attached",
        "cooldown",
    )
    circuit = True
    local_sprite = True
    power = 0
    facing = 0
    mount = 3
    ticks = 0
    pending = -1
    mask = 0
    delay = 1
    locked = False
    inverted = False
    extended = False
    open = False
    powered = False
    note = 0
    attached = False
    cooldown = 0
    directional = False
    has_transparent_pixels = False

    def get_state_for_placement(self, location, *, placement_face=None, player=None, context=None):
        if self.directional:
            dx, dy = getattr(context, "ray_direction", (1, 0))
            self.facing = (1 if dy > 0 else 3) if abs(dy) > abs(dx) else (0 if dx >= 0 else 2)
            if self.block_id in ("piston", "sticky_piston", "dropper", "dispenser"):
                self.facing = OPPOSITE[self.facing]
            elif self.block_id == "hopper":
                self.facing = OPPOSITE[FACES.get(placement_face, 1)]
                if self.facing == 1:
                    self.facing = 3
        return self

    def get_texture_path(self):
        return self._texture_path

    @client_method
    def get_texture(self, size, client=None):
        from src.client.render.redstone import texture
        return texture(self, size, client.resources_manager)


class Mounted(Component):
    has_transparent_pixels = True
    solid = suffocating = redstone_conducting = False
    collision_box = EMPTY
    light_attenuation = 1
    hardness = 0
    mounts = (3, 4, 5, 2, 0, 1)

    def supported(self, location, direction):
        support = location.add(*OFFSETS[direction])
        return support.z in (0, 1) and SupportedBlock.is_full_block(location.world.get_block(support))

    def get_state_for_placement(self, location, *, placement_face=None, player=None, context=None):
        super().get_state_for_placement(location, placement_face=placement_face, player=player, context=context)
        if not self.mounts:
            return self
        depth = getattr(context, "target_z", location.z) != location.z
        preferred = 4 + location.z if depth else OPPOSITE[FACES.get(placement_face, 1)]
        for d in (preferred, *self.mounts):
            if d in self.mounts and self.supported(location, d):
                self.mount = d
                return self
        return self if getattr(location.world, "structure_build_mode", False) else None

    def on_update(self):
        loc = self.location
        if not self.mounts or loc is None:
            return
        support = loc.add(*OFFSETS[self.mount])
        if not loc.world.is_position_loaded(support.x, support.y, support.z):
            return
        if not self.supported(loc, self.mount):
            loc.world.break_block(loc)


@register_block
class REDSTONE_WIRE(Mounted):
    block_id = "redstone_wire"
    name = "tile.redstoneDust.name"
    _texture_path = "blocks.redstone_dust_cross"

    def get_placement_location(self, target, *, player=None, fore_place=False, context=None):
        if isinstance(target, REDSTONE_WIRE) and target.location is not None:
            loc = target.location
            layer = 0 if fore_place or getattr(context, "fore_place", False) else 1
            if layer != loc.z:
                across = loc.add(0, 0, layer - loc.z)
                if across.world.get_block(across).replaceable and any(
                        self.supported(across, d) for d in self.mounts):
                    return across
        return super().get_placement_location(target, player=player, fore_place=fore_place, context=context)


@register_block
class REDSTONE_TORCH(Mounted):
    block_id = "redstone_torch"
    name = "tile.notGate.name"
    _texture_path = "blocks.redstone_torch_on"
    power = 15
    light_source = 7
    mounts = (3, 4, 5, 2, 0)
    break_sound = "dig.wood"

    def orientation(self):
        return {0: "left", 2: "right", 3: "up"}.get(self.mount, "back")

    def get_selection_box(self):
        from .lighting import TORCH
        return TORCH.selection_for(self.orientation())

    def get_texture_path(self):
        return self._texture_path if self.power else "blocks.redstone_torch_off"

    @client_method
    def get_texture(self, size, client=None):
        from .lighting import TORCH
        sprite = client.resources_manager.get_texture_img(self.get_texture_path())
        return TORCH.oriented_texture(sprite, size, self.orientation())


class Switch(Mounted):
    hardness = .5

    def on_right_click(self, player):
        if self.block_id == "lever":
            update(self, power=15 - self.power)
        elif self.power:
            return True
        else:
            update(self, power=15, ticks=20 if self.block_id == "stone_button" else 30)
        sound(self, pitch=.6 if self.power else .5)
        network = self.location.world.redstone
        network.changed(self)
        if self.ticks:
            network.schedule((self.location.x, self.location.y, self.location.z), self, self.ticks)
        return True


class Diode(Mounted):
    directional = True
    break_sound = "dig.wood"

    def on_right_click(self, player):
        if self.block_id == "repeater":
            update(self, delay=self.delay % 4 + 1)
        else:
            update(self, inverted=not self.inverted)
        sound(self, pitch=.55 if self.inverted else .5)
        self.location.world.redstone.changed(self)
        return True


class Plate(Mounted):
    mounts = (3,)
    hardness = .5


class Daylight(Component):
    has_transparent_pixels = True
    collision_box = BlockCollisionBox.from_box(0, 0, 1, .375)
    suffocating = redstone_conducting = False
    light_attenuation = 1
    preferred_tool = "axe"

    def on_right_click(self, player):
        update(self, inverted=not self.inverted)
        self.location.world.redstone.changed(self)
        return True


class Note(Component):
    preferred_tool = "axe"
    break_sound = "dig.wood"

    def play(self):
        loc = self.location
        if loc.world.get_block(loc.add(0, 1, 0)).block_id != "air":
            return
        bottom = loc.world.get_block(loc.add(0, -1, 0))
        instrument = {"dig.wood": "bass", "dig.stone": "bd",
                      "dig.sand": "snare", "dig.glass": "hat"}.get(bottom.break_sound, "harp")
        if bottom.block_id == "air":
            instrument = "harp"
        sound(self, "note." + instrument, 2 ** ((self.note - 12) / 12))

    def on_right_click(self, player):
        update(self, note=(self.note + 1) % 25)
        self.play()
        return True

    def on_left_click(self, player):
        self.play()
        return False


class Gate(Component):
    has_transparent_pixels = True
    solid = suffocating = redstone_conducting = False
    light_attenuation = 1
    break_sound = "dig.wood"
    preferred_tool = "axe"

    def get_state_for_placement(self, location, *, placement_face=None, player=None, context=None):
        if self.block_id.endswith("trapdoor"):
            if getattr(context, "target_z", location.z) != location.z:
                self.mount = 4 + location.z
            else:
                self.mount = {"left": 0, "right": 2}.get(placement_face, 4 + location.z)
            self.inverted = placement_face == "bottom"
            if self.mount in (0, 2) and context:
                ox, oy = context.ray_origin
                dx, dy = context.ray_direction
                if dx:
                    edge = location.x + (self.mount == 0)
                    self.inverted = oy + (edge - ox) * dy / dx > location.y + .5
        return self

    def get_collision_box(self):
        if self.block_id.endswith("trapdoor"):
            if self.open:
                if self.mount >= 4:
                    return EMPTY
                x = .8125 if self.mount == 0 else 0
                return BlockCollisionBox.from_box(x, 0, x + .1875, 1)
            y = .8125 if self.inverted else 0
            return BlockCollisionBox.from_box(0, y, 1, y + .1875)
        return EMPTY if self.open else BlockCollisionBox.from_box(.375, 0, .625, 1.5)

    def on_right_click(self, player):
        if self.block_id == "iron_trapdoor":
            return False
        update(self, open=not self.open)
        sound(self, "random.door_open" if self.open else "random.door_close")
        return True


@register_block
class IRON_DOOR(DoorBlock):
    block_id = "iron_door"
    name = "item.doorIron.name"
    texture_stem = "iron"
    preferred_tool = "pickaxe"
    requires_correct_tool = True
    hardness = 5
    break_sound = "dig.stone"

    def on_right_click(self, player):
        return False


@register_block
class TRAPPED_CHEST(CHEST):
    circuit = True
    block_id = "trapped_chest"
    name = "tile.chestTrap.name"
    _texture_path = "entity.chest.trapped"
    power = 0

    def get_texture_path(self):
        return self._texture_path if self.get_chest_type() == "single" else self._texture_path + "_double"


@register_block
class SLIME_BLOCK(Block):
    block_id = "slime_block"
    name = "tile.slime.name"
    _texture_path = "blocks.slime"
    hardness = 0
    light_attenuation = 1
    suffocating = False
    break_sound = "mob.slime.big"
    place_sound = "mob.slime.big"

    def get_step_sound(self):
        return "mob.slime.small"

    def on_fallen_on(self, entity, fall_distance):
        if getattr(entity, "sneaking", False):
            return super().on_fallen_on(entity, fall_distance)
        return False

    def on_landed(self, entity, impact_velocity):
        entity.motion.y = 0 if getattr(entity, "sneaking", False) else abs(impact_velocity)
        if entity.motion.y > .1 and self.location and getattr(self.location.world, "server", None):
            sound(self, "mob.slime.big")


class Piston(Component):
    local_sprite = False
    has_transparent_pixels = True
    directional = True
    redstone_conducting = False
    hardness = .5
    break_sound = "dig.wood"

    def on_break(self):
        if self.extended and getattr(self.location.world, "server", None):
            from .basic_blocks import AIR
            head = self.location.add(*OFFSETS[self.facing])
            if head.world.get_block(head).block_id == "piston_head":
                head.world.set_block(AIR(), head)


@register_block
class PISTON_HEAD(Component):
    has_transparent_pixels = True
    block_id = "piston_head"
    name = "tile.pistonBase.name"
    _texture_path = "blocks.piston_side"
    redstone_conducting = False
    drops = ()

    def on_break(self):
        world = self.location.world
        if getattr(world, "server", None):
            base = self.location.add(*OFFSETS[OPPOSITE[self.facing]])
            piston = world.get_block(base)
            if isinstance(piston, Piston) and piston.extended and piston.facing == self.facing:
                piston.extended = False
                world.break_block(base)


def _register(key, base, texture, **attrs):
    attrs.update(block_id=key, name=materials.get_material_by_id(key).name,
                 _texture_path="blocks." + texture, __module__=__name__)
    globals()[key.upper()] = register_block(type(key.upper(), (base,), attrs))


_register("redstone_block", Component, "redstone_block", power=15, redstone_conducting=False,
          preferred_tool="pickaxe", requires_correct_tool=True, hardness=5)
_register("redstone_lamp", Component, "redstone_lamp_off", hardness=.3, break_sound="dig.glass")
_register("lever", Switch, "lever")
_register("stone_button", Switch, "stone")
_register("stone_pressure_plate", Plate, "stone")
_register("light_weighted_pressure_plate", Plate, "gold_block")
_register("heavy_weighted_pressure_plate", Plate, "iron_block")
_register("repeater", Diode, "repeater_off")
_register("comparator", Diode, "comparator_off")
_register("daylight_detector", Daylight, "daylight_detector_top")
_register("note_block", Note, "noteblock")
_register("piston", Piston, "piston_side")
_register("sticky_piston", Piston, "piston_side")
_register("oak_trapdoor", Gate, "trapdoor")
_register("iron_trapdoor", Gate, "iron_trapdoor", preferred_tool="pickaxe", requires_correct_tool=True)
_register("tripwire_hook", Mounted, "trip_wire_source", mounts=(2, 0))
for _wood in ("oak", "spruce", "birch", "jungle", "acacia", "dark_oak"):
    _path = "planks_" + ("big_oak" if _wood == "dark_oak" else _wood)
    _register(_wood + "_button", Switch, _path, break_sound="dig.wood")
    _register(_wood + "_pressure_plate", Plate, _path, break_sound="dig.wood")
    _register(_wood + "_fence_gate", Gate, _path)
for _rail, _sprite in (("rail", "normal"), ("powered_rail", "golden"),
                       ("activator_rail", "activator"), ("detector_rail", "detector")):
    _register(_rail, Mounted, "rail_" + _sprite, mounts=(3,), hardness=.7)


@register_block
class TRIPWIRE(Mounted):
    block_id = "tripwire"
    name = "tile.tripWire.name"
    _texture_path = "blocks.trip_wire"
    mounts = ()
