"""Server-side inspection and editing of a single live object."""

from dataclasses import dataclass
from enum import Enum
import json
import math
from uuid import UUID, uuid4

from src.protocol import make_packet
from src.server.attributes import AttributeMap
from src.server.block_class import Block
from src.server.inventory import Inventory, serialize_inventory, stack_to_payload
from src.server.item_class import ItemStack
from src.server.location import Location, Vector
from src.server.status_effects import StatusEffectInstance


ITEM_ID = "debug_stick"
MAX_VALUE_LENGTH = 4096
_SCALARS = {bool: "bool", int: "int", float: "float", str: "string"}
_READ_ONLY = {
    "block_id", "entity_id", "uuid", "world", "location", "removed",
    "is_operator", "gamemode", "initial_load_complete_sent", "client_loaded_regions",
    "loading_regions", "open_inventory_containers",
}
_BLOCK_CHOICES = {
    "slab_type": ("bottom", "top", "double"),
    "half": ("lower", "upper"),
    "hinge": ("left", "right"),
    "part": ("foot", "head"),
}


def holds_stick(player):
    stack = player.inventory[player.selected_slot]
    return not stack.is_empty() and stack.material.name_id == ITEM_ID


def can_inspect(player):
    return (
        getattr(player.world.server, "debug_stick_enabled", False) and player.is_operator
        and player.health > 0 and not player.sleeping
        and player.gamemode.name_id != "spectator" and holds_stick(player)
    )


def _preview_value(value, budget, depth=0):
    """Format gameplay data without traversing arbitrary server objects."""
    budget[0] -= 1
    if value is None or type(value) in (int, float, bool):
        return value
    if isinstance(value, Enum):
        return value.name
    if isinstance(value, str):
        return value[:512]
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, Location):
        return {"world": value.world.id_name, "x": value.x, "y": value.y, "z": value.z}
    if isinstance(value, Vector):
        return {"x": value.x, "y": value.y}
    if depth < 4:
        if isinstance(value, Inventory):
            value = serialize_inventory(value)
        elif isinstance(value, ItemStack):
            value = stack_to_payload(value)
        elif isinstance(value, AttributeMap):
            value = value.to_persistent_data()
        elif isinstance(value, StatusEffectInstance):
            value = value.to_dict(include_hidden=False)
        if type(value) is dict:
            result = {}
            for index, (key, entry) in enumerate(value.items()):
                if index == 48 or budget[0] <= 0:
                    result["…"] = f"{len(value) - index} more entries"
                    break
                label = str(key) if type(key) in (str, int, float, bool) else type(key).__name__
                result[label] = _preview_value(entry, budget, depth + 1)
            return result
        if type(value) in (list, tuple):
            result = []
            for entry in value[:48]:
                if budget[0] <= 0:
                    break
                result.append(_preview_value(entry, budget, depth + 1))
            if len(value) > len(result):
                result.append(f"… {len(value) - len(result)} more entries")
            return result
    return f"<{type(value).__name__}>"


def _describe_fields(target):
    attributes = {
        name: value for name, value in vars(target).items()
        if not name.startswith("_") and not callable(value)
    }
    if isinstance(target, Block):
        nbt = {name: getattr(target, name) for name in target.debug_nbt_defaults}
        nbt.update(target.parse_nbt())
        attributes.update({
            name: value for name, value in nbt.items()
            if not isinstance(attributes.get(name), Enum)
        })
        attributes["block_id"] = target.block_id
        stored = nbt.keys() | {
            name for name, value in attributes.items() if isinstance(value, Enum)
        }
    else:
        for owner in reversed(type(target).__mro__):
            for name, descriptor in vars(owner).items():
                if not name.startswith("_") and isinstance(descriptor, property) and descriptor.fset:
                    attributes[name] = getattr(target, name)
        stored = attributes.keys()

    fields = {}
    for name, value in sorted(attributes.items()):
        kind, choices = "readonly", ()
        if name in stored and name not in _READ_ONLY:
            if isinstance(value, Enum):
                kind, choices = "enum", tuple(type(value).__members__)
            else:
                kind = _SCALARS.get(type(value), "readonly")
                if kind == "string" and isinstance(target, Block):
                    choices = _BLOCK_CHOICES.get(name, ())
                    if value in choices:
                        kind = "enum"
        fields[name] = kind, value, choices
    return fields


