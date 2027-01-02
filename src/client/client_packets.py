# Commented and arranged by ChatGPT
import logging
import time
from typing import TYPE_CHECKING

from src.client.client_player import ClientPlayer
from src.client.game_mode import get_gamemode_by_id
from src.server.block_class import Block
from src.server.blocks import get_block_by_id
from src.server.inventory import payload_to_stack, restore_inventory
from src.server.location import Location
from src.server.text import Text
from src.server.status_effects import StatusEffectInstance, get_status_effect
from src.protocol import (
    CLIENTBOUND,
    SERVERBOUND,
    Packet,
    PacketDecodeError,
    PacketDispatcher,
    encode_payload,
    make_packet,
)

if TYPE_CHECKING:
    from src.client.client_main import Client


def _set_inventory_cursor(client: "Client", cursor) -> None:
    player = client.client_player
    if player is None:
        return
    player.inventory_cursor = cursor
    candidates = list(getattr(client.render, "drawing_GUIs", []))
    game_mode = getattr(player, "game_mode", None)
    if game_mode is not None:
        candidates.extend(
            value
            for value in vars(game_mode).values()
            if hasattr(value, "dragging_item")
        )
    for gui in candidates:
        if hasattr(gui, "dragging_item"):
            gui.dragging_item = cursor


def _set_crafting_grid(client: "Client", payload, size=None, result=None) -> None:
    player = client.client_player
    if player is None:
        return
    game_mode = getattr(player, "game_mode", None)
    if game_mode is None:
        return
    for gui in vars(game_mode).values():
        if hasattr(gui, "crafting_slots"):
            restore_inventory(gui.crafting_slots, payload)
            gui.crafting_result = None
            if size == gui.crafting_columns == gui.crafting_rows and result is not None:
                stack = payload_to_stack(result)
                if not stack.is_empty():
                    gui.crafting_result = stack


def _set_equipment(player, payload) -> None:
    if not isinstance(payload, dict):
        return
    for slot in ("offhand", "head", "chest", "legs", "feet"):
        if slot in payload:
            player.equipment[slot] = payload_to_stack(payload[slot])


def _stop_local_item_use(player) -> None:
    stop = getattr(getattr(player, "game_mode", None), "stop_item_use", None)
    if callable(stop):
        stop(notify_server=False)


def _apply_local_attribute_snapshot(player, payload) -> None:
    # Snapshot application removes and re-adds modifiers. Preserve absorption
    # across that transient max_absorption=0 state, then clamp once atomically.
    absorption_amount = max(0.0, float(getattr(player, "absorption_amount", 0.0)))
    player.attributes.apply_sync_snapshot(payload)
    try:
        maximum_absorption = player.get_attribute_value("max_absorption")
    except (AttributeError, KeyError, TypeError, ValueError):
        maximum_absorption = 0.0
    player.absorption_amount = min(absorption_amount, maximum_absorption)
    reconcile = getattr(
        getattr(player, "game_mode", None),
        "reconcile_attribute_predictions",
        None,
    )
    if callable(reconcile):
        reconcile()


def _apply_effect_snapshot(entity, payload) -> None:
    effects = {}
    if isinstance(payload, list):
        for entry in payload:
            if not isinstance(entry, dict):
                continue
            try:
                instance = StatusEffectInstance.from_dict(entry)
            except (TypeError, ValueError):
                continue
            effect = get_status_effect(instance.effect_id)
            if effect is not None and instance.duration != 0:
                effects[effect.id] = instance
    entity.active_effects = effects


CLIENT_PACKET_DISPATCHER = PacketDispatcher["Client"](CLIENTBOUND)


def decode_packet(packet: dict, client: "Client") -> None:
    """Validate and dispatch one server-to-client packet."""
    try:
        CLIENT_PACKET_DISPATCHER.dispatch(packet, client)
    except PacketDecodeError as exc:
        logging.warning("Rejected clientbound packet: %s", exc)


@CLIENT_PACKET_DISPATCHER.handler("Disconnect")
def _handle_disconnect(packet: dict, client: "Client") -> None:
    reason = packet.get("reason", "")
    if isinstance(reason, str) and reason.startswith("mods.networkMismatch: "):
        reason = client.resources_manager.get_translation_key("mods.networkMismatch", reason.split(": ", 1)[1])
    if packet.get("reason_is_translation_key") and isinstance(reason, str):
        reason = client.resources_manager.get_translation_key(reason)
    elif isinstance(reason, dict):
        try:
            reason = Text.from_dict(reason)
        except (KeyError, TypeError, ValueError):
            logging.warning("Received malformed disconnect reason")
            reason = client.resources_manager.get_translation_key(
                "disconnect.closed"
            )
    elif not isinstance(reason, str):
        reason = str(reason)

    client.sent_packet(make_packet("DisconnectAck"))
    client.show_disconnect("disconnect.disconnected", reason)


