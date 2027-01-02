# Commented and arranged by ChatGPT
import ast
import logging
import math
import random
import struct
import uuid
from uuid import UUID

from src.server.damange_type import (
    ARROW,
    DamageType,
    DROWN,
    GENERIC,
    LAVA,
    MOB_ATTACK,
    ON_FIRE,
    PLAYER_ATTACK,
)
from src.server.location import Vector
from src.server.game_rules import game_rule_enabled
from src.server.tags import DamageTag
from src.server.utils import is_safe_value
from src.server.block_collision import EMPTY, coerce_collision_shape
from src.server.attributes import (
    AttributeMap,
    AttributeModifier,
    BLOCKING_SPEED_MODIFIER,
    SPRINTING_SPEED_MODIFIER,
)
from src.server.status_effects import (
    INFINITE_DURATION,
    StatusEffectInstance,
    get_status_effect,
    merge_effect,
)


class Entity:
    entity_id = "null"
    registry_key = None
    summonable = False
    persistent = False
    persists_while_dying = False
    # Zero uses ordinary chunk tracking. Large bosses can opt into a distance.
    tracking_range = 0
    sounds = {}

    blocks_block_placement = True
    attackable = True
    receives_damage = True
    fire_immune = False
    MAX_AIR_SUPPLY = 300
    # Cosmetic flame overlay, independent of ignition and fire damage.
    has_visual_fire = False
    translation_key: str | None = None
    ambient_sound_interval = (160, 360)
    initial_ambient_sound_interval = (80, 220)

    def __init__(self, x, y, world):
        self.uuid = uuid.uuid4()
        self.entity_id = type(self).entity_id
        self.x = x
        self.y = y
        self.world = world
        self.motion = Vector(0, 0)
        self.attributes = AttributeMap(on_dirty=self._on_attribute_dirty)
        self.width = 1
        self.height = 1

        self.move_speed = 0.1
        self.air_acceleration = 0.02
        self.air_friction = 0.91
        self.damping = self.air_friction
        self.gravity = 0.08
        self.drag_vertical = 0.98

        self.fluid_horizontal_drag = 0.65
        self.fluid_vertical_drag = 0.65
        self.jump_height = 0.42
        self.jump_factor = 1.0
        self.speed_factor = 1.0
        self.max_health = 20
        self.health = self.max_health
        self.hurt_time = 0
        self.on_ground = False
        self.horizontal_collision = False
        self.vertical_collision = False
        self.flying = False
        self.no_physics = False
        self.sneaking = False
        self.interact_range = 3.5
        self.facing = 0  # 0: 左边 1: 右边
        self.body_facing = self.facing
        self.front_view = False
        self.turn_target = None
        self.turn_ticks = 0
        self.sprinting = False
        self.removed = False
        self.in_fluid = False
        self.in_water = False
        self.in_lava = False
        self.air_supply = self.MAX_AIR_SUPPLY
        self.fluid_type: str | None = None
        self._active_fluid_block = None
        self.swimming_up = False
        self._jumped_this_tick = False
        self.jump_ticks = 0
        self.jumping = False
        self.wall_jumps_used = 0
        self.jump_input_held = False
        self.fire_ticks = 0
        self.active_effects: dict[str, StatusEffectInstance] = {}
        self.absorption_amount = 0.0
        self._status_effect_ages: dict[str, int] = {}
        self.last_damage_type = None
        self.last_damage_source = None
        self.last_hurt_damage = 0.0
        self.knockback_resistance = 0.0
        self.attack_damage = 1.0
        self.follow_range = 35.0
        self.attack_cooldown_ticks = 0
        self.attack_interval_ticks = 20
        self.attack_animation_ticks = 0
        self.attack_animation_duration = 8
        self.target_uuid: str | None = None
        self.look_angle = 0.0
        self.command_tags: set[str] = set()
        self.no_ai = False
        self.silent = False
        self.persistence_required = False
        self.max_step_height = 0.5
        self.drops = []
        self._death_handled = False
        self._ambient_sound_cooldown = self._new_ambient_sound_delay(initial=True)

    def _on_attribute_dirty(self, instance) -> None:
        if instance.definition.id == "minecraft:max_health" and hasattr(self, "health"):
            self.health = max(0.0, min(float(self.health), instance.value))
        elif instance.definition.id == "minecraft:max_absorption" and hasattr(
            self, "absorption_amount"
        ):
            self.absorption_amount = max(
                0.0, min(float(self.absorption_amount), instance.value)
            )

    def get_status_effect(self, effect_id: str) -> StatusEffectInstance | None:
        effect = get_status_effect(effect_id)
        return self.active_effects.get(effect.id) if effect is not None else None

    def has_status_effect(self, effect_id: str) -> bool:
        return self.get_status_effect(effect_id) is not None

    def status_effects_payload(self) -> list[dict]:
        return [
            instance.to_dict(include_hidden=False)
            for instance in self.active_effects.values()
        ]

    def _replace_status_effect_modifiers(
        self, effect_id: str, instance: StatusEffectInstance | None
    ) -> None:
        effect = get_status_effect(effect_id)
        entries = (
            ()
            if effect is None or instance is None
            else effect.attribute_modifiers(instance.amplifier)
        )
        self.attributes.replace_source(f"status_effect:{effect_id}", entries)
        if effect_id == "absorption":
            maximum = self.get_attribute_value("max_absorption")
            self.absorption_amount = max(
                0.0, min(float(self.absorption_amount), maximum)
            )

    def add_status_effect(self, instance: StatusEffectInstance) -> bool:
        effect = get_status_effect(instance.effect_id)
        if effect is None or instance.duration == 0:
            return False
        incoming = instance.copy(effect_id=effect.id)
        current = self.active_effects.get(effect.id)
        old_amplifier = current.amplifier if current is not None else None
        if current is None:
            merged, changed = incoming, True
        else:
            merged, changed = merge_effect(current, incoming)
        if not changed:
            return False
        self.active_effects[effect.id] = merged
        self._status_effect_ages.setdefault(effect.id, 0)
        if old_amplifier != merged.amplifier:
            self._replace_status_effect_modifiers(effect.id, merged)
            self._status_effect_ages[effect.id] = 0
            if effect.id == "absorption":
                self.absorption_amount = self.get_attribute_value("max_absorption")
        self._on_status_effects_changed()
        return True

    def remove_status_effect(self, effect_id: str) -> bool:
        effect = get_status_effect(effect_id)
        if effect is None or self.active_effects.pop(effect.id, None) is None:
            return False
        self._status_effect_ages.pop(effect.id, None)
        self._replace_status_effect_modifiers(effect.id, None)
        self._on_status_effects_changed()
        return True

    def clear_status_effects(self) -> int:
        effect_ids = tuple(self.active_effects)
        if not effect_ids:
            return 0
        for effect_id in effect_ids:
            self.active_effects.pop(effect_id, None)
            self._replace_status_effect_modifiers(effect_id, None)
        self._status_effect_ages.clear()
        self._on_status_effects_changed()
        return len(effect_ids)

    def _on_status_effects_changed(self) -> None:
        pass

    @staticmethod
    def _tick_hidden_effects(instance: StatusEffectInstance | None) -> None:
        while instance is not None:
            if instance.duration > 0:
                instance.duration -= 1
            instance = instance.hidden_effect

    def _apply_periodic_status_effect(
        self, instance: StatusEffectInstance, age: int
    ) -> bool:
        effect_id = instance.effect_id
        amplifier = instance.amplifier
        duration = instance.duration
        intervals = {
            "regeneration": max(1, 50 >> amplifier),
            "poison": max(1, 25 >> amplifier),
            "wither": max(1, 40 >> amplifier),
        }
        interval = intervals.get(effect_id)
        due = interval is not None and (
            (duration != INFINITE_DURATION and duration % interval == 0)
            or (duration == INFINITE_DURATION and age % interval == 0)
        )
        if effect_id == "hunger":
            add_exhaustion = getattr(self, "add_exhaustion", None)
            if callable(add_exhaustion):
                add_exhaustion(0.005 * (amplifier + 1))
            return False
        if not due:
            return False
        old_health = float(self.health)
        if effect_id == "regeneration" and self.health < self.max_health:
            self.health = min(float(self.max_health), float(self.health) + 1.0)
        elif effect_id == "poison" and self.health > 1.0:
            from src.server.damange_type import MAGIC

            self.apply_damage(min(1.0, float(self.health) - 1.0), MAGIC)
        elif effect_id == "wither" and self.health > 0.0:
            from src.server.damange_type import WITHER

            self.apply_damage(1.0, WITHER)
        return float(self.health) != old_health

    def tick_status_effects(self) -> bool:
        health_changed = False
        visible_changed = False
        for effect_id, instance in tuple(self.active_effects.items()):
            age = self._status_effect_ages.get(effect_id, 0)
            health_changed = (
                self._apply_periodic_status_effect(instance, age) or health_changed
            )
            self._status_effect_ages[effect_id] = age + 1
            self._tick_hidden_effects(instance.hidden_effect)
            if instance.duration > 0:
                instance.duration -= 1
            if instance.duration == 0:
                promoted = instance.hidden_effect
                while promoted is not None and promoted.duration == 0:
                    promoted = promoted.hidden_effect
                if promoted is None:
                    self.active_effects.pop(effect_id, None)
                    self._status_effect_ages.pop(effect_id, None)
                    self._replace_status_effect_modifiers(effect_id, None)
                else:
                    self.active_effects[effect_id] = promoted
                    self._status_effect_ages[effect_id] = 0
                    self._replace_status_effect_modifiers(effect_id, promoted)
                visible_changed = True
        if visible_changed:
            self._on_status_effects_changed()
        self._spawn_status_effect_particle()
        return health_changed

    def _spawn_status_effect_particle(self) -> None:
        visible = [
            instance
            for instance in self.active_effects.values()
            if instance.show_particles
        ]
        if not visible:
            return
        age = max(
            (
                self._status_effect_ages.get(instance.effect_id, 0)
                for instance in visible
            ),
            default=0,
        )
        ambient = all(instance.ambient for instance in visible)
        if age % (20 if ambient else 10):
            return
        colored = [
            (definition.color, instance.amplifier + 1)
            for instance in visible
            if (definition := get_status_effect(instance.effect_id)) is not None
        ]
        total_weight = sum(weight for _color, weight in colored)
        if not total_weight:
            return
        red = (
            sum(((color >> 16) & 255) * weight for color, weight in colored)
            // total_weight
        )
        green = (
            sum(((color >> 8) & 255) * weight for color, weight in colored)
            // total_weight
        )
        blue = (
            sum((color & 255) * weight for color, weight in colored)
            // total_weight
        )
        from src.server.particles import MOB_EFFECT

        spawner = getattr(self.world, "spawn_particle", None)
        if callable(spawner):
            spawner(
                MOB_EFFECT(
                    self.x + self.width * 0.5,
                    self.y + self.height * 0.5,
                    getattr(self, "z", 0),
                    motion=(0.0, 0.012),
                    data={
                        "color": (red << 16) | (green << 8) | blue,
                        "ambient": ambient,
                        "position_spread": (self.width * 0.45, self.height * 0.45),
                        "motion_spread": (0.006, 0.008),
                    },
                )
            )

    def restore_status_effects(self, payload) -> None:
        self.clear_status_effects()
        if not isinstance(payload, list):
            return
        for entry in payload:
            if not isinstance(entry, dict):
                continue
            try:
                instance = StatusEffectInstance.from_dict(entry)
            except (TypeError, ValueError):
                continue
            effect = get_status_effect(instance.effect_id)
            if effect is None or instance.duration == 0:
                continue
            self.active_effects[effect.id] = instance
            self._status_effect_ages[effect.id] = 0
            self._replace_status_effect_modifiers(effect.id, instance)
        self._on_status_effects_changed()

    def refresh_attribute_modifiers(self) -> None:
        sprinting = bool(getattr(self, "sprinting", False))
        if sprinting == getattr(self, "_sprinting_attribute_state", None):
            return
        entries = (("movement_speed", SPRINTING_SPEED_MODIFIER),) if sprinting else ()
        self.attributes.replace_source("state:sprinting", entries)
        self._sprinting_attribute_state = sprinting

    def get_attribute_instance(self, attribute_id: str):
        self.refresh_attribute_modifiers()
        return self.attributes.get_instance(attribute_id)

    def get_attribute_value(self, attribute_id: str) -> float:
        self.refresh_attribute_modifiers()
        return self.attributes.get_value(attribute_id)

    def get_attribute_base_value(self, attribute_id: str) -> float:
        return self.attributes.get_base_value(attribute_id)

    def set_attribute_base_value(self, attribute_id: str, value: float) -> None:
        self.attributes.set_base_value(attribute_id, value)

    def add_attribute_modifier(
        self,
        attribute_id: str,
        modifier: AttributeModifier,
        *,
        permanent: bool = False,
        source: str | None = None,
        replace: bool = False,
    ) -> None:
        self.attributes.add_modifier(
            attribute_id,
            modifier,
            permanent=permanent,
            source=source,
            replace=replace,
        )

    def remove_attribute_modifier(self, attribute_id: str, modifier_id: str) -> bool:
        return self.attributes.remove_modifier(attribute_id, modifier_id)

    def replace_attribute_modifiers(self, source: str, entries) -> None:
        self.attributes.replace_source(source, entries)

    @property
    def max_health(self) -> float:
        return self.get_attribute_value("max_health")

    @max_health.setter
    def max_health(self, value: float) -> None:
        self.set_attribute_base_value("max_health", value)

    @property
    def scale(self) -> float:
        return self.get_attribute_value("scale")

    @scale.setter
    def scale(self, value: float) -> None:
        self.set_attribute_base_value("scale", value)

    @property
    def width(self) -> float:
        return float(getattr(self, "_base_width", 1.0)) * self.scale

    @width.setter
    def width(self, value: float) -> None:
        scale = self.scale
        self._base_width = float(value) / scale if scale else float(value)

    @property
    def height(self) -> float:
        return float(getattr(self, "_base_height", 1.0)) * self.scale

    @height.setter
    def height(self, value: float) -> None:
        scale = self.scale
        self._base_height = float(value) / scale if scale else float(value)

    @property
    def move_speed(self) -> float:
        return self.get_attribute_value("movement_speed")

    @move_speed.setter
    def move_speed(self, value: float) -> None:
        self.set_attribute_base_value("movement_speed", value)

    @property
    def gravity(self) -> float:
        return self.get_attribute_value("gravity")

    @gravity.setter
    def gravity(self, value: float) -> None:
        self.set_attribute_base_value("gravity", value)

    @property
    def jump_height(self) -> float:
        return self.get_attribute_value("jump_strength")

    @jump_height.setter
    def jump_height(self, value: float) -> None:
        self.set_attribute_base_value("jump_strength", value)

    @property
    def max_step_height(self) -> float:
        return self.get_attribute_value("step_height")

    @max_step_height.setter
    def max_step_height(self, value: float) -> None:
        self.set_attribute_base_value("step_height", value)

    @property
    def knockback_resistance(self) -> float:
        return self.get_attribute_value("knockback_resistance")

    @knockback_resistance.setter
    def knockback_resistance(self, value: float) -> None:
        self.set_attribute_base_value("knockback_resistance", value)

    @property
    def follow_range(self) -> float:
        return self.get_attribute_value("follow_range")

    @follow_range.setter
    def follow_range(self, value: float) -> None:
        self.set_attribute_base_value("follow_range", value)

    @property
    def interact_range(self) -> float:
        return self.get_attribute_value("entity_interaction_range")

    @interact_range.setter
    def interact_range(self, value: float) -> None:
        self.set_attribute_base_value("entity_interaction_range", value)

    @property
    def block_interaction_range(self) -> float:
        return self.get_attribute_value("block_interaction_range")

    @block_interaction_range.setter
    def block_interaction_range(self, value: float) -> None:
        self.set_attribute_base_value("block_interaction_range", value)

    @property
    def tempt_range(self) -> float:
        return self.get_attribute_value("tempt_range")

    @tempt_range.setter
    def tempt_range(self, value: float) -> None:
        self.set_attribute_base_value("tempt_range", value)

    def teleport_to(self, x, y, world=None):
        self.x = x
        self.y = y
        if world:
            self.world = world

    def get_safe_attributes(self):
        """
        获取当前实例的所有安全属性，返回一个字典。
        """
        safe_data = {}
        # 使用 vars(self) 获取实例变量（适用于普通类，不处理 __slots__）
        for key, value in vars(self).items():
            if is_safe_value(value):
                safe_data[key] = value
        return safe_data

    def parse_nbt(self) -> str:
        nbt = self.get_safe_attributes()
        return str(nbt)

    def is_tracked_by(self, player) -> bool:
        if player.world is not self.world:
            return False
        if self.tracking_range:
            return abs(player.x + player.width / 2 - self.x - self.width / 2) <= self.tracking_range
        return player.is_loading_position(math.floor(self.x), math.floor(self.y), getattr(self, "z", 0))

    def to_entity_data(self) -> dict:
        self.refresh_attribute_modifiers()
        data = {
            "uuid": str(self.uuid),
            "entity_id": self.entity_id,
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
            "motion": {"x": self.motion.x, "y": self.motion.y},
            "facing": self.facing,
            "sneaking": self.sneaking,
            "sprinting": self.sprinting,
            "on_ground": self.on_ground,
            "health": self.health,
            "max_health": self.max_health,
            "absorption_amount": self.absorption_amount,
            "active_effects": self.status_effects_payload(),
            "attributes": self.attributes.sync_snapshot(),
            "hurt_time": self.hurt_time,
            "aggressive": self.get_target() is not None,
            "look_angle": self.look_angle,
            "body_facing": self.body_facing,
            "front_view": self.front_view,
            "attack_animation_ticks": self.attack_animation_ticks,
            "attackable": bool(self.attackable),
            "fire_ticks": max(0, int(self.fire_ticks)),
            "has_visual_fire": bool(self.has_visual_fire),
        }
        if hasattr(self, "z"):
            data["z"] = getattr(self, "z")
        if self.tracking_range:
            data["tracking_range"] = self.tracking_range
        if hasattr(self, "name"):
            data["name"] = getattr(self, "name")
        block = getattr(self, "block", None)
        if block is not None:
            data["block_data"] = block.to_dict()
        item = getattr(self, "item", None)
        if item is not None:
            data["item_data"] = {
                "id": item.material.name_id,
                "amount": item.amount,
                "nbt": item.nbt,
            }

        if self.entity_id == "player" and hasattr(self, "inventory"):
            data["gamemode"] = getattr(
                getattr(self, "gamemode", None), "name_id", "survival"
            )
            try:
                selected = int(getattr(self, "selected_slot", 0))
                selected = max(0, min(len(self.inventory) - 1, selected))
                held = self.inventory[selected]
                data["held_item_data"] = {
                    "id": held.material.name_id,
                    "amount": int(getattr(held, "amount", 0)),
                    "nbt": getattr(held, "nbt", {}),
                }
            except (AttributeError, TypeError, ValueError, IndexError):
                pass
            equipment = getattr(self, "equipment", None)
            if isinstance(equipment, dict):
                data["equipment_data"] = {
                    str(slot): {
                        "id": stack.material.name_id,
                        "amount": int(getattr(stack, "amount", 0)),
                        "nbt": getattr(stack, "nbt", {}),
                    }
                    for slot, stack in equipment.items()
                }
            breaking_target = getattr(self, "breaking_target", None)
            data["breaking"] = breaking_target is not None
            data["break_progress"] = float(getattr(self, "break_progress", 0.0))
            data["eating"] = bool(getattr(self, "eating", False))
            data["blocking"] = bool(getattr(self, "blocking", False))
            data["using_bow"] = bool(getattr(self, "using_bow", False))
            data["bow_draw_ticks"] = max(
                0, int(getattr(self, "bow_draw_ticks", 0))
            )
            data["sleeping"] = bool(getattr(self, "sleeping", False))
            sleeping_bed = getattr(self, "sleeping_bed", None)
            data["sleeping_bed"] = (
                dict(sleeping_bed) if isinstance(sleeping_bed, dict) else None
            )
            if breaking_target is not None:
                data["break_target"] = list(breaking_target[:3])
        data.update(self.get_synced_data())
        held = getattr(self, "held_item", None)
        if held is not None:
            data["held_item_data"] = {"id": held.material.name_id,
                                      "amount": held.amount, "nbt": held.nbt}
        return data

    def get_synced_data(self) -> dict:
        return {}

    def get_persistent_data(self) -> dict:
        return {}

    def read_persistent_data(self, data: dict) -> None:
        pass

    def to_save_data(self) -> dict:
        registry_key = getattr(type(self), "registry_key", None)
        return {
            "id": str(registry_key) if registry_key is not None else self.entity_id,
            "uuid": str(self.uuid),
            "entity_id": self.entity_id,
            "x": float(self.x),
            "y": float(self.y),
            "z": int(getattr(self, "z", 0)),
            "motion": {"x": float(self.motion.x), "y": float(self.motion.y)},
            "health": float(self.health),
            "attributes": self.attributes.to_persistent_data(),
            "facing": int(self.facing),
            "on_ground": bool(self.on_ground),
            "sneaking": bool(self.sneaking),
            "sprinting": bool(self.sprinting),
            "fire_ticks": max(0, int(self.fire_ticks)),
            "has_visual_fire": bool(self.has_visual_fire),
            "absorption_amount": float(self.absorption_amount),
            "active_effects": [
                instance.to_dict(include_hidden=True)
                for instance in self.active_effects.values()
            ],
            "no_ai": bool(self.no_ai),
            "silent": bool(self.silent),
            "persistence_required": bool(self.persistence_required),
            "command_tags": sorted(self.command_tags),
            "portal_cooldown": max(0, int(getattr(self, "portal_cooldown", 0))),
            **({"name": str(self.name)} if hasattr(self, "name") else {}),
            "data": self.get_persistent_data(),
        }

    @classmethod
    def create_from_save(cls, data: dict, world):
        return cls(
            float(data.get("x", 0.0)),
            float(data.get("y", 0.0)),
            world,
            int(data.get("z", 0)),
        )

    def restore_common_save_data(self, data: dict) -> None:
        try:
            self.uuid = UUID(str(data.get("uuid", self.uuid)))
        except (TypeError, ValueError):
            pass
        self.attributes.load_persistent_data(data.get("attributes", []))
        self.restore_status_effects(data.get("active_effects", []))
        self.health = max(
            0.0, min(self.max_health, float(data.get("health", self.health)))
        )
        self.facing = 1 if int(data.get("facing", self.facing)) == 1 else 0
        self.on_ground = bool(data.get("on_ground", self.on_ground))
        self.sneaking = bool(data.get("sneaking", self.sneaking))
        self.sprinting = bool(data.get("sprinting", self.sprinting))
        self.fire_ticks = max(0, int(data.get("fire_ticks", self.fire_ticks)))
        self.portal_cooldown = max(0, int(data.get("portal_cooldown", 0)))
        self.has_visual_fire = bool(data.get("has_visual_fire", self.has_visual_fire))
        self.absorption_amount = max(
            0.0,
            min(
                self.get_attribute_value("max_absorption"),
                float(data.get("absorption_amount", self.absorption_amount)),
            ),
        )
        self.no_ai = bool(data.get("no_ai", self.no_ai))
        self.silent = bool(data.get("silent", self.silent))
        self.persistence_required = bool(
            data.get("persistence_required", self.persistence_required)
        )
        self.command_tags = {str(tag) for tag in data.get("command_tags", ())}
        if isinstance(data.get("name"), str):
            self.name = data["name"][:64]
        motion = data.get("motion", {})
        if isinstance(motion, dict):
            self.motion.x = float(motion.get("x", self.motion.x))
            self.motion.y = float(motion.get("y", self.motion.y))
        subtype = data.get("data", {})
        if isinstance(subtype, dict):
            self.read_persistent_data(subtype)

    def interact(self, player, held_stack) -> bool:
        return False

    @property
    def attack_damage(self):
        return self.get_attribute_value("attack_damage")

    @attack_damage.setter
    def attack_damage(self, value) -> None:
        self.set_attribute_base_value("attack_damage", value)

    def apply_summon_nbt(self, nbt: dict) -> None:
        for attribute_key in ("attributes", "Attributes"):
            if isinstance(nbt.get(attribute_key), list):
                self.attributes.load_persistent_data(nbt[attribute_key])
        aliases = {
            "Health": "health",
            "NoAI": "no_ai",
            "Silent": "silent",
            "PersistenceRequired": "persistence_required",
            "CustomName": "name",
        }
        if isinstance(nbt.get("Tags"), list):
            self.command_tags = {str(tag)[:128] for tag in nbt["Tags"][:1024]}
        for raw_key, value in nbt.items():
            key = aliases.get(str(raw_key), str(raw_key))
            if key in {"attributes", "Attributes"}:
                continue
            if key == "health":
                self.health = max(0.0, min(self.max_health, float(value)))
            elif key in {"no_ai", "silent", "persistence_required"}:
                setattr(self, key, bool(value))
            elif key == "name" and isinstance(value, str):
                self.name = value.strip('"')[:64]

    def write_nbt(self, nbt: str):
        nbt = ast.literal_eval(nbt)
        for key, value in nbt.items():
            if hasattr(self, key):
                current_attr = getattr(self, key)
                current_type = type(current_attr)
                if type(value) is current_type:  # 严格类型相等
                    setattr(self, key, value)
                else:
                    logging.warning(
                        f"There exists a incorrect type nbt, expect {type(current_attr)}, but got {type(value)}."
                    )
            else:
                logging.warning(f"Entity {self.uuid} has no attribute {key}.")

    def _is_block_solid(self, x: int, y: int, z: int = 0) -> bool:
        try:
            block = self.world.get_block(x, y, z)
            getter = getattr(block, "get_collision_box", None)
            shape = (
                getter() if callable(getter) else getattr(block, "collision_box", EMPTY)
            )
            return bool(coerce_collision_shape(shape))
        except (IndexError, AttributeError, TypeError, ValueError):
            return False

    def has_clear_view(self, start, end):
        # Test actual collision boxes, including slabs, along the sight ray.
        from src.server.entities.projectile import Projectile

        dx, dy = end[0] - start[0], end[1] - start[1]
        for x in range(math.floor(min(start[0], end[0])),
                       math.floor(max(start[0], end[0])) + 1):
            for y in range(math.floor(min(start[1], end[1])),
                           math.floor(max(start[1], end[1])) + 1):
                for box in self._get_collision_boxes(x, y, getattr(self, "z", 0)):
                    hit = Projectile._segment_aabb_hit(
                        *start, dx, dy, box.min_x, box.min_y, box.max_x, box.max_y)
                    if hit is not None and 1e-6 < hit[0] < 1.0 - 1e-6:
                        return False
        return True

    def _get_collision_boxes(self, x: int, y: int, z: int = 0):
        try:
            block = self.world.get_block(x, y, z)
            getter = getattr(block, "get_collision_box", None)
            shape = coerce_collision_shape(
                getter() if callable(getter) else getattr(block, "collision_box", EMPTY)
            )
            return tuple(box.translated(x, y) for box in shape)
        except (IndexError, AttributeError, TypeError, ValueError):
            return ()

    def _get_block_at(self, x: float, y: float, z: int = 0):
        try:
            return self.world.get_block(math.floor(x), math.floor(y), z)
        except (IndexError, AttributeError, TypeError):
            return None

    def _get_fluid_interaction(self) -> tuple[bool, float, float]:
        epsilon = 0.001
        min_x = math.floor(self.x + epsilon)
        max_x = math.ceil(self.x + self.width - epsilon)
        min_y = math.floor(self.y + epsilon)
        max_y = math.ceil(self.y + self.height - epsilon)
        layer = getattr(self, "z", 0)
        samples: dict[str, dict[str, object]] = {}

        for block_x in range(min_x, max_x):
            for block_y in range(min_y, max_y):
                block = self._get_block_at(block_x, block_y, layer)
                if not getattr(block, "is_fluid", False):
                    continue

                height_ratio = 1.0
                height_getter = getattr(block, "fluid_height_ratio", None)
                if callable(height_getter):
                    height_ratio = height_getter()
                fluid_top = block_y + max(0.0, min(1.0, height_ratio))
                overlap = min(self.y + self.height - epsilon, fluid_top) - max(
                    self.y + epsilon, float(block_y)
                )
                if overlap <= 0.0:
                    continue

                fluid_id = str(getattr(block, "block_id", "fluid"))
                sample = samples.setdefault(
                    fluid_id,
                    {"depth": 0.0, "flow_x": 0.0, "flow_y": 0.0, "block": block},
                )
                sample["depth"] = float(sample["depth"]) + overlap
                vector_getter = getattr(block, "get_flow_vector", None)
                if callable(vector_getter):
                    fx, fy = vector_getter()
                    sample["flow_x"] = float(sample["flow_x"]) + float(fx)
                    sample["flow_y"] = float(sample["flow_y"]) + float(fy)

        if not samples:
            self.fluid_type = None
            self._active_fluid_block = None
            self.in_water = False
            self.in_lava = False
            return False, 0.0, 0.0

        fluid_id, sample = max(
            samples.items(), key=lambda entry: float(entry[1]["depth"])
        )
        flow_x = float(sample["flow_x"])
        flow_y = float(sample["flow_y"])
        flow_length = math.hypot(flow_x, flow_y)
        if flow_length > 1.0e-12:
            flow_x /= flow_length
            flow_y /= flow_length
        self.fluid_type = fluid_id
        self._active_fluid_block = sample["block"]
        self.in_water = fluid_id == "water"
        self.in_lava = fluid_id == "lava"
        return True, flow_x, flow_y

    def _get_water_interaction(self) -> tuple[bool, float, float]:
        touching, flow_x, flow_y = self._get_fluid_interaction()
        return touching and self.in_water, flow_x, flow_y

    def _iter_inside_blocks(self):
        epsilon = 0.001
        min_x = math.floor(self.x + epsilon)
        max_x = math.ceil(self.x + self.width - epsilon)
        min_y = math.floor(self.y + epsilon)
        max_y = math.ceil(self.y + self.height - epsilon)
        for block_x in range(min_x, max_x):
            for block_y in range(min_y, max_y):
                block = self._get_block_at(block_x, block_y, getattr(self, "z", 0))
                if block is not None:
                    yield block

    def call_inside_block_hooks(self) -> None:
        blocks = list(self._iter_inside_blocks())
        # A background portal is visually behind the player but remains
        # reachable in the 2.5D world.  Include the corresponding cell in the
        # rear layer when the entity occupies the foreground layer.
        if int(getattr(self, "z", 0)) == 0:
            seen = {id(block) for block in blocks}
            for x in range(math.floor(self.x + 0.01), math.ceil(self.x + self.width - 0.01)):
                for y in range(math.floor(self.y + 0.01), math.ceil(self.y + self.height - 0.01)):
                    block = self._get_block_at(x, y, 1)
                    if block is not None and id(block) not in seen and getattr(block, "block_id", None) == "nether_portal":
                        blocks.append(block)
        for block in blocks:
            callback = getattr(block, "on_entity_inside", None)
            if callable(callback):
                callback(self)

    def get_climbable_block(self):
        """Return the climbable block at the entity's feet, if any.

        Minecraft performs this test at the living entity's in-block position,
        rather than treating ladders as solid collision geometry.  ``x`` is the
        left edge in this project, so sample the horizontal centre to preserve
        the vanilla centre-position behaviour.
        """
        if self.flying:
            return None
        if (
            getattr(getattr(self, "gamemode", None), "name_id", None)
            == "spectator"
        ):
            return None
        block = self._get_block_at(
            self.x + self.width * 0.5,
            self.y + 0.001,
            getattr(self, "z", 0),
        )
        return block if getattr(block, "climbable", False) else None

    def is_on_climbable(self) -> bool:
        return self.get_climbable_block() is not None

    def _handle_on_climbable(self) -> bool:
        if self.in_fluid or not self.is_on_climbable():
            return False
        self.motion.x = max(-0.15, min(0.15, self.motion.x))
        self.motion.y = max(-0.15, self.motion.y)
        if self.sneaking and self.motion.y < 0.0:
            self.motion.y = 0.0
        if hasattr(self, "fall_distance"):
            self.fall_distance = 0.0
        return True

    def get_ground_block(self):
        return self._get_block_at(self.x + self.width * 0.5, self.y - 0.05)

    def _resolve_landing_block_overlap(self, block) -> bool:
        location = getattr(block, "location", None)
        if location is None:
            return False
        getter = getattr(block, "get_collision_box", None)
        try:
            shape = coerce_collision_shape(
                getter() if callable(getter) else getattr(block, "collision_box", EMPTY)
            )
        except (TypeError, ValueError):
            return False

        entity_top = self.y + self.height
        correction_y = self.y
        for local_box in shape:
            box = local_box.translated(location.x, location.y)
            if not box.overlaps(self.x, self.y, self.x + self.width, entity_top):
                continue
            correction_y = max(correction_y, box.max_y)

        if correction_y <= self.y or self._check_collision_at(self.x, correction_y):
            return False
        self.y = correction_y
        self.motion.y = max(0.0, self.motion.y)
        self.on_ground = bool(self._check_support_at())
        return True

    def on_landed(self, fall_distance: float, impact_velocity: float = 0.0, *,
                  apply_velocity: bool = True) -> bool:
        ground = self._get_landing_block()
        location = getattr(ground, "location", None)
        if ground is None:
            self.cause_fall_damage(fall_distance)
            return False
        changed = bool(ground.on_fallen_on(self, max(0.0, float(fall_distance))))
        if location is None:
            if apply_velocity:
                ground.on_landed(self, float(impact_velocity))
            return False
        world = location.world
        coordinates = int(location.x), int(location.y), int(location.z)
        replacement = world.get_block(*coordinates)
        if apply_velocity:
            replacement.on_landed(self, float(impact_velocity))
        return changed and self._resolve_landing_block_overlap(replacement)

    def cause_fall_damage(
        self, fall_distance: float, damage_multiplier: float = 1.0
    ) -> float:
        safe_distance = self.get_attribute_value("safe_fall_distance")
        damage = math.ceil(
            max(0.0, float(fall_distance) - safe_distance)
            * self.get_attribute_value("fall_damage_multiplier")
            * max(0.0, float(damage_multiplier))
        )
        if damage <= 0:
            return 0.0
        from src.server.damange_type import FALL

        return self.apply_damage(damage, FALL, source=None)

    def get_ground_friction(self) -> float:
        block = self.get_ground_block()
        return float(getattr(block, "friction", 0.6)) if block is not None else 1.0

    def get_ground_speed_factor(self) -> float:
        block = self.get_ground_block()
        return float(getattr(block, "speed_factor", 1.0)) if block is not None else 1.0

    def get_ground_jump_factor(self) -> float:
        block = self.get_ground_block()
        return float(getattr(block, "jump_factor", 1.0)) if block is not None else 1.0

    def _can_leave_fluid(self, x, y):
        if self._check_collision_at(x, y):
            return False
        layer = getattr(self, "z", 0)
        for bx in range(math.floor(x + 1e-7), math.ceil(x + self.width - 1e-7)):
            for by in range(math.floor(y), math.ceil(y + self.height)):
                if getattr(self._get_block_at(bx, by, layer), "is_fluid", False):
                    return False
        return True

    def _check_collision_at(self, x: float, y: float) -> bool:
        min_x = math.floor(x) - 1
        max_x = math.floor(x + self.width) + 1
        min_y = math.floor(y) - 1
        max_y = math.floor(y + self.height) + 1
        for block_x in range(min_x, max_x + 1):
            for block_y in range(min_y, max_y + 1):
                for box in self._get_collision_boxes(
                    block_x, block_y, getattr(self, "z", 0)
                ):
                    if box.overlaps(x, y, x + self.width, y + self.height):
                        return True
        return False

    def _supporting_block_position(
        self, x: float | None = None, y: float | None = None, *, prefer_center: bool = False
    ) -> tuple[int, int, int] | None:
        x = self.x if x is None else x
        y = self.y if y is None else y
        epsilon = 1.0e-7
        min_x = math.floor(x) - 1
        max_x = math.floor(x + self.width) + 1

        layer = getattr(self, "z", 0)
        center_x = math.floor(x + self.width * 0.5)
        support = None
        for block_x in range(min_x, max_x + 1):
            for block_y in range(math.floor(y) - 2, math.floor(y) + 1):
                for box in self._get_collision_boxes(
                    block_x, block_y, layer
                ):
                    horizontal = (
                        box.max_x > x + epsilon and box.min_x < x + self.width - epsilon
                    )
                    top_near_feet = y - 0.01 <= box.max_y <= y + epsilon
                    if horizontal and top_near_feet:
                        if not prefer_center or block_x == center_x:
                            return block_x, block_y, layer
                        if support is None:
                            support = block_x, block_y, layer
        return support

    def _check_support_at(self, x: float | None = None, y: float | None = None) -> bool:
        return self._supporting_block_position(x, y) is not None

    def _get_landing_block(self):
        position = self._supporting_block_position(prefer_center=True)
        return self._get_block_at(*position) if position is not None else None

    def _prevent_edge_fall(self, dx: float) -> float:
        if dx == 0 or not self.on_ground or not self.sneaking:
            return dx

        candidate_x = self.x + dx
        if self._check_support_at(candidate_x, self.y):
            return dx

        low, high = 0.0, 1.0
        for _ in range(12):
            fraction = (low + high) * 0.5
            if self._check_support_at(self.x + dx * fraction, self.y):
                low = fraction
            else:
                high = fraction
        return dx * low

    def _sweep_x(self, dx: float):
        if dx == 0:
            return 0.0, False

        y_min, y_max = self.y, self.y + self.height
        leading_x = self.x + self.width if dx > 0 else self.x
        low_x, high_x = sorted((leading_x, leading_x + dx))
        best_hit = None
        for block_x in range(math.floor(low_x) - 2, math.floor(high_x) + 3):
            for block_y in range(math.floor(y_min) - 2, math.floor(y_max) + 3):
                for box in self._get_collision_boxes(
                    block_x, block_y, getattr(self, "z", 0)
                ):
                    if box.max_y <= y_min + 1e-9 or box.min_y >= y_max - 1e-9:
                        continue
                    hit_x = box.min_x if dx > 0 else box.max_x
                    distance = hit_x - leading_x
                    if (dx > 0 and distance >= -1e-9 and distance <= dx + 1e-9) or (
                        dx < 0 and distance <= 1e-9 and distance >= dx - 1e-9
                    ):
                        if best_hit is None or abs(distance) < abs(best_hit):
                            best_hit = distance
        if best_hit is None:
            return dx, False
        hit_x = leading_x + best_hit
        final_x = hit_x - self.width - 0.001 if dx > 0 else hit_x + 0.001
        return final_x - self.x, True

    def _step_height_candidates(self, dx: float) -> tuple[float, ...]:
        try:
            max_step = max(0.0, float(self.max_step_height))
        except (AttributeError, TypeError, ValueError):
            return ()
        if dx == 0 or max_step <= 0:
            return ()

        y_min, y_max = self.y, self.y + self.height
        leading_x = self.x + self.width if dx > 0 else self.x
        low_x, high_x = sorted((leading_x, leading_x + dx))
        candidates = set()
        for block_x in range(math.floor(low_x) - 2, math.floor(high_x) + 3):
            for block_y in range(math.floor(y_min) - 2, math.floor(y_max) + 3):
                for box in self._get_collision_boxes(
                    block_x, block_y, getattr(self, "z", 0)
                ):
                    if box.max_y <= y_min + 1e-9 or box.min_y >= y_max - 1e-9:
                        continue
                    hit_x = box.min_x if dx > 0 else box.max_x
                    distance = hit_x - leading_x
                    in_path = (dx > 0 and -1e-9 <= distance <= dx + 1e-9) or (
                        dx < 0 and dx - 1e-9 <= distance <= 1e-9
                    )
                    if not in_path:
                        continue
                    relative_height = box.max_y - self.y
                    if 1e-9 < relative_height <= max_step + 0.002:
                        candidates.add(round(relative_height + 0.001, 9))
        return tuple(sorted(candidates))

    def _try_step_up(self, dx: float, blocked_dx: float | None = None):
        if (
            dx == 0
            or not self.on_ground
            or self.flying
            or self.in_fluid
            or self.motion.y > 1e-9
        ):
            return None

        if blocked_dx is None:
            blocked_dx, collided = self._sweep_x(dx)
            if not collided:
                return None

        original_x, original_y = self.x, self.y
        best = None
        try:
            for lift in self._step_height_candidates(dx):
                self.x, self.y = original_x, original_y
                actual_up, _ = self._sweep_y(lift)
                if actual_up + 1e-7 < lift:
                    continue
                self.y += actual_up

                step_dx, step_collided = self._sweep_x(dx)
                if abs(step_dx) <= abs(blocked_dx) + 1e-7:
                    continue
                self.x += step_dx

                actual_down, landed = self._sweep_y(-(actual_up + 0.02))
                self.y += actual_down
                if not landed and not self._check_support_at():
                    continue

                vertical_delta = self.y - original_y
                try:
                    max_step = max(0.0, float(self.max_step_height))
                except (AttributeError, TypeError, ValueError):
                    continue
                if vertical_delta < -0.002 or vertical_delta > max_step + 0.005:
                    continue

                candidate = (step_dx, vertical_delta, step_collided)
                if best is None or abs(step_dx) > abs(best[0]) + 1e-7:
                    best = candidate
        finally:
            self.x, self.y = original_x, original_y
        return best

    def can_step_up(self, dx: float) -> bool:
        blocked_dx, collided = self._sweep_x(dx)
        return bool(collided and self._try_step_up(dx, blocked_dx) is not None)

    def _sweep_y(self, dy: float):
        if dy == 0:
            return 0.0, False

        x_min, x_max = self.x, self.x + self.width
        leading_y = self.y + self.height if dy > 0 else self.y
        low_y, high_y = sorted((leading_y, leading_y + dy))
        best_hit = None
        for block_x in range(math.floor(x_min) - 2, math.floor(x_max) + 3):
            for block_y in range(math.floor(low_y) - 2, math.floor(high_y) + 3):
                for box in self._get_collision_boxes(
                    block_x, block_y, getattr(self, "z", 0)
                ):
                    if box.max_x <= x_min + 1e-9 or box.min_x >= x_max - 1e-9:
                        continue
                    hit_y = box.min_y if dy > 0 else box.max_y
                    distance = hit_y - leading_y
                    if (dy > 0 and distance >= -1e-9 and distance <= dy + 1e-9) or (
                        dy < 0 and distance <= 1e-9 and distance >= dy - 1e-9
                    ):
                        if best_hit is None or abs(distance) < abs(best_hit):
                            best_hit = distance
        if best_hit is None:
            return dy, False
        hit_y = leading_y + best_hit
        final_y = hit_y - self.height - 0.001 if dy > 0 else hit_y + 0.001
        return final_y - self.y, True

    def collision_check(self, steps: int = 16):
        requested_dx = self.motion.x
        actual_dx, collided_x = self._sweep_x(requested_dx)
        step = self._try_step_up(requested_dx, actual_dx) if collided_x else None
        if step is not None:
            actual_dx, step_dy, collided_x = step
            self.y += step_dy
        else:
            actual_dx = self._prevent_edge_fall(actual_dx)
        self.x += actual_dx
        if collided_x:
            self.motion.x = 0

        requested_dy = self.motion.y
        actual_dy, collided_y = self._sweep_y(requested_dy)
        self.y += actual_dy
        if collided_y:
            if requested_dy < 0.0:
                ground = self.get_ground_block()
                callback = getattr(ground, "on_landed", None)
                if callable(callback):
                    callback(self, requested_dy)
                else:
                    self.motion.y = 0.0
            else:
                self.motion.y = 0.0

        self.horizontal_collision = collided_x
        self.vertical_collision = collided_y
        self.on_ground = (collided_y and requested_dy < 0) or self._check_support_at()

    def escape_solid_block(self) -> bool:
        if not self._check_collision_at(self.x, self.y):
            return False

        boxes = []
        min_block_x = math.floor(self.x) - 1
        max_block_x = math.floor(self.x + self.width) + 2
        min_block_y = math.floor(self.y) - 1
        max_block_y = math.floor(self.y + self.height) + 2
        for block_x in range(min_block_x, max_block_x):
            for block_y in range(min_block_y, max_block_y):
                boxes.extend(
                    self._get_collision_boxes(block_x, block_y, getattr(self, "z", 0))
                )
        overlapping = [
            box
            for box in boxes
            if box.overlaps(self.x, self.y, self.x + self.width, self.y + self.height)
        ]
        if not overlapping:
            return False

        epsilon = 0.001
        side_candidates = []
        upward_candidates = []
        for box in overlapping:
            side_candidates.extend(
                (
                    box.min_x - self.width - epsilon,
                    box.max_x + epsilon,
                )
            )
            upward_candidates.append(box.max_y + epsilon)

        speed = max(0.0, float(getattr(self, "escape_speed", 0.1)))
        for candidate_x in sorted(
            set(side_candidates), key=lambda candidate: abs(candidate - self.x)
        ):
            if not self._check_collision_at(candidate_x, self.y):
                self.motion.x = -speed if candidate_x < self.x else speed
                return True
        for candidate_y in sorted(
            set(upward_candidates), key=lambda candidate: abs(candidate - self.y)
        ):
            if not self._check_collision_at(self.x, candidate_y):
                self.motion.y = max(speed, self.motion.y)
                return True
        return False

    def _movement_multiplier(self) -> float:
        multiplier = (
            self.get_attribute_value("sneaking_speed") if self.sneaking else 1.0
        )
        if self.sprinting:
            multiplier *= 2.0 if self.flying else 1.0
        multiplier *= self.speed_factor
        return multiplier

    def get_move_acceleration(self, *, blocking: bool | None = None) -> float:
        move_speed = (
            self.move_speed if blocking is None
            else self.get_attribute_instance("movement_speed").value_with_modifier(
                BLOCKING_SPEED_MODIFIER, blocking
            )
        )
        try:
            if self.flying:
                speed_scale = max(0.0, self.get_attribute_value("flying_speed") / 0.4)
            else:
                speed_scale = max(0.0, float(move_speed) / 0.1)
        except (TypeError, ValueError):
            speed_scale = 1.0

        if self.flying:
            base = 0.049 * speed_scale
        elif self.in_fluid:
            base = float(
                getattr(self._active_fluid_block, "entity_move_acceleration", 0.02)
            )
            if self.in_water:
                efficiency = self.get_attribute_value("water_movement_efficiency")
                if not self.on_ground:
                    efficiency *= 0.5
                base += (float(move_speed) - base) * efficiency
        elif self.on_ground:
            slipperiness = max(1.0e-6, self.get_ground_friction() * self.air_friction)
            base = float(move_speed) * 0.16277136 / (
                slipperiness * slipperiness * slipperiness
            )
        else:
            base = self.air_acceleration * speed_scale

        block_factor = 1.0
        if self.on_ground and not self.flying and not self.in_fluid:
            block_factor = self.get_ground_speed_factor()
            efficiency = self.get_attribute_value("movement_efficiency")
            block_factor += (1.0 - block_factor) * efficiency
        return base * self._movement_multiplier() * block_factor

    def move_right(self):
        self.motion.x += self.get_move_acceleration()

    def move_left(self):
        self.motion.x -= self.get_move_acceleration()

    def handle_gravity(self):
        self.motion.y -= self.gravity

    def jump(self):
        """Request jumping for this tick; onLivingUpdate handles the cooldown."""
        self.jumping = True

    def _ground_jump_velocity(self) -> float:
        # Vanilla widens the base impulse and Jump Boost from floats separately.
        boost = self.active_effects.get("jump_boost")
        level = boost.amplifier + 1 if boost is not None else 0
        base = struct.unpack("f", struct.pack("f", self.jump_height - 0.1 * level))[0]
        bonus = struct.unpack("f", struct.pack("f", 0.10000000149011612 * level))[0]
        return base + bonus

    def _take_off(self) -> None:
        self.motion.y = self._ground_jump_velocity()
        if self.sprinting:
            self.motion.x += (1 if self.facing == 1 else -1) * 0.20000000298023224
        self._jumped_this_tick = True
        self.jump_ticks = 10

    def _jump_height_limit(self, max_height: float) -> float:
        """Simulate free upward travel until the apex or the useful scan limit."""
        velocity = self._ground_jump_velocity()
        gravity, drag = self.gravity, self.drag_vertical
        height = 0.0
        while velocity > 0.0:
            height += velocity
            if height >= max_height:
                return max_height
            next_velocity = (velocity - gravity) * drag
            if abs(next_velocity) < 0.005:
                break
            if next_velocity >= velocity:
                return max_height
            velocity = next_velocity
        return height

    def _tick_jump(self):
        pressed = self.jumping and not self.jump_input_held
        self.jump_input_held = self.jumping
        if self.jump_ticks > 0:
            self.jump_ticks -= 1
        if not self.jumping:
            self.jump_ticks = 0
            return
        if self.flying:
            self.motion += Vector(0, self.jump_height * 1.5)
        elif self._get_fluid_interaction()[0]:
            self.swimming_up = True
        elif self.is_on_climbable() and not self.sneaking:
            # In the two-dimensional projection the wall may be behind us,
            # so use the upward input as well as vanilla's wall collision.
            self.motion.y = max(0.2, self.motion.y)
        elif self.on_ground and self.jump_ticks == 0:
            self._take_off()
            self.wall_jumps_used = 0
        elif (
            not self.on_ground
            and pressed
            and self.entity_id == "player"
            and not self.no_physics
            and self.wall_jumps_used < getattr(self.world, "wall_jump_max", 1)
        ):
            wall = self._wall_jump_side()
            if wall:
                self._take_off()
                self.motion.x -= wall * 0.06
                self.wall_jumps_used += 1

    def _wall_jump_side(self) -> int:
        # Allow for the separation left by the normal collision sweep.
        reach = 0.04
        left, right = self.x, self.x + self.width
        bottom, top = self.y, self.y + self.height
        layer = getattr(self, "z", 0)
        closest, side = reach, 0
        contact = None
        for block_x in range(math.floor(left - reach), math.floor(right + reach) + 1):
            # Fences can extend above their block cell.
            for block_y in range(math.floor(bottom) - 1, math.ceil(top)):
                for box in self._get_collision_boxes(block_x, block_y, layer):
                    if box.max_y <= bottom + 0.001 or box.min_y >= top - 0.001:
                        continue
                    for gap, direction in ((left - box.max_x, -1), (box.min_x - right, 1)):
                        if -0.001 <= gap < closest:
                            closest, side = gap, direction
                            contact = block_x, max(bottom, box.min_y)
        if contact is not None:
            wall_x, contact_y = contact
            # Probe the column beneath the contact, on the player's side of
            # the wall, so the wall itself does not count as nearby ground.
            depth = self._jump_height_limit(max(0.0, contact_y) / 0.8) * 0.8
            if depth > 0.0:
                first_y = math.ceil(contact_y) - 1
                last_y = max(0, math.ceil(contact_y - depth) - 1)
                for y in range(first_y, last_y - 1, -1):
                    if getattr(self._get_block_at(wall_x - side, y, layer), "solid", False):
                        return 0
        return side

    def apply_movement_input(self, controls):
        """Shared prediction/server simulation; controls contain no position or velocity."""
        self.sneaking = bool(controls.get("sneaking")) and not self.flying
        self.facing = 1 if controls.get("facing") == 1 else 0
        self.look_angle = float(controls.get("look_angle", self.look_angle))
        axis = max(-1, min(1, int(controls.get("move_axis", 0))))
        tap = controls.get("turn_tap", 0)
        if not axis and tap in (-1, 1):
            self.update_body_facing(tap)
        self.update_body_facing(axis, controls.get("mouse_active") is True)
        blocking = controls.get("blocking")
        self.sprinting = bool(controls.get("sprinting")) and not (
            getattr(self, "blocking", False) if blocking is None else blocking
        )
        if axis and (axis > 0) != (self.facing == 1):
            self.sprinting = False
        self.jumping = controls.get("jumping") is True
        if axis:
            acceleration = (
                self.get_move_acceleration() if blocking is None
                else self.get_move_acceleration(blocking=blocking)
            )
            self.motion.x += axis * acceleration
        if controls.get("descending") is True:
            Entity.handle_shift(self)

    TURN_DURATION_TICKS = 2

    def face_cursor(self):
        self.body_facing = self.facing
        self.front_view = False
        self.turn_target = None
        self.turn_ticks = 0

    def update_body_facing(self, axis, mouse_active=False):
        """Keyboard reversal passes through front; releasing there holds that view."""
        if mouse_active:
            self.face_cursor()
            return
        if not axis:
            self.turn_target = None
            self.turn_ticks = 0
            return
        target = 1 if axis > 0 else 0
        if not self.front_view and target == self.body_facing:
            return
        self.front_view = True
        self.turn_ticks = self.turn_ticks + 1 if self.turn_target == target else 1
        self.turn_target = target
        if self.turn_ticks >= self.TURN_DURATION_TICKS:
            self.body_facing = target
            self.front_view = False
            self.turn_target = None
            self.turn_ticks = 0

    def handle_shift(self):
        if self.flying:
            self.motion -= Vector(0, self.jump_height * 1.5)
        elif self._get_fluid_interaction()[0]:
            self.motion.y -= 0.04

    def switch_sprint(self, mode=None):
        if mode is None:
            self.sprinting = not self.sprinting
        else:
            self.sprinting = mode

    def update_damping(self):
        if self.flying:
            self.damping = self.air_friction
            return
        if self.in_fluid:
            self.damping = float(
                getattr(
                    self._active_fluid_block,
                    "entity_horizontal_drag",
                    self.fluid_horizontal_drag,
                )
            )
            if self.in_water:
                efficiency = self.get_attribute_value("water_movement_efficiency")
                if not self.on_ground:
                    efficiency *= 0.5
                self.damping += (0.54600006 - self.damping) * efficiency
            return

        block_below = self.get_ground_block()
        if (
            block_below is None
            or getattr(block_below, "block_id", "air") == "air"
            or not self.on_ground
        ):
            self.damping = self.air_friction
        else:
            self.damping = self.air_friction * self.get_ground_friction()

    def move_update(self):
        if abs(self.motion.y) < 0.005:
            self.motion.y = 0.0
        self._tick_jump()
        self.jumping = False
        if self.no_physics:
            self.in_fluid = False
            self.in_water = False
            self.in_lava = False
            self.fluid_type = None
            self._active_fluid_block = None
            self.x += self.motion.x
            self.y += self.motion.y
            self.horizontal_collision = False
            self.vertical_collision = False
            self.on_ground = False
            self.motion.y *= 0.5
            if abs(self.motion.y) < 0.001:
                self.motion.y = 0.0
            self.update_damping()
            self.motion.x *= self.damping
            if abs(self.motion.x) < 0.001:
                self.motion.x = 0.0
            self.swimming_up = False
            self._jumped_this_tick = False
            return

        self.in_fluid, flow_x, flow_y = self._get_fluid_interaction()
        if self.flying:
            self.motion.y *= 0.5
            if abs(self.motion.y) < 0.1:
                self.motion.y = 0
        elif self.in_fluid:
            current_push = float(
                getattr(self._active_fluid_block, "entity_current_push", 0.014)
            )
            self.motion.x += flow_x * current_push
            self.motion.y += flow_y * current_push
            if self.swimming_up:
                self.motion.y += 0.04

        if self.on_ground:
            self.flying = False

        previous_y = self.y
        on_climbable = self._handle_on_climbable()
        self.collision_check(steps=4)
        if self.on_ground:
            self.wall_jumps_used = 0
        if on_climbable and self.horizontal_collision and not self.sneaking:
            self.motion.y = max(0.2, self.motion.y)
        self.call_inside_block_hooks()
        # Java 1.10 magma block damage.
        # if self.on_ground and not self.sneaking and self.receives_damage and hasattr(self.world, "server"):
        #     ground = self._get_block_at(self.x + self.width / 2, self.y - 0.05, getattr(self, "z", 0))
        #     if getattr(ground, "block_id", None) == "magma_block":
        #         from src.server.damange_type import HOT_FLOOR

        #         boots = getattr(self, "equipment", {}).get("feet")
        #         if not boots or not boots.get_enchantment_level("frost_walker"):
        #             self.apply_damage(1, HOT_FLOOR)

        if self.in_fluid and not self.flying:
            self.motion.y *= float(
                getattr(
                    self._active_fluid_block,
                    "entity_vertical_drag",
                    self.fluid_vertical_drag,
                )
            )
            self.motion.y -= float(
                getattr(self._active_fluid_block, "entity_gravity", 0.02)
            )
            # EntityLivingBase.moveEntityWithHeading probes from the pre-move
            # height, after drag. A submerged or obstructed box cannot vault.
            if self.horizontal_collision and self.entity_id == "player":
                probe_y = previous_y + self.motion.y + 0.6
                if self._can_leave_fluid(self.x + self.motion.x, probe_y):
                    self.motion.y = 0.3
        else:
            if not self.flying:
                self.handle_gravity()
            self.motion.y *= self.drag_vertical
        self.update_damping()
        self.motion.x *= self.damping
        if abs(self.motion.x) < 0.001:
            self.motion.x = 0

        self.swimming_up = False
        self._jumped_this_tick = False

    def update(self):
        self.tick_damage_state()
        self.tick_status_effects()
        if self.health <= 0:
            self.die()
            return
        if self.attack_cooldown_ticks > 0:
            self.attack_cooldown_ticks -= 1
        if self.attack_animation_ticks > 0:
            self.attack_animation_ticks -= 1
        self.update_ai()
        self._tick_ambient_sound()
        self.move_update()
        self.tick_air_supply()
        if self.in_lava:
            self.lava_hurt()

    def tick_air_supply(self) -> bool:
        """Drain air with the eyes below the surface and return submersion."""
        submerged = False
        if self.in_water:
            x = math.floor(self.x + self.width * 0.5)
            eyes = self.y + getattr(self, "eye_height", self.height * 0.85)
            y = math.floor(eyes)
            block = self.world.get_block(x, y, getattr(self, "z", 0))
            submerged = block.block_id == "water" and eyes < y + block.fluid_height_ratio()
        if not submerged:
            self.air_supply = self.MAX_AIR_SUPPLY
        # Java 1.13 bubble column air supply.
        # elif getattr(block, "bubble_direction", 0):
        #     self.air_supply = min(self.MAX_AIR_SUPPLY, self.air_supply + 4)
        elif not (
            getattr(getattr(self, "gamemode", None), "name_id", "") in {"creative", "spectator"}
            or self.has_status_effect("water_breathing")
        ):
            helmet = getattr(self, "equipment", {}).get("head")
            respiration = helmet.get_enchantment_level("respiration") if helmet else 0
            if random.randrange(respiration + 1) == 0:
                self.air_supply -= 1
            if self.air_supply <= -20:
                self.air_supply = 0
                self.apply_damage(2, DROWN)
        return submerged

    def update_ai(self) -> None:
        pass

    def get_target(self):
        ai = getattr(self, "ai", None)
        getter = getattr(ai, "get_target", None)
        return getter() if callable(getter) else None

    def _new_ambient_sound_delay(self, *, initial: bool = False) -> int:
        interval = (
            self.initial_ambient_sound_interval
            if initial
            else self.ambient_sound_interval
        )
        low, high = int(interval[0]), int(interval[1])
        return random.randint(min(low, high), max(low, high))

    def _tick_ambient_sound(self) -> None:
        sound = self.get_sound("ambient")
        if self.silent or not sound:
            return
        self._ambient_sound_cooldown -= 1
        if self._ambient_sound_cooldown > 0:
            return
        self._ambient_sound_cooldown = self._new_ambient_sound_delay()
        server = getattr(self.world, "server", None)
        if server is not None:
            server.broadcast_sound(
                sound, self.x, self.y, getattr(self, "z", 0),
                volume=0.9, world=self.world,
            )

    def is_burning(self) -> bool:
        return not self.fire_immune and self.fire_ticks > 0

    def can_ignite(self) -> bool:
        mode = getattr(getattr(self, "gamemode", None), "name_id", None)
        return (
            not self.fire_immune
            and mode not in {"creative", "spectator"}
            and not self.has_status_effect("fire_resistance")
        )

    def _sync_fire_state(self) -> None:
        server = getattr(self.world, "server", None)
        send = getattr(server, "send_client_socket", None)
        if not callable(send):
            return
        players = tuple(getattr(server, "players", ()))
        if self not in players:
            return
        packet = {
            "__class__": "EntityUpdate",
            "uuid": str(self.uuid),
            "fire_ticks": max(0, int(self.fire_ticks)),
            "has_visual_fire": bool(self.has_visual_fire),
        }
        send(self, packet, "Forward")

    def clear_fire(self) -> None:
        if self.fire_ticks <= 0:
            self.fire_ticks = 0
            return
        self.fire_ticks = 0
        self._sync_fire_state()

    def tick_damage_state(self, *, apply_fire_damage: bool = True) -> None:
        if self.fire_ticks > 0:
            if self.in_water or self.fire_immune:
                self.clear_fire()
            else:
                if (
                    apply_fire_damage
                    and not self.in_lava
                    and self.fire_ticks % 20 == 0
                ):
                    self.apply_damage(1.0, ON_FIRE, source=None)
                self.fire_ticks -= 1
                if self.fire_ticks <= 0:
                    self.fire_ticks = 0
                    self._sync_fire_state()
        if self.hurt_time <= 0:
            self.hurt_time = 0
            self.last_hurt_damage = 0.0
            return
        self.hurt_time -= 1
        if self.hurt_time <= 0:
            self.hurt_time = 0
            self.last_hurt_damage = 0.0

    def set_seconds_on_fire(self, seconds: float) -> None:
        try:
            armor = getattr(self, "equipment", {})
            protection = max((stack.get_enchantment_level("fire_protection") for slot, stack in armor.items()
                              if slot in {"head", "chest", "legs", "feet"}), default=0)
            if protection:
                seconds = float(seconds) * (1 - .15 * protection)
            ticks = max(
                0,
                int(
                    math.ceil(
                        float(seconds)
                        * 20.0
                        * self.get_attribute_value("burning_time")
                    )
                ),
            )
        except (TypeError, ValueError, OverflowError):
            return
        if not self.can_ignite() or ticks <= self.fire_ticks:
            return
        self.fire_ticks = ticks
        self._sync_fire_state()

    def on_struck_by_lightning(self, lightning) -> None:
        from src.server.damange_type import LIGHTNING_BOLT

        # 1.8.9 lightning damage is separate from the subsequent burning.
        self.apply_damage(5.0, LIGHTNING_BOLT, source=None)
        if self.fire_ticks <= 0:
            self.set_seconds_on_fire(8.0)

    def lava_hurt(self) -> float:
        if not self.can_ignite():
            return 0.0
        self.set_seconds_on_fire(15.0)
        return self.apply_damage(4.0, LAVA, source=None)

    def can_take_damage(self, damage_type: type[DamageType] = GENERIC) -> bool:
        return self.receives_damage and not self.removed and self.health > 0

    def tick_entity_portal(self) -> bool:
        """Non-player portal travel, including entities with custom update loops."""
        cooldown = max(0, int(getattr(self, "portal_cooldown", 0)) - 1)
        self.portal_cooldown = cooldown
        layers = (0, 1) if int(getattr(self, "z", 0)) == 0 else (1,)
        for x in range(math.floor(self.x + 0.001), math.ceil(self.x + self.width - 0.001)):
            for y in range(math.floor(self.y + 0.001), math.ceil(self.y + self.height - 0.001)):
                for z in layers:
                    block = self.world.get_block(x, y, z)
                    if getattr(block, "block_id", None) == "end_portal" and z == 0 and self.y < y + 0.75:
                        from src.server.end_portal import request_end_entry
                        if request_end_entry(self, block.location):
                            return True
                    if getattr(block, "block_id", None) != "nether_portal":
                        continue
                    if cooldown:
                        self.portal_cooldown = 300
                        return False
                    destination_id = {"overworld": "nether", "nether": "overworld"}.get(self.world.id_name)
                    destination = self.world.server.worlds.get(destination_id)
                    if destination is None:
                        return False
                    from src.server.nether_portal import request_portal_destination

                    factor = 8.0 if self.world.id_name == "nether" else 0.125
                    arrival = request_portal_destination(destination, self.x * factor, self.y)
                    if arrival is None:
                        return False
                    tx, ty = arrival
                    self.world.remove_entity(self)
                    self.x, self.y, self.z = tx, ty, 0
                    self.portal_cooldown = 300
                    self.fall_distance = 0.0
                    self.teleport_revision = getattr(self, "teleport_revision", 0) + 1
                    destination.spawn_entity(self)
                    return True
        return False

    @staticmethod
    def _damage_type_has_tag(damage_type, tag: DamageTag) -> bool:
        checker = getattr(damage_type, "has_tag", None)
        if callable(checker):
            return bool(checker(tag))
        tags = getattr(damage_type, "tags", ())
        return tag in tags or tag.value in tags

    @staticmethod
    def calculate_armor_reduction(
        damage: float, armor: float, toughness: float
    ) -> float:
        damage = max(0.0, float(damage))
        armor = max(0.0, min(30.0, float(armor)))
        toughness = max(0.0, min(20.0, float(toughness)))
        effective_armor = min(
            20.0,
            max(armor * 0.2, armor - damage / (2.0 + toughness * 0.25)),
        )
        return damage * (1.0 - effective_armor / 25.0)

    def modify_damage_for_armor(
        self, damage: float, damage_type: type[DamageType]
    ) -> float:
        if self._damage_type_has_tag(damage_type, DamageTag.BYPASSES_ARMOR):
            return max(0.0, float(damage))
        try:
            armor, toughness = self.get_armor_attr()
            return self.calculate_armor_reduction(damage, armor, toughness)
        except (TypeError, ValueError):
            return max(0.0, float(damage))

    def apply_knockback(
        self,
        knockback: Vector,
        *,
        minecraft_18_melee: bool = False,
        minecraft_18_base: bool = True,
    ) -> bool:
        if not isinstance(knockback, Vector):
            raise TypeError("knockback must be a Vector")
        resistance = max(
            0.0,
            min(1.0, self.get_attribute_value("knockback_resistance")),
        )
        if minecraft_18_melee:
            # 1.8.9 LivingEntity.knockBack halves existing velocity before
            # adding the base impulse. The later sprint/enchantment addVelocity
            # bonus is deliberately separate and is not resistance-gated.
            horizontal_sign = 1.0 if knockback.x >= 0.0 else -1.0
            base_horizontal = horizontal_sign * min(0.4, abs(knockback.x))
            bonus_horizontal = knockback.x - base_horizontal
            base_vertical = max(-0.4, min(0.4, knockback.y))
            bonus_vertical = max(0.0, knockback.y - 0.4)
            applied = False
            if minecraft_18_base and random.random() >= resistance:
                self.motion.x = self.motion.x * 0.5 + base_horizontal
                self.motion.y = min(0.4, self.motion.y * 0.5 + base_vertical)
                applied = True
            self.motion.x += bonus_horizontal
            self.motion.y += bonus_vertical
            return applied or bool(bonus_horizontal or bonus_vertical)
        else:
            adjusted = knockback * (1.0 - resistance)
            self.motion.x += adjusted.x
            self.motion.y = max(self.motion.y, adjusted.y)
        return True

    def apply_damage(
        self,
        amount: float,
        damage_type: type[DamageType] = GENERIC,
        source=None,
        knockback: Vector | None = None,
        *,
        allow_zero_damage: bool = False,
    ) -> float:
        try:
            raw_damage = float(amount)
        except (TypeError, ValueError):
            return 0.0
        if (
            not math.isfinite(raw_damage)
            or raw_damage < 0.0
            or (raw_damage == 0.0 and not allow_zero_damage)
            or not self.can_take_damage(damage_type)
        ):
            return 0.0

        if (
            self.fire_immune or self.has_status_effect("fire_resistance")
        ) and self._damage_type_has_tag(damage_type, DamageTag.IS_FIRE):
            return 0.0

        bypasses_cooldown = self._damage_type_has_tag(
            damage_type, DamageTag.BYPASSES_COOLDOWN
        )
        already_hurt = self.hurt_time > 0 and not bypasses_cooldown
        if already_hurt:
            if raw_damage <= self.last_hurt_damage:
                return 0.0
            damage_to_process = raw_damage - self.last_hurt_damage
            self.last_hurt_damage = raw_damage
        else:
            damage_to_process = raw_damage
            self.last_hurt_damage = raw_damage
            self.hurt_time = 10

        # 零伤害命中仍会受击，但不磨损护甲或消耗吸收生命。
        reduced_damage = (
            self.modify_damage_for_armor(damage_to_process, damage_type)
            if damage_to_process > 0.0
            else 0.0
        )
        resistance = self.get_status_effect("resistance")
        if resistance is not None and not self._damage_type_has_tag(
            damage_type, DamageTag.BYPASSES_EFFECTS
        ):
            reduced_damage *= max(0.0, 1.0 - 0.2 * (resistance.amplifier + 1))
        absorbed = min(max(0.0, reduced_damage), self.absorption_amount)
        self.absorption_amount -= absorbed
        reduced_damage = max(0.0, reduced_damage - absorbed)
        old_health = float(self.health)
        self.health = max(0.0, old_health - reduced_damage)
        actual_damage = absorbed + old_health - self.health
        if actual_damage <= 0 and not (allow_zero_damage and raw_damage == 0.0):
            return 0.0

        self.last_damage_type = damage_type
        self.last_damage_source = source
        if knockback is not None:
            self.apply_knockback(
                knockback,
                minecraft_18_melee=damage_type in {PLAYER_ATTACK, MOB_ATTACK, ARROW},
                minecraft_18_base=not already_hurt,
            )
        self.on_damage_applied(actual_damage, raw_damage, damage_type, source)
        from src.server.damange_type import THORNS
        if source is not None and damage_type is not THORNS:
            armor = getattr(self, "equipment", {})
            enchanted = [stack for slot, stack in armor.items()
                         if slot in {"head", "chest", "legs", "feet"}
                         and stack.get_enchantment_level("thorns") > 0]
            if enchanted:
                level = max(stack.get_enchantment_level("thorns") for stack in enchanted)
                selected = random.choice(enchanted)
                if random.random() < .15 * level:
                    source.apply_damage(random.randint(1, 4), THORNS, source=self)
                    selected.hurt_and_break(3, self)
                else:
                    selected.hurt_and_break(1, self)
        return actual_damage

    def on_damage_applied(
        self,
        actual_damage: float,
        raw_damage: float,
        damage_type: type[DamageType],
        source,
    ) -> None:
        sound = self.get_hurt_sound(damage_type, actual_damage)
        server = getattr(self.world, "server", None)
        if sound and not self.silent and server is not None:
            server.broadcast_sound(sound, self.x, self.y, getattr(self, "z", 0), world=self.world,
                                   **self._sound_options())
        ai = getattr(self, "ai", None)
        notifier = getattr(ai, "on_hurt", None)
        if callable(notifier) and self.health > 0:
            notifier(source)

    def _sound_options(self):
        return {}

    def get_hurt_sound(
        self, damage_type: type[DamageType], actual_damage: float
    ) -> str | None:
        return None if self.health <= 0 else self.get_sound("hurt")

    def get_sound(self, event: str) -> str | None:
        sound = self.sounds.get(event)
        return str(sound) if sound else None

    def get_attack_damage(self, target=None) -> float:
        return max(0.0, float(getattr(self, "attack_damage", 1.0)))

    def get_attack_knockback(self, target, bonus_levels: float = 0.0) -> Vector:
        source_center = self.x + self.width * 0.5
        target_center = target.x + target.width * 0.5
        delta_x = target_center - source_center
        if abs(delta_x) < 1e-8:
            delta_x = 1.0 if int(getattr(self, "facing", 1)) == 1 else -1.0
        bonus = max(
            0.0,
            float(bonus_levels) + self.get_attribute_value("attack_knockback"),
        )
        strength = 0.4 + bonus * 0.5
        vertical = 0.4 + (0.1 if bonus else 0.0)
        return Vector(strength if delta_x > 0 else -strength, vertical)

    def attack(
        self,
        target,
        damage_type: type[DamageType] | None = None,
        amount: float | None = None,
        knockback: Vector | None = None,
    ) -> float:
        if target is self or not hasattr(target, "apply_damage"):
            return 0.0
        if damage_type is None:
            damage_type = PLAYER_ATTACK if self.entity_id == "player" else MOB_ATTACK
        if amount is None:
            amount = self.get_attack_damage(target)
        if knockback is None:
            knockback = self.get_attack_knockback(target)
        return target.apply_damage(
            amount, damage_type, source=self, knockback=knockback
        )

    def try_attack(self, target) -> bool:
        if self.attack_cooldown_ticks > 0:
            return False
        self.attack_cooldown_ticks = self.attack_interval_ticks
        self.attack_animation_ticks = self.attack_animation_duration
        return self.attack(target) > 0

    def get_display_name_data(self):
        custom_name = getattr(self, "name", None)
        if custom_name:
            return str(custom_name)
        if self.translation_key:
            return {"translate": self.translation_key}
        return self.entity_id.replace("_", " ").title()

    def get_death_message(self) -> dict:
        damage_type = self.last_damage_type or GENERIC
        message_id = getattr(damage_type, "message_id", "generic") or "generic"
        args = [self.get_display_name_data()]
        source = self.last_damage_source
        if source is not None:
            name_getter = getattr(source, "get_display_name_data", None)
            args.append(name_getter() if callable(name_getter) else str(source))
        builder = getattr(damage_type, "get_death_info", None)
        if callable(builder):
            return builder(*args)
        return {"key": f"death.attack.{message_id}", "args": args}

    def die(self) -> None:
        if not self.emit_death_effects():
            return
        remover = getattr(self.world, "remove_entity", None)
        if callable(remover):
            remover(self)

    def emit_death_effects(self) -> bool:
        if self._death_handled or self.removed:
            return False
        self._death_handled = True
        server = getattr(self.world, "server", None)
        death_sound = self.get_sound("death")
        if death_sound and not self.silent and server is not None:
            server.broadcast_sound(death_sound, self.x, self.y, getattr(self, "z", 0), world=self.world,
                                   **self._sound_options())
        self.spawn_death_particles()
        if self.entity_id != "player" and game_rule_enabled(self.world, "doMobLoot"):
            self.spawn_drops()
            self.spawn_experience_reward()
        return True

    def get_experience_reward(self) -> int:
        return max(0, int(getattr(self, "experience_reward", 0)))

    def spawn_experience_reward(self) -> None:
        source = self.last_damage_source
        if getattr(source, "entity_id", None) != "player":
            return
        reward = self.get_experience_reward()
        spawner = getattr(self.world, "spawn_experience", None)
        if reward > 0 and callable(spawner):
            spawner(
                self.x + self.width * 0.5,
                self.y + self.height * 0.5,
                getattr(self, "z", 0),
                reward,
            )

    def spawn_death_particles(self) -> None:
        spawn_particle = getattr(self.world, "spawn_particle", None)
        if not callable(spawn_particle):
            return
        from src.server.particles import GENERIC

        spawn_particle(
            GENERIC(
                self.x + self.width * 0.5,
                self.y + self.height * 0.5,
                getattr(self, "z", 0),
                count=20,
                motion=(0.0, 0.025),
                data={
                    "position_spread": [self.width * 0.65, self.height * 0.65],
                    "motion_spread": [0.07, 0.05],
                },
            )
        )

    def drop_item_stack(self, stack, *, speed: float = 0.3, pickup_delay: int = 10):
        if stack is None or stack.is_empty() or stack.amount <= 0:
            return None
        spawn_entity = getattr(self.world, "spawn_entity", None)
        if not callable(spawn_entity):
            return None
        from src.server.entities.item import Item

        direction = 1.0 if int(getattr(self, "facing", 1)) == 1 else -1.0
        angle = math.radians(float(getattr(self, "look_angle", 0.0)))
        forward_x = direction * math.cos(angle)
        forward_y = direction * math.sin(angle)
        head_x = self.x + self.width * 0.5
        head_y = self.y + max(0.1, self.height * 0.85)
        launch_offset = max(0.2, self.width * 0.5 + 0.08)
        dropped = Item(
            head_x + forward_x * launch_offset,
            head_y + forward_y * launch_offset,
            self.world,
            stack,
            int(getattr(self, "z", 0)),
        )
        launch_speed = max(0.0, float(speed))
        dropped.motion.x = forward_x * launch_speed
        dropped.motion.y = forward_y * launch_speed
        dropped.pickup_delay = max(0, int(pickup_delay))
        spawn_entity(dropped)
        return dropped

    def spawn_drops(self) -> None:
        drops = self.get_drops()
        source = self.last_damage_source
        looting = 0
        if getattr(source, "entity_id", None) == "player":
            looting = source.inventory[source.selected_slot].get_enchantment_level("looting")
        if looting:
            # Common drops receive an independent [0, Looting] bonus in 1.8.
            # Include zero-count base drops, which get_drops normally omits.
            eligible = {
                "zombie": ("rotten_flesh",), "zombie_villager": ("rotten_flesh",),
                "zombie_pigman": ("rotten_flesh", "gold_nugget"),
                "skeleton": ("bone", "arrow"), "wither_skeleton": ("bone", "coal"),
                "spider": ("string",), "cave_spider": ("string",),
                "creeper": ("gunpowder",), "enderman": ("ender_pearl",),
                "ghast": ("ghast_tear", "gunpowder"), "blaze": ("blaze_rod",),
                "magma_cube": ("magma_cream",),
                "cow": ("leather", "cooked_beef" if self.fire_ticks > 0 else "raw_beef"),
                "pig": ("cooked_porkchop" if self.fire_ticks > 0 else "raw_porkchop",),
                "chicken": ("feather", "cooked_chicken" if self.fire_ticks > 0 else "raw_chicken"),
            }.get(self.entity_id, ())
            if getattr(self, "is_baby", False) or (self.entity_id == "magma_cube" and getattr(self, "size", 1) <= 1):
                eligible = ()
            from src.server.item_class import ItemStack
            from src.server.materials import get_material_by_id
            for name in eligible:
                bonus = random.randrange(looting + 1)
                if not bonus:
                    continue
                found = next((stack for stack in drops if stack.material.name_id == name), None)
                if found is not None:
                    found.amount += bonus
                else:
                    drops.append(ItemStack(get_material_by_id(name), bonus))
        for stack in drops:
            if stack is None or stack.is_empty() or stack.amount <= 0:
                continue
            self.drop_item_stack(stack, speed=0.1, pickup_delay=10)

    def get_armor_attr(self):
        """
        返回实体的护甲值和盔甲韧性
        :return:
        """
        return (
            self.get_attribute_value("armor"),
            self.get_attribute_value("armor_toughness"),
        )

    def calc_entity_distance(self, other: UUID | str) -> float:
        """
        计算实体到另一个实体之间的距离
        :param other: 可为实体对象/实体UUID/实体UUID的字符串形式
        :return: float 距离
        """
        if isinstance(other, UUID):
            other: Entity = self.world.entities[str(other)]
        if isinstance(other, str):
            other: Entity = self.world.entities[other]
        xd = self.x - other.x
        yd = self.y - other.y
        distance = math.sqrt(xd**2 + yd**2)
        return distance

    def get_drops(self):
        from src.server.item_class import ItemStack

        result = []
        for stack in self.drops:
            if stack is None or getattr(stack, "amount", 0) <= 0:
                continue
            result.append(
                ItemStack(
                    stack.material,
                    int(stack.amount),
                    dict(getattr(stack, "nbt", {})),
                )
            )
        return result