def _format_fields(target):
    rows = []
    for name, (kind, value, choices) in _describe_fields(target).items():
        if kind == "readonly":
            display = json.dumps(_preview_value(value, [192]), ensure_ascii=False, indent=2)
            if len(display) > MAX_VALUE_LENGTH:
                display = display[:MAX_VALUE_LENGTH] + "\n…"
        elif kind == "string":
            # Escape line breaks so a single-line editor can still edit them.
            display = json.dumps(value, ensure_ascii=False)[1:-1]
        else:
            display = value.name if isinstance(value, Enum) else str(value)
        rows.append({"name": name, "kind": kind, "value": display, "choices": list(choices)})
    return rows


def _parse_value(row, text):
    kind, current, choices = row
    if not isinstance(text, str) or len(text) > MAX_VALUE_LENGTH:
        raise ValueError
    if kind == "bool" and text in ("True", "False"):
        return text == "True"
    if kind == "enum" and text in choices:
        return type(current)[text] if isinstance(current, Enum) else text
    if kind == "int":
        value = int(text, 10)
        if -(2**31) <= value < 2**31:
            return value
    if kind == "float":
        value = float(text)
        if math.isfinite(value) and abs(value) <= 2**31:
            return value
    if kind == "string":
        value = json.loads('"' + text + '"')
        value.encode("utf-8")
        return value
    raise ValueError