@CLIENT_PACKET_DISPATCHER.handler("PingProbe")
def _handle_ping_probe(packet: dict, client: "Client") -> None:
    if type(packet["id"]) is int:
        client.sent_packet(make_packet("PingReply", id=packet["id"]))


@CLIENT_PACKET_DISPATCHER.handler("Chunk")
def _handle_chunk(packet: dict, client: "Client") -> None:
    pool = client.chunk_load_pool
    load_version = client.client_world.begin_chunk_load(packet["x"])
    pool.submit(client.client_world.load_chunk_packet, packet, load_version)


@CLIENT_PACKET_DISPATCHER.handler("PlayerMovementState")
def _handle_player_movement_state(packet: dict, client: "Client") -> None:
    player = client.client_player
    if player is not None:
        # Replay and local prediction both mutate the same player physics state.
        with player._movement_lock:
            # Replaying earlier inputs on predicted terrain uses the wrong
            # collision geometry. The edit result arrives before later states.
            if client.client_world.movement_predates_pending_terrain_change(packet["sequence"]):
                return
            player.reconcile_movement(packet)


@CLIENT_PACKET_DISPATCHER.handler("PlayerLook")
def _handle_player_look(packet: dict, client: "Client") -> None:
    if client.client_player is not None:
        client.client_player.apply_command_look(packet["facing"], packet["look_angle"])


@CLIENT_PACKET_DISPATCHER.handler("Teleport")
def _handle_teleport(packet: dict, client: "Client") -> None:
    client.client_world.clear_block_predictions()
    client.server_player_uuid = packet.get(
        "uuid", getattr(client, "server_player_uuid", None)
    )
    if packet.get("name") and client.client_player is not None:
        client.client_player.name = packet["name"]
    client.client_player.x = packet["x"]
    client.client_player.y = packet["y"]
    logging.debug(f'Received server teleport to {packet["x"]}, {packet["y"]}')
    _stop_local_item_use(client.client_player)
    apply_bow_state = getattr(
        client.client_player.game_mode, "apply_server_bow_state", None
    )
    using_bow = bool(packet.get("using_bow", False))
    bow_draw_ticks = max(0, int(packet.get("bow_draw_ticks", 0)))
    if callable(apply_bow_state):
        apply_bow_state(using_bow, bow_draw_ticks)
    else:
        client.client_player.using_bow = using_bow
        client.client_player.bow_draw_ticks = bow_draw_ticks
    client.client_player.z = int(packet.get("z", 0))
    _apply_sleep_state(packet, client)

    client.client_player._pending_movement = []
    client.client_player.jump_ticks = 0
    client.client_player.jumping = False
    client.client_player.wall_jumps_used = 0
    client.client_player.jump_input_held = False
    client.client_player.motion.x = 0
    client.client_player.motion.y = 0
    client.client_player.in_fluid = client.client_player.in_water = client.client_player.in_lava = False
    client.client_player._active_fluid_block = None
    if client.client_player is not None:
        for key in (
            "health",
            "absorption_amount",
            "hurt_time",
            "last_hurt_damage",
            "fire_ticks",
            "has_visual_fire",
            "food_level",
            "saturation",
            "experience",
            "experience_level",
            "experience_total",
            "score",
        ):
            if key in packet:
                setattr(client.client_player, key, packet[key])
        if "inventory" in packet:
            restore_inventory(client.client_player.inventory, packet["inventory"])
        _set_equipment(client.client_player, packet.get("equipment"))
        if "crafting" in packet:
            _set_crafting_grid(
                client, packet["crafting"], packet.get("crafting_size"), packet.get("crafting_result")
            )
        if "cursor" in packet:
            cursor = payload_to_stack(packet["cursor"])
            _set_inventory_cursor(client, cursor)
        if "selected_slot" in packet and not getattr(
            client.client_player, "selected_hotbar_locally", False
        ):
            try:
                client.client_player.selected_slot = max(
                    0, min(8, int(packet["selected_slot"]))
                )
            except (TypeError, ValueError):
                client.client_player.selected_slot = 0
        if "attributes" in packet:
            _apply_local_attribute_snapshot(
                client.client_player, packet["attributes"]
            )
        _apply_effect_snapshot(
            client.client_player, packet.get("active_effects", [])
        )
        client.client_player.dead = False
        client.close_death_screen()

    teleport_id = packet.get("teleport_id")
    client.handle_server_teleport(teleport_id)


@CLIENT_PACKET_DISPATCHER.handler("BlockPredictionAck")
def _handle_block_prediction_ack(packet: dict, client: "Client") -> None:
    prediction_id = packet["prediction_id"]
    if isinstance(prediction_id, str):
        client.client_world.finish_block_prediction(prediction_id)


