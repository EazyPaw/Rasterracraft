# Commented and arranged by ChatGPT
import math
import uuid
from typing import TYPE_CHECKING

import pygame

from src.client.entity_skeleton import PlayerSkeleton
from src.client.game_mode import (
    CreativeMode,
    SpectatorMode,
    SurvivalMode,
    get_gamemode_by_id,
)
from src.server.damange_type import GENERIC, DamageType
from src.server.entity import Entity
from src.server.experience import experience_to_next_level
from src.server.inventory import Inventory
from src.server.item_class import EmptyItemStack

if TYPE_CHECKING:
    from src.client.client_main import Client
    from src.client.client_world import ClientWorld


class ClientPlayer(Entity):
    world: "ClientWorld"
    HURT_FLASH_TICKS = 10
    _LOOK_HORIZONTAL_EPSILON = 1.0e-6
    _MOVEMENT_DIRECTION_EPSILON = 1.0e-3

    def __init__(self, client: "Client", game_mode: str = "survival"):
        super().__init__(0, 15, client.client_world)
        self.uuid = uuid.UUID("{00000000-0000-0000-0000-000000000000}")
        self.entity_id = "player"
        self.client = client
        self.move_speed = 0.1
        self.damping = 0.91
        self.width = 0.6
        self.height = 1.8
        self.jump_height = 0.42
        self._movement_sequence = 0
        self._pending_movement = []
        self._input_axis = 0
        self._input_descending = False
        self._mouse_turn_requested = False
        self._turn_tap_axis = 0
        self.set_attribute_base_value("waypoint_receive_range", 60_000_000.0)
        self.set_attribute_base_value("waypoint_transmit_range", 60_000_000.0)
        self.max_health = 20
        self.health = self.max_health
        self.food_level = 20
        self.saturation = 5.0
        self.blocking = False
        self.using_bow = False
        self.bow_draw_ticks = 0
        self.sleeping = False
        self.sleeping_bed = None
        self.hurt_time = 0
        self.dead = False
        self.experience = 0
        self.experience_level = 0
        self.experience_total = 0
        self.score = 0
        self.choosing_block = None
        self.choosing_entity = None
        self.flyable = False
        self.inventory = Inventory(36)
        self.equipment = {
            slot: EmptyItemStack()
            for slot in ("offhand", "head", "chest", "legs", "feet")
        }
        self.skeleton = PlayerSkeleton(self)
        self.skeleton.x = self.client.render.SCREEN_WIDTH / 2
        self.skeleton.y = self.client.render.SCREEN_HEIGHT / 2
        self.selected_slot = 0
        try:
            game_mode_type = get_gamemode_by_id(str(game_mode).lower())
        except ValueError:
            game_mode_type = SurvivalMode
        self.game_mode = game_mode_type(self)
        self.fore_place = False
        self.portal_effect_ticks = 0
        self.portal_effect_duration = 80
        self.portal_strength = 0.0
        self.portal_effect_active = False

    @staticmethod
    def _mouse_look_from_screen(
        mouse_position: tuple[float, float],
        eye_position: tuple[float, float],
        previous_facing: int,
    ) -> tuple[int, float]:
        """Return the exact logical facing/look angle from eye to cursor."""
        dx = float(mouse_position[0]) - float(eye_position[0])
        # Pygame screen Y grows downward, while entity/world Y grows upward.
        dy = float(eye_position[1]) - float(mouse_position[1])

        if dx > ClientPlayer._LOOK_HORIZONTAL_EPSILON:
            facing = 1
        elif dx < -ClientPlayer._LOOK_HORIZONTAL_EPSILON:
            facing = 0
        else:
            # A vertical look has no horizontal side; retaining the last side
            # avoids texture flicker while still allowing an exact +/-90 angle.
            facing = 1 if int(previous_facing) == 1 else 0

        direction = 1.0 if facing == 1 else -1.0
        look_angle = math.degrees(math.atan2(dy, max(abs(dx), 1.0e-12)))
        return facing, look_angle * direction

    def update_mouse_look(self) -> None:
        """Make authoritative local look state point at the visible cursor."""
        render = self.client.render
        block_size = float(getattr(render, "block_size", 0.0))
        if block_size <= 0.0:
            return

        player_screen_x, player_screen_y = render.camera.get_player_screen_center(
            (render.SCREEN_WIDTH, render.SCREEN_HEIGHT), block_size
        )
        visual_center_y = float(self.skeleton._visual_center[1])
        eye_height = float(getattr(self, "eye_height", self.height * 0.85))
        eye_screen_y = player_screen_y - (eye_height - visual_center_y) * block_size
        self.facing, self.look_angle = self._mouse_look_from_screen(
            pygame.mouse.get_pos(),
            (player_screen_x, eye_screen_y),
            self.facing,
        )
        buttons = pygame.mouse.get_pressed()
        if (buttons[0] or buttons[2] or getattr(self, "_mouse_turn_requested", False)) and not self.client.game_manager.gameplay_input_blocked():
            self.face_cursor()
        if self._movement_opposes_look(self.motion.x):
            self.sprinting = False

    def _movement_opposes_look(self, horizontal: float) -> bool:
        if abs(horizontal) <= self._MOVEMENT_DIRECTION_EPSILON:
            return False
        return (horizontal > 0.0) != (self.facing == 1)

    def _prepare_horizontal_movement(self, direction: int) -> None:
        self.update_mouse_look()
        if self._movement_opposes_look(float(direction)):
            self.sprinting = False

    def move_right(self):
        self._prepare_horizontal_movement(1)
        self._input_axis = min(1, self._input_axis + 1)

    def move_left(self):
        self._prepare_horizontal_movement(-1)
        self._input_axis = max(-1, self._input_axis - 1)

    def handle_shift(self):
        self._input_descending = True

    def begin_keyboard_turn(self, axis):
        """Capture even a press/release that fits between two 20 Hz input polls."""
        self._turn_tap_axis = axis

    def switch_sprint(self, mode=None):
        self.update_mouse_look()
        requested = not self.sprinting if mode is None else bool(mode)
        if requested and self._movement_opposes_look(self.motion.x):
            self.sprinting = False
            return
        super().switch_sprint(mode)

    def set_creative_slot(
        self,
        slot: int | None,
        item_id: str = "air",
        amount: int = 64,
        nbt=None,
        *,
        target: str = "inventory",
    ) -> None:
        packet = {
            "__class__": "CreativeSetSlot",
            "target": str(target),
            "item": {"id": str(item_id), "amount": int(amount), "nbt": nbt or {}},
        }
        if slot is not None:
            packet["slot"] = int(slot)
        self.client.sent_packet(packet)

    def set_creative_cursor(
        self, item_id: str = "air", amount: int = 64, nbt=None
    ) -> None:
        """Ask the server to create a stack on the creative inventory cursor."""
        self.set_creative_slot(
            None,
            item_id,
            amount,
            nbt,
            target="cursor",
        )

    def clear_creative_inventory(self) -> None:
        """Clear all player inventory and equipment slots while in creative mode."""
        self.client.sent_packet({"__class__": "CreativeClearInventory"})

    def move_update(self):
        self.update_mouse_look()
        self.world.expire_block_predictions()
        if self.dead or self.sleeping or not self.client.can_simulate_player(self):
            self._input_axis = 0
            self._input_descending = False
            self._turn_tap_axis = 0
            self._mouse_turn_requested = False
            self.jumping = False
        if self.dead:
            return
        if self.sleeping:
            self.motion.x = 0
            self.motion.y = 0
            self.sneaking = False
            self.sprinting = False
            return
        if not self.client.can_simulate_player(self):
            self.motion.x = 0
            self.motion.y = 0
            return
        blocked = self.client.game_manager.gameplay_input_blocked()
        keys = pygame.key.get_pressed()
        buttons = pygame.mouse.get_pressed()
        controls = {
            "move_axis": 0 if blocked else self._input_axis,
            "jumping": not blocked and bool(keys[pygame.K_SPACE] or keys[pygame.K_w]),
            "descending": not blocked and self._input_descending,
            "sneaking": not blocked and bool(keys[pygame.K_LSHIFT] or keys[pygame.K_s]),
            "sprinting": self.sprinting, "facing": self.facing,
            "look_angle": self.look_angle, "flying": self.flying,
            "mouse_active": not blocked and bool(buttons[0] or buttons[2] or self._mouse_turn_requested),
            "turn_tap": (self._turn_tap_axis if not blocked and not (keys[pygame.K_a] or keys[pygame.K_d]) else 0),
        }
        self._mouse_turn_requested = False
        self._turn_tap_axis = 0
        self._input_axis = 0
        self._input_descending = False
        self._movement_sequence += 1
        self._movement_controls = controls
        self.apply_movement_input(controls)
        super().move_update()
        self._update_survival_state()
        self._pending_movement.append((self._movement_sequence, controls.copy()))
        self._pending_movement = self._pending_movement[-100:]
        self.client.sent_packet(self, "PlayerMove")

    def reconcile_movement(self, packet):
        if getattr(self, "sleeping", False):
            return
        """Restore the server result, then predict only inputs it has not acknowledged."""
        self.x, self.y = float(packet["x"]), float(packet["y"])
        self.motion.x, self.motion.y = float(packet["motion"]["x"]), float(packet["motion"]["y"])
        self.on_ground = bool(packet["on_ground"])
        self.flying = bool(packet["flying"])
        self.jump_ticks = int(packet["jump_ticks"])
        for name in ("body_facing", "front_view", "turn_target", "turn_ticks"):
            if name in packet:
                setattr(self, name, packet[name])
        self._pending_movement = [(seq, controls) for seq, controls in self._pending_movement
                                  if seq > int(packet["sequence"])]
        for _seq, controls in self._pending_movement:
            self.flying = bool(controls["flying"])
            self.apply_movement_input(controls)
            Entity.move_update(self)

    def _update_survival_state(self):

        if self.portal_effect_active:
            self.portal_strength = min(1.0, self.portal_strength + 0.0125)
        else:
            self.portal_strength = max(0.0, self.portal_strength - 0.05)

        # The client predicts the visible countdown only. Health changes are
        # authoritative on the server and arrive in PlayerHurt packets.
        self.tick_damage_state(apply_fire_damage=False)
        for effect_id, instance in tuple(self.active_effects.items()):
            if instance.duration > 0:
                instance.duration -= 1
                if instance.duration == 0:
                    self.active_effects.pop(effect_id, None)
        if not isinstance(self.game_mode, SurvivalMode):
            return
        if self.food_level <= 6:
            self.sprinting = False
        self._request_nearby_item_pickups()
        self.game_mode.tick()

    def can_take_damage(self, damage_type: type[DamageType] = GENERIC) -> bool:
        return (
            not self.dead
            and not isinstance(self.game_mode, (CreativeMode, SpectatorMode))
            and super().can_take_damage(damage_type)
        )

    def on_damage_applied(
        self,
        actual_damage: float,
        raw_damage: float,
        damage_type: type[DamageType],
        source,
    ) -> None:
        if self.health <= 0:
            self.dead = True
            args = [getattr(self, "name", "Player")]
            if source is not None:
                args.append(getattr(source, "name", str(source)))
            self.client.show_death_screen(
                {
                    "key": f"death.attack.{getattr(damage_type, 'message_id', 'generic')}",
                    "args": args,
                }
            )

    def add_experience(self, amount: int):
        amount = max(0, int(amount))
        self.experience += amount
        self.experience_total += amount
        self.score += amount
        while self.experience >= self.experience_to_next_level():
            self.experience -= self.experience_to_next_level()
            self.experience_level += 1

    def experience_to_next_level(self) -> int:
        return experience_to_next_level(self.experience_level)

    def _request_nearby_item_pickups(self):
        if self.client.client_ticks % 5:
            return
        for entity in self.client.client_world.iter_entities():
            if entity.entity_id != "item":
                continue
            if (
                abs(entity.x - (self.x + self.width / 2)) <= 1.2
                and self.y - 0.5 <= entity.y <= self.y + self.height + 0.7
            ):
                self.client.sent_packet(
                    {"__class__": "PickupItem", "uuid": entity.uuid}
                )
