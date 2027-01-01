# Commented and arranged by ChatGPT
import time
from contextlib import nullcontext
from typing import TYPE_CHECKING

from src.client.GUI.chat import ChatGUI
from src.client.GUI.inventory.backpack import Backpack
from src.client.GUI.inventory.crafting_table import CraftingTable
from src.client.GUI.inventory.creative_inventory import CreativeInventory
from src.client.GUI.inventory.hotbar import HotBar
from src.client.GUI.survival_hud import SurvivalHUD
from src.server.attributes import BLOCKING_SPEED_MODIFIER
from src.server.block_class import Block
from src.server.blocks import AIR, WATER, PairedBlock
from src.server.blocks.shaped_blocks import SLABS
from src.server.blocks.support import SupportedBlock
from src.server.entity import Entity
from src.server.location import Location
from src.server.material_class import create_block_for_placement
from src.server.targeting import INTERACTION_REACH_GRACE
from abc import ABC

if TYPE_CHECKING:
    from src.client.client_player import ClientPlayer


class GameMode(ABC):
    name_id = "null"
    name = "null"
    durability_consumption = True

    def __init__(self, player: "ClientPlayer"):
        self.player = player
        self._item_use_request_active = False
        self._bow_use_started_at: float | None = None
        self.player.interact_range = 5
        self.player.block_interaction_range = 5
        self.update_gui()

    def update_gui(self):
        self.player.client.render.drawing_GUIs.clear()

    def left_click_on_block(self, block: Block):
        pass

    def right_click_on_block(self, block: Block):
        if self._item_use_request_active:
            self._update_local_bow_use()
            self.player.client.sent_packet(
                {"__class__": "PlayerAction", "action": "continue_item_use"}
            )
            return

        target = self.player.choosing_block
        packet = {"__class__": "RightClick"}
        location = getattr(target, "location", None)
        if location is None and isinstance(target, AIR):
            # Compact chunks share one location-less AIR instance.  A void
            # world therefore has no solid block from which placement can
            # inherit coordinates, so materialize a positioned AIR target
            # from the renderer's selected grid cell for this interaction.
            block_x, block_y = self.player.client.render.choosing_position
            target_z = 0 if self.player.fore_place else 1
            location = Location(
                self.player.client.client_world,
                int(block_x),
                int(block_y),
                target_z,
            )
            positioned_air = AIR()
            positioned_air.location = location
            target = positioned_air
        self._item_use_request_active = True
        self._begin_local_bow_use()
        self._begin_local_blocking(target)
        world = self.player.client.client_world
        with getattr(self.player, "_movement_lock", nullcontext()):
            context = None
            if location is not None:
                packet.update(x=int(location.x), y=int(location.y), z=int(location.z))
                packet.update(self._block_selection_input())
                get_context = getattr(self.player.client.render, "get_placement_context", None)
                if callable(get_context):
                    context = get_context(target, self.player)
                if context is not None:
                    packet["context"] = {
                        "hit_face": context.hit_face,
                        "ray_direction": list(context.ray_direction),
                        "target_z": int(context.target_z),
                        "fore_place": bool(context.fore_place),
                    }
            changes = self._placement_prediction(target, context)
            prediction_id = world.predict_blocks(
                changes, movement_sequence=getattr(self.player, "_movement_sequence", 0)
            )
        self._send_block_action(packet, world, prediction_id)

    def _placement_prediction(self, target, context):
        player = self.player
        if (
            getattr(target, "location", None) is None
            or getattr(player, "sleeping", False)
            or getattr(player, "health", 1) <= 0
        ):
            return {}
        stack = player.inventory[player.selected_slot]
        if stack.is_empty() or target.may_handle_right_click(stack.material):
            return {}
        block = create_block_for_placement(stack)
        if block is None:
            return {}
        world = target.location.world
        if isinstance(block, WATER) and world.environment == -1:
            return {}
        location = block.resolve_placement_location(target, player=player, context=context)
        if location is None:
            return {}
        x, y, z = int(location.x), int(location.y), int(location.z)
        if not 0 <= y < world.y_max or not world.is_chunk_loaded(x // 16):
            return {}
        dx = x + 0.5 - (player.x + player.width * 0.5)
        dy = y + 0.5 - (player.y + player.height * 0.5)
        if dx * dx + dy * dy > (player.block_interaction_range + INTERACTION_REACH_GRACE) ** 2:
            return {}
        block = block.get_state_for_placement(
            location, player=player, context=context,
            placement_face=getattr(context, "placement_face", None),
        )
        if block is None:
            return {}
        existing = world.get_block(x, y, z)
        merges_slab = (
            isinstance(block, SLABS) and type(existing) is type(block)
            and block.slab_type == "double" and existing.slab_type != "double"
        )
        if not (existing.replaceable or merges_slab):
            return {}
        if isinstance(block, SupportedBlock) and not block.can_place_at(location):
            return {}
        changes = {(x, y, z): block}
        if isinstance(block, PairedBlock):
            other = block.get_counterpart_location_for(location)
            if not world.get_block(other).replaceable:
                return {}
            changes[(int(other.x), int(other.y), int(other.z))] = block.make_counterpart()
        for (block_x, block_y, block_z), placed in changes.items():
            if int(player.z) == block_z and any(
                box.translated(block_x, block_y).overlaps(
                    player.x, player.y, player.x + player.width, player.y + player.height
                )
                for box in placed.get_collision_box()
            ):
                return {}
        return changes

    def _send_block_action(self, packet, world, prediction_id):
        if prediction_id is not None:
            packet["prediction_id"] = prediction_id
        if not self.player.client.sent_packet(packet) and prediction_id is not None:
            world.finish_block_prediction(prediction_id)

    def _block_selection_input(self):
        render = getattr(self.player.client, "render", None)
        cursor = getattr(render, "hovered_cursor", None)
        if cursor is None:
            return {}
        return {
            "selection": {"cursor": list(cursor), "fore_place": self.player.fore_place}
        }

    def holding_debug_stick(self):
        held = self.player.inventory[self.player.selected_slot]
        return not held.is_empty() and held.material.name_id == "debug_stick"

    def inspect_target(self):
        if self.name_id == "spectator":
            return
        client = self.player.client
        render = client.render
        entity = render.get_hovered_entity(include_non_attackable=True)
        if entity is not None:
            client.sent_packet({
                "__class__": "DebugStickAction", "action": "entity",
                "direction": list(render.get_attack_direction()),
            })
            return
        block = self.player.choosing_block
        if block is not None and block.location is not None and block.block_id != "air":
            location = block.location
            client.sent_packet({
                "__class__": "DebugStickAction", "action": "block",
                "x": int(location.x), "y": int(location.y), "z": int(location.z),
                **self._block_selection_input(),
            })

    def _finish_local_break(self, x, y, z):
        world = self.player.client.client_world
        packet = {
            "__class__": "BreakBlock", "x": x, "y": y, "z": z,
            **self._block_selection_input(),
        }
        with getattr(self.player, "_movement_lock", nullcontext()):
            prediction_id = world.predict_break(
                x, y, z, movement_sequence=getattr(self.player, "_movement_sequence", 0)
            )
        self._send_block_action(packet, world, prediction_id)

    def _can_locally_draw_bow(self) -> bool:
        try:
            stack = self.player.inventory[self.player.selected_slot]
        except (AttributeError, IndexError, TypeError, ValueError):
            return False
        if (
            stack.is_empty()
            or getattr(stack.material, "tool_type", None) != "bow"
        ):
            return False
        if self.name_id == "creative":
            return True
        return any(
            not candidate.is_empty()
            and getattr(candidate.material, "name_id", "") == "arrow"
            for candidate in (
                self.player.equipment.get("offhand"),
                *tuple(self.player.inventory),
            )
            if candidate is not None
        )

    def _begin_local_bow_use(self) -> None:
        if not self._can_locally_draw_bow():
            return
        self.player.using_bow = True
        self.player.bow_draw_ticks = 0
        self._bow_use_started_at = time.perf_counter()

    def _update_local_bow_use(self) -> None:
        if not bool(getattr(self.player, "using_bow", False)):
            return
        self.player.bow_draw_ticks = self.get_bow_draw_ticks()

    def apply_server_bow_state(self, using_bow: bool, draw_ticks: int = 0) -> None:
        using_bow = bool(using_bow)
        draw_ticks = max(0, int(draw_ticks))
        self.player.using_bow = using_bow
        self.player.bow_draw_ticks = draw_ticks
        if using_bow:
            self._bow_use_started_at = time.perf_counter() - draw_ticks / 20.0
        else:
            self._bow_use_started_at = None

    def get_bow_draw_ticks(self) -> int:
        if (
            not bool(getattr(self.player, "using_bow", False))
            or self._bow_use_started_at is None
        ):
            return 0
        return max(0, int((time.perf_counter() - self._bow_use_started_at) * 20.0))

    def get_bow_draw_progress(self) -> float:
        if (
            not bool(getattr(self.player, "using_bow", False))
            or self._bow_use_started_at is None
        ):
            return 0.0
        # Keep camera focus continuous between 20 Hz gameplay ticks. Texture
        # stages and server authority still use integer draw ticks.
        charge = max(0.0, time.perf_counter() - self._bow_use_started_at)
        return min(1.0, (charge * charge + charge * 2.0) / 3.0)

    def _begin_local_blocking(self, target=None) -> None:
        player = self.player
        if getattr(player, "sleeping", False) or getattr(player, "health", 1) <= 0:
            return
        stack = player.inventory[player.selected_slot]
        if stack.is_empty() or getattr(stack.material, "tool_type", None) != "sword":
            return
        if target is None or not target.may_handle_right_click(stack.material):
            self._set_local_blocking(True)

    def _set_local_blocking(self, blocking: bool) -> None:
        if bool(getattr(self.player, "blocking", False)) != blocking:
            self.player.blocking = blocking
            self.reconcile_attribute_predictions()

    def reconcile_attribute_predictions(self) -> None:
        if self.player.blocking:
            self.player.add_attribute_modifier(
                "movement_speed", BLOCKING_SPEED_MODIFIER, replace=True,
            )
        else:
            self.player.remove_attribute_modifier("movement_speed", BLOCKING_SPEED_MODIFIER.id)

    def stop_item_use(self, *, notify_server: bool = True) -> None:
        was_using = self._item_use_request_active
        self._item_use_request_active = False
        self._set_local_blocking(False)
        self.player.using_bow = False
        self.player.bow_draw_ticks = 0
        self._bow_use_started_at = None
        if notify_server and was_using:
            self.player.client.sent_packet(
                {"__class__": "PlayerAction", "action": "stop_item_use"}
            )

    def left_click_on_entity(self, entity: Entity):
        if entity is None or self.player.client.hold_mouse_buttons[0]:
            return
        self._set_local_blocking(False)
        self.player.client.sent_packet(
            {
                "__class__": "AttackEntity",
                "uuid": str(entity.uuid),
                "direction": list(self.player.client.render.get_attack_direction()),
            }
        )

    def right_click_on_entity(self, entity: Entity):
        if entity is None:
            return
        if self._item_use_request_active:
            self._update_local_bow_use()
            self.player.client.sent_packet(
                {"__class__": "PlayerAction", "action": "continue_item_use"}
            )
            return
        self._item_use_request_active = True
        self._begin_local_bow_use()
        self._begin_local_blocking()
        self.player.client.sent_packet(
            {
                "__class__": "InteractEntity",
                "uuid": str(entity.uuid),
            }
        )

    def get_choosing_block(self):
        pass

    def mouse_wheel(self, direction):
        pass

    def select_hotbar_slot(self, slot):
        if self.name_id != "spectator":
            CreativeMode.select_hotbar_slot(self, slot)

    def open_inventory(self):
        pass


class CreativeMode(GameMode):
    name_id = "creative"
    name = "gameMode.creative"
    durability_consumption = False

    def __init__(self, player: "ClientPlayer"):
        super().__init__(player)
        self.player = player
        self.player.interact_range = 5
        self.player.block_interaction_range = 5
        self.player.flyable = True
        self.player.no_physics = False
        self.update_gui()
        self.inv = CreativeInventory(self.player.client.render)
        self.crafting_table = CraftingTable(self.player.client.render)

    def update_gui(self):
        # 确保 ChatGUI 单例存在（首次创建）
        if self.player.client.chat_gui is None:
            self.player.client.chat_gui = ChatGUI(self.player.client.render)
        self.player.client.render.drawing_GUIs = [
            HotBar(self.player.client.render),
            self.player.client.chat_gui,
        ]

    def left_click_on_block(self, block: Block):
        if self.player.client.hold_mouse_buttons[0]:
            return
        held = self.player.inventory[self.player.selected_slot]
        if not held.is_empty() and getattr(held.material, "tool_type", None) == "sword":
            return
        target = self.player.choosing_block
        location = getattr(target, "location", None)
        if location is None:
            return
        block = self.player.client.client_world.get_block(location)
        if block.can_player_break(creative=True):
            self.player.client.sent_packet(
                {
                    "__class__": "PlayerAction",
                    "action": "continue_breaking",
                    "x": location.x,
                    "y": location.y,
                    "z": location.z,
                    **self._block_selection_input(),
                }
            )
            self._finish_local_break(location.x, location.y, location.z)

    def right_click_on_block(self, block: Block):
        super().right_click_on_block(block)

    def get_choosing_block(self):
        render = self.player.client.render
        render.get_hovered_block_position()
        self.player.choosing_block = getattr(render, "hovered_block", None)
        if self.player.choosing_block is None or isinstance(self.player.choosing_block, (AIR, WATER)):
            reset = getattr(self, "reset_breaking", None)
            if callable(reset):
                reset(notify_server=True)

    def mouse_wheel(self, direction):
        # 物品名称必须在渲染循环中持续绘制；直接在事件处理阶段调用
        # render_text() 会在下一帧场景重绘时被覆盖。
        hotbar_slots = min(9, len(self.player.inventory))
        if direction == 0 or hotbar_slots == 0:
            return
        slot_delta = -1 if direction > 0 else 1
        self.select_hotbar_slot((self.player.selected_slot + slot_delta) % hotbar_slots)

    def select_hotbar_slot(self, slot):
        if not 0 <= slot < min(9, len(self.player.inventory)):
            return
        self.stop_item_use(notify_server=True)
        self.player.selected_hotbar_locally = True
        self.player.selected_slot = slot
        self.player.client.sent_packet(
            {
                "__class__": "SelectHotbarSlot",
                "slot": self.player.selected_slot,
            }
        )

        item_stack = self.player.inventory[self.player.selected_slot]
        item_name = "" if item_stack.is_empty() else item_stack.get_name()
        for gui in self.player.client.render.drawing_GUIs:
            if isinstance(gui, HotBar):
                gui.show_item_name(item_name)
                break

    def open_inventory(self):
        if self.inv in self.player.client.render.drawing_GUIs:
            self.player.client.render.close_gui(self.inv)
        else:
            self.player.client.render.show_gui(self.inv)


class SurvivalMode(GameMode):
    name_id = "survival"
    name = "gameMode.survival"

    def __init__(self, player: "ClientPlayer"):
        self.break_target = None
        self.break_progress = 0.0
        self._breaking_request_active = False
        super().__init__(player)
        self.player.flyable = False
        self.player.flying = False
        self.player.no_physics = False
        self.inv = Backpack(self.player.client.render)
        self.crafting_table = CraftingTable(self.player.client.render)

    def update_gui(self):
        if self.player.client.chat_gui is None:
            self.player.client.chat_gui = ChatGUI(self.player.client.render)
        self.player.client.render.drawing_GUIs = [
            SurvivalHUD(self.player.client.render),
            self.player.client.chat_gui,
        ]

    @staticmethod
    def _target_key(block):
        location = getattr(block, "location", None)
        if location is None:
            return None
        return int(location.x), int(location.y), int(location.z), block.block_id

    def reset_breaking(self, *, notify_server: bool = False):
        old_target = self.break_target
        if notify_server and self._breaking_request_active:
            self.player.client.sent_packet(
                {
                    "__class__": "PlayerAction",
                    "action": "abort_breaking",
                }
            )
        self.break_target = None
        self.break_progress = 0.0
        self._breaking_request_active = False
        if old_target is not None:
            miner_uuid = str(
                getattr(self.player.client, "server_player_uuid", None)
                or self.player.uuid
            )
            self.player.client.client_world.update_break_progress(
                {
                    "miner_uuid": miner_uuid,
                    "active": False,
                }
            )

    def _destroy_delta(self, block: Block) -> float:
        hardness = float(getattr(block, "hardness", 1.5))
        if hardness < 0:
            return 0.0
        material = self.player.inventory[self.player.selected_slot].material
        speed = 1.0
        if getattr(material, "tool_type", None) == getattr(
            block, "preferred_tool", None
        ):
            speed = max(0.0, float(getattr(material, "mining_speed", 1.0)))
            speed += self.player.get_attribute_value("mining_efficiency")
        speed *= self.player.get_attribute_value("block_break_speed")
        inside_block = bool(
            self.player._check_collision_at(self.player.x, self.player.y)
        )
        if not inside_block:
            if self.player.in_fluid:
                speed *= self.player.get_attribute_value("submerged_mining_speed")
            if not self.player.on_ground:
                speed /= 5.0
        divisor = 30.0 if block.can_harvest(material) else 100.0
        return 1.0 if hardness == 0 else speed / hardness / divisor

    def _publish_local_break_progress(self) -> None:
        if self.break_target is None:
            return
        x, y, z = self.break_target[:3]
        miner_uuid = str(
            getattr(self.player.client, "server_player_uuid", None) or self.player.uuid
        )
        self.player.client.client_world.update_break_progress(
            {
                "miner_uuid": miner_uuid,
                "x": x,
                "y": y,
                "z": z,
                "progress": self.break_progress,
                "active": True,
            }
        )

    def left_click_on_block(self, block: Block):
        target = self.player.choosing_block
        if target is None:
            self.reset_breaking(notify_server=True)
            return
        if not target.on_left_click(self.player):
            if not target.can_player_break():
                self.reset_breaking(notify_server=True)
                return
            key = self._target_key(target)
            if self.break_target is None or tuple(self.break_target[:3]) != key[:3]:
                self.reset_breaking()
                self.break_target = key
                self.break_progress = 0.0
            self._breaking_request_active = True
            self._set_local_blocking(False)
            self.break_progress = min(
                1.0, self.break_progress + self._destroy_delta(target)
            )
            self.player.client.sent_packet(
                {
                    "__class__": "PlayerAction",
                    "action": "continue_breaking",
                    "x": target.location.x,
                    "y": target.location.y,
                    "z": target.location.z,
                    **self._block_selection_input(),
                }
            )
            self._publish_local_break_progress()
            self.player.skeleton.trigger_swing()
            if self.break_progress < 1.0:
                return

            x, y, z, _block_id = key
            self._finish_local_break(x, y, z)
            self.reset_breaking()

    def right_click_on_block(self, block: Block):
        super().right_click_on_block(block)

    def tick(self):
        if not self.player.client.hold_mouse_buttons[0]:
            self.reset_breaking(notify_server=True)

    def get_choosing_block(self):
        CreativeMode.get_choosing_block(self)

    def mouse_wheel(self, direction):
        CreativeMode.mouse_wheel(self, direction)

    def open_inventory(self):
        if self.inv in self.player.client.render.drawing_GUIs:
            self.player.client.render.close_gui(self.inv)
        else:
            self.player.client.render.show_gui(self.inv)


class SpectatorMode(GameMode):
    """Non-interacting, invulnerable flight mode controlled by the server."""

    name_id = "spectator"
    name = "gameMode.spectator"
    durability_consumption = False

    def __init__(self, player: "ClientPlayer"):
        super().__init__(player)
        self.player.flyable = True
        self.player.flying = True
        self.player.no_physics = True
        self.player.sneaking = False
        self.player.sprinting = False
        self.update_gui()

    def update_gui(self):
        if self.player.client.chat_gui is None:
            self.player.client.chat_gui = ChatGUI(self.player.client.render)
        # Entity teleport selection has not been implemented yet. Keep chat
        # available without exposing an inventory that spectators could edit.
        self.player.client.render.drawing_GUIs = [self.player.client.chat_gui]

    def left_click_on_block(self, block: Block):
        return None

    def right_click_on_block(self, block: Block):
        return None

    def left_click_on_entity(self, entity: Entity):
        return None

    def right_click_on_entity(self, entity: Entity):
        return None

    def get_choosing_block(self):
        self.player.choosing_block = None
        self.player.choosing_entity = None

    def mouse_wheel(self, direction):
        return None

    def open_inventory(self):
        return None


_GAMEMODE_REGISTRY: dict[str, type] = None  # None = 尚未构建


def _build_gamemode_id_cache() -> dict[str, type]:
    cache: dict[str, type] = {}

    def collect(cls):
        for subclass in cls.__subclasses__():
            bid = getattr(subclass, "name_id", None)
            if bid is not None:
                cache[bid] = subclass
            collect(subclass)

    collect(GameMode)
    return cache


def get_gamemode_by_id(gamemode_id: str) -> type:
    global _GAMEMODE_REGISTRY
    if _GAMEMODE_REGISTRY is None:
        _GAMEMODE_REGISTRY = _build_gamemode_id_cache()

    cls = _GAMEMODE_REGISTRY.get(gamemode_id)
    if cls is not None:
        return cls
    raise ValueError(f"Unknown gamemode ID: {gamemode_id}")