@CLIENT_PACKET_DISPATCHER.handler("BreakBlock")
def _handle_break_block(packet: dict, client: "Client") -> None:
    world = client.client_world
    if 0 <= packet["y"] < world.y_max:
        world.clear_break_progress_at(packet["x"], packet["y"], packet["z"])
        world.break_block(packet["x"], packet["y"], packet["z"])


@CLIENT_PACKET_DISPATCHER.handler("BlockBreakProgress")
def _handle_block_break_progress(packet: dict, client: "Client") -> None:
    if str(packet.get("miner_uuid", "")) != str(
        getattr(client, "server_player_uuid", "")
    ):
        client.client_world.update_break_progress(packet)


@CLIENT_PACKET_DISPATCHER.handler("BlockBreakCorrection")
def _handle_block_break_correction(packet: dict, client: "Client") -> None:
    world = client.client_world
    try:
        x, y, z = int(packet["x"]), int(packet["y"]), int(packet["z"])
        block_data = packet["block_data"]
        block = get_block_by_id(block_data["id"])
        if isinstance(block_data.get("nbt"), dict):
            block.write_nbt(block_data["nbt"])
    except (KeyError, TypeError, ValueError):
        return
    world.set_block(block, x, y, z)
    world.clear_break_progress_at(x, y, z)


@CLIENT_PACKET_DISPATCHER.handler("BlockUpdate")
def _handle_block_update(packet: dict, client: "Client") -> None:
    world = client.client_world
    if isinstance(packet.get("blocks"), list):
        changes = []
        debris_blocks = []
        explosion = packet.get("explosion", {})
        if not isinstance(explosion, dict):
            explosion = {}
        debris_positions = {
            tuple(position)
            for position in explosion.get("debris", ())
            if isinstance(position, (list, tuple)) and len(position) == 3
        }
        for position in packet["blocks"]:
            if not isinstance(position, (list, tuple)) or len(position) != 3:
                continue
            try:
                x, y, z = (int(value) for value in position)
            except (TypeError, ValueError):
                continue
            if (x, y, z) in debris_positions:
                block = world.get_block(x, y, z)
                if getattr(block, "block_id", "air") != "air":
                    debris_blocks.append((block, Location(world, x, y, z)))
            changes.append((get_block_by_id("air"), x, y, z))
            world.clear_break_progress_at(x, y, z)

        for update in packet.get("updates", ()):
            if not isinstance(update, (list, tuple)) or len(update) != 4:
                continue
            try:
                x, y, z = (int(value) for value in update[:3])
                block_data = update[3]
                block = get_block_by_id(block_data["id"])
                if isinstance(block_data.get("nbt"), dict):
                    block.write_nbt(block_data["nbt"])
            except (KeyError, TypeError, ValueError):
                continue
            changes.append((block, x, y, z))
            world.clear_break_progress_at(x, y, z)

        try:
            explosion_x = float(explosion["x"])
            explosion_y = float(explosion["y"])
            explosion_z = int(explosion["z"])
            power = max(0.0, float(explosion["power"]))
        except (KeyError, TypeError, ValueError):
            explosion_x = explosion_y = power = 0.0
            explosion_z = 0

        for block, location in debris_blocks:
            client.particle_manager.spawn_block_break(block, location, count=2)
        set_blocks = getattr(world, "set_blocks", None)
        if callable(set_blocks) and packet.get("piston"):
            set_blocks(changes, piston=packet["piston"])
        elif callable(set_blocks):
            set_blocks(changes)
        else:
            for block, x, y, z in changes:
                world.set_block(block, x, y, z)
        if not explosion:
            return
        client.particle_manager.handle_packet(
            {
                "__class__": "Particle",
                "particle_id": explosion.get(
                    "particle_id", "minecraft:explosion"
                ),
                "x": explosion_x,
                "y": explosion_y,
                "z": explosion_z,
                "count": 1,
                "motion": [0.0, 0.0],
                "data": {"power": power},
            }
        )
        world.play_sound("random.explode", explosion_x, explosion_y, explosion_z)
        return

    x, y, z = packet["x"], packet["y"], packet["z"]
    if 0 <= y < world.y_max:
        previous = world.get_block(x, y, z)
        block_data = packet["block_data"]
        block = get_block_by_id(block_data["id"])
        if "nbt" in block_data:
            block.write_nbt(block_data["nbt"])
        world.set_block(block, x, y, z)
        world.clear_break_progress_at(x, y, z)
        if getattr(previous, "block_id", None) == "lava" and getattr(
            block, "block_id", None
        ) in {"stone", "cobblestone", "obsidian"}:
            world.play_sound("random.fizz", x + 0.5, y + 0.5, z, volume=0.8)


