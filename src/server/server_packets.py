# Commented and arranged by ChatGPT
import logging
import math

from src.server.entity import Entity
from src.server import debug_stick
from src.server.block_class import PlacementContext
from src.server.dragon_geometry import DragonPart, damage_targets
from src.server.location import Location
from src.server.inventory import (
    close_open_inventory_containers,
    payload_to_stack,
    serialize_inventory,
    stack_to_payload,
)
from src.server.item_class import EmptyItemStack
from src.server.material_class import BlockItem
from src.server.particles import ParticleEffect
from src.server.player import Player
from src.server.targeting import (
    INTERACTION_REACH_GRACE, block_placement_context, pick_entity, pick_hovered_block,
)
from src.server.world_class import Chunk
from src.server.structure import apply_structure_mask
from src.protocol import (
    CLIENTBOUND,
    SERVERBOUND,
    Packet,
    PacketDecodeError,
    PacketDispatcher,
    decode_payload,
    encode_payload,
    make_packet,
)


def encode_packet(obj, obj_type=None, args=None) -> dict:
    """Adapt gameplay objects and validate the clientbound contract once."""
    return encode_payload(_encode_packet_object(obj, obj_type, args), CLIENTBOUND)


def _encode_packet_object(obj, obj_type, args) -> Packet | dict:
    if args is None:
        args = []
    if isinstance(obj, Packet):
        return obj
    if isinstance(obj, dict) and "__class__" in obj and obj_type in (None, "Forward"):
        return obj
    if type(obj) == Chunk:
        return obj.to_dict()
    elif isinstance(obj, Player) and obj_type == "Teleport":
        obj.refresh_attribute_modifiers()
        packet = {
            "__class__": "Teleport",
            "x": obj.x,
            "y": obj.y,
            "z": getattr(obj, "z", 0),
            "uuid": str(obj.uuid),
            "name": obj.name,
            "health": obj.health,
            "absorption_amount": getattr(obj, "absorption_amount", 0.0),
            "hurt_time": obj.hurt_time,
            "last_hurt_damage": obj.last_hurt_damage,
            "fire_ticks": max(0, int(obj.fire_ticks)),
            "has_visual_fire": bool(obj.has_visual_fire),
            "food_level": getattr(obj, "food_level", 20),
            "saturation": getattr(obj, "saturation", 5.0),
            "experience": getattr(obj, "experience", 0),
            "experience_level": getattr(obj, "experience_level", 0),
            "experience_total": getattr(obj, "experience_total", 0),
            "score": getattr(obj, "score", 0),
            "sleeping": bool(getattr(obj, "sleeping", False)),
            "sleeping_bed": getattr(obj, "sleeping_bed", None),
            "selected_slot": getattr(obj, "selected_slot", 0),
            "teleport_id": getattr(obj, "_pending_teleport_id", None),
            "inventory": serialize_inventory(obj.inventory),
            "cursor": stack_to_payload(obj.cursor_stack),
            "equipment": {
                slot: stack_to_payload(stack) for slot, stack in obj.equipment.items()
            },
            "attributes": obj.attributes.sync_snapshot(),
            "active_effects": obj.status_effects_payload(),
        }
        return packet
    elif isinstance(obj, Entity) and obj_type in ("EntitySpawn", "EntityUpdate"):
        packet = obj.to_entity_data()
        packet["__class__"] = obj_type
        return packet
    elif obj_type == "EntityRemove":
        return {
            "__class__": "EntityRemove",
            "uuid": str(obj.uuid) if isinstance(obj, Entity) else str(obj["uuid"]),
        }
    elif isinstance(obj, ParticleEffect):
        return obj.to_packet()
    elif obj_type == "LightUpdate":
        if obj.get("format") == 2:
            return {
                "__class__": "LightUpdate",
                "rx": obj["rx"],
                "format": 2,
                "height": obj["height"],
                "sky_light": obj["sky_light"],
                "block_light": obj["block_light"],
            }

        return {
            "__class__": "LightUpdate",
            "rx": obj["rx"],
            "light_array": obj["light_array"],
            "sky_light_array": obj.get("sky_light_array"),
            "block_light_array": obj.get("block_light_array"),
        }
    elif obj_type == "BiomeUpdate":
        # obj 应该是 {'rx': int, 'biome_array': dict}
        return {
            "__class__": "BiomeUpdate",
            "rx": obj["rx"],
            "biome_array": obj["biome_array"],
        }
    elif obj_type == "UnloadChunk":
        return {
            "__class__": "UnloadChunk",
            "rx": obj["rx"],
        }
    elif isinstance(obj, Location) and obj_type == "BreakBlock":
        return {
            "__class__": "BreakBlock",
            "x": obj.x,
            "y": obj.y,
            "z": obj.z,
        }
    elif obj_type == "BlockUpdate":
        # obj 是 Block 实例，发送单个方块的更新数据
        return {
            "__class__": "BlockUpdate",
            "x": obj.location.x,
            "y": obj.location.y,
            "z": obj.location.z,
            "block_data": obj.to_dict(),
        }
    elif obj_type == "GamemodeUpdate" and isinstance(obj, Player):
        return {"__class__": "GamemodeUpdate", "new_mode": obj.gamemode.name_id}
    logging.warning("Unknown packet type to encode")
    return {}


def _find_attack_target(player: Player, target_uuid: str):
    target_uuid = str(target_uuid)
    target = player.world.entities.get(target_uuid)
    if target is not None:
        return target
    for candidate in tuple(player.world.server.players):
        if str(getattr(candidate, "uuid", "")) == target_uuid:
            return candidate
    return None