def _write_block(block, name, value):
    from src.server.blocks.chest import CHEST
    from src.server.blocks.fluids import FluidBlock
    from src.server.blocks.paired_blocks import DoorBlock
    from src.server.blocks.redstone import Component

    world = block.location.world
    x, y, z = block.location.x, block.location.y, block.location.z
    light_state = block.get_light_state()
    counterpart = (
        block.get_counterpart()
        if isinstance(block, DoorBlock) and name in ("open", "powered", "hinge", "facing")
        else None
    )
    if isinstance(block, CHEST) and name == "pair_offset":
        _write_chest_pair(block, value)
    elif isinstance(value, Enum):
        # A mod may use a Python Enum in live state and serialize it by name itself.
        setattr(block, name, value)
    else:
        if isinstance(block, Component):
            limits = {
                "facing": (0, 5), "mount": (0, 5), "power": (0, 15),
                "delay": (1, 4), "note": (0, 24), "mask": (0, 15),
            }
            if name in limits and not limits[name][0] <= value <= limits[name][1]:
                raise ValueError
        if isinstance(block, FluidBlock):
            if name == "level" and not 0 <= value <= block.max_level:
                raise ValueError
            if name == "flow_direction" and value not in (-1, 0, 1):
                raise ValueError

        # Normalize with the existing NBT reader on a detached block. Apply
        # only the requested field so live inventories and viewers stay attached.
        attribute = "brewing_ingredient" if name == "ingredient" else name
        draft = type(block)()
        draft.write_nbt({**block.parse_nbt(), name: value})
        setattr(block, attribute, getattr(draft, attribute))
        if counterpart is not None:
            setattr(counterpart, attribute, getattr(block, attribute))
            counterpart.notify_state_changed()
    block.notify_state_changed()
    if not world.structure_build_mode:
        if getattr(block, "circuit", False):
            world.redstone.replace((x, y, z), block)
        else:
            world.redstone.changed(block)
        if isinstance(block, FluidBlock):
            world.schedule_fluid_around(x, y, z)
        if block.get_light_state() != light_state:
            world.schedule_light_recalculation(x // 16)


def _write_chest_pair(chest, offset):
    if offset not in (-1, 0, 1):
        raise ValueError
    location = chest.location.add(offset, 0, 0)
    partner = location.world.get_block(location) if offset else None
    current = chest.get_pair()
    if partner is current and partner is not None:
        return
    if offset and (type(partner) is not type(chest) or partner.get_pair() is not None):
        raise ValueError
    chest.close_all_viewers()
    if partner is not None:
        partner.close_all_viewers()
    chest._unlink_pair()
    if partner is not None:
        chest._set_pair(partner)
        partner.notify_state_changed()


def _write_entity(target, name, value):
    if name in ("x", "y") and abs(value) > 30_000_000:
        raise ValueError
    if name == "z" and value not in (0, 1):
        raise ValueError
    if name in ("facing", "body_facing") and value not in (0, 1):
        raise ValueError
    if name in ("width", "height") and not 0 < value <= 64:
        raise ValueError
    if name == "selected_slot" and not 0 <= value < min(9, len(target.inventory)):
        raise ValueError
    if name == "health":
        if not 0 <= value <= target.max_health or (value == 0 and target.entity_id == "player"):
            raise ValueError
        if value == 0:
            target.health = value
            target.die()
            return
    if name == "name" and (len(value) > 64 or (value and not value.isprintable())):
        raise ValueError
    if target.entity_id == "villager" and name in ("profession", "career"):
        from src.server.merchant import CAREERS

        profession = value if name == "profession" else target.profession
        if not 0 <= profession < len(CAREERS):
            raise ValueError
        if name == "career" and not 0 <= value <= len(CAREERS[profession]):
            raise ValueError
        if name == "profession" and not 0 <= target.career <= len(CAREERS[profession]):
            raise ValueError
    if target.entity_id == "item_frame":
        if (name == "mount" and not 0 <= value < 6) or (name == "rotation" and not 0 <= value < 8):
            raise ValueError
        if name in ("x", "y", "z"):
            _move_item_frame(target, name, value)
    if target.entity_id == "player" and name in ("x", "y"):
        target.teleport_to(value if name == "x" else target.x, value if name == "y" else target.y)
        return
    if name == "age_ticks" and callable(getattr(target, "set_age", None)):
        target.set_age(value)
    else:
        setattr(target, name, value)
    if target.entity_id == "item_frame" and name == "rotation":
        target.world.redstone.dirty.add(target.cell)
    if target.entity_id == "player":
        target.sync_inventory()
        if name in ("experience", "experience_level", "experience_total"):
            target.sync_experience()
    server = target.world.server
    for observer in tuple(server.players):
        if observer is not target and target.is_tracked_by(observer):
            server.send_client_socket(observer, target, "EntityUpdate")


def _move_item_frame(frame, name, value):
    old_cell = frame.cell
    cell = tuple(
        math.floor(value if axis == name else getattr(frame, axis))
        for axis in ("x", "y", "z")
    )
    if cell == old_cell:
        return
    redstone = frame.world.redstone
    if cell in redstone.frames:
        raise ValueError
    redstone.frames.pop(old_cell, None)
    redstone.frames[cell] = frame
    redstone.dirty.update((old_cell, cell))


@dataclass
class Inspection:
    target: object
    world: object
    token: str
    position: tuple[int, int, int] | None = None
    fields: list | None = None

    def target_exists(self):
        if self.position is not None:
            return self.world.get_block(*self.position) is self.target
        target = self.target
        return (
            target.world is self.world and not target.removed and target.health > 0
            and (self.world.entities.get(str(target.uuid)) is target
                 or target in self.world.server.players)
        )

    def send(self, player, action, error=None):
        data = {"action": action, "session": self.token}
        if action != "close":
            fields = _format_fields(self.target)
            if action == "refresh" and fields == self.fields:
                return
            self.fields = data["fields"] = fields
        if action == "open":
            data["target"] = (
                {"id": self.target.block_id, "position": list(self.position)}
                if self.position is not None else
                {"id": self.target.entity_id, "uuid": str(self.target.uuid)}
            )
        if error is not None:
            data["error"] = error
        self.world.server.send_client_socket(player, make_packet("DebugStickState", **data))


def open_inspection(player, target, position=None):
    player.clear_breaking()
    inspection = Inspection(target, player.world, uuid4().hex, position)
    inspection.send(player, "open")
    player._debug_inspection = inspection


def tick_inspection(player, *, refresh=False):
    inspection = getattr(player, "_debug_inspection", None)
    if inspection is not None:
        if not can_inspect(player) or player.world is not inspection.world or not inspection.target_exists():
            player._debug_inspection = None
            inspection.send(player, "close")
            return None
        if refresh:
            inspection.send(player, "refresh")
    return inspection


def edit_inspection(player, packet):
    inspection = tick_inspection(player)
    if inspection is None or packet.get("session") != inspection.token:
        return
    if packet.get("action") == "close":
        player._debug_inspection = None
        return
    name = packet.get("name")
    target = inspection.target
    try:
        row = _describe_fields(target).get(name) if isinstance(name, str) else None
        if row is None:
            raise ValueError
        value = _parse_value(row, packet.get("value"))
        if inspection.position is not None:
            _write_block(target, name, value)
        else:
            _write_entity(target, name, value)
    except (ValueError, TypeError, AttributeError, OverflowError, KeyError, IndexError):
        inspection.send(player, "result", "debugStick.invalidValue")
        return
    if tick_inspection(player) is not None:
        inspection.send(player, "result")