@CLIENT_PACKET_DISPATCHER.handler("LightUpdate")
def _handle_light_update(packet: dict, client: "Client") -> None:
    if packet.get("format") == 2:
        client.client_world.update_lights_compact(
            packet["rx"], packet["height"], packet["sky_light"], packet["block_light"]
        )
        return
    client.client_world.update_lights(
        packet["rx"],
        packet["light_array"],
        packet.get("sky_light_array"),
        packet.get("block_light_array"),
    )


@CLIENT_PACKET_DISPATCHER.handler("BiomeUpdate")
def _handle_biome_update(packet: dict, client: "Client") -> None:
    client.client_world.update_biomes(packet["rx"], packet["biome_array"])


@CLIENT_PACKET_DISPATCHER.handler("UnloadChunk")
def _handle_unload_chunk(packet: dict, client: "Client") -> None:
    client.client_world.unload_chunk(packet["rx"])


@CLIENT_PACKET_DISPATCHER.handler("TimeUpdate")
def _handle_time_update(packet: dict, client: "Client") -> None:
    client.client_world.world_time = packet["time"] % 24000
    client.client_world.daylight_cycle = packet.get("daylight_cycle", True)
    client.client_world.reduced_debug_info = packet.get("reduced_debug_info", False)
    client.client_world.wall_jump_max = max(0, int(packet.get("wall_jump_max", 1)))


@CLIENT_PACKET_DISPATCHER.handler("DeathMessage")
def _handle_death_message(packet: dict, client: "Client") -> None:
    from src.client.GUI.death_screen import translate_death_message

    client.add_chat_message(translate_death_message(client.resources_manager, packet["message"]))


@CLIENT_PACKET_DISPATCHER.handler("WorldLoadStart")
def _handle_world_load_start(packet: dict, client: "Client") -> None:
    if packet.get("reset", False):
        from src.client.client_world import ClientWorld
        client.client_world = ClientWorld(client)
        client.render.client_world = client.client_world
        client.client_player.world = client.client_world
        client.initial_sync_received = False
        client.loaded_chunk_regions = set()
        client.particle_manager.particles.clear()
        client.world_loading = True
        client.render.sky_cache_key = None
        client.render.current_sky_state = None
        client.render._invalidate_world_scale_caches(client.render.block_size, client.render.block_size)
        for gui in client.render.drawing_GUIs[:]:
            client.render.close_gui(gui)
        # Rebuild the persistent HUD/chat after closing world-bound screens.
        client.client_player.game_mode.update_gui()
        client.client_player.portal_effect_active = False
        client.client_player.portal_effect_ticks = 0
        client.client_player.portal_strength = 0.0
    client.client_world.id_name = str(packet.get("world_id", "overworld"))
    client.client_world.environment = int(packet.get("environment", 0))
    seed = packet.get("seed")
    client.client_world.seed = seed if type(seed) is int else None
    client.client_world.y_max = int(packet.get("height", 256))
    client.handle_initial_world_start(packet["regions"])


@CLIENT_PACKET_DISPATCHER.handler("WorldLoadComplete")
def _handle_world_load_complete(packet: dict, client: "Client") -> None:
    client.handle_initial_world_complete(packet["regions"])


@CLIENT_PACKET_DISPATCHER.handler("WeatherUpdate")
def _handle_weather_update(packet: dict, client: "Client") -> None:
    weather = str(packet.get("weather", "clear")).lower()
    client.client_world.weather = weather if weather in ("clear", "rain", "thunder") else "clear"
    client.client_world.weather_remaining_ticks = max(
        0, int(packet.get("remaining_ticks", 0))
    )


@CLIENT_PACKET_DISPATCHER.handler("BossState")
def _handle_boss_state(packet: dict, client: "Client") -> None:
    if packet.get("world_id") != client.client_world.id_name:
        return
    client.client_world.boss_bars.update(packet)


@CLIENT_PACKET_DISPATCHER.handler("Particle")
def _handle_particle(packet: dict, client: "Client") -> None:
    client.particle_manager.handle_packet(packet)


@CLIENT_PACKET_DISPATCHER.handler("StopSound")
def _handle_stop_sound(packet: dict, client: "Client") -> None:
    client.resources_manager.stop_sound(packet.get("sound_id"), packet.get("category"))


@CLIENT_PACKET_DISPATCHER.handler("SoundEffect")
def _handle_sound_effect(packet: dict, client: "Client") -> None:
    sound_id = packet.get("sound_id", "")
    if sound_id == "mob.guardian.curse" and packet.get("elder_appearance"):
        client.client_world.elder_appearance_start = time.perf_counter()
    volume = float(packet.get("volume", 1.0))
    sound_options = {"pitch": float(packet["pitch"])} if "pitch" in packet else {}
    if "category" in packet:
        sound_options["category"] = str(packet["category"])
    if packet.get("global", False):
        client.resources_manager.play_sound(sound_id, volume=volume, **sound_options)
    else:
        if "radius" in packet:
            sound_options["radius"] = float(packet["radius"])
        client.client_world.play_sound(
            sound_id,
            float(packet.get("x", 0.0)),
            float(packet.get("y", 0.0)),
            float(packet.get("z", 0.0)),
            volume=volume,
            **sound_options,
        )