def _entity_distance_squared(player: Player, target: Entity) -> float:
    horizontal_gap = max(
        target.x - (player.x + player.width), player.x - (target.x + target.width), 0.0,
    )
    vertical_gap = max(
        target.y - (player.y + player.height), player.y - (target.y + target.height), 0.0,
    )
    return horizontal_gap * horizontal_gap + vertical_gap * vertical_gap


def _can_player_reach_entity(player: Player, target: Entity) -> bool:
    if target is player or getattr(target, "world", None) is not player.world:
        return False
    if getattr(target, "removed", False) or getattr(target, "health", 0) <= 0:
        return False
    if not bool(getattr(target, "attackable", True)):
        return False
    if int(getattr(player, "z", 0)) != int(getattr(target, "z", 0)):
        return False
    mode = getattr(getattr(player, "gamemode", None), "name_id", "survival")
    if mode == "spectator":
        return False
    reach = max(0.0, float(getattr(player, "interact_range", 5.0))) + INTERACTION_REACH_GRACE
    return _entity_distance_squared(player, target) <= reach * reach


def _can_player_reach_block(player: Player, x: int, y: int, z: int) -> bool:
    return player.can_reach_block(x, y, z)


def _read_block_position(packet: dict) -> tuple[int, int, int] | None:
    try:
        values = packet.get("x"), packet.get("y"), packet.get("z")
        if any(isinstance(value, bool) for value in values):
            return None
        numeric = tuple(float(value) for value in values)
        if not all(math.isfinite(value) and value.is_integer() for value in numeric):
            return None
        return tuple(int(value) for value in numeric)
    except (TypeError, ValueError, OverflowError):
        return None


def _read_placement_context(
    packet: dict, player: Player, target_z: int
) -> PlacementContext | None:
    raw = packet.get("context")
    if raw is None:
        return PlacementContext(None, (0.0, 0.0), (0.0, 0.0), target_z, False)
    if not isinstance(raw, dict):
        return None
    hit_face = raw.get("hit_face")
    if hit_face not in (None, "top", "bottom", "left", "right"):
        return None
    try:
        direction = tuple(
            float(value) for value in raw.get("ray_direction", (0.0, 0.0))
        )
        if len(direction) != 2 or not all(math.isfinite(value) for value in direction):
            return None
        reported_target_z = int(raw.get("target_z", target_z))
    except (TypeError, ValueError, OverflowError):
        return None
    if reported_target_z not in (0, 1):
        return None
    eye = (
        float(player.x) + float(player.width) * 0.5,
        float(player.y) + float(getattr(player, "eye_height", player.height * 0.85)),
    )
    return PlacementContext(
        hit_face,
        eye,
        direction,
        # 目标层以服务端读取的方块坐标为准。旧客户端在前景放置模式下
        # 可能上报 0；这里兼容它们，但不让该值改变背景层的射线语义。
        target_z,
        raw.get("fore_place") is True,
    )


