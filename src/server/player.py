# Commented and arranged by ChatGPT
import math as _math
import random as _random
import struct
from collections import deque
from threading import Lock
from time import monotonic_ns

from src.client.game_mode import SurvivalMode
from src.server.attributes import (
    BLOCKING_SPEED_MODIFIER,
    BOW_DRAWING_SPEED_MODIFIER,
    EATING_SPEED_MODIFIER,
)
from src.server.damange_type import DamageType, FALL, GENERIC, STARVE
from src.server.entity import Entity
from src.server.experience import (
    experience_to_next_level,
    total_experience_for_level,
)
from src.server.game_rules import game_rule_enabled
from src.server.inventory import (
    close_open_inventory_containers,
    Inventory,
    click_inventory_slot,
    place_into_inventory_slot,
    serialize_inventory,
    stack_to_payload,
)
from src.server.item_class import EmptyItemStack, ItemStack
from src.server.location import Location, decide_x_or_loc
from src.server.material_class import Food, create_block_for_placement
from src.server.targeting import INTERACTION_REACH_GRACE
from src.server.particles import ITEM, SPRINT_STEP
from src.server.tags import DamageTag
from src.server.world_class import World


class Player(Entity):
    PING_TIMEOUT_NS = 10_000_000_000
    BREAK_KEEPALIVE_GRACE_TICKS = 20
    BREAK_MAX_PROGRESS_TOLERANCE = 0.25
    BREAK_FINISH_GRACE_TICKS = 6
    MAX_FOOD_LEVEL = 20
    EXHAUSTION_THRESHOLD = 4.0
    NATURAL_REGEN_FOOD_LEVEL = 18
    NATURAL_REGEN_TICKS = 80
    STARVATION_TICKS = 80
    SLEEP_DURATION_TICKS = 100

    MAIN_TOP_LEFT_ORDER = (
        tuple(range(27, 36)) + tuple(range(18, 27)) + tuple(range(9, 18))
    )
    MAIN_BOTTOM_RIGHT_ORDER = (
        tuple(range(17, 8, -1)) + tuple(range(26, 17, -1)) + tuple(range(35, 26, -1))
    )
    HOTBAR_LEFT_ORDER = tuple(range(9))
    HOTBAR_RIGHT_ORDER = tuple(range(8, -1, -1))
    PLAYER_JAVA_RECEIVE_ORDER = HOTBAR_RIGHT_ORDER + MAIN_BOTTOM_RIGHT_ORDER

    sounds = {
        "hurt": "game.player.hurt",
        "fall_big": "game.player.hurt.fall.big",
        "fall_small": "game.player.hurt.fall.small",
        "death": "game.player.die",
    }

    def __init__(self, x, y, world, gamemode=None):
        super().__init__(x, y, world)
        self.world: World = world
        self.entity_id = "player"
        self._movement_inputs = deque()
        self._command_inputs: deque[str] = deque()
        self.loading_regions = []

        self.client_loaded_regions: set[int] = set()
        self.initial_load_complete_sent = False
        self.name = "Player_" + self.uuid.hex[:8]
        self.is_operator = False
        self.ping_ms: float | None = None
        self._ping_sent_ns: int | None = None
        self._ping_lock = Lock()
        self.width = 0.6
        self.height = 1.8
        self.max_health = 20
        self.health = self.max_health
        self.attack_damage = 1.0
        self.block_interaction_range = 5.0
        self.interact_range = 5.0
        self.set_attribute_base_value("waypoint_receive_range", 60_000_000.0)
        self.set_attribute_base_value("waypoint_transmit_range", 60_000_000.0)
        self._equipment_attribute_signature = None
        self.food_level = 20
        self.saturation = 5.0
        self.experience = 0
        self.experience_level = 0
        self.experience_total = 0
        self.enchantment_seed = _random.randrange(-(1 << 31), 1 << 31)
        self.score = 0
        self.take_xp_delay = 0
        self._last_level_up_sound_tick = -100
        self.gamemode = gamemode if gamemode is not None else SurvivalMode
        self.inventory = Inventory(36)
        self.equipment = {
            slot: EmptyItemStack()
            for slot in ("offhand", "head", "chest", "legs", "feet")
        }
        self.crafting_grid = Inventory(9)
        self.crafting_table = None
        self.cursor_stack = EmptyItemStack()
        self.saved_hotbars = [Inventory(9) for _ in range(9)]

        self.open_inventory_containers: dict[str, Inventory] = {}
        self._initialize_inventory()
        self.selected_slot = 0

        self.breaking_target: tuple[int, int, int, str] | None = None
        self.break_progress = 0.0
        self._breaking_ticks = 0
        self._breaking_tool_key = None
        self._last_break_action_tick = -10_000
        self._step_distance = 0.0
        self._next_step_distance = 1
        self.eating = False
        self._eating_slot: int | None = None
        self._eating_material_id: str | None = None
        self._eat_progress = 0
        self._last_eat_action_tick = -10_000
        self.blocking = False
        self._blocking_slot: int | None = None
        self._blocking_material_id: str | None = None
        self._last_block_action_tick = -10_000
        self.using_bow = False
        self.bow_draw_ticks = 0
        self._bow_slot: int | None = None
        self._bow_stack: ItemStack | None = None
        self._bow_draw_started_tick = 0
        self._last_bow_action_tick = -10_000
        self._bow_last_broadcast_stage = -1
        self.sleeping = False
        self.sleep_ticks = 0
        self.sleeping_bed: dict[str, int | str] | None = None
        self.attack_strength_ticker = 20
        self._last_attribute_attack_tick: int | None = None
        self.exhaustion = 0.0
        self.food_tick_timer = 0
        self.fall_distance = 0.0

        self._teleport_id = 0
        self._pending_teleport_id: int | None = None
        # 疾跑粒子节流：避免每帧都生成粒子造成刷屏
        self._sprint_particle_timer: int = 0
        self._last_sprint_particle_x: float | None = None
        self.spawn_point = 0
        self.portal_cooldown = 0
        self.portal_counter = 0
        self.portal_effect_ticks = 0
        self._apply_gamemode_state()

    def _apply_gamemode_state(self) -> None:
        mode = getattr(self.gamemode, "name_id", "survival")
        spectator = mode == "spectator"
        self.no_physics = spectator
        self.attackable = not spectator
        self.blocks_block_placement = not spectator
        if spectator:
            self.flying = True
            self.on_ground = False
            self.in_fluid = False
            self.in_water = False
            self.in_lava = False
            self.fall_distance = 0.0
            self.sneaking = False
            self.sprinting = False
        elif mode != "creative":
            self.flying = False

    def set_gamemode(self, gamemode, *, sync: bool = True) -> None:
        """Apply a server-authoritative mode transition and cancel old actions."""
        self.gamemode = gamemode
        self.clear_breaking()
        self.clear_eating()
        self.clear_blocking()
        self.clear_bow_use()
        if self.sleeping:
            self.stop_sleeping(reposition=True, sync=False)
        self._apply_gamemode_state()

        server = getattr(self.world, "server", None)
        if not sync or server is None or self not in getattr(server, "players", ()):
            return
        server.send_client_socket(self, self, "GamemodeUpdate")
        self._broadcast_action_state()

    def _initialize_inventory(self) -> None:
        from src.server.materials import (
            APPLE,
            BREAD,
            FLINT_AND_STEEL,
            GLOWSTONE,
            SAND,
            WATER,
            get_material_by_id,
        )

        if getattr(self.gamemode, "name_id", "survival") == "creative":
            self.inventory[9] = ItemStack(get_material_by_id("tnt"), 64)
            self.inventory[10] = ItemStack(FLINT_AND_STEEL(), 1)
        else:
            self.inventory[0] = ItemStack(APPLE(), 3)
            self.inventory[1] = ItemStack(BREAD(), 2)

    def give_item_stack(self, stack: ItemStack, *, sync: bool = True) -> int:
        before = max(0, int(stack.amount))
        self.inventory.add_item(stack)
        added = before - max(0, int(stack.amount))
        if added and sync:
            self.sync_inventory()
        return added

    def give_item(
        self, material, amount: int = 1, nbt=None, *, sync: bool = True
    ) -> int:
        if isinstance(material, str):
            from src.server.materials import get_material_by_id

            material = get_material_by_id(material)
        return self.give_item_stack(
            ItemStack(material, max(0, int(amount)), nbt), sync=sync
        )

    def get_equipped_item(self, slot: str) -> ItemStack:
        slot = str(slot).lower().replace("_", "")
        if slot == "mainhand":
            return self.inventory[self.selected_slot]
        if slot not in self.equipment:
            raise ValueError(f"unknown equipment slot: {slot}")
        return self.equipment[slot]

    def set_equipped_item(
        self, slot: str, stack: ItemStack, *, sync: bool = True
    ) -> None:
        slot = str(slot).lower().replace("_", "")
        if slot == "mainhand":
            self.inventory[self.selected_slot] = stack
        elif slot in self.equipment:
            if not self._is_valid_equipment_stack(slot, stack):
                raise ValueError(f"item cannot be equipped in slot: {slot}")
            self.equipment[slot] = stack
        else:
            raise ValueError(f"unknown equipment slot: {slot}")
        self._equipment_attribute_signature = None
        if sync:
            self.sync_inventory()

    @staticmethod
    def _equipment_slot_for_stack(stack: ItemStack) -> str | None:
        if stack is None or stack.is_empty():
            return None
        slot = getattr(stack.material, "equipment_slot", None)
        return str(slot).lower().replace("_", "") if slot is not None else None

    @classmethod
    def _is_valid_equipment_stack(cls, slot: str, stack: ItemStack) -> bool:
        slot = str(slot).lower().replace("_", "")
        if stack is None or stack.is_empty():
            return True
        if slot == "offhand":
            return True
        return cls._equipment_slot_for_stack(stack) == slot

    def inventory_packet(self) -> dict:
        self.refresh_attribute_modifiers()
        crafting_size = self._crafting_menu_size()
        match = self._crafting_match(crafting_size, crafting_size)
        return {
            "__class__": "InventoryUpdate",
            "inventory": serialize_inventory(self.inventory),
            "equipment": {
                slot: stack_to_payload(stack) for slot, stack in self.equipment.items()
            },
            "crafting": serialize_inventory(self.crafting_grid),
            "crafting_size": crafting_size,
            "crafting_result": stack_to_payload(match.result) if match else None,
            "cursor": stack_to_payload(self.cursor_stack),
            "selected_slot": int(self.selected_slot),
            "health": float(self.health),
            "absorption_amount": float(self.absorption_amount),
            "food_level": int(self.food_level),
            "saturation": float(self.saturation),
            "blocking": bool(self.blocking),
            "using_bow": bool(self.using_bow),
            "bow_draw_ticks": max(0, int(self.bow_draw_ticks)),
            "attributes": self.attributes.sync_snapshot(),
            "active_effects": self.status_effects_payload(),
        }

    def sync_inventory(self, *, click_sequence: int | None = None) -> None:
        packet = self.inventory_packet()
        if click_sequence is not None:
            packet["click_sequence"] = click_sequence
        self.world.server.send_client_socket(self, packet, "Forward")

    def effect_packet(self) -> dict:
        self.refresh_attribute_modifiers()
        return {
            "__class__": "EffectUpdate",
            "uuid": str(self.uuid),
            "active_effects": self.status_effects_payload(),
            "health": float(self.health),
            "max_health": float(self.max_health),
            "absorption_amount": float(self.absorption_amount),
            "attributes": self.attributes.sync_snapshot(),
        }

    def sync_effects(self) -> None:
        server = getattr(self.world, "server", None)
        if server is None or self not in getattr(server, "players", ()):
            return
        server.send_client_socket(self, self.effect_packet(), "Forward")
        for observer in tuple(server.players):
            if observer is self or observer.world is not self.world:
                continue
            if observer.is_loading_position(
                int(self.x), int(self.y), getattr(self, "z", 0)
            ):
                server.send_client_socket(observer, self, "EntityUpdate")

    def _on_status_effects_changed(self) -> None:
        self.sync_effects()

    def apply_item_event(self, stack: ItemStack, event: str, *args) -> bool:
        if stack is None or stack.is_empty():
            return False
        material = stack.material
        callback = getattr(material, str(event), None)
        if not callable(callback) or not bool(callback(stack, self, *args)):
            return False
        self._equipment_attribute_signature = None
        self.sync_inventory()
        return True

    def use_held_item(self, *, target=None, context=None) -> bool:
        """Run the selected stack's server-side right-click behavior."""
        if getattr(self.gamemode, "name_id", "survival") == "spectator":
            return False
        selected = max(0, min(len(self.inventory) - 1, int(self.selected_slot)))
        stack = self.inventory[selected]
        if stack.is_empty():
            return False
        callback = getattr(stack.material, "right_click", None)
        if not callable(callback) or not bool(
            callback(stack, self, target=target, context=context)
        ):
            return False
        self._equipment_attribute_signature = None
        self.sync_inventory()
        return True

    def use_with_remainder(self, stack, remainder):
        stack.reduce_amount(1)
        if stack.is_empty():
            self.inventory[self.selected_slot] = remainder
        else:
            self.inventory.insert_stack(remainder)
            if not remainder.is_empty():
                self.drop_item_stack(remainder, pickup_delay=0)

    def _block_item_intersects_entity(self, block, location: Location) -> bool:
        get_shape = getattr(block, "get_collision_box", None)
        shape = get_shape() if callable(get_shape) else None
        if not shape:
            return False
        entities = [self, *getattr(self.world, "entities", {}).values()]
        entities.extend(getattr(self.world.server, "players", ()))
        seen = set()
        for entity in entities:
            if getattr(entity, "world", None) is not self.world:
                continue
            identity = id(entity)
            if identity in seen or getattr(entity, "removed", False):
                continue
            seen.add(identity)
            if not getattr(entity, "blocks_block_placement", True):
                continue
            if int(getattr(entity, "z", 0)) != int(location.z):
                continue
            min_x = float(entity.x)
            min_y = float(entity.y)
            max_x = min_x + float(getattr(entity, "width", 1.0))
            max_y = min_y + float(getattr(entity, "height", 1.0))
            if any(
                box.translated(location.x, location.y).overlaps(
                    min_x, min_y, max_x, max_y
                )
                for box in shape
            ):
                return True
        return False

    def place_block_item(self, stack: ItemStack, target, context=None) -> bool:
        """Resolve and validate block-item placement entirely on the server."""
        target_location = getattr(target, "location", None)
        if (
            stack is None
            or stack.is_empty()
            or target_location is None
            or target_location.world is not self.world
        ):
            return False

        block = create_block_for_placement(stack)
        if block is None:
            return False
        place_location = block.resolve_placement_location(target, player=self, context=context)
        if place_location is None:
            return False
        try:
            x, y, z = (
                int(place_location.x),
                int(place_location.y),
                int(place_location.z),
            )
        except (TypeError, ValueError, OverflowError):
            return False
        if (
            (x, y, z)
            != (place_location.x, place_location.y, place_location.z)
            or not 0 <= y < self.world.attribute.MAX_BUILD_HEIGHT
            or z not in (0, 1)
            or x // 16 not in self.client_loaded_regions
            or not self.world.is_chunk_loaded(x // 16)
            or not self.can_reach_block(x, y, z)
        ):
            return False

        location = Location(self.world, x, y, z)
        get_placement_state = getattr(block, "get_state_for_placement", None)
        if callable(get_placement_state):
            block = get_placement_state(
                location,
                placement_face=getattr(
                    context, "placement_face", getattr(context, "hit_face", None)
                ),
                player=self,
                context=context,
            )
            if block is None:
                return False
        if self._block_item_intersects_entity(block, location):
            return False
        if block.place_at(location) is False:
            return False
        if getattr(self.gamemode, "name_id", "survival") != "creative":
            stack.reduce_amount(1)
        server = getattr(self.world, "server", None)
        if server is not None:
            server.broadcast_sound(
                block.get_place_sound(), x + 0.5, y + 0.5, z, world=self.world
            )
        return True

    def can_reach_block(self, x: int, y: int, z: int) -> bool:
        if self.health <= 0 or z not in (0, 1):
            return False
        if getattr(self.gamemode, "name_id", "survival") == "spectator":
            return False
        center_x = self.x + self.width * 0.5
        center_y = self.y + self.height * 0.5
        dx = x + 0.5 - center_x
        dy = y + 0.5 - center_y
        reach = max(0.0, float(self.block_interaction_range)) + INTERACTION_REACH_GRACE
        return dx * dx + dy * dy <= reach * reach

    def _send_break_progress(self, target, progress: float, active: bool) -> None:
        if target is None:
            return
        x, y, z, _block_id = target
        packet = {
            "__class__": "BlockBreakProgress",
            "miner_uuid": str(self.uuid),
            "x": x,
            "y": y,
            "z": z,
            "progress": max(0.0, min(1.0, float(progress))),
            "active": bool(active),
        }
        for observer in tuple(self.world.server.players):
            if observer.world is self.world and observer.is_loading_position(x, y, z):
                self.world.server.send_client_socket(observer, packet, "Forward")

    def _broadcast_action_state(self) -> None:
        for observer in tuple(self.world.server.players):
            if observer is self or observer.world is not self.world:
                continue
            if observer.is_loading_position(
                int(self.x), int(self.y), getattr(self, "z", 0)
            ):
                self.world.server.send_client_socket(observer, self, "EntityUpdate")

    def _sync_sleeping_state(self) -> None:
        server = getattr(self.world, "server", None)
        if server is None or self not in getattr(server, "players", ()):
            return
        # The local player is normally omitted from entity replication, but
        # sleeping is server-authoritative and must drive its own skeleton too.
        server.send_client_socket(self, self, "EntityUpdate")
        self._broadcast_action_state()

    def _get_sleeping_bed(self):
        state = self.sleeping_bed
        if not isinstance(state, dict):
            return None
        if str(state.get("world")) != str(getattr(self.world, "id_name", "")):
            return None
        try:
            location = Location(
                self.world,
                int(state["x"]),
                int(state["y"]),
                int(state["z"]),
            )
        except (KeyError, TypeError, ValueError, OverflowError):
            return None
        bed = self.world.get_block(location)
        if getattr(bed, "block_id", None) != "bed" or getattr(
            bed, "part", None
        ) != "head":
            return None
        return bed

    def start_sleeping(self, bed) -> bool:
        """Enter the authoritative lying state at a bed's head block."""
        location = getattr(bed, "location", None)
        if self.health <= 0 or location is None or location.world is not self.world:
            return False
        sleeping_bed = {
            "world": str(self.world.id_name),
            "x": int(location.x),
            "y": int(location.y),
            "z": int(location.z),
        }
        if self.sleeping and self.sleeping_bed == sleeping_bed:
            return True
        if self.sleeping:
            self.stop_sleeping(reposition=True)

        # A background bed never moves the player into its depth layer.
        self.z = 0
        sleep_x = float(location.x) + 0.5 - self.width * 0.5
        sleep_y = float(location.y) + 9 / 16
        if self._check_collision_at(sleep_x, sleep_y):
            return False
        self.teleport_to(
            sleep_x,
            sleep_y,
        )
        self.facing = 1 if int(getattr(bed, "facing", 1)) == 1 else 0
        self.sneaking = False
        self.sprinting = False
        self.sleeping = True
        self.sleep_ticks = 0
        self.sleeping_bed = sleeping_bed
        self._sync_sleeping_state()
        return True

    def stop_sleeping(self, *, reposition: bool = True, sync: bool = True) -> None:
        """Leave the bed and, when possible, stand at its safe exit position."""
        if not self.sleeping and self.sleeping_bed is None:
            return
        bed = self._get_sleeping_bed()
        wake_position = (
            bed.get_respawn_position(self)
            if reposition and bed is not None and hasattr(bed, "get_respawn_position")
            else None
        )
        self.sleeping = False
        self.sleep_ticks = 0
        self.sleeping_bed = None
        self.z = 0
        if wake_position is not None:
            wake_x, wake_y, wake_z = wake_position
            self.z = int(wake_z)
            if sync:
                self.teleport_to(wake_x, wake_y)
            else:
                self.x = float(wake_x)
                self.y = float(wake_y)
                self.motion.x = 0.0
                self.motion.y = 0.0
                self.fall_distance = 0.0
        elif sync:
            self._sync_sleeping_state()
        if sync and wake_position is not None:
            self._broadcast_action_state()

    def tick_sleeping(self) -> None:
        if not self.sleeping:
            return
        if self._get_sleeping_bed() is None or self.health <= 0:
            self.stop_sleeping(reposition=False)
            return
        time_of_day = int(self.world.world_time) % 24000
        if (not 12542 <= time_of_day <= 23459
                and getattr(getattr(self.world, "weather", None), "value", "clear") != "thunder"):
            self.stop_sleeping(reposition=True)
            return
        self.motion.x = 0.0
        self.motion.y = 0.0
        self.sprinting = False
        self.sneaking = False
        self.sleep_ticks = min(self.SLEEP_DURATION_TICKS, self.sleep_ticks + 1)

    def clear_breaking(self, *, notify: bool = True) -> None:
        old_target = self.breaking_target
        self.breaking_target = None
        self.break_progress = 0.0
        self._breaking_ticks = 0
        self._breaking_tool_key = None
        if notify and old_target is not None:
            self._send_break_progress(old_target, 0.0, False)

    def can_mine_with_held_item(self) -> bool:
        held = self.inventory[self.selected_slot]
        return not (
            getattr(self.gamemode, "name_id", "survival") == "creative"
            and not held.is_empty()
            and getattr(held.material, "tool_type", None) == "sword"
        )

    def request_breaking(self, x: int, y: int, z: int) -> bool:
        if not self.can_mine_with_held_item():
            self.clear_breaking()
            return False
        if self.eating:
            self.clear_eating(sync=True)
        if self.blocking:
            self.clear_blocking(sync=True)
        if self.using_bow:
            self.clear_bow_use(sync=True)
        world = self.world
        if not (0 <= y < world.attribute.MAX_BUILD_HEIGHT and z in (0, 1)):
            self.clear_breaking()
            return False
        if x // 16 not in self.client_loaded_regions or not world.is_chunk_loaded(
            x // 16
        ):
            self.clear_breaking()
            return False
        if not self.can_reach_block(x, y, z):
            self.clear_breaking()
            return False
        block = world.get_block(x, y, z)
        if (
            not block.can_player_break(self.gamemode.name_id == "creative")
            or getattr(block, "block_id", "air") == "air"
        ):
            self.clear_breaking()
            return False

        if block.on_left_click(self):
            self.clear_breaking()
            return False

        held = self.inventory[self.selected_slot]
        tool_key = (
            getattr(held.material, "name_id", "air"),
            repr(getattr(held, "nbt", {})),
        )
        target = (x, y, z, str(block.block_id))
        if target != self.breaking_target or tool_key != self._breaking_tool_key:
            self.clear_breaking()
            self.breaking_target = target
            self.break_progress = 0.0
            self._breaking_tool_key = tool_key
            self._send_break_progress(target, 0.0, True)
        self._last_break_action_tick = int(getattr(world.server, "server_ticks", 0))
        return True

    def _destroy_delta(self, block) -> float:
        if getattr(self.gamemode, "name_id", "survival") == "creative":
            return 1.0
        hardness = float(getattr(block, "hardness", 1.5))
        if hardness < 0:
            return 0.0
        held = self.inventory[self.selected_slot].material
        speed = 1.0
        if getattr(held, "tool_type", None) == getattr(block, "preferred_tool", None):
            speed = max(0.0, float(getattr(held, "mining_speed", 1.0)))
            speed += self.get_attribute_value("mining_efficiency")
        speed *= self.get_attribute_value("block_break_speed")

        inside_block = bool(self._check_collision_at(self.x, self.y))
        if not inside_block:
            if self._get_fluid_interaction()[0]:
                speed *= self.get_attribute_value("submerged_mining_speed")
            if not self._check_support_at():
                speed /= 5.0
        divisor = 30.0 if block.can_harvest(held) else 100.0
        return 1.0 if hardness == 0 else speed / hardness / divisor

    def tick_breaking(self) -> None:
        target = self.breaking_target
        if target is None:
            return
        if not self.can_mine_with_held_item():
            self.clear_breaking()
            return
        current_tick = int(getattr(self.world.server, "server_ticks", 0))

        if (
            current_tick - self._last_break_action_tick
            > self.BREAK_KEEPALIVE_GRACE_TICKS
        ):
            self.clear_breaking()
            return
        x, y, z, block_id = target
        block = self.world.get_block(x, y, z)
        if (
            getattr(block, "block_id", "air") != block_id
            or not block.can_player_break(self.gamemode.name_id == "creative")
            or not self.can_reach_block(x, y, z)
        ):
            self.clear_breaking()
            return

        destroy_delta = self._destroy_delta(block)
        if (
            self.gamemode.name_id == "survival"
            and self.break_progress < 1.0
            and 0.0 < destroy_delta < 1.0
        ):
            if self._breaking_ticks % 4 == 0:
                # Vanilla plays ongoing hits for the miner alone.
                self.world.server.send_client_socket(self, {
                    "__class__": "SoundEffect",
                    "sound_id": block.get_step_sound(),
                    "x": x + 0.5, "y": y + 0.5, "z": z,
                    "volume": (block.step_sound_volume + 1.0) / 8.0,
                    "pitch": block.step_sound_pitch * 0.5,
                }, "Forward")
            self._breaking_ticks += 1
        self.break_progress = min(1.0, self.break_progress + destroy_delta)
        self._send_break_progress(target, self.break_progress, True)

    def finish_breaking(self, x: int, y: int, z: int) -> bool:
        world = self.world
        if (
            not (0 <= y < world.attribute.MAX_BUILD_HEIGHT)
            or z not in (0, 1)
            or x // 16 not in self.client_loaded_regions
            or not world.is_chunk_loaded(x // 16)
        ):
            self.clear_breaking()
            return False
        target = self.breaking_target
        block = world.get_block(x, y, z)
        held_stack = self.inventory[self.selected_slot]
        current_tool_key = (
            getattr(held_stack.material, "name_id", "air"),
            repr(getattr(held_stack, "nbt", {})),
        )
        valid_target = (
            self.can_mine_with_held_item()
            and target is not None
            and target[:3] == (x, y, z)
            and getattr(block, "block_id", "air") == target[3]
            and block.can_player_break(self.gamemode.name_id == "creative")
            and self.can_reach_block(x, y, z)
            and current_tool_key == self._breaking_tool_key
        )

        destroy_delta = self._destroy_delta(block) if valid_target else 0.0
        progress_tolerance = min(
            self.BREAK_MAX_PROGRESS_TOLERANCE,
            destroy_delta * self.BREAK_FINISH_GRACE_TICKS,
        )
        enough_progress = valid_target and (
            destroy_delta >= 1.0
            or self.break_progress >= 1.0 - progress_tolerance - 1.0e-9
        )
        if not enough_progress:
            self.clear_breaking()
            world.server.send_client_socket(
                self,
                {
                    "__class__": "BlockBreakCorrection",
                    "x": x,
                    "y": y,
                    "z": z,
                    "block_data": block.to_dict(),
                },
                "Forward",
            )
            return False

        mined_block = block
        self.clear_breaking(notify=False)
        world.break_block(x, y, z, tool=held_stack, creative=self.gamemode.name_id == "creative")
        if self.apply_item_event(held_stack, "on_mined_block", mined_block):
            self._broadcast_action_state()
        self.add_exhaustion(0.005)
        self._send_break_progress(target, 0.0, False)
        return True

    def experience_to_next_level(self) -> int:
        return experience_to_next_level(self.experience_level)

    def sync_experience(self) -> None:
        server = getattr(self.world, "server", None)
        if server is None:
            return
        server.send_client_socket(
            self,
            {
                "__class__": "Experience",
                "experience": max(0, int(self.experience)),
                "experience_level": max(0, int(self.experience_level)),
                "experience_total": max(0, int(self.experience_total)),
                "score": max(0, int(self.score)),
            },
            "Forward",
        )

    def _play_level_up_sound(self) -> None:
        current_tick = int(getattr(self.world.server, "server_ticks", 0))
        if current_tick - self._last_level_up_sound_tick < 100:
            return
        self._last_level_up_sound_tick = current_tick
        volume = min(1.0, self.experience_level / 30.0) * 0.75
        self.world.server.broadcast_sound(
            "random.levelup",
            self.x,
            self.y,
            getattr(self, "z", 0),
            volume=volume,
            world=self.world,
        )

    def add_experience(self, amount: int) -> int:
        amount = max(0, int(amount))
        if amount <= 0:
            return 0
        self.experience += amount
        self.experience_total += amount
        self.score += amount
        old_level = self.experience_level
        while self.experience >= self.experience_to_next_level():
            self.experience -= self.experience_to_next_level()
            self.experience_level += 1
            if self.experience_level % 5 == 0:
                self._play_level_up_sound()
        self.sync_experience()
        return self.experience_level - old_level

    def normalize_experience_state(self) -> None:
        self.experience = max(0, int(self.experience))
        self.experience_level = max(0, int(self.experience_level))
        while self.experience >= self.experience_to_next_level():
            self.experience -= self.experience_to_next_level()
            self.experience_level += 1
        minimum_total = (
            total_experience_for_level(self.experience_level) + self.experience
        )
        self.experience_total = max(
            minimum_total, int(getattr(self, "experience_total", minimum_total))
        )
        self.score = max(0, int(getattr(self, "score", self.experience_total)))

    def drop_experience_on_death(self, *, sync: bool = True) -> int:
        amount = min(max(0, int(self.experience_level)) * 7, 100)
        spawner = getattr(self.world, "spawn_experience", None)
        if amount > 0 and callable(spawner):
            spawner(
                self.x + self.width * 0.5,
                self.y + self.height * 0.5,
                getattr(self, "z", 0),
                amount,
            )
        self.experience = 0
        self.experience_level = 0
        self.experience_total = 0
        if sync:
            self.sync_experience()
        return amount

    def request_eating(self, stack: ItemStack | None = None) -> bool:
        if self.breaking_target is not None:
            self.clear_breaking()
        if self.blocking:
            self.clear_blocking()
        held = self.inventory[self.selected_slot]
        if stack is not None and stack is not held:
            self.clear_eating()
            return False
        material_id = getattr(held.material, "name_id", "air")
        food = held.material
        if held.is_empty() or not isinstance(food, Food) or not food.can_consume(self):
            self.clear_eating()
            return False
        if (
            self._eating_slot != self.selected_slot
            or self._eating_material_id != material_id
            or (food.drink and held is not getattr(self, "_drinking_stack", None))
        ):
            self.clear_eating()
            self.eating = True
            self._eating_slot = self.selected_slot
            self._eating_material_id = material_id
            self._drinking_stack = held if food.drink else None
            self._eat_progress = 0
            self.replace_attribute_modifiers(
                "state:eating", (("movement_speed", EATING_SPEED_MODIFIER),)
            )
            self._broadcast_action_state()
        self._last_eat_action_tick = int(getattr(self.world.server, "server_ticks", 0))
        return True

    @staticmethod
    def get_bow_power_for_ticks(draw_ticks: int) -> float:
        charge = max(0.0, float(draw_ticks)) / 20.0
        charge = (charge * charge + charge * 2.0) / 3.0
        return min(1.0, charge)

    def _find_arrow_ammo(self):
        offhand = self.equipment.get("offhand")
        if (
            offhand is not None
            and not offhand.is_empty()
            and getattr(offhand.material, "name_id", "") == "arrow"
        ):
            return "offhand", None, offhand
        for slot, candidate in enumerate(self.inventory):
            if (
                not candidate.is_empty()
                and getattr(candidate.material, "name_id", "") == "arrow"
            ):
                return "inventory", slot, candidate
        return None

    def _held_bow_matches_use_state(self) -> bool:
        if self._bow_slot is None or self._bow_stack is None:
            return False
        if self.selected_slot != self._bow_slot:
            return False
        held = self.inventory[self.selected_slot]
        return (
            held is self._bow_stack
            and not held.is_empty()
            and getattr(held.material, "tool_type", None) == "bow"
        )

    def request_bow_use(self, stack: ItemStack | None = None) -> bool:
        mode = getattr(self.gamemode, "name_id", "survival")
        if self.health <= 0 or mode == "spectator":
            self.clear_bow_use()
            return False
        held = self.inventory[self.selected_slot]
        if (
            (stack is not None and stack is not held)
            or held.is_empty()
            or getattr(held.material, "tool_type", None) != "bow"
            or (mode != "creative" and self._find_arrow_ammo() is None)
        ):
            self.clear_bow_use()
            return False
        self.clear_breaking()
        self.clear_eating()
        self.clear_blocking()
        current_tick = int(getattr(self.world.server, "server_ticks", 0))
        if not self.using_bow or not self._held_bow_matches_use_state():
            self.clear_bow_use()
            self.using_bow = True
            self.bow_draw_ticks = 0
            self._bow_slot = self.selected_slot
            self._bow_stack = held
            self._bow_draw_started_tick = current_tick
            self._bow_last_broadcast_stage = 0
            self.replace_attribute_modifiers(
                "state:using_bow",
                (("movement_speed", BOW_DRAWING_SPEED_MODIFIER),),
            )
            self._broadcast_action_state()
        self._last_bow_action_tick = current_tick
        return True

    def clear_bow_use(self, *, sync: bool = False) -> None:
        was_using = self.using_bow
        self.using_bow = False
        self.bow_draw_ticks = 0
        self._bow_slot = None
        self._bow_stack = None
        self._bow_draw_started_tick = 0
        self._bow_last_broadcast_stage = -1
        self.replace_attribute_modifiers("state:using_bow", ())
        if was_using:
            self._broadcast_action_state()
            if sync:
                self.sync_inventory()

    def release_bow(self) -> bool:
        if not self.using_bow or not self._held_bow_matches_use_state():
            self.clear_bow_use(sync=True)
            return False
        bow_stack = self._bow_stack
        current_tick = int(getattr(self.world.server, "server_ticks", 0))
        draw_ticks = max(
            self.bow_draw_ticks, current_tick - self._bow_draw_started_tick
        )
        mode = getattr(self.gamemode, "name_id", "survival")
        ammo = self._find_arrow_ammo()
        self.clear_bow_use()
        if bow_stack is None or (mode != "creative" and ammo is None):
            self.sync_inventory()
            return False
        power = self.get_bow_power_for_ticks(draw_ticks)
        if power < 0.1:
            self.sync_inventory()
            return False

        from src.server.entities.arrow import Arrow

        power_level = bow_stack.get_enchantment_level("power")
        punch_level = bow_stack.get_enchantment_level("punch")
        has_flame = bow_stack.get_enchantment_level("flame") > 0
        has_infinity = bow_stack.get_enchantment_level("infinity") > 0
        infinite_ammo = mode == "creative" or has_infinity
        base_damage = 2.0
        if power_level > 0:
            base_damage += 0.5 * power_level + 0.5
        projectile = Arrow.from_shooter(
            self,
            speed=power * 3.0,
            inaccuracy=Arrow.default_inaccuracy,
            base_damage=base_damage,
            critical=power >= 1.0,
            punch_level=punch_level,
            flame=has_flame,
            pickup="creative_only" if infinite_ammo else "allowed",
        )
        self.world.spawn_entity(projectile)
        if mode != "creative" and not has_infinity and ammo is not None:
            ammo[2].reduce_amount(1)
        bow_stack.hurt_and_break(1, self)
        self.world.server.broadcast_sound(
            "random.bow",
            self.x + self.width * 0.5,
            self.y + getattr(self, "eye_height", self.height * 0.85),
            getattr(self, "z", 0),
            world=self.world,
        )
        self._equipment_attribute_signature = None
        self.sync_inventory()
        return True

    def tick_bow_use(self) -> None:
        if not self.using_bow:
            return
        current_tick = int(getattr(self.world.server, "server_ticks", 0))
        if (
            current_tick - self._last_bow_action_tick > 2
            or not self._held_bow_matches_use_state()
        ):
            self.clear_bow_use(sync=True)
            return
        self.bow_draw_ticks = max(0, current_tick - self._bow_draw_started_tick)
        if self.bow_draw_ticks < 13:
            stage = 0
        elif self.bow_draw_ticks < 18:
            stage = 1
        else:
            stage = 2
        if stage != self._bow_last_broadcast_stage:
            self._bow_last_broadcast_stage = stage
            self._broadcast_action_state()

    def can_consume_food(self, food: Food) -> bool:
        if self.health <= 0:
            return False
        mode = getattr(self.gamemode, "name_id", "survival")
        if mode == "creative":
            return True
        if mode != "survival":
            return False
        return bool(food.always_edible or self.food_level < self.MAX_FOOD_LEVEL)

    def consume_food(self, food: Food) -> None:
        nutrition = max(0, int(food.food_value))
        saturation_gain = nutrition * max(0.0, float(food.saturation_modifier)) * 2.0
        self.food_level = min(self.MAX_FOOD_LEVEL, self.food_level + nutrition)
        self.saturation = min(
            float(self.food_level),
            max(0.0, self.saturation) + saturation_gain,
        )

        if (
            self.food_level >= self.NATURAL_REGEN_FOOD_LEVEL
            and self.health < self.max_health
            and game_rule_enabled(self.world, "naturalRegeneration")
        ):
            healed = min(2.0, float(self.max_health) - float(self.health))
            self.health += healed
            self.add_exhaustion(6.0 * healed)

    def clear_eating(self, *, sync: bool = False) -> None:
        was_eating = self.eating
        self.eating = False
        self.replace_attribute_modifiers("state:eating", ())
        self._eating_slot = None
        self._eating_material_id = None
        self._drinking_stack = None
        self._eat_progress = 0
        if was_eating:
            self._broadcast_action_state()
            if sync:
                self.sync_inventory()

    def _held_sword_matches_blocking_state(self) -> bool:
        try:
            held = self.inventory[self.selected_slot]
        except (AttributeError, IndexError, TypeError, ValueError):
            return False
        if held.is_empty() or getattr(held.material, "tool_type", None) != "sword":
            return False
        return (
            self.selected_slot == self._blocking_slot
            and getattr(held.material, "name_id", "air")
            == self._blocking_material_id
        )

    def request_blocking(self, stack: ItemStack | None = None) -> bool:
        if self.health <= 0:
            self.clear_blocking()
            return False
        if self.breaking_target is not None:
            self.clear_breaking()
        if self.eating:
            self.clear_eating()
        held = self.inventory[self.selected_slot]
        if (
            (stack is not None and stack is not held)
            or held.is_empty()
            or getattr(held.material, "tool_type", None) != "sword"
        ):
            self.clear_blocking()
            return False

        material_id = getattr(held.material, "name_id", "air")
        if (
            not self.blocking
            or self._blocking_slot != self.selected_slot
            or self._blocking_material_id != material_id
        ):
            self.clear_blocking()
            self.blocking = True
            self._blocking_slot = self.selected_slot
            self._blocking_material_id = material_id
            self.replace_attribute_modifiers(
                "state:blocking", (("movement_speed", BLOCKING_SPEED_MODIFIER),)
            )
            self._broadcast_action_state()
        self._last_block_action_tick = int(
            getattr(self.world.server, "server_ticks", 0)
        )
        return True

    def clear_blocking(self, *, sync: bool = False) -> None:
        was_blocking = self.blocking
        self.blocking = False
        self.replace_attribute_modifiers("state:blocking", ())
        self._blocking_slot = None
        self._blocking_material_id = None
        if was_blocking:
            self._broadcast_action_state()
            if sync:
                self.sync_inventory()

    def tick_blocking(self) -> None:
        if not self.blocking:
            return
        current_tick = int(getattr(self.world.server, "server_ticks", 0))
        if (
            current_tick - self._last_block_action_tick > 2
            or not self._held_sword_matches_blocking_state()
        ):
            self.clear_blocking(sync=True)

    def _mouth_position(self) -> tuple[float, float, int]:
        direction = 1.0 if int(self.facing) == 1 else -1.0
        angle = _math.radians(float(self.look_angle))
        forward = 0.27 * direction
        down = -0.06
        return (
            self.x
            + self.width * 0.5
            + forward * _math.cos(angle)
            - down * _math.sin(angle),
            self.y + 1.55 + forward * _math.sin(angle) + down * _math.cos(angle),
            int(getattr(self, "z", 0)),
        )

    def _spawn_eating_particles(self, material_id: str) -> None:
        mouth_x, mouth_y, z = self._mouth_position()
        direction = 1.0 if int(self.facing) == 1 else -1.0
        self.world.spawn_particle(
            ITEM(
                mouth_x,
                mouth_y,
                z,
                count=3,
                motion=(-0.018 * direction, -0.035),
                data={
                    "item_id": material_id,
                    "position_spread": (0.04, 0.025),
                    "motion_spread": (0.025, 0.018),
                },
            )
        )

    def _play_eating_sound(self, sound_id: str) -> None:
        mouth_x, mouth_y, z = self._mouth_position()
        self.world.server.broadcast_sound(sound_id, mouth_x, mouth_y, z, world=self.world)

    def tick_eating(self) -> None:
        if not self.eating:
            return
        current_tick = int(getattr(self.world.server, "server_ticks", 0))
        if current_tick - self._last_eat_action_tick > 2:
            self.clear_eating(sync=True)
            return
        held = self.inventory[self.selected_slot]
        material_id = getattr(held.material, "name_id", "air")
        food = held.material
        if (
            self.selected_slot != self._eating_slot
            or material_id != self._eating_material_id
            or held.is_empty()
            or not isinstance(food, Food)
            or not food.can_consume(self)
            or (food.drink and held is not self._drinking_stack)
        ):
            self.clear_eating(sync=True)
            return
        self._eat_progress += 1
        if self._eat_progress % 4 == 0:
            if food.drink:
                self._play_eating_sound("random.drink")
            else:
                self._spawn_eating_particles(material_id)
                self._play_eating_sound("random.eat")
        if self._eat_progress < food.consume_duration_ticks:
            return
        if not food.consume(held, self):
            self.clear_eating(sync=True)
            return
        if not food.drink and self.food_level >= self.MAX_FOOD_LEVEL:
            self._play_eating_sound("random.burp")
        self.clear_eating()
        self.sync_inventory()

    def _play_movement_step(self, horizontal_distance: float, vertical_distance: float) -> None:
        if self.flying or self.in_fluid or (self.on_ground and self.sneaking):
            return
        climbable = self.get_climbable_block()
        if climbable is None and not self.on_ground:
            return
        distance = horizontal_distance
        if climbable is not None:
            distance = _math.hypot(distance, vertical_distance)
        if distance <= 0.0:
            return
        self._step_distance += distance * 0.6
        if self._step_distance <= self._next_step_distance:
            return

        block = climbable
        if block is None:
            support = self._supporting_block_position(prefer_center=True)
            if support is None:
                return
            x, y, z = support
            block = self._get_block_at(x, y, z)
            snow = self._get_block_at(x, y + 1, z)
            if getattr(snow, "block_id", None) == "snow":
                block = snow
        self._next_step_distance = int(self._step_distance) + 1
        self.world.server.broadcast_sound(
            block.get_step_sound(), self.x, self.y, getattr(self, "z", 0),
            volume=block.step_sound_volume * 0.15,
            pitch=block.step_sound_pitch, world=self.world,
        )

    def record_server_movement(
        self, previous_y: float, was_on_ground: bool, horizontal_distance: float
    ) -> None:
        distance = max(0.0, float(horizontal_distance))
        self._play_movement_step(distance, self.y - previous_y)
        if self.in_fluid:
            swim_distance = _math.hypot(distance, float(self.y) - float(previous_y))
            self.add_exhaustion(swim_distance * 0.01)
        elif self.sprinting:
            self.add_exhaustion(distance * 0.1)
        if (
            not self.in_fluid
            and not self.flying
            and was_on_ground
            and not self.on_ground
            and self.y > previous_y
        ):
            self.add_exhaustion(0.2 if self.sprinting else 0.05)
        if self.in_water or self.flying or self.is_on_climbable():
            self.fall_distance = 0.0
            return
        if self.in_lava:
            self.fall_distance *= 0.5
        if self.on_ground:
            landing_distance = self.fall_distance
            self.fall_distance = 0.0
            if landing_distance <= 0.0:
                return
            # Entering water on the landing tick clears the accumulated fall.
            self.in_fluid, _, _ = self._get_fluid_interaction()
            if self.in_water:
                return
            impact_velocity = self.motion.y
            # collision_check already applied the block's landing velocity before
            # gravity/drag; only fall effects remain after server simulation.
            position_corrected = self.on_landed(
                landing_distance, impact_velocity, apply_velocity=False
            )
            if position_corrected:
                self.teleport_to(self.x, self.y)
            elif self.motion.y > 0.0 and self.motion.y != impact_velocity:
                self.sync_velocity()
        elif self.y < previous_y:
            # Entity.updateFallState keeps the accumulated distance as a float.
            self.fall_distance = struct.unpack("f", struct.pack(
                "f", self.fall_distance + (previous_y - self.y)
            ))[0]

    def _tick_survival_state(self) -> None:
        if getattr(self.gamemode, "name_id", "survival") != "survival":
            return
        if self.health <= 0:
            return

        state_changed = False

        if self.exhaustion >= self.EXHAUSTION_THRESHOLD:
            self.exhaustion -= self.EXHAUSTION_THRESHOLD
            if self.saturation > 0:
                self.saturation = max(0.0, self.saturation - 1.0)
                state_changed = True
            elif self.food_level > 0:
                self.food_level -= 1
                state_changed = True
        if self.food_level <= 6:
            self.sprinting = False

        if (
            self.food_level >= self.NATURAL_REGEN_FOOD_LEVEL
            and self.health < self.max_health
        ):
            self.food_tick_timer += 1
            if self.food_tick_timer >= self.NATURAL_REGEN_TICKS:
                healed = min(1.0, float(self.max_health) - float(self.health))
                self.health += healed
                self.add_exhaustion(6.0 * healed)
                self.food_tick_timer = 0
                state_changed = True
        elif self.food_level == 0:
            self.food_tick_timer += 1
            if self.food_tick_timer >= self.STARVATION_TICKS:
                self.apply_damage(1, STARVE, source=None)
                self.food_tick_timer = 0
        else:
            self.food_tick_timer = 0
        if state_changed:
            self.sync_inventory()

    def add_exhaustion(self, amount: float) -> None:
        if (
            getattr(self.gamemode, "name_id", "survival") != "survival"
            or self.health <= 0
        ):
            return
        try:
            amount = float(amount)
        except (TypeError, ValueError):
            return
        if amount > 0:
            self.exhaustion = min(40.0, self.exhaustion + amount)

    def tick_server(self) -> None:
        if getattr(self, "_pending_end_entry", None) is not None:
            self._movement_inputs.clear()
            return
        if self._movement_inputs:
            from src.server.server_packets import process_player_inputs

            process_player_inputs(self)
        self.tick_nether_portal()
        self.tick_end_portal()
        if self.portal_cooldown > 0:
            self.portal_cooldown -= 1
        if self.portal_effect_ticks > 0:
            self.portal_effect_ticks -= 1
        self.tick_sleeping()
        self.tick_damage_state()
        if self.in_lava:
            self.lava_hurt()
        if self.tick_status_effects():
            self.sync_effects()
        submerged = self.tick_air_supply()
        bubbles = (max(0, self.air_supply) + 29) // 30 if submerged else None
        if bubbles != getattr(self, "_shown_air_bubbles", None):
            self._shown_air_bubbles = bubbles
            self.world.server.send_client_socket(
                self, {"__class__": "AirSupply", "bubbles": bubbles}, "Forward"
            )
        if self.attack_cooldown_ticks > 0:
            self.attack_cooldown_ticks -= 1
        if self.attack_animation_ticks > 0:
            self.attack_animation_ticks -= 1
        self.attack_strength_ticker += 1
        if self.take_xp_delay > 0:
            self.take_xp_delay -= 1
        self._tick_survival_state()
        self.tick_breaking()
        self.tick_eating()
        self.tick_blocking()
        self.tick_bow_use()
        for container_id, container in tuple(self.open_inventory_containers.items()):
            tick_container = getattr(container, "tick", None)
            if callable(tick_container):
                tick_container()
            owner = getattr(
                container,
                "owner_block",
                getattr(container, "furnace", None),
            )
            if owner is None:
                continue
            if self.get_inventory_container(container_id) is None:
                server = getattr(self.world, "server", None)
                if server is not None:
                    server.send_client_socket(
                        self,
                        {
                            "__class__": getattr(
                                owner,
                                "closed_packet_class",
                                "FurnaceClosed",
                            ),
                            "container": container_id,
                        },
                        "Forward",
                    )
        self._sync_modified_attributes()

    def begin_nether_portal(self, location=None) -> None:
        # Arrival portals hold the travel cooldown until the player leaves.
        # Collision hooks must not restart the visual effect during that time.
        if self.portal_cooldown > 0:
            self.end_nether_portal()
            return
        if getattr(self, "_portal_effect_active", False):
            return
        self._portal_effect_active = True
        self.portal_effect_ticks = 80
        server = getattr(self.world, "server", None)
        if server is not None:
            server.send_client_socket(self, {"__class__": "PortalEffect", "active": True, "duration": 80, "fade_in": 40, "fade_out": 20}, "Forward")

    def tick_nether_portal(self) -> None:
        # Recheck even when stationary: frame destruction and teleports may
        # change contact without a movement packet.
        if self.health > 0 and getattr(self.gamemode, "name_id", "survival") != "spectator":
            layers = (0, 1) if int(getattr(self, "z", 0)) == 0 else (1,)
            for x in range(_math.floor(self.x + 0.001), _math.ceil(self.x + self.width - 0.001)):
                for y in range(_math.floor(self.y + 0.001), _math.ceil(self.y + self.height - 0.001)):
                    for z in layers:
                        block = self.world.get_block(x, y, z)
                        if getattr(block, "block_id", None) == "nether_portal":
                            if self.portal_cooldown > 0:
                                self.portal_cooldown = 10
                                self.portal_counter = 0
                                self.end_nether_portal()
                                return
                            self.begin_nether_portal(block.location)
                            self.portal_counter += 1
                            delay = 1 if getattr(self.gamemode, "name_id", "survival") == "creative" else 80
                            if self.portal_counter >= delay:
                                self.travel_through_nether_portal(block.location)
                            return
        self.portal_counter = max(0, self.portal_counter - 4)
        self.end_nether_portal()

    def end_nether_portal(self) -> None:
        if not getattr(self, "_portal_effect_active", False):
            return
        self._portal_effect_active = False
        server = getattr(self.world, "server", None)
        if server is not None:
            server.send_client_socket(self, {"__class__": "PortalEffect", "active": False}, "Forward")

    def tick_end_portal(self):
        if self.health <= 0 or self.sleeping or self.is_awaiting_teleport_confirmation:
            return
        if int(getattr(self, "z", 0)) != 0:
            return
        for x in range(_math.floor(self.x + 0.001), _math.ceil(self.x + self.width - 0.001)):
            y = _math.floor(self.y + 0.001)
            block = self.world.get_block(x, y, 0)
            if block.block_id == "end_portal" and self.y < y + 0.75:
                self.travel_through_end_portal(block.location)
                return

    def travel_through_end_portal(self, location=None):
        from src.server.end_portal import request_end_entry
        return request_end_entry(self, location)

    def travel_through_nether_portal(self, location=None):
        if self.world.id_name not in {"overworld", "nether"}:
            return False
        destination = self.world.server.worlds.get(
            "overworld" if self.world.id_name == "nether" else "nether")
        if destination is None:
            return False
        from src.server.nether_portal import request_portal_destination
        factor = 8.0 if self.world.id_name == "nether" else 0.125
        arrival = request_portal_destination(destination, self.x * factor, self.y)
        if arrival is None:
            return False
        x, y = arrival
        self.z = 0
        self.portal_counter = 0
        self.portal_cooldown = 10
        self.teleport_to(x, y, destination)
        self.end_nether_portal()
        return True

    def _sync_modified_attributes(self) -> None:
        self.refresh_attribute_modifiers()
        if not self.attributes.take_dirty_syncable():
            return
        server = getattr(self.world, "server", None)
        if server is None or not hasattr(server, "send_client_socket"):
            return
        server.send_client_socket(
            self,
            {
                "__class__": "AttributeUpdate",
                "uuid": str(self.uuid),
                "attributes": self.attributes.sync_snapshot(),
                "max_health": float(self.max_health),
            },
            "Forward",
        )
        for observer in tuple(getattr(server, "players", ())):
            if observer is self or observer.world is not self.world:
                continue
            if observer.is_loading_position(
                int(self.x), int(self.y), getattr(self, "z", 0)
            ):
                server.send_client_socket(observer, self, "EntityUpdate")

    def can_take_damage(self, damage_type: type[DamageType] = GENERIC) -> bool:
        mode = getattr(self.gamemode, "name_id", "survival")
        return mode not in {"creative", "spectator"} and super().can_take_damage(
            damage_type
        )

    def attack(
        self,
        target,
        damage_type: type[DamageType] | None = None,
        amount: float | None = None,
        knockback=None,
    ) -> float:
        current_tick = int(
            getattr(getattr(self.world, "server", None), "server_ticks", 0)
        )
        if self._last_attribute_attack_tick is not None:
            self.attack_strength_ticker = max(
                self.attack_strength_ticker,
                current_tick - self._last_attribute_attack_tick,
            )
        was_sprinting = bool(self.sprinting)
        if amount is None:
            amount = self.get_attack_damage(target)
        if knockback is None:
            knockback = self.get_attack_knockback(
                target, bonus_levels=1.0 if was_sprinting else 0.0
            )
        self.attack_strength_ticker = 0
        self._last_attribute_attack_tick = current_tick
        actual_damage = super().attack(target, damage_type, amount, knockback)
        if actual_damage > 0:
            fire_aspect = self.inventory[self.selected_slot].get_enchantment_level("fire_aspect")
            if fire_aspect:
                target.set_seconds_on_fire(4 * fire_aspect)
            bane = self.inventory[self.selected_slot].get_enchantment_level("bane_of_arthropods")
            if bane and getattr(target, "entity_id", "") in {"spider", "cave_spider", "silverfish", "endermite"}:
                from src.server.status_effects import StatusEffectInstance
                target.add_status_effect(StatusEffectInstance("slowness", 20 + _random.randrange(10 * bane), 3))
            if was_sprinting:
                self.motion.x *= 0.6
                self.sprinting = False
                self.sync_velocity()
            self.add_exhaustion(0.1)
            held = self.inventory[self.selected_slot]
            self.apply_item_event(held, "on_post_hurt_enemy", target)
        return actual_damage

    def sync_velocity(self) -> None:
        server = getattr(self.world, "server", None)
        if server is None:
            return
        server.send_client_socket(
            self,
            {
                "__class__": "PlayerVelocity",
                "motion": {"x": float(self.motion.x), "y": float(self.motion.y)},
                "sprinting": bool(self.sprinting),
            },
            "Forward",
        )

    def get_attack_strength_scale(self, partial_tick: float = 0.0) -> float:
        attack_speed = self.get_attribute_value("attack_speed")
        if attack_speed <= 0.0:
            return 0.0
        recharge_ticks = 20.0 / attack_speed
        return max(
            0.0, min(1.0, (self.attack_strength_ticker + partial_tick) / recharge_ticks)
        )

    def get_attack_damage(self, target=None) -> float:
        damage = super().get_attack_damage(target)
        held = self.inventory[self.selected_slot]
        target_id = getattr(target, "entity_id", "")
        if target_id in {"zombie", "skeleton", "wither_skeleton", "zombie_pigman", "wither"}:
            damage += held.get_enchantment_level("smite") * 2.5
        if target_id in {"spider", "cave_spider", "silverfish", "endermite"}:
            damage += held.get_enchantment_level("bane_of_arthropods") * 2.5
        return damage

    def refresh_attribute_modifiers(self) -> None:
        super().refresh_attribute_modifiers()
        try:
            selected = max(0, min(len(self.inventory) - 1, int(self.selected_slot)))
            equipped = {"mainhand": self.inventory[selected], **self.equipment}
            signature = tuple(
                (
                    slot,
                    getattr(stack.material, "name_id", "air"),
                    repr(getattr(stack, "nbt", {})),
                    int(getattr(stack, "amount", 0)),
                )
                for slot, stack in equipped.items()
            )
        except (AttributeError, IndexError, TypeError, ValueError):
            signature = None
            equipped = {}
        if signature == getattr(self, "_equipment_attribute_signature", None):
            return
        entries = tuple(
            entry
            for slot, stack in equipped.items()
            for entry in stack.get_attribute_modifiers(slot)
        )
        self.attributes.replace_source("equipment", entries)
        self._equipment_attribute_signature = signature

    def modify_damage_for_armor(
        self, damage: float, damage_type: type[DamageType]
    ) -> float:
        if self.blocking and self._held_sword_matches_blocking_state() and not (
            self._damage_type_has_tag(damage_type, DamageTag.BYPASSES_ARMOR)
        ):
            damage *= 0.5
        reduced = super().modify_damage_for_armor(damage, damage_type)
        if not self._damage_type_has_tag(damage_type, DamageTag.BYPASSES_ARMOR):
            durability_damage = max(1, int(float(damage) / 4.0))
            changed = False
            for slot in ("head", "chest", "legs", "feet"):
                stack = self.equipment[slot]
                if stack is None or stack.is_empty():
                    continue
                changed = stack.hurt_and_break(durability_damage, self) or changed
            if changed:
                self._equipment_attribute_signature = None
                self.sync_inventory()

        from src.server.enchantments import reduce_damage_by_armor_enchantments

        return reduce_damage_by_armor_enchantments(
            reduced,
            (self.equipment[slot] for slot in ("head", "chest", "legs", "feet")),
            damage_type,
        )

    def get_hurt_sound(
        self, damage_type: type[DamageType], actual_damage: float
    ) -> str | None:
        if self.health <= 0:
            return None
        if damage_type is FALL:
            return self.get_sound("fall_big" if actual_damage >= 5 else "fall_small")
        return self.get_sound("hurt")

    def on_damage_applied(
        self,
        actual_damage: float,
        raw_damage: float,
        damage_type: type[DamageType],
        source,
    ) -> None:
        if self.sleeping:
            self.stop_sleeping(reposition=True)
        super().on_damage_applied(actual_damage, raw_damage, damage_type, source)
        if self.health <= 0:
            if self.blocking:
                self.clear_blocking(sync=True)
            self.clear_bow_use(sync=True)
        if actual_damage > 0.0:
            self.add_exhaustion(getattr(damage_type, "exhaustion", 0.0))
        server = getattr(self.world, "server", None)
        if server is None:
            return

        self._server_health_lock_until = server.server_ticks + self.hurt_time
        packet = {
            "__class__": "PlayerHurt",
            "health": self.health,
            "absorption_amount": self.absorption_amount,
            "hurt_time": self.hurt_time,
            "last_hurt_damage": self.last_hurt_damage,
            "fire_ticks": max(0, int(self.fire_ticks)),
            "cause": getattr(damage_type, "message_id", "generic"),
            "damage": actual_damage,
            "motion": {"x": self.motion.x, "y": self.motion.y},
        }
        if self.health <= 0:
            packet["death_message"] = {}
            for container in tuple(self.open_inventory_containers.values()):
                close = getattr(container, "close", None)
                if callable(close):
                    close()
            death_score = max(0, int(self.score))
            if self.emit_death_effects():
                if not game_rule_enabled(self.world, "keepInventory"):
                    self._drop_death_inventory()
                    self.drop_experience_on_death(sync=False)
                    self.score = 0
                    self.sync_inventory()
                if game_rule_enabled(self.world, "showDeathMessages"):
                    death_message = self.get_death_message()
                    packet["death_message"] = death_message
                    for recipient in tuple(server.players):
                        server.send_client_socket(recipient, {
                            "__class__": "DeathMessage", "message": death_message,
                        }, "Forward")
            packet["score"] = death_score
        server.send_client_socket(self, packet, "Forward")
        if self.health <= 0:
            self.sync_experience()
        for other in tuple(server.players):
            if other is self or other.world is not self.world:
                continue
            if other.is_loading_position(
                int(self.x), int(self.y), getattr(self, "z", 0)
            ):
                server.send_client_socket(other, self, "EntityUpdate")

    def _drop_death_inventory(self) -> None:
        for inventory in (self.inventory, self.crafting_grid, self.equipment):
            slots = inventory if isinstance(inventory, dict) else range(len(inventory))
            for slot in slots:
                self.drop_item_stack(inventory[slot], speed=0.1, pickup_delay=40)
                inventory[slot] = EmptyItemStack()
        self.drop_item_stack(self.cursor_stack, speed=0.1, pickup_delay=40)
        self.cursor_stack = EmptyItemStack()

    def _click_inventory(self, slot: int, button: int) -> None:
        self._click_container(self.inventory, slot, button)

    def get_inventory_container(self, container_id: str):
        container_id = str(container_id)
        built_in = {
            "inventory": self.inventory,
            "crafting": self.crafting_grid,
            "equipment": self.equipment,
        }.get(container_id)
        if built_in is not None:
            return built_in
        container = self.open_inventory_containers.get(container_id)
        cart = getattr(container, "owner_entity", None)
        if cart is not None and (cart.removed or cart.world is not self.world
                                 or (cart.x-self.x)**2 + (cart.y-self.y)**2 > 64):
            cart.close_for(self)
            return None
        can_use = getattr(container, "can_use", None)
        if callable(can_use) and not can_use():
            container.close()
            return None
        owner = getattr(
            container,
            "owner_block",
            getattr(container, "furnace", None),
        )
        owners = tuple(getattr(container, "owner_blocks", (owner,)))
        locations = tuple(getattr(block, "location", None) for block in owners)
        invalid_owner = owner is not None and (
            any(
                location is None
                or location.world is not self.world
                or self.world.get_block(location) is not block
                for block, location in zip(owners, locations)
            )
            or not any(
                self.can_reach_block(
                    int(location.x),
                    int(location.y),
                    int(location.z),
                )
                for location in locations
                if location is not None
            )
        )
        if invalid_owner:
            close = getattr(container, "close", None)
            if callable(close):
                close()
            self.open_inventory_containers.pop(container_id, None)
            for block in owners:
                viewers = getattr(block, "_viewers", None)
                if viewers is not None:
                    viewers.discard(self)
                    if block.block_id == "trapped_chest":
                        block._update_trapped_power()
            return None
        refresh = getattr(container, "refresh", None)
        if callable(refresh):
            refresh()
        return container

    def register_inventory_container(
        self, container_id: str, container: Inventory
    ) -> None:
        container_id = str(container_id)
        if container_id in {"inventory", "crafting", "equipment"}:
            raise ValueError(f"reserved container id: {container_id}")
        if not isinstance(container, Inventory):
            raise TypeError("containers must inherit Inventory")
        self.open_inventory_containers[container_id] = container

    def unregister_inventory_container(self, container_id: str) -> None:
        self.open_inventory_containers.pop(str(container_id), None)

    def _container_can_place(self, container, slot, stack: ItemStack) -> bool:
        if container is self.equipment:
            return self._is_valid_equipment_stack(str(slot), stack)
        callback = getattr(container, "can_place", None)
        return not callable(callback) or bool(callback(int(slot), stack))

    def _container_can_take(self, container, slot) -> bool:
        callback = getattr(container, "can_take", None)
        return not callable(callback) or bool(callback(int(slot), self))

    @staticmethod
    def _container_changed(container) -> None:
        callback = getattr(container, "on_changed", None)
        if callable(callback):
            callback()

    def _container_taken(self, container, slot, amount: int) -> None:
        callback = getattr(container, "on_take", None)
        if callable(callback) and amount > 0:
            callback(int(slot), int(amount), self)

    def _container_slot_valid(self, container, slot) -> bool:
        if container is None:
            return False
        if isinstance(container, dict):
            return slot in container
        try:
            slot = int(slot)
        except (TypeError, ValueError):
            return False
        size = self._crafting_menu_size() ** 2 if container is self.crafting_grid else len(container)
        return 0 <= slot < size

    @staticmethod
    def _container_get(container, slot) -> ItemStack:
        return container[slot if isinstance(container, dict) else int(slot)]

    @staticmethod
    def _container_set(container, slot, stack: ItemStack) -> None:
        container[slot if isinstance(container, dict) else int(slot)] = stack

    def container_click(
        self, container_id: str, slot, button: int, *, click_sequence: int | None = None
    ) -> None:
        container = self.get_inventory_container(container_id)
        if isinstance(container, Inventory) or container is self.equipment:
            self._click_container(container, slot, int(button))
            if container is self.equipment:
                self._equipment_attribute_signature = None
        if click_sequence is None:
            self.sync_inventory()
        else:
            self.sync_inventory(click_sequence=click_sequence)

    def container_drag(
        self, container_id: str, slots, button: int, *, click_sequence: int | None = None
    ) -> None:
        container = self.get_inventory_container(container_id)
        if isinstance(container, Inventory):
            self._drag_container(container, slots, int(button))
        if click_sequence is None:
            self.sync_inventory()
        else:
            self.sync_inventory(click_sequence=click_sequence)

    def container_swap(
        self,
        source_container_id: str,
        source_slot,
        target_container_id: str,
        target_slot,
    ) -> None:
        source_container_id = str(source_container_id)
        target_container_id = str(target_container_id)
        allowed_target = (
            target_container_id == "inventory"
            and str(target_slot).lstrip("-").isdigit()
            and 0 <= int(target_slot) < 9
        ) or (target_container_id == "equipment" and target_slot == "offhand")
        source = self.get_inventory_container(source_container_id)
        if not isinstance(source, Inventory) or not allowed_target:
            self.sync_inventory()
            return
        target = self.get_inventory_container(target_container_id)
        if not self._container_slot_valid(source, source_slot):
            self.sync_inventory()
            return
        if not self._container_slot_valid(target, target_slot):
            self.sync_inventory()
            return
        source_key = source_slot if isinstance(source, dict) else int(source_slot)
        target_key = target_slot if isinstance(target, dict) else int(target_slot)
        if not self._container_can_take(source, source_key):
            self.sync_inventory()
            return
        if source is target and source_key == target_key:
            self.sync_inventory()
            return
        source_stack = self._container_get(source, source_key)
        target_stack = self._container_get(target, target_key)
        if not self._container_can_place(target, target_key, source_stack):
            self.sync_inventory()
            return
        if not self._container_can_place(source, source_key, target_stack):
            if target_stack.is_empty() and self._container_can_take(source, source_key):
                self._container_set(source, source_key, EmptyItemStack())
                self._container_set(target, target_key, source_stack)
                self._container_taken(source, source_key, source_stack.amount)
                self._container_changed(source)
                self._container_changed(target)
            self.sync_inventory()
            return
        if target_stack.amount > getattr(source, "slot_limit", lambda _slot, stack: stack.max_stack_size)(source_key, target_stack):
            self.sync_inventory()
            return
        self._container_set(source, source_key, target_stack)
        self._container_set(target, target_key, source_stack)
        self._container_taken(source, source_key, source_stack.amount)
        self._container_changed(source)
        if target is not source:
            self._container_changed(target)
        self._equipment_attribute_signature = None
        self.sync_inventory()

    def _quick_move_route(
        self,
        source_container_id: str,
        source_slot: int,
        screen: str,
        crafting_size: int,
    ):
        if screen.startswith("container:"):
            external_id = screen.removeprefix("container:")
            external = self.get_inventory_container(external_id)
            if source_container_id == "inventory" and external is not None:
                if getattr(external, "inventory_quick_move_only", False):
                    slots = self.MAIN_TOP_LEFT_ORDER if source_slot < 9 else self.HOTBAR_LEFT_ORDER
                    return self.inventory, slots
                return external, tuple(range(len(external)))
            if source_container_id == external_id and external is not None:
                return self.inventory, self.PLAYER_JAVA_RECEIVE_ORDER
            return None, ()
        if source_container_id == "crafting":
            return self.inventory, self.PLAYER_JAVA_RECEIVE_ORDER
        if source_container_id != "inventory":
            return None, ()
        if screen == "crafting_table":
            if self._crafting_menu_size() == 3:
                return self.crafting_grid, tuple(range(9))
            return None, ()
        if screen == "inventory":
            stack = self.inventory[source_slot]
            equipment_slot = self._equipment_slot_for_stack(stack)
            if (
                equipment_slot in {"head", "chest", "legs", "feet"}
                and self.equipment[equipment_slot].is_empty()
            ):
                return self.equipment, (equipment_slot,)
            if source_slot < 9:
                return self.inventory, self.MAIN_TOP_LEFT_ORDER
            return self.inventory, self.HOTBAR_LEFT_ORDER
        return None, ()

    def container_quick_move(
        self,
        source_container_id: str,
        source_slot,
        *,
        screen: str = "inventory",
        crafting_size: int = 4,
        all_matching: bool = False,
    ) -> None:
        source_container_id = str(source_container_id)
        screen = str(screen)
        source = self.get_inventory_container(source_container_id)
        if source is self.equipment:
            source_slot = str(source_slot)
            if source_slot not in self.equipment:
                self.sync_inventory()
                return
            reference = self.equipment[source_slot]
            if reference.is_empty():
                self.sync_inventory()
                return
            moved = self.inventory.insert_stack(
                reference, self.PLAYER_JAVA_RECEIVE_ORDER
            )
            if reference.amount <= 0:
                self.equipment[source_slot] = EmptyItemStack()
            if moved:
                self._equipment_attribute_signature = None
            self.sync_inventory()
            return
        try:
            source_slot = int(source_slot)
        except (TypeError, ValueError):
            self.sync_inventory()
            return
        crafting_size = self._crafting_menu_size() ** 2 if source is self.crafting_grid else 0
        if not isinstance(source, Inventory) or not self._container_slot_valid(source, source_slot):
            self.sync_inventory()
            return
        if not self._container_can_take(source, source_slot):
            self._container_changed(source)
            self.sync_inventory()
            return
        reference = source[source_slot]
        if reference.is_empty():
            self.sync_inventory()
            return

        destination, target_slots = self._quick_move_route(
            source_container_id,
            source_slot,
            screen,
            crafting_size,
        )
        if destination is self.equipment:
            target_slot = target_slots[0] if target_slots else None
            if (
                target_slot is None
                or not self.equipment[target_slot].is_empty()
                or not self._is_valid_equipment_stack(target_slot, reference)
            ):
                self.sync_inventory()
                return
            self.equipment[target_slot] = reference
            source[source_slot] = EmptyItemStack()
            self._equipment_attribute_signature = None
            self.sync_inventory()
            return
        if not isinstance(destination, Inventory):
            self.sync_inventory()
            return

        if all_matching and source is destination and screen == "inventory":
            source.consolidate_matching(
                reference,
                source_slots=self.MAIN_TOP_LEFT_ORDER + self.HOTBAR_LEFT_ORDER,
                destination_slots=self.MAIN_TOP_LEFT_ORDER,
            )
        elif all_matching:
            source_slots = (
                self.MAIN_TOP_LEFT_ORDER + self.HOTBAR_LEFT_ORDER
                if source_container_id == "inventory"
                else (
                    tuple(range(min(len(source), max(0, crafting_size))))
                    if source_container_id == "crafting"
                    else tuple(range(len(source)))
                )
            )
            for slot in source_slots:
                if not self._container_can_take(source, slot):
                    continue
                stack = source[slot]
                if stack.is_empty() or not stack.is_stackable_with(
                    reference, require_full_fit=False
                ):
                    continue
                moved = source.transfer_stack_to(
                    slot,
                    destination,
                    target_slots,
                )
                self._container_taken(source, slot, moved)
        else:
            moved = source.transfer_stack_to(source_slot, destination, target_slots)
            self._container_taken(source, source_slot, moved)
        self._container_changed(source)
        if destination is not source:
            self._container_changed(destination)
        self.sync_inventory()

    def _click_container(self, container, slot, button: int) -> None:
        if button not in (1, 3):
            return
        if isinstance(container, dict):
            slot = str(slot)
            if slot not in container:
                return
        else:
            slot = int(slot)
            if not self._container_slot_valid(container, slot):
                return
        if not self._container_can_take(container, slot):
            self._container_changed(container)
            return
        target = container[slot]
        cursor = self.cursor_stack
        if not cursor.is_empty() and not self._container_can_place(container, slot, cursor):
            if not target.is_empty() and target.is_stackable_with(
                cursor, require_full_fit=False
            ):
                amount = min(
                    target.amount if button == 1 else 1,
                    cursor.max_stack_size - cursor.amount,
                )
                if amount > 0:
                    cursor.amount += amount
                    target.amount -= amount
                    if target.amount <= 0:
                        container[slot] = EmptyItemStack()
                    self._container_taken(container, slot, amount)
                    self._container_changed(container)
            return
        result = click_inventory_slot(container, slot, cursor, button)
        if result is None:
            return
        self.cursor_stack, taken = result
        self._container_taken(container, slot, taken)
        self._container_changed(container)

    def inventory_click(self, slot: int, button: int) -> None:
        self._click_inventory(slot, button)
        self.sync_inventory()

    def crafting_click(self, slot: int, button: int) -> None:
        self._click_container(self.crafting_grid, slot, button)
        self.sync_inventory()

    def _crafting_menu_size(self) -> int:
        table = self.crafting_table
        if table is None:
            return 2
        location = table.location
        if (
            location is not None
            and location.world is self.world
            and self.can_reach_block(int(location.x), int(location.y), int(location.z))
            and self.world.get_block(location) is table
        ):
            return 3
        return 0

    def _crafting_match(self, width: int, height: int):
        from src.server.crafting import find_crafting_match

        if width == height and width in (2, 3) and width == self._crafting_menu_size():
            return find_crafting_match(
                list(self.crafting_grid)[: width * height], width, height, world=self.world
            )
        return None

    def crafting_take(self, width: int = 2, height: int = 2) -> None:
        match = self._crafting_match(width, height)
        if match is not None:
            cursor = self.cursor_stack
            if cursor.is_empty():
                self.cursor_stack = match.result
                self._consume_recipe(match)
            elif cursor.is_stackable_with(match.result):
                cursor.amount += match.result.amount
                self._consume_recipe(match)
        self.sync_inventory()

    def _consume_recipe(self, match):
        for index, amount in match.consumption.items():
            ingredient = self.crafting_grid[index]
            remainder = match.remainders.get(index)
            ingredient.reduce_amount(amount)
            if ingredient.is_empty():
                self.crafting_grid[index] = remainder if remainder is not None else EmptyItemStack()
            elif remainder is not None:
                if ingredient.is_stackable_with(remainder):
                    ingredient.amount += remainder.amount
                else:
                    self.give_item_stack(remainder, sync=False)
                    if not remainder.is_empty():
                        self.drop_item_stack(remainder, pickup_delay=40)

    def crafting_quick_take(self, width: int = 2, height: int = 2) -> None:
        slots = self.PLAYER_JAVA_RECEIVE_ORDER
        match = self._crafting_match(width, height)
        first = match
        while match is not None and first is not None:
            result = match.result
            if match.recipe is not first.recipe or not first.result.is_stackable_with(
                result, require_full_fit=False
            ):
                break
            if self.inventory.capacity_for(result, slots) < result.amount:
                break
            moving = Inventory.copy_stack(result)
            if self.inventory.insert_stack(moving, slots) != result.amount:
                break
            self._consume_recipe(match)
            match = self._crafting_match(width, height)
        self.sync_inventory()

    def crafting_close(self) -> None:
        self.crafting_table = None
        for index in range(len(self.crafting_grid)):
            stack = self.crafting_grid[index]
            if stack.is_empty():
                continue
            self.give_item_stack(stack, sync=False)
            if stack.amount > 0:
                self.drop_item_stack(stack, pickup_delay=40)
            self.crafting_grid[index] = EmptyItemStack()
        self.sync_inventory()

    def inventory_drag(self, slots, button: int) -> None:
        self._drag_container(self.inventory, slots, button)
        self.sync_inventory()

    def crafting_drag(self, slots, button: int) -> None:
        self._drag_container(self.crafting_grid, slots, button)
        self.sync_inventory()

    def _drag_container(self, container, slots, button: int) -> None:
        if container is self.inventory:
            if isinstance(slots, list):
                self.cursor_stack = container.distribute_cursor(slots, self.cursor_stack, button)
            return
        valid = []
        for slot in slots if isinstance(slots, list) else []:
            try:
                slot = int(slot)
            except (TypeError, ValueError):
                continue
            if self._container_slot_valid(container, slot) and slot not in valid:
                valid.append(slot)
        if not self.cursor_stack.is_empty() and valid:
            if button == 1:
                each = self.cursor_stack.amount // len(valid)
                for slot in valid:
                    if each:
                        self._place_into_container(container, slot, each)
            elif button == 3:
                for slot in valid:
                    if self.cursor_stack.is_empty():
                        break
                    self._place_into_container(container, slot, 1)

    def _place_into_container(self, container, slot: int, amount: int) -> None:
        remaining = place_into_inventory_slot(container, slot, self.cursor_stack, amount)
        if remaining is not None:
            self.cursor_stack = remaining
            self._container_changed(container)

    def drop_container(
        self,
        container_id: str = "inventory",
        slot=None,
        *,
        cursor: bool = False,
        amount: int | None = None,
        click_sequence: int | None = None,
    ) -> None:
        self._drop_container_item(container_id, slot, cursor=cursor, amount=amount)
        if click_sequence is None:
            self.sync_inventory()
        else:
            self.sync_inventory(click_sequence=click_sequence)

    def _drop_container_item(self, container_id, slot, *, cursor, amount) -> None:
        container = None if cursor else self.get_inventory_container(container_id)
        if not cursor and not isinstance(container, Inventory):
            return
        if cursor:
            stack = self.cursor_stack
        elif self._container_slot_valid(container, slot):
            if not self._container_can_take(container, slot):
                self._container_changed(container)
                return
            stack = self._container_get(container, slot)
        else:
            return
        if stack.is_empty():
            return
        if amount is not None and int(amount) <= 0:
            return
        amount = (
            stack.amount if amount is None else max(1, min(int(amount), stack.amount))
        )
        dropped = Inventory.copy_stack(stack, amount)
        stack.amount -= amount
        if stack.amount <= 0:
            if cursor:
                self.cursor_stack = EmptyItemStack()
            else:
                self._container_set(container, slot, EmptyItemStack())
        if not cursor:
            self._container_taken(container, slot, amount)
            self._container_changed(container)
        self.drop_item_stack(dropped, pickup_delay=40)

    def drop_inventory(
        self, cursor: bool = True, slot: int | None = None, amount: int | None = None
    ) -> None:
        self.drop_container(
            "inventory",
            slot,
            cursor=cursor,
            amount=amount,
        )

    def save_hotbar(self, preset: int) -> None:
        try:
            preset = int(preset)
        except (TypeError, ValueError):
            return
        if (
            getattr(self.gamemode, "name_id", "survival") != "creative"
            or not 0 <= preset < 9
        ):
            self.sync_inventory()
            return
        for slot in range(9):
            self.saved_hotbars[preset][slot] = Inventory.copy_stack(
                self.inventory[slot]
            )
        self.sync_inventory()

    def load_hotbar(self, preset: int) -> None:
        try:
            preset = int(preset)
        except (TypeError, ValueError):
            return
        if (
            getattr(self.gamemode, "name_id", "survival") != "creative"
            or not 0 <= preset < 9
        ):
            self.sync_inventory()
            return
        for slot in range(9):
            self.inventory[slot] = Inventory.copy_stack(
                self.saved_hotbars[preset][slot]
            )
        self.sync_inventory()

    def count_item_stack(self, item_stack: ItemStack) -> int:
        return sum(
            stack.amount
            for stack in self.inventory
            if not stack.is_empty()
            and stack.material == item_stack.material
            and stack.nbt == item_stack.nbt
        )

    def has_item_stack(self, item_stack: ItemStack, amount: int = 1) -> bool:
        return amount >= 0 and self.count_item_stack(item_stack) >= amount

    def remove_item_stack(
        self, item_stack: ItemStack, amount: int = 1, *, sync: bool = True
    ) -> bool:
        try:
            amount = int(amount)
        except (TypeError, ValueError):
            return False
        if amount < 0 or not self.has_item_stack(item_stack, amount):
            return False
        remaining = amount
        for index in range(len(self.inventory)):
            if remaining <= 0:
                break
            slot = self.inventory[index]
            if (
                slot.is_empty()
                or slot.material != item_stack.material
                or slot.nbt != item_stack.nbt
            ):
                continue
            removed = min(remaining, slot.amount)
            slot.amount -= removed
            remaining -= removed
            if slot.amount <= 0:
                self.inventory[index] = EmptyItemStack()
        if sync:
            self.sync_inventory()
        return True

    def discard_inventory_item(self, slot: int, amount: int) -> bool:
        try:
            slot, amount = int(slot), int(amount)
        except (TypeError, ValueError):
            return False
        if not 0 <= slot < len(self.inventory) or amount <= 0:
            return False
        before = self.inventory[slot].amount
        if before <= 0 or self.inventory[slot].is_empty():
            return False
        self.drop_inventory(cursor=False, slot=slot, amount=min(amount, before))
        return True

    def on_moving(self):
        rx = int(self.x // 16)
        for x in range(
            rx - self.world.server.view_distance,
            rx + self.world.server.view_distance + 1,
        ):
            if x not in self.loading_regions and x in self.world.regions:
                self.world.server.send_client_socket(self, self.world.regions[x])
        if self.sprinting:
            self._spawn_sprint_particles()
        else:
            self._last_sprint_particle_x = self.x
            self._sprint_particle_timer = 0

    def _spawn_sprint_particles(self) -> None:
        """疾跑时在脚底生成脚下方块的碎片粒子。

        每 3 帧生成一次（避免粒子过密），方向感知：
        粒子主要向玩家身后散射，模拟跑步扬尘的物理效果。
        玩家原地不动时不生成粒子。
        """
        # 玩家没有水平移动时不生成粒子
        last_x = self._last_sprint_particle_x
        self._last_sprint_particle_x = self.x
        if last_x is None:
            return
        # 粒子只应出现在真正高速疾跑时；按本 tick 的水平位移和状态
        # 过滤掉原地切换疾跑、缓慢起步以及飞行/流体中的移动。
        speed = abs(self.x - last_x)
        if (
            speed < 0.001
            or not self.on_ground
            or self.in_fluid
            or self.flying
            # 客户端移动包只携带位置，不保证服务端 motion 已同步；用相邻
            # 包的位移作为每 tick 速度。0.22 可过滤普通行走的低速阶段。
            or speed < 0.22
        ):
            return

        self._sprint_particle_timer += 1
        if self._sprint_particle_timer % 3 != 0:
            return

        # 获取脚下方块，空气方块不生成粒子
        foot_block_x = _math.floor(self.x + self.width / 2)
        foot_block_y = _math.floor(self.y - 0.05)
        try:
            block_below = self.world.get_block(foot_block_x, foot_block_y, 0)
        except (IndexError, AttributeError, TypeError):
            return
        if block_below is None or getattr(block_below, "block_id", None) == "air":
            return

        # 粒子生成位置：脚底，略微偏向身体中心
        base_x = self.x + self.width / 2
        foot_y = self.y

        # 根据朝向确定身后方向（粒子踢向身后）
        # facing: 0=左(RIGHT), 1=右(LEFT)
        behind_dir = -1.0 if self.facing == 0 else 1.0

        for _ in range(2):
            # 随机偏移：粒子散布在脚底附近
            offset_x = _random.uniform(-0.15, 0.15)
            offset_y = _random.uniform(0.0, 0.1)

            # 水平速度：向身后 + 随机扰动
            vel_x = behind_dir * _random.uniform(0.02, 0.08) + _random.uniform(
                -0.03, 0.03
            )
            vel_y = _random.uniform(0.01, 0.06)  # 轻微上扬

            self.world.spawn_particle(
                SPRINT_STEP(
                    base_x + offset_x,
                    foot_y + offset_y,
                    0,
                    count=1,
                    motion=(vel_x, vel_y),
                    data={"block_id": block_below.block_id},
                )
            )

    def teleport_to(self, x, y, world=None):
        previous_world = self.world
        if self.sleeping:
            self.stop_sleeping(reposition=False, sync=False)
        if world is not None and world is not previous_world:
            close_open_inventory_containers(self)
        self.x = x
        self.y = y
        self._step_distance = 0.0
        self._next_step_distance = 1
        if world:
            self.world = world
        if previous_world is not self.world:
            server = self.world.server
            for observer in tuple(server.players):
                if observer is not self and observer.world is previous_world:
                    server.send_client_socket(observer, self, "EntityRemove")
            self.loading_regions.clear()
            self.client_loaded_regions.clear()
            self.initial_load_complete_sent = False
            center = int(x // 16)
            server.send_client_socket(self, {
                "__class__": "WorldLoadStart", "reset": True,
                "world_id": self.world.id_name,
                "environment": self.world.attribute.ENVIRONMENT,
                "height": self.world.attribute.MAX_BUILD_HEIGHT,
                "regions": list(range(center - server.view_distance, center + server.view_distance + 1)),
            }, "Forward")
            server.send_client_socket(self, self.world.get_weather_packet(), "Forward")
            server.send_client_socket(self, self.world.get_time_packet(), "Forward")
            for observer in tuple(server.players):
                if observer is not self and observer.world is self.world and observer.is_loading_position(int(x), int(y), self.z):
                    server.send_client_socket(observer, self, "EntitySpawn")
        self.motion.x = 0.0
        self.motion.y = 0.0
        self.fall_distance = 0.0
        self.jump_ticks = 0
        self.jumping = False
        self.wall_jumps_used = 0
        self.jump_input_held = False
        self._movement_inputs.clear()
        self._movement_credit = 0
        self._movement_credit_tick = int(getattr(self.world.server, "server_ticks", 0))
        self.clear_breaking()
        self.clear_eating()
        self.clear_blocking()
        self.clear_bow_use()
        self._teleport_id += 1
        self._pending_teleport_id = self._teleport_id
        self.in_fluid = self.in_water = self.in_lava = False
        self._active_fluid_block = None
        self.world.server.send_client_socket(self, self, "Teleport")

    def send_look(self) -> None:
        self.world.server.send_client_socket(
            self, {"__class__": "PlayerLook", "facing": self.facing, "look_angle": self.look_angle}, "Forward"
        )

    def confirm_teleport(self, teleport_id) -> bool:
        try:
            teleport_id = int(teleport_id)
        except (TypeError, ValueError):
            return False
        if teleport_id != self._pending_teleport_id:
            return False
        self._pending_teleport_id = None
        return True

    @property
    def is_awaiting_teleport_confirmation(self) -> bool:
        return self._pending_teleport_id is not None

    def is_loading_position(self, x_loc: int | Location, y=None, z=None) -> bool:
        """
        检测某个位置是否被改玩家加载
        :param x_loc: 可传入 x 坐标或 Location
        :param y: 可不填写
        :param z: 可不填写
        :return:
        """
        x, y, z = decide_x_or_loc(x_loc, y, z)
        rx = int(x // 16)
        return rx in self.loading_regions

    def send_ping_probe(self):
        with self._ping_lock:
            sent_ns = monotonic_ns()
            if self._ping_sent_ns is not None:
                if sent_ns - self._ping_sent_ns < self.PING_TIMEOUT_NS:
                    return
                self.ping_ms = None
            self._ping_sent_ns = sent_ns
        self.world.server.send_client_socket(
            self, {"__class__": "PingProbe", "id": sent_ns}, "Forward"
        )

    def accept_ping_reply(self, probe_id):
        received_ns = monotonic_ns()
        with self._ping_lock:
            if type(probe_id) is not int or probe_id != self._ping_sent_ns:
                return
            elapsed_ns = received_ns - probe_id
            if 0 <= elapsed_ns < self.PING_TIMEOUT_NS:
                self.ping_ms = elapsed_ns / 1_000_000
                self._ping_sent_ns = None

    def __str__(self):
        return self.name

    def get_held_item(self) -> ItemStack:
        """
        获取玩家手持物品
        :return:
        """
        return self.inventory[self.selected_slot]