@CLIENT_PACKET_DISPATCHER.handler("InventoryUpdate")
def _handle_inventory_update(packet: dict, client: "Client") -> None:
    player = client.client_player
    if player is not None:
        inventory = packet.get("inventory", [])
        cursor = payload_to_stack(packet.get("cursor", {}))
        apply_inventory = getattr(player, "apply_inventory_update", None)
        if callable(apply_inventory):
            apply_inventory(inventory, cursor, packet.get("click_sequence"))
        else:
            restore_inventory(player.inventory, inventory)
            _set_inventory_cursor(client, cursor)
        _set_equipment(player, packet.get("equipment"))
        _set_crafting_grid(
            client, packet.get("crafting", []), packet.get("crafting_size"), packet.get("crafting_result")
        )
        for key in (
            "health",
            "absorption_amount",
            "food_level",
            "saturation",
        ):
            if key in packet:
                setattr(player, key, packet[key])
        if getattr(player, "blocking", False):
            held = player.inventory[player.selected_slot]
            if held.is_empty() or getattr(held.material, "tool_type", None) != "sword":
                _stop_local_item_use(player)
        apply_bow_state = getattr(player.game_mode, "apply_server_bow_state", None)
        using_bow = bool(packet.get("using_bow", False))
        bow_draw_ticks = max(0, int(packet.get("bow_draw_ticks", 0)))
        if callable(apply_bow_state):
            apply_bow_state(using_bow, bow_draw_ticks)
        else:
            player.using_bow = using_bow
            player.bow_draw_ticks = bow_draw_ticks
        if "selected_slot" in packet and not getattr(player, "selected_hotbar_locally", False):
            try:
                player.selected_slot = max(0, min(8, int(packet["selected_slot"])))
            except (TypeError, ValueError):
                player.selected_slot = 0
        if "attributes" in packet:
            _apply_local_attribute_snapshot(player, packet["attributes"])
        _apply_effect_snapshot(player, packet.get("active_effects", []))


def _furnace_type():
    from src.client.GUI.inventory.furnace import Furnace

    return Furnace


def _close_block_container_guis(client: "Client") -> None:
    container_types = (_furnace_type(), _chest_type())
    for gui in list(client.render.drawing_GUIs):
        if isinstance(gui, container_types):
            gui._server_closed = True
            client.render.close_gui(gui)


@CLIENT_PACKET_DISPATCHER.handler("MerchantOpen")
def _handle_merchant_open(packet: dict, client: "Client") -> None:
    from src.client.GUI.inventory.merchant import Merchant

    _close_block_container_guis(client)
    client.render.show_gui(Merchant(client.render, packet))


@CLIENT_PACKET_DISPATCHER.handler("MerchantUpdate")
@CLIENT_PACKET_DISPATCHER.handler("MerchantClosed")
def _handle_merchant_state(packet: dict, client: "Client") -> None:
    from src.client.GUI.inventory.merchant import Merchant

    for gui in list(client.render.drawing_GUIs):
        if isinstance(gui, Merchant) and gui.container_id == packet["container"]:
            if packet["__class__"] == "MerchantClosed":
                gui._server_closed = True
                client.render.close_gui(gui)
            else:
                gui.apply_update(packet)


@CLIENT_PACKET_DISPATCHER.handler("WorkstationOpen")
def _handle_workstation_open(packet: dict, client: "Client") -> None:
    from src.client.GUI.inventory.workstation import Workstation
    _close_block_container_guis(client)
    client.render.show_gui(Workstation(client.render, packet))


@CLIENT_PACKET_DISPATCHER.handler("WorkstationUpdate")
def _handle_workstation_update(packet: dict, client: "Client") -> None:
    from src.client.GUI.inventory.workstation import Workstation
    for gui in list(client.render.drawing_GUIs):
        if isinstance(gui, Workstation) and gui.container_id == str(packet.get("container", "")):
            gui.apply_update(packet)


@CLIENT_PACKET_DISPATCHER.handler("WorkstationClosed")
def _handle_workstation_closed(packet: dict, client: "Client") -> None:
    from src.client.GUI.inventory.workstation import Workstation
    for gui in list(client.render.drawing_GUIs):
        if isinstance(gui, Workstation) and gui.container_id == str(packet.get("container", "")):
            gui._server_closed = True
            client.render.close_gui(gui)


@CLIENT_PACKET_DISPATCHER.handler("FurnaceOpen")
def _handle_furnace_open(packet: dict, client: "Client") -> None:
    furnace_type = _furnace_type()
    _close_block_container_guis(client)
    client.render.show_gui(furnace_type(client.render, packet))