def _validate_block_selection(packet, player, position, *, allow_air=False):
    selection = packet.get("selection")
    if not isinstance(selection, dict):
        return None
    cursor = selection.get("cursor")
    fore_place = selection.get("fore_place")
    if (
        not isinstance(fore_place, bool)
        or not isinstance(cursor, (list, tuple))
        or len(cursor) != 2
        or any(type(value) not in (int, float) for value in cursor)
    ):
        return None
    x, y, z = position
    world = player.world
    try:
        if not all(math.isfinite(value) for value in cursor):
            return None
    except OverflowError:
        return None
    if (
        (math.floor(cursor[0]), math.floor(cursor[1])) != (x, y)
        or not 0 <= y < world.attribute.MAX_BUILD_HEIGHT
        or x // 16 not in player.client_loaded_regions
        or not world.is_chunk_loaded(x // 16)
    ):
        return None
    picked = pick_hovered_block(world, cursor, fore_place)
    if picked is None:
        return None
    block, layer = picked
    if layer != z or (block.block_id in ("air", "water") and not allow_air):
        return None
    return block_placement_context(block, position, player, cursor, fore_place)


def _process_right_click(packet: dict, player: Player) -> None:
    if player.health <= 0 or player.sleeping:
        return

    position_keys = ("x", "y", "z")
    has_position = any(key in packet for key in position_keys)
    position = _read_block_position(packet) if has_position else None
    if has_position and position is None:
        return

    player.clear_breaking()
    target = None
    context = None
    if position is not None:
        x, y, z = position
        world = player.world
        position_loaded = (
            0 <= y < world.attribute.MAX_BUILD_HEIGHT
            and z in (0, 1)
            and x // 16 in player.client_loaded_regions
            and world.is_chunk_loaded(x // 16)
        )
        if not position_loaded or not _can_player_reach_block(player, x, y, z):
            return

        # The client chooses a face at click time. Resolve the destination from
        # that face and the current world, even if the eye or selection has changed.
        if "context" not in packet and "selection" in packet:
            context = _validate_block_selection(packet, player, position, allow_air=True)
            if context is None:
                context = _read_placement_context(packet, player, z)
        else:
            context = _read_placement_context(packet, player, z)
        if context is None:
            return

        target = world.get_block(x, y, z)
        if target.location is None and target.block_id == "air":
            # Empty cells can share a location-less AIR instance.
            target = type(target)()
            target.location = Location(world, x, y, z)
        if target.block_id not in ("air", "water"):
            held = player.inventory[player.selected_slot]
            item_used_on_block = not held.is_empty() and bool(target.accepts_item_use(held.material))
            placing = player.sneaking and isinstance(held.material, BlockItem)
            handled = not placing and bool(target.on_right_click(player))
            if not handled and not held.is_empty():
                handled = bool(target.on_use(player, held.material))
                item_used_on_block = handled
            if handled:
                if item_used_on_block:
                    player.apply_item_event(held, "on_successful_block_use", target)
                player.clear_eating()
                player.clear_blocking()
                player.sync_inventory()
                player.attack_animation_ticks = max(player.attack_animation_ticks, 6)
                forward_packet_to_others(player, player, mode="entity_update")
                return

    if player.use_held_item(target=target, context=context):
        player.attack_animation_ticks = max(player.attack_animation_ticks, 6)
        forward_packet_to_others(player, player, mode="entity_update")


SERVER_PACKET_DISPATCHER = PacketDispatcher[Player](SERVERBOUND)
_MAX_QUEUED_INPUTS = 100
_MAX_MOVEMENT_CREDIT = 10
_MAX_MOVEMENT_STEPS_PER_TICK = 4
_WORLD_INPUTS = frozenset({
    "BreakBlock", "RightClick", "AttackEntity", "InteractEntity", "PickupItem",
    "DebugStickAction", "StructureEdit",
})
_ORDERED_INPUTS = _WORLD_INPUTS | {
    "PlayerAction", "SelectHotbarSlot", "SaveHotbar", "LoadHotbar",
    "WorkstationAction", "MerchantAction", "CloseChest",
    "CloseFurnace", "CloseBrewingStand",
}
_INVENTORY_PREFIXES = ("Inventory", "Container", "Crafting", "Creative")

_SPECTATOR_BLOCKED_PACKETS = frozenset(
    {
        "PlayerAction",
        "BreakBlock",
        "RightClick",
        "PickupItem",
        "AttackEntity",
        "InteractEntity",
        "DebugStickAction",
        "InventoryClick",
        "ContainerClick",
        "ContainerQuickMove",
        "ContainerSwap",
        "ContainerDrop",
        "CreativeSetSlot",
        "CreativeClearInventory",
        "InventoryDrag",
        "ContainerDrag",
        "CraftingDrag",
        "InventoryDrop",
        "CraftingClick",
        "CraftingTake",
        "CraftingQuickTake",
        "CraftingClose",
        "SaveHotbar",
        "LoadHotbar",
    }
)


def decode_packet(packet: dict, player: Player) -> None:
    """Validate and dispatch one client-to-server packet."""
    try:
        decoded = decode_payload(packet, SERVERBOUND)
        if getattr(player, "_disconnecting", False) and decoded.name != "DisconnectAck":
            return
        if decoded.name == "DebugStickAction" and not debug_stick.can_inspect(player):
            return
        chat_text = decoded.get("text") if decoded.name == "ChatMessage" else None
        command = isinstance(chat_text, str) and chat_text.startswith("/")
        if command:
            if len(player._command_inputs) < 16:
                player._command_inputs.append(chat_text)
            return
        if decoded.name in _ORDERED_INPUTS or decoded.name.startswith(_INVENTORY_PREFIXES):
            # Movement, terrain edits and changes to the held item share wire order.
            if len(player._movement_inputs) < _MAX_QUEUED_INPUTS:
                player._movement_inputs.append(decoded)
            else:
                _acknowledge_block_prediction(decoded, player)
            return
        _dispatch_player_packet(decoded, player)
    except PacketDecodeError as exc:
        logging.warning("Rejected serverbound packet: %s", exc)


def _dispatch_player_packet(packet: Packet, player: Player) -> None:
    try:
        if (
            getattr(getattr(player, "gamemode", None), "name_id", "survival")
            == "spectator"
            and packet.name in _SPECTATOR_BLOCKED_PACKETS
        ):
            if any(word in packet.name for word in ("Inventory", "Container", "Crafting")):
                player.sync_inventory()
            return
        inventory_action = packet.name.startswith(_INVENTORY_PREFIXES)
        merchant_open = inventory_action and any(
            container_id.startswith("merchant:")
            for container_id in tuple(getattr(player, "open_inventory_containers", ()))
        )
        if packet.name == "MerchantAction" or merchant_open:
            from src.server.merchant import MERCHANT_LOCK

            with MERCHANT_LOCK:
                SERVER_PACKET_DISPATCHER.dispatch_packet(packet, player)
        else:
            SERVER_PACKET_DISPATCHER.dispatch_packet(packet, player)
    finally:
        # Reliable block updates are sent before the acknowledgment.
        _acknowledge_block_prediction(packet, player)


def _acknowledge_block_prediction(packet: Packet, player: Player) -> None:
    if packet.name not in {"RightClick", "BreakBlock"}:
        return
    prediction_id = packet.get("prediction_id")
    if isinstance(prediction_id, str) and len(prediction_id) == 32:
        player.world.server.send_client_socket(
            player,
            {"__class__": "BlockPredictionAck", "prediction_id": prediction_id},
            "Forward",
        )


def process_player_inputs(player: Player) -> None:
    # Recover a short burst after missed input ticks while averaging at most one
    # movement step per server tick. Extra packets cannot grant movement credit.
    tick = int(getattr(player.world.server, "server_ticks", 0))
    previous_tick = getattr(player, "_movement_credit_tick", tick - 1)
    credit = min(_MAX_MOVEMENT_CREDIT, getattr(player, "_movement_credit", 0) + tick - previous_tick)
    steps_remaining = _MAX_MOVEMENT_STEPS_PER_TICK
    player._movement_credit_tick = tick
    for _ in range(len(player._movement_inputs)):
        if not player._movement_inputs:
            break
        command = player._movement_inputs.popleft()
        can_act = (
            player.health > 0 and not player.sleeping
            and not player.is_awaiting_teleport_confirmation
        )
        if isinstance(command, Packet):
            needs_active_player = command.name in _WORLD_INPUTS or (
                command.name == "PlayerAction" and command.get("action") != "wake_up"
            )
            if can_act or not needs_active_player:
                _dispatch_player_packet(command, player)
            else:
                _acknowledge_block_prediction(command, player)
        else:
            if credit <= 0 or steps_remaining <= 0:
                player._movement_inputs.appendleft(command)
                break
            if can_act and _simulate_player_input(command, player):
                credit -= 1
                steps_remaining -= 1
    player._movement_credit = 0 if player.is_awaiting_teleport_confirmation else credit


@SERVER_PACKET_DISPATCHER.handler("DisconnectAck")
def _handle_disconnect_ack(packet: dict, player: Player) -> None:
    player.world.server.acknowledge_disconnect(player)


@SERVER_PACKET_DISPATCHER.handler("PingReply")
def _handle_ping_reply(packet: dict, player: Player) -> None:
    player.accept_ping_reply(packet["id"])


@SERVER_PACKET_DISPATCHER.handler("PlayerMove")
def _handle_player_move(packet: dict, player: Player) -> None:
    if getattr(player, "_pending_end_entry", None) is not None:
        return
    if player.is_awaiting_teleport_confirmation:
        return
    if player.health <= 0:
        return
    if player.sleeping:
        return
    # Socket workers only enqueue commands. Physics runs at 20 Hz in tick_server.
    try:
        sequence = int(packet["sequence"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return
    if sequence > getattr(player, "_last_queued_input", -1) and len(player._movement_inputs) < _MAX_QUEUED_INPUTS:
        player._movement_inputs.append(dict(packet))
        player._last_queued_input = sequence


def _simulate_player_input(packet: dict, player: Player) -> bool:
    """The client predicts movement; collision, impulses and cooldowns run here."""
    try:
        sequence = int(packet["sequence"])
        axis = int(packet.get("move_axis", 0))
        facing = int(packet.get("facing", player.facing))
        look = float(packet.get("look_angle", player.look_angle))
    except (TypeError, ValueError, OverflowError):
        return False
    if axis not in (-1, 0, 1) or facing not in (0, 1) or not math.isfinite(look):
        return False
    if sequence <= getattr(player, "_last_input_sequence", -1):
        return False
    if (not player.world.is_chunk_loaded(int(player.x // 16))
            or int(player.x // 16) not in player.client_loaded_regions):
        return False
    mode = getattr(player.gamemode, "name_id", "survival")
    player.no_physics = mode == "spectator"
    player.flying = mode == "spectator" or (mode == "creative" and packet.get("flying") is True)
    controls = dict(packet)
    controls["blocking"] = player.blocking
    controls["look_angle"] = max(-90.0, min(90.0, look))
    controls["sprinting"] = packet.get("sprinting") is True and (mode != "survival" or player.food_level > 6)
    previous_x, previous_y = player.x, player.y
    was_on_ground = bool(player.on_ground)
    player.apply_movement_input(controls)
    cart = getattr(player, "_cart", None)
    if cart and (cart.removed or player.sneaking or cart.world is not player.world
                 or mode == "spectator" or abs(cart.x-player.x) > 2 or abs(cart.y-player.y) > 2):
        cart.eject()
        cart = None
    if cart:
        if abs(cart.motion.x) < .1:
            cart.motion.x += axis * .04
        player.motion.x, player.motion.y = cart.motion.x, 0
        player.x, player.y = cart.x + (.98-player.width)/2, cart.y+.35
    else:
        player.move_update()
    destination_rx = int(player.x // 16)
    if (not player.world.is_chunk_loaded(destination_rx)
            or destination_rx not in player.client_loaded_regions):
        player.x = previous_x
        player.motion.x = 0.0
    player.record_server_movement(previous_y, was_on_ground, abs(player.x - previous_x))
    player.on_moving()
    player._last_input_sequence = sequence
    player.world.server.send_client_socket(player, {
        "__class__": "PlayerMovementState", "sequence": sequence,
        "x": player.x, "y": player.y,
        "motion": {"x": player.motion.x, "y": player.motion.y},
        "on_ground": player.on_ground, "flying": player.flying,
        "jump_ticks": player.jump_ticks,
        "wall_jumps_used": player.wall_jumps_used,
        "jump_input_held": player.jump_input_held,
        "body_facing": player.body_facing, "front_view": player.front_view,
        "turn_target": player.turn_target, "turn_ticks": player.turn_ticks,
    }, "Forward")
    forward_packet_to_others(player, player, mode="entity_update")
    return True


@SERVER_PACKET_DISPATCHER.handler("TeleportConfirm")
def _handle_teleport_confirm(packet: dict, player: Player) -> None:
    player.confirm_teleport(packet.get("teleport_id"))


@SERVER_PACKET_DISPATCHER.handler("ChunkReady")
def _handle_chunk_ready(packet: dict, player: Player) -> None:
    if packet.get("world_id", player.world.id_name) != player.world.id_name:
        return
    try:
        rx = int(packet.get("rx"))
    except (TypeError, ValueError):
        return
    if rx in player.loading_regions and rx in player.world.regions:
        player.client_loaded_regions.add(rx)


@SERVER_PACKET_DISPATCHER.handler("PlayerAction")
def _handle_player_action(packet: dict, player: Player) -> None:
    action = packet.get("action")
    if action == "wake_up":
        if player.sleeping:
            player.stop_sleeping(reposition=True)
        return
    if player.sleeping:
        return
    if action == "abort_breaking":
        player.clear_breaking()
        return
    if action in {"continue_item_use", "continue_eating"}:
        if player.using_bow:
            player.request_bow_use()
        elif player.blocking:
            player.request_blocking()
        elif player.eating:
            player.request_eating()
        return
    if action in {"stop_item_use", "stop_eating"}:
        if player.using_bow:
            player.release_bow()
        player.clear_eating(sync=True)
        player.clear_blocking(sync=True)
        return
    if action != "continue_breaking":
        return
    position = _read_block_position(packet)
    if position is not None:
        player.request_breaking(*position)


@SERVER_PACKET_DISPATCHER.handler("BreakBlock")
def _handle_break_block(packet: dict, player: Player) -> None:
    if player.sleeping:
        return
    position = _read_block_position(packet)
    if position is not None:
        player.finish_breaking(*position)


@SERVER_PACKET_DISPATCHER.handler("RightClick")
def _handle_right_click(packet: dict, player: Player) -> None:
    _process_right_click(packet, player)


@SERVER_PACKET_DISPATCHER.handler("DebugStickAction")
def _handle_debug_stick(packet: dict, player: Player) -> None:
    if not debug_stick.can_inspect(player):
        return
    action = packet.get("action")
    if action in ("set", "close"):
        debug_stick.edit_inspection(player, packet)
        return
    if action == "block":
        position = _read_block_position(packet)
        if (
            position is None or not _can_player_reach_block(player, *position)
            or _validate_block_selection(packet, player, position, allow_air=True) is None
        ):
            return
        target = player.world.get_block(*position)
        if target.block_id != "air":
            debug_stick.open_inspection(player, target, position)
    elif action == "entity":
        direction = packet.get("direction")
        if not isinstance(direction, (tuple, list)):
            return
        world = player.world
        candidates = (*tuple(world.entities.values()), *tuple(world.server.players))
        target = pick_entity(player, world, candidates, direction, include_non_attackable=True)
        if target is not None:
            debug_stick.open_inspection(player, target.parent if isinstance(target, DragonPart) else target)


@SERVER_PACKET_DISPATCHER.handler("PickupItem")
def _handle_pickup_item(packet: dict, player: Player) -> None:
    if player.sleeping:
        return
    from src.server.entities.item import Item

    entity = player.world.entities.get(str(packet.get("uuid", "")))
    if isinstance(entity, Item):
        entity.pick_up(player)


@SERVER_PACKET_DISPATCHER.handler("AttackEntity")
def _handle_attack_entity(packet: dict, player: Player) -> None:
    if player.sleeping or player.health <= 0:
        return
    target = _find_attack_target(player, packet.get("uuid", ""))
    if target is None:
        return
    if callable(getattr(target, "get_damage_parts", None)):
        # The ray selects a dragon part when its pose still matches the client.
        parts = [part for part in damage_targets(target) if _can_player_reach_entity(player, part)]
        if not parts:
            return
        hit = pick_entity(player, player.world, (target,), packet.get("direction"))
        if hit is not None and _can_player_reach_entity(player, hit):
            target = hit
        else:
            target = min(parts, key=lambda part: _entity_distance_squared(player, part))
    elif not _can_player_reach_entity(player, target):
        return
    player.clear_breaking()
    player.clear_eating(sync=True)
    player.clear_blocking(sync=True)
    player.clear_bow_use(sync=True)
    player.attack_animation_ticks = player.attack_animation_duration
    player.attack(target)
    forward_packet_to_others(player, player, mode="entity_update")


@SERVER_PACKET_DISPATCHER.handler("InteractEntity")
def _handle_interact_entity(packet: dict, player: Player) -> None:
    if player.sleeping:
        return
    target = _find_attack_target(player, packet.get("uuid", ""))
    if target is not None and _can_player_reach_entity(player, target):
        slot = max(0, min(len(player.inventory) - 1, int(player.selected_slot)))
        held = player.inventory[slot]
        handled = bool(target.interact(player, held))
        if handled:
            player.apply_item_event(
                held,
                "on_successful_entity_interaction",
                target,
            )
            player.sync_inventory()
            player.attack_animation_ticks = max(player.attack_animation_ticks, 6)
            forward_packet_to_others(player, player, mode="entity_update")
        elif player.use_held_item():
            player.attack_animation_ticks = max(player.attack_animation_ticks, 6)
            forward_packet_to_others(player, player, mode="entity_update")


@SERVER_PACKET_DISPATCHER.handler("SelfDamage")
def _handle_self_damage(packet: dict, player: Player) -> None:
    return


def process_player_commands(player: Player) -> None:
    """Execute queued commands after input while retaining chat across teleports."""
    for _ in range(len(player._command_inputs)):
        if getattr(player, "_disconnecting", False):
            player._command_inputs.clear()
            break
        _handle_chat_message({"text": player._command_inputs.popleft()}, player)


@SERVER_PACKET_DISPATCHER.handler("ChatMessage")
def _handle_chat_message(packet: dict, player: Player) -> None:
    from src.protocol import MAX_CHAT_LENGTH, MAX_COMMAND_LENGTH

    text = packet.get("text")
    if not isinstance(text, str) or not text:
        return
    server = player.world.server
    if text.startswith("/"):
        from src.server.text import Text, TextColor

        if len(text) > MAX_COMMAND_LENGTH:
            result = Text("Command is too long.", TextColor.RED)
        else:
            result = server.command_executor.execute_command(player, text)
        if result is not None:
            server.send_chat_to_player(player, result)
        return
    server.broadcast_chat(f"<{player.name}> {text[:MAX_CHAT_LENGTH]}", (255, 255, 255))


@SERVER_PACKET_DISPATCHER.handler("CommandSuggestionsRequest")
def _handle_command_suggestions_request(packet: dict, player: Player) -> None:
    from src.protocol import MAX_COMMAND_LENGTH

    request_id, text, cursor = (packet.get(key) for key in ("id", "text", "cursor"))
    if (type(request_id) is not int or not 0 <= request_id < 2**31
            or not isinstance(text, str) or not text.startswith("/") or len(text) > MAX_COMMAND_LENGTH
            or type(cursor) is not int or not 1 <= cursor <= len(text)):
        return
    view = packet.get("view")
    if not isinstance(view, (tuple, list)) or len(view) != 2:
        view = None
    server = player.world.server
    suggestions, spans = server.command_executor.suggest(player, text, cursor, view, packet.get("fore_place"))
    server.send_client_socket(player, {
        "__class__": "CommandSuggestions", "id": request_id, "suggestions": suggestions, "spans": spans,
    }, "Forward")


@SERVER_PACKET_DISPATCHER.handler("ClientShutdown")
def _handle_client_shutdown(packet: dict, player: Player) -> None:
    close_open_inventory_containers(player)
    player.world.server.save_all(player, force=True)
    player.world.server.send_client_socket(
        player, make_packet("SaveComplete")
    )


@SERVER_PACKET_DISPATCHER.handler("InventoryClick")
def _handle_inventory_click(packet: dict, player: Player) -> None:
    try:
        player.inventory_click(int(packet.get("slot")), int(packet.get("button")))
    except (TypeError, ValueError):
        player.sync_inventory()


def _inventory_confirmation(packet: dict) -> dict:
    sequence = packet.get("click_sequence")
    return {"click_sequence": sequence} if type(sequence) is int and sequence > 0 else {}


@SERVER_PACKET_DISPATCHER.handler("ContainerClick")
def _handle_container_click(packet: dict, player: Player) -> None:
    options = _inventory_confirmation(packet)
    try:
        player.container_click(
            str(packet.get("container", "")),
            packet.get("slot"),
            int(packet.get("button")),
            **options,
        )
    except (TypeError, ValueError, IndexError):
        player.sync_inventory(**options)


@SERVER_PACKET_DISPATCHER.handler("CloseFurnace")
def _handle_close_furnace(packet: dict, player: Player) -> None:
    container_id = str(packet.get("container", ""))
    container = player.open_inventory_containers.get(container_id)
    furnace = getattr(container, "furnace", None)
    if furnace is not None:
        furnace.close_for(player)


@SERVER_PACKET_DISPATCHER.handler("CloseBrewingStand")
def _handle_close_brewing_stand(packet: dict, player: Player) -> None:
    from src.server.blocks import BrewingInventory

    container = player.open_inventory_containers.get(str(packet.get("container", "")))
    if isinstance(container, BrewingInventory):
        container.owner_block.close_for(player)


@SERVER_PACKET_DISPATCHER.handler("WorkstationAction")
def _handle_workstation_action(packet: dict, player: Player) -> None:
    from src.server.workstations import WorkstationInventory

    container_id = str(packet.get("container", ""))
    container = player.get_inventory_container(container_id)
    if not isinstance(container, WorkstationInventory):
        return
    action = packet.get("action")
    if action == "close":
        container.close()
    elif action == "rename":
        container.rename(packet.get("name"))
    elif action == "enchant":
        try:
            container.enchant(int(packet.get("option", -1)))
        except (TypeError, ValueError):
            container.send()


@SERVER_PACKET_DISPATCHER.handler("CloseChest")
def _handle_close_chest(packet: dict, player: Player) -> None:
    container_id = str(packet.get("container", ""))
    container = player.open_inventory_containers.get(container_id)
    chest = getattr(container, "chest", None)
    if chest is not None:
        chest.close_for(player)


@SERVER_PACKET_DISPATCHER.handler("MerchantAction")
def _handle_merchant_action(packet: dict, player: Player) -> None:
    from src.server.merchant import MerchantInventory

    container = player.get_inventory_container(str(packet.get("container", "")))
    if not isinstance(container, MerchantInventory):
        return
    action = packet.get("action")
    index = packet.get("index")
    if action == "close":
        container.close()
    elif action == "select":
        container.select(index)
    elif type(packet.get("offer")) is not int or packet["offer"] != container.selected:
        container.send()
    elif action in ("cursor", "inventory", "drop"):
        container.take_result(action)
    elif action == "hotbar" and type(index) is int and 0 <= index < 9:
        container.take_result("inventory", index)


@SERVER_PACKET_DISPATCHER.handler("ContainerQuickMove")
def _handle_container_quick_move(packet: dict, player: Player) -> None:
    try:
        player.container_quick_move(
            str(packet.get("container", "")),
            packet.get("slot"),
            screen=str(packet.get("screen", "inventory")),
            crafting_size=int(packet.get("crafting_size", 4)),
            all_matching=bool(packet.get("all_matching", False)),
        )
    except (TypeError, ValueError, IndexError):
        player.sync_inventory()


@SERVER_PACKET_DISPATCHER.handler("ContainerSwap")
def _handle_container_swap(packet: dict, player: Player) -> None:
    try:
        player.container_swap(
            str(packet.get("container", "")),
            packet.get("slot"),
            str(packet.get("target_container", "")),
            packet.get("target_slot"),
        )
    except (TypeError, ValueError, IndexError):
        player.sync_inventory()


@SERVER_PACKET_DISPATCHER.handler("ContainerDrop")
def _handle_container_drop(packet: dict, player: Player) -> None:
    options = _inventory_confirmation(packet)
    try:
        player.drop_container(
            str(packet.get("container", "inventory")),
            packet.get("slot"),
            cursor=bool(packet.get("cursor", False)),
            amount=packet.get("amount"),
            **options,
        )
    except (TypeError, ValueError, IndexError):
        player.sync_inventory(**options)


@SERVER_PACKET_DISPATCHER.handler("CreativeSetSlot")
def _handle_creative_set_slot(packet: dict, player: Player) -> None:
    options = _inventory_confirmation(packet)
    if getattr(player.gamemode, "name_id", "survival") != "creative":
        player.sync_inventory(**options)
        return
    try:
        item_payload = packet.get("item", packet)
        item = payload_to_stack(item_payload)
        item = EmptyItemStack() if item.is_empty() else item
        if packet.get("target", "inventory") == "cursor":
            player.cursor_stack = item
        else:
            slot = int(packet.get("slot"))
            if not 0 <= slot < len(player.inventory):
                raise ValueError
            player.inventory[slot] = item
    except (TypeError, ValueError):
        pass
    player.sync_inventory(**options)


@SERVER_PACKET_DISPATCHER.handler("CreativeClearInventory")
def _handle_creative_clear_inventory(packet: dict, player: Player) -> None:
    if getattr(player.gamemode, "name_id", "survival") != "creative":
        player.sync_inventory()
        return
    for slot in range(len(player.inventory)):
        player.inventory[slot] = EmptyItemStack()
    for slot in player.equipment:
        player.equipment[slot] = EmptyItemStack()
    player._equipment_attribute_signature = None
    player.sync_inventory()


@SERVER_PACKET_DISPATCHER.handler("InventoryDrag")
def _handle_inventory_drag(packet: dict, player: Player) -> None:
    try:
        button = int(packet.get("button"))
    except (TypeError, ValueError):
        button = 0
    player.inventory_drag(packet.get("slots", []), button)


@SERVER_PACKET_DISPATCHER.handler("ContainerDrag")
def _handle_container_drag(packet: dict, player: Player) -> None:
    try:
        button = int(packet.get("button"))
    except (TypeError, ValueError):
        button = 0
    player.container_drag(
        str(packet.get("container", "")),
        packet.get("slots", []),
        button,
        **_inventory_confirmation(packet),
    )


@SERVER_PACKET_DISPATCHER.handler("CraftingDrag")
def _handle_crafting_drag(packet: dict, player: Player) -> None:
    try:
        button = int(packet.get("button"))
    except (TypeError, ValueError):
        button = 0
    player.crafting_drag(packet.get("slots", []), button)


@SERVER_PACKET_DISPATCHER.handler("InventoryDrop")
def _handle_inventory_drop(packet: dict, player: Player) -> None:
    cursor = bool(packet.get("cursor", True))
    slot = packet.get("slot")
    try:
        if not cursor:
            slot = int(slot)
            if not 0 <= slot < len(player.inventory):
                raise ValueError
        amount = packet.get("amount")
        player.drop_inventory(cursor=cursor, slot=slot, amount=amount)
    except (TypeError, ValueError, IndexError):
        player.sync_inventory()


@SERVER_PACKET_DISPATCHER.handler("InventoryResyncRequest")
def _handle_inventory_resync_request(packet: dict, player: Player) -> None:
    player.sync_inventory()


@SERVER_PACKET_DISPATCHER.handler("CraftingClick")
def _handle_crafting_click(packet: dict, player: Player) -> None:
    try:
        player.crafting_click(int(packet.get("slot")), int(packet.get("button")))
    except (TypeError, ValueError):
        player.sync_inventory()


@SERVER_PACKET_DISPATCHER.handler("CraftingTake")
def _handle_crafting_take(packet: dict, player: Player) -> None:
    try:
        width, height = int(packet.get("width", 2)), int(packet.get("height", 2))
    except (TypeError, ValueError):
        width, height = 2, 2
    player.crafting_take(width, height)


@SERVER_PACKET_DISPATCHER.handler("CraftingQuickTake")
def _handle_crafting_quick_take(packet: dict, player: Player) -> None:
    try:
        width, height = int(packet.get("width", 2)), int(packet.get("height", 2))
    except (TypeError, ValueError):
        width, height = 2, 2
    player.crafting_quick_take(width, height)


@SERVER_PACKET_DISPATCHER.handler("CraftingClose")
def _handle_crafting_close(packet: dict, player: Player) -> None:
    player.crafting_close()


@SERVER_PACKET_DISPATCHER.handler("SaveHotbar")
def _handle_save_hotbar(packet: dict, player: Player) -> None:
    player.save_hotbar(packet.get("preset"))


@SERVER_PACKET_DISPATCHER.handler("LoadHotbar")
def _handle_load_hotbar(packet: dict, player: Player) -> None:
    player.load_hotbar(packet.get("preset"))


@SERVER_PACKET_DISPATCHER.handler("SelectHotbarSlot")
def _handle_select_hotbar_slot(packet: dict, player: Player) -> None:
    old_slot = player.selected_slot
    try:
        player.selected_slot = max(0, min(8, int(packet.get("slot"))))
    except (TypeError, ValueError):
        pass
    if player.selected_slot != old_slot:
        player.clear_breaking()
        player.clear_eating()
        player.clear_blocking()
        player.clear_bow_use()
    player.sync_inventory()


@SERVER_PACKET_DISPATCHER.handler("RequestRespawn")
def _handle_request_respawn(packet: dict, player: Player) -> None:
    if player.health > 0:
        return
    player.world.server.register_event(_respawn_player, player)


def _respawn_player(player: Player) -> None:
    if player.health > 0 or getattr(player, "_disconnecting", False):
        return
    world, x, y, z = _resolve_respawn_position(player)
    player.clear_status_effects()
    player.health = player.max_health
    player.air_supply = player.MAX_AIR_SUPPLY
    player.absorption_amount = 0.0
    player.hurt_time = 0
    player.last_hurt_damage = 0.0
    player.last_damage_source = None
    player.last_damage_type = None
    player.clear_fire()
    player.portal_counter = 0
    player.portal_cooldown = 0
    player._death_handled = False
    player.motion.x = 0.0
    player.motion.y = 0.0
    player.food_level = 20
    player.saturation = 5.0
    player.exhaustion = 0.0
    player.food_tick_timer = 0
    player.fall_distance = 0.0
    player.clear_breaking()
    player.clear_eating()
    player.clear_blocking()
    spawn = player.spawn_point
    angle = getattr(world, "spawn_angle", None)
    if (isinstance(spawn, dict) and spawn.get("forced") is True
            and (spawn.get("world"), spawn.get("x"), spawn.get("y"), spawn.get("z")) == (world.id_name, math.floor(x), y, z)):
        angle = spawn.get("angle")
    has_angle = type(angle) in (int, float) and math.isfinite(angle)
    if has_angle:
        player.facing = int(math.sin(math.radians(angle)) <= 0)
        player.look_angle = 0.0
    player.z = z
    player.teleport_to(x, y, world)
    if has_angle:
        player.send_look()


def _resolve_respawn_position(player: Player):
    saved_spawn = player.spawn_point
    if isinstance(saved_spawn, dict):
        server = player.world.server
        world = server.worlds.get(str(saved_spawn.get("world", "")))
        try:
            bed_x = int(saved_spawn["x"])
            bed_y = int(saved_spawn["y"])
            bed_z = int(saved_spawn["z"])
        except (KeyError, TypeError, ValueError, OverflowError):
            world = None
        if world is not None and (world.attribute.ENVIRONMENT == 0 or saved_spawn.get("forced") is True) and 0 <= bed_y < world.attribute.MAX_BUILD_HEIGHT:
            if saved_spawn.get("forced") is True and bed_z in (0, 1):
                return world, bed_x + 0.5, bed_y, bed_z
            if not world.is_chunk_loaded(bed_x // 16):
                world.generate_chunk(bed_x // 16)
            bed = world.get_block(bed_x, bed_y, bed_z)
            counterpart_location = getattr(
                bed, "get_counterpart_location", lambda: None
            )()
            if (
                counterpart_location is not None
                and not world.is_chunk_loaded(int(counterpart_location.x) // 16)
            ):
                world.generate_chunk(int(counterpart_location.x) // 16)
            respawn_position = getattr(bed, "get_respawn_position", lambda _p: None)(
                player
            )
            if respawn_position is not None:
                respawn_x, respawn_y, respawn_z = respawn_position
                return world, respawn_x, respawn_y, int(respawn_z)
        server.send_chat_to_player(player, "Your home bed was missing or obstructed.")

    respawn_world = player.world.server.worlds["overworld"]
    x, y = respawn_world.find_player_spawn()
    return respawn_world, x, y, 0


def _read_structure_point(value) -> tuple[int, int, int] | None:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        return None
    try:
        numbers = tuple(float(part) for part in value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not all(math.isfinite(part) and part.is_integer() for part in numbers):
        return None
    return tuple(int(part) for part in numbers)


@SERVER_PACKET_DISPATCHER.handler("StructureEdit")
def _handle_structure_edit(packet: dict, player: Player) -> None:
    world = player.world
    if not world.structure_build_mode:
        return
    held = player.inventory[player.selected_slot]
    if not held.is_empty() or getattr(player.gamemode, "name_id", "") != "creative":
        return
    action = str(packet.get("action", ""))
    start = _read_structure_point(packet.get("start"))
    end = _read_structure_point(packet.get("end"))
    if start is None or end is None:
        return
    if action == "toggle":
        end = start
        position = start
        if getattr(world.get_block(*position), "block_id", "air") != "air":
            return
        kind = (
            "air"
            if position in world.structure_void_positions
            else "structure_void"
        )
    elif action == "fill":
        kind = str(packet.get("kind", ""))
    else:
        return
    if kind not in {"air", "structure_void"}:
        return
    if start[2] != end[2]:
        return
    for point in (start, end):
        x, y, z = point
        if (
            not 0 <= y < world.attribute.MAX_BUILD_HEIGHT
            or z not in (0, 1)
            or x // 16 not in player.client_loaded_regions
        ):
            return
    try:
        apply_structure_mask(world, kind, start, end)
    except ValueError as exc:
        logging.warning("Rejected structure edit from %s: %s", player.name, exc)


# ClientHello is consumed before a Player exists in SocketServer.receive_client_hello.
SERVER_PACKET_DISPATCHER.validate_handlers(exclude=("ClientHello",))


def _send_light_updates_for_boundary(world, player, rx: int):
    """发送主区块及其相邻区块的光照更新数据包"""
    for chunk_rx in (rx - 1, rx, rx + 1):
        chunk = world.regions.get(chunk_rx)
        if chunk is not None:
            player.world.server.send_client_socket(
                player, chunk.get_light_update_packet(), "LightUpdate"
            )


def _send_biome_updates_for_boundary(world, player, rx: int):
    """发送主区块及其相邻区块的生物群系更新数据包"""
    for chunk_rx in (rx - 1, rx, rx + 1):
        chunk = world.regions.get(chunk_rx)
        if chunk is not None:
            biome_update = {"rx": chunk_rx, "biome_array": chunk.get_full_biome_dict()}
            player.world.server.send_client_socket(player, biome_update, "BiomeUpdate")


def forward_packet_to_others(packet, player: Player, mode=0):
    if mode == 0:
        for other_player in player.world.server.players:
            if other_player != player and other_player.world is player.world:
                other_player.world.server.send_client_socket(
                    other_player, packet, "Forward"
                )
    elif mode == "entity_update":
        server = player.world.server
        recipients = [
            other for other in server.players
            if other is not player and player.is_tracked_by(other)
        ]
        send_many = getattr(server, "send_client_sockets", None)
        if callable(send_many):
            send_many(recipients, packet, "EntityUpdate")
        else:
            for other in recipients:
                server.send_client_socket(other, packet, "EntityUpdate")