@CLIENT_PACKET_DISPATCHER.handler("BrewingStandOpen")
def _handle_brewing_stand_open(packet: dict, client: "Client") -> None:
    from src.client.GUI.inventory.brewing_stand import BrewingStand

    _close_block_container_guis(client)
    client.render.show_gui(BrewingStand(client.render, packet))


@CLIENT_PACKET_DISPATCHER.handler("BrewingStandUpdate")
@CLIENT_PACKET_DISPATCHER.handler("BrewingStandClosed")
def _handle_brewing_stand_state(packet: dict, client: "Client") -> None:
    from src.client.GUI.inventory.brewing_stand import BrewingStand

    for gui in list(client.render.drawing_GUIs):
        if isinstance(gui, BrewingStand) and gui.container_id == packet["container"]:
            if packet["__class__"] == "BrewingStandClosed":
                gui._server_closed = True
                client.render.close_gui(gui)
            else:
                gui.apply_update(packet)


@CLIENT_PACKET_DISPATCHER.handler("FurnaceUpdate")
def _handle_furnace_update(packet: dict, client: "Client") -> None:
    furnace_type = _furnace_type()
    for gui in list(client.render.drawing_GUIs):
        if isinstance(gui, furnace_type) and gui.container_id == str(
            packet.get("container", "")
        ):
            gui.apply_update(packet)


@CLIENT_PACKET_DISPATCHER.handler("FurnaceClosed")
def _handle_furnace_closed(packet: dict, client: "Client") -> None:
    furnace_type = _furnace_type()
    for gui in list(client.render.drawing_GUIs):
        if isinstance(gui, furnace_type) and gui.container_id == str(
            packet.get("container", "")
        ):
            gui._server_closed = True
            client.render.close_gui(gui)


def _chest_type():
    from src.client.GUI.inventory.chest import Chest

    return Chest


@CLIENT_PACKET_DISPATCHER.handler("ChestOpen")
def _handle_chest_open(packet: dict, client: "Client") -> None:
    chest_type = _chest_type()
    _close_block_container_guis(client)
    client.render.show_gui(chest_type(client.render, packet))


@CLIENT_PACKET_DISPATCHER.handler("ChestUpdate")
def _handle_chest_update(packet: dict, client: "Client") -> None:
    chest_type = _chest_type()
    for gui in list(client.render.drawing_GUIs):
        if isinstance(gui, chest_type) and gui.container_id == str(
            packet.get("container", "")
        ):
            gui.apply_update(packet)


@CLIENT_PACKET_DISPATCHER.handler("ChestClosed")
def _handle_chest_closed(packet: dict, client: "Client") -> None:
    chest_type = _chest_type()
    for gui in list(client.render.drawing_GUIs):
        if isinstance(gui, chest_type) and gui.container_id == str(
            packet.get("container", "")
        ):
            gui._server_closed = True
            client.render.close_gui(gui)


@CLIENT_PACKET_DISPATCHER.handler("CraftingTableOpen")
def _handle_crafting_table_open(packet: dict, client: "Client") -> None:
    player = client.client_player
    game_mode = getattr(player, "game_mode", None)
    gui = getattr(game_mode, "crafting_table", None)
    if gui is not None and gui not in client.render.drawing_GUIs:
        client.render.show_gui(gui)


@CLIENT_PACKET_DISPATCHER.handler("PlayerHurt")
def _handle_player_hurt(packet: dict, client: "Client") -> None:
    player = client.client_player
    if player is not None:
        player.health = max(
            0.0, min(player.max_health, float(packet.get("health", player.health)))
        )
        player.absorption_amount = max(
            0.0,
            float(packet.get("absorption_amount", player.absorption_amount)),
        )
        player.hurt_time = max(
            player.hurt_time, int(packet.get("hurt_time", player.HURT_FLASH_TICKS))
        )
        player.last_hurt_damage = float(
            packet.get("last_hurt_damage", player.last_hurt_damage)
        )
        player.fire_ticks = max(
            0, int(packet.get("fire_ticks", getattr(player, "fire_ticks", 0)))
        )
        motion = packet.get("motion", {})
        player.motion.x = float(motion.get("x", player.motion.x))
        player.motion.y = float(motion.get("y", player.motion.y))
        if player.health <= 0:
            _stop_local_item_use(player)
            client.show_death_screen(
                packet.get("death_message"),
                score=int(packet.get("score", getattr(player, "score", 0))),
            )


@CLIENT_PACKET_DISPATCHER.handler("AttributeUpdate")
def _handle_attribute_update(packet: dict, client: "Client") -> None:
    player = client.client_player
    target_uuid = str(packet.get("uuid", ""))
    if player is not None and target_uuid in {
        "",
        str(player.uuid),
        str(getattr(client, "server_player_uuid", "")),
    }:
        _apply_local_attribute_snapshot(player, packet.get("attributes", []))
    else:
        entity = client.client_world.entities.get(target_uuid)
        if entity is not None:
            entity.attributes.apply_sync_snapshot(packet.get("attributes", []))
            entity.max_health = float(packet.get("max_health", entity.max_health))


@CLIENT_PACKET_DISPATCHER.handler("AirSupply")
def _handle_air_supply(packet: dict, client: "Client") -> None:
    if client.client_player is not None:
        bubbles = packet.get("bubbles")
        client.client_player.air_bubbles = max(0, min(10, int(bubbles))) if bubbles is not None else None


@CLIENT_PACKET_DISPATCHER.handler("EffectUpdate")
def _handle_effect_update(packet: dict, client: "Client") -> None:
    player = client.client_player
    target_uuid = str(packet.get("uuid", ""))
    if player is not None and target_uuid in {
        "",
        str(player.uuid),
        str(getattr(client, "server_player_uuid", "")),
    }:
        _apply_effect_snapshot(player, packet.get("active_effects", []))
        if "attributes" in packet:
            _apply_local_attribute_snapshot(player, packet["attributes"])
        player.health = max(
            0.0, min(player.max_health, float(packet.get("health", player.health)))
        )
        player.absorption_amount = max(
            0.0,
            float(packet.get("absorption_amount", player.absorption_amount)),
        )


@CLIENT_PACKET_DISPATCHER.handler("PlayerVelocity")
def _handle_player_velocity(packet: dict, client: "Client") -> None:
    player = client.client_player
    if player is not None:
        motion = packet.get("motion", {})
        player.motion.x = float(motion.get("x", player.motion.x))
        player.motion.y = float(motion.get("y", player.motion.y))
        if "sprinting" in packet:
            player.sprinting = packet.get("sprinting") is True


@CLIENT_PACKET_DISPATCHER.handler("Experience")
def _handle_experience(packet: dict, client: "Client") -> None:
    if client.client_player is not None:
        player = client.client_player
        if "experience" in packet and "experience_level" in packet:
            player.experience = max(0, int(packet["experience"]))
            player.experience_level = max(0, int(packet["experience_level"]))
            player.experience_total = max(
                0, int(packet.get("experience_total", player.experience_total))
            )
            player.score = max(0, int(packet.get("score", player.score)))
        else:
            player.add_experience(int(packet.get("amount", 0)))


@CLIENT_PACKET_DISPATCHER.handler("EntitySpawn")
@CLIENT_PACKET_DISPATCHER.handler("EntityUpdate")
def _handle_entity_update(packet: dict, client: "Client") -> None:
    player = client.client_player
    target_uuid = str(packet.get("uuid", ""))
    if player is not None and target_uuid in {
        str(getattr(player, "uuid", "")),
        str(getattr(client, "server_player_uuid", "")),
    }:
        if "fire_ticks" in packet:
            player.fire_ticks = max(0, int(packet["fire_ticks"]))
        if "has_visual_fire" in packet:
            player.has_visual_fire = bool(packet["has_visual_fire"])
        _apply_sleep_state(packet, client)
        return
    client.client_world.update_entity(packet)


def _apply_sleep_state(packet, client):
    if "sleeping" not in packet:
        return
    player = client.client_player
    was_sleeping = bool(getattr(player, "sleeping", False))
    player.sleeping = bool(packet["sleeping"])
    player.sleeping_bed = packet.get("sleeping_bed")
    chat = getattr(client, "chat_gui", None)
    if player.sleeping:
        if not was_sleeping:
            _stop_local_item_use(player)
            player._sleep_started_at = time.perf_counter()
            if chat is not None:
                chat.open_chat()
        player.x = float(packet.get("x", player.x))
        player.y = float(packet.get("y", player.y))
        player.facing = int(packet.get("facing", player.facing))
        player.z = 0
        player.motion.x = player.motion.y = 0.0
        player._pending_movement = []
        player.sprinting = player.sneaking = False
    elif was_sleeping and chat is not None:
        chat.close_chat()


@CLIENT_PACKET_DISPATCHER.handler("EntityRemove")
def _handle_entity_remove(packet: dict, client: "Client") -> None:
    client.client_world.remove_entity(packet.get("uuid", ""))


@CLIENT_PACKET_DISPATCHER.handler("PortalEffect")
def _handle_portal_effect(packet: dict, client: "Client") -> None:
    player = client.client_player
    if player is None:
        return
    player.portal_effect_duration = max(1, int(packet.get("duration", 80)))
    player.portal_effect_active = packet.get("active", True) is True


@CLIENT_PACKET_DISPATCHER.handler("CommandSuggestions")
def _handle_command_suggestions(packet: dict, client: "Client") -> None:
    client.command_suggestions = packet


@CLIENT_PACKET_DISPATCHER.handler("Title")
def _handle_title(packet: dict, client: "Client") -> None:
    client.title_overlay.receive(packet)


@CLIENT_PACKET_DISPATCHER.handler("ChatMessage")
def _handle_chat_message(packet: dict, client: "Client") -> None:
    text_payload = packet.get("text", "")
    if isinstance(text_payload, dict):
        try:
            text_payload = Text.from_dict(text_payload)
        except (KeyError, TypeError, ValueError):
            logging.warning("Received malformed formatted chat message")
            text_payload = ""
    elif isinstance(text_payload, list):
        try:
            text_payload = Text.from_dict({"text": text_payload})
        except (KeyError, TypeError, ValueError):
            logging.warning("Received malformed formatted chat message")
            text_payload = ""

    color_raw = packet.get("color", [255, 255, 255])
    color = tuple(color_raw) if isinstance(color_raw, list) else color_raw
    client.add_chat_message(text_payload, color)


@CLIENT_PACKET_DISPATCHER.handler("SaveComplete")
def _handle_save_complete(packet: dict, client: "Client") -> None:
    if hasattr(client, "save_complete_event"):
        client.save_complete_event.set()


@CLIENT_PACKET_DISPATCHER.handler("GamemodeUpdate")
def _handle_gamemode_update(packet: dict, client: "Client") -> None:
    if client.client_player is None:
        return
    gamemode_type = get_gamemode_by_id(packet["new_mode"])
    _stop_local_item_use(client.client_player)
    from src.client.GUI.debug_stick import DebugStickGUI
    for gui in tuple(client.render.drawing_GUIs):
        if isinstance(gui, DebugStickGUI):
            client.render.close_gui(gui)
    client.client_player.game_mode = gamemode_type(client.client_player)

    client._install_game_controls()

    if client.loading_screen is not None:
        client.render.show_gui(client.loading_screen)


@CLIENT_PACKET_DISPATCHER.handler("DebugStickState")
def _handle_debug_stick_state(packet: dict, client: "Client") -> None:
    if not getattr(client, "under_dev", False) or not client.in_game:
        return
    from src.client.GUI.debug_stick import DebugStickGUI

    action, session = packet["action"], packet["session"]
    for gui in tuple(client.render.drawing_GUIs):
        if isinstance(gui, DebugStickGUI):
            if action == "open":
                client.render.close_gui(gui)
            elif gui.session == session:
                if action == "close":
                    gui.close(notify=False)
                else:
                    gui.update_fields(packet)
                return
    if action == "open":
        client.render.show_gui(DebugStickGUI(client.render, packet))


@CLIENT_PACKET_DISPATCHER.handler("StructureBuildState")
def _handle_structure_build_state(packet: dict, client: "Client") -> None:
    client.structure_build_mode = packet.get("mode") is True
    bounds = packet.get("bounds")
    if isinstance(bounds, (list, tuple)) and len(bounds) == 4:
        try:
            client.structure_bounds = tuple(int(value) for value in bounds)
        except (TypeError, ValueError):
            client.structure_bounds = None
    else:
        client.structure_bounds = None
    def read_cells(key):
        cells = set()
        for value in packet.get(key, ()):
            if not isinstance(value, (list, tuple)) or len(value) != 3:
                continue
            try:
                cells.add(tuple(int(part) for part in value))
            except (TypeError, ValueError):
                continue
        return cells

    if packet.get("full", True):
        client.structure_void_cells = read_cells("void_cells")
    else:
        client.structure_void_cells.update(read_cells("void_add"))
        client.structure_void_cells.difference_update(read_cells("void_remove"))
    if client.structure_build_mode and client.client_player is not None:
        client.client_player.flyable = True
        client.client_player.flying = True


CLIENT_PACKET_DISPATCHER.validate_handlers()


def encode_packet(obj, obj_type=None, args=None) -> dict:
    """Adapt gameplay objects and validate the serverbound contract once."""
    return encode_payload(_encode_packet_object(obj, obj_type, args), SERVERBOUND)


def _encode_packet_object(obj, obj_type=None, args=None) -> Packet | dict:
    """
    将客户端数据包编码为字典发送至服务器
    """
    if args is None:
        args = []
    if type(obj) == ClientPlayer and obj_type == "PlayerMove":
        return {
            "__class__": "PlayerMove",
            "sequence": obj._movement_sequence,
            **obj._movement_controls,
        }
    elif isinstance(obj, Block) and obj_type == "BreakBlock":
        location: Location = obj.location
        return {
            "__class__": "BreakBlock",
            "x": location.x,
            "y": location.y,
            "z": location.z,
        }
    elif isinstance(obj, Packet):
        return obj
    elif isinstance(obj, dict) and "__class__" in obj:
        # 直传已构建好的数据包（如 ChatMessage）
        return obj
    logging.warning("Unknown packet to encode")
    logging.debug(f"Encoding{type(obj)},{obj_type} packet.")
    return {}
