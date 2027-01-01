# Commented and arranged by ChatGPT
import math
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.client.client_main import Client

import pygame

from src.client.entity_skeleton import PlayerSkeleton
from src.server.entities.falling_block import FallingBlockSkeleton
from src.server.entities.primed_tnt import PrimedTNTSkeleton
from src.server.entities.zombie import ZombieSkeleton
from src.client.nether_entities import PigmanSkeleton, NetherSkeleton, RegularSkeleton, NetherMobSkeleton
from src.server.entities.chicken import ChickenSkeleton
from src.server.entities.cow import CowSkeleton
from src.server.entities.pig import PigSkeleton
from src.server.entities.sheep import SheepSkeleton
from src.server.entities.snow_ball import SnowBallSkeleton
from src.server.entities.egg import EggSkeleton
from src.server.entities.ender_pearl import EnderPearlSkeleton
from src.server.entities.ender_eye import EnderEyeSkeleton
from src.client.ender_entities import EndermanSkeleton, EndermiteSkeleton
from src.client.aquatic import AquaticSkeleton, TEXTURES as AQUATIC_TEXTURES
from src.client.hostile_models import CreeperSkeleton, SpiderSkeleton
from src.server.entities.arrow import ArrowSkeleton
from src.server.blocks import get_block_by_id
from src.server.item_class import ItemStack
from src.server.location import Location, Vector
from src.server.materials import get_material_by_id
from src.server.utils import client_method
from src.server.attributes import AttributeMap
from src.server.status_effects import StatusEffectInstance, get_status_effect
from src.server.experience import experience_orb_icon


class ItemEntityRenderer:
    COPY_OFFSETS = (
        (0.000, 0.000),
        (-0.095, 0.035),
        (0.080, 0.070),
        (-0.040, -0.075),
        (0.070, -0.040),
    )

    @client_method
    def __init__(self, entity, client=None):
        self.client = client
        self.entity = entity
        self.created_at = time.perf_counter()

    def update(self):
        pass

    @staticmethod
    def get_render_copy_count(amount: int) -> int:
        amount = max(0, int(amount))
        if amount >= 49:
            return 5
        if amount >= 33:
            return 4
        if amount >= 17:
            return 3
        if amount >= 2:
            return 2
        return 1

    @classmethod
    def get_copy_offsets(cls, amount: int):
        return cls.COPY_OFFSETS[: cls.get_render_copy_count(amount)]

    def draw(self):
        item = getattr(self.entity, "item", None)
        if item is None or item.is_empty():
            return
        render = self.client.render
        texture = item.get_texture(render.trans_scale * 0.36, shadow=True)
        if texture is None:
            return
        bob = (
            math.sin((time.perf_counter() - self.created_at) * 4.0)
            * render.block_size
            * 0.04
        )
        sx, sy = render.trans_world_location((self.entity.x, self.entity.y + 0.22))

        tint = render.get_world_light_tint(self.entity.x, self.entity.y)
        texture = render.get_tinted_surface(texture, tint)
        origin_x = sx - texture.get_width() / 2
        origin_y = sy - texture.get_height() / 2 + bob
        for offset_x, offset_y in self.get_copy_offsets(item.amount):
            render.blit(
                texture,
                (
                    round(origin_x + offset_x * render.block_size),
                    round(origin_y + offset_y * render.block_size),
                ),
            )


class ExperienceOrbRenderer:
    TEXTURE_KEY = "entity.experience_orb"

    @client_method
    def __init__(self, entity, client=None):
        self.client = client
        self.entity = entity
        self._frame_icon = None
        self._frame = None
        self._render_cache_key = None
        self._rendered_surface = None

    @staticmethod
    def get_frame_rect(value: int) -> tuple[int, int, int, int]:
        icon = experience_orb_icon(value)
        return (icon % 4 * 16, icon // 4 * 16, 16, 16)

    @staticmethod
    def get_color(age: float) -> tuple[int, int, int]:
        phase = float(age) / 2.0
        red = int((math.sin(phase) + 1.0) * 0.5 * 255.0)
        blue = int((math.sin(phase + math.pi * 4.0 / 3.0) + 1.0) * 0.1 * 255.0)
        return red, 255, blue

    def _get_frame(self):
        value = max(1, int(getattr(self.entity, "experience_value", 1)))
        icon = experience_orb_icon(value)
        if self._frame is not None and icon == self._frame_icon:
            return self._frame
        sheet = self.client.resources_manager.get_texture_img(self.TEXTURE_KEY)
        self._frame = sheet.subsurface(self.get_frame_rect(value)).copy()
        self._frame_icon = icon
        return self._frame

    def update(self):
        pass

    def draw(self):
        render = self.client.render
        frame = self._get_frame()
        age = float(getattr(self.entity, "orb_age", 0))
        size = max(1, round(render.block_size * 0.5))

        world_tint = render.get_world_light_tint(self.entity.x, self.entity.y)
        glow_tint = tuple(
            round(channel + (255 - channel) * 7 / 15) for channel in world_tint
        )
        color = self.get_color(age)
        cache_key = (self._frame_icon, color, size, glow_tint)
        if cache_key != self._render_cache_key:
            colored = self.client.resources_manager.stain_grayscale(frame, color)
            colored = pygame.transform.scale(colored, (size, size))
            colored.set_alpha(128)
            self._rendered_surface = render.get_tinted_surface(colored, glow_tint)
            self._render_cache_key = cache_key
        colored = self._rendered_surface
        center_x = self.entity.x + self.entity.width * 0.5
        center_y = self.entity.y + self.entity.height * 0.5 + 0.1
        sx, sy = render.trans_world_location((center_x, center_y))
        render.blit(
            colored,
            (
                round(sx - colored.get_width() * 0.5),
                round(sy - colored.get_height() * 0.5),
            ),
        )


class ClientEntity:
    def __init__(self, client: "Client", packet: dict) -> None:
        self.client = client
        self.uuid = str(packet.get("uuid", ""))
        self.entity_id = packet.get("entity_id", "null")
        self.x = float(packet.get("x", 0.0))
        self.y = float(packet.get("y", 0.0))
        self.z = int(packet.get("z", 0))
        self.width = float(packet.get("width", 1.0))
        self.height = float(packet.get("height", 1.0))
        self.motion = Vector(0.0, 0.0)
        self.facing = int(packet.get("facing", 0))
        self.sneaking = bool(packet.get("sneaking", False))
        self.sprinting = bool(packet.get("sprinting", False))
        self.on_ground = bool(packet.get("on_ground", False))
        self.health = float(packet.get("health", 20))
        self.max_health = float(packet.get("max_health", 20))
        self.absorption_amount = float(packet.get("absorption_amount", 0.0))
        self.active_effects = {}
        self.attributes = AttributeMap()
        self.hurt_time = int(packet.get("hurt_time", 0))
        self.aggressive = bool(packet.get("aggressive", False))
        self.look_angle = float(packet.get("look_angle", 0.0))
        self.attack_animation_ticks = int(packet.get("attack_animation_ticks", 0))
        self.attackable = bool(packet.get("attackable", True))
        self.gamemode = str(packet.get("gamemode", "survival"))
        self.experience_value = max(1, int(packet.get("experience_value", 1)))
        self.orb_age = max(0, int(packet.get("orb_age", 0)))
        self.orb_count = max(1, int(packet.get("orb_count", 1)))
        self.is_baby = bool(packet.get("is_baby", False))
        self.age_scale = float(packet.get("age_scale", 1.0))
        self.flap_speed = float(packet.get("flap_speed", 0.0))
        self.sheared = bool(packet.get("sheared", False))
        self.wool_color = packet.get("wool_color", "white")
        self.eat_animation_ticks = int(packet.get("eat_animation_ticks", 0))
        self.saddled = bool(packet.get("saddled", False))
        self.projectile_age = max(0, int(packet.get("projectile_age", 0)))
        self.owner_uuid = packet.get("owner_uuid")
        self.in_ground = bool(packet.get("in_ground", False))
        self.fire_ticks = max(0, int(packet.get("fire_ticks", 0)))
        self.has_visual_fire = bool(packet.get("has_visual_fire", False))
        self.critical = bool(packet.get("critical", False))
        self.flame = bool(packet.get("flame", False))
        self.shake_time = max(0, int(packet.get("shake_time", 0)))
        self.breaking = bool(packet.get("breaking", False))
        self.eating = bool(packet.get("eating", False))
        self.blocking = bool(packet.get("blocking", False))
        self.using_bow = bool(packet.get("using_bow", False))
        self.bow_draw_ticks = max(0, int(packet.get("bow_draw_ticks", 0)))
        self.sleeping = bool(packet.get("sleeping", False))
        self.sleeping_bed = packet.get("sleeping_bed")
        self.break_progress = float(packet.get("break_progress", 0.0))
        raw_break_target = packet.get("break_target")
        self.break_target = (
            tuple(raw_break_target[:3])
            if isinstance(raw_break_target, (list, tuple))
            else None
        )
        self.fuse = int(packet.get("fuse", 0))
        self.initial_fuse = int(packet.get("initial_fuse", self.fuse))
        self.name = packet.get("name", self.uuid[:8])
        self.block = None
        self.equipment = {
            slot: ItemStack(get_material_by_id("air"), 0)
            for slot in ("offhand", "head", "chest", "legs", "feet")
        }
        self._equipment_payload = {}
        self._item_payload = None
        self._held_item_payload = None
        self.skeleton = None
        self.apply_packet(packet, initial=True)

    def apply_packet(self, packet: dict, *, initial: bool = False):
        self.tracking_range = int(packet.get("tracking_range", getattr(self, "tracking_range", 0)))
        for key, default in (("dragon_yaw", 90.0), ("dragon_turn", 0.0), ("dragon_anim", 0.0)):
            setattr(self, key, float(packet.get(key, getattr(self, key, default))))
        for key in ("dragon_age", "dragon_death_ticks"):
            setattr(self, key, int(packet.get(key, getattr(self, key, 0))))
        self.dragon_history = packet.get("dragon_history", getattr(self, "dragon_history", []))
        if "dragon_age" in packet or initial:
            self.dragon_received_at = time.perf_counter()
        self.inner_rotation = int(packet.get("inner_rotation", getattr(self, "inner_rotation", 0)))
        self.healing_crystal_uuid = packet.get("healing_crystal_uuid", getattr(self, "healing_crystal_uuid", None))
        self.lightning_state = int(packet.get("lightning_state", getattr(self, "lightning_state", -1)))
        self.bolt_vertex = int(packet.get("bolt_vertex", getattr(self, "bolt_vertex", 0)))
        for key, default in (("swell_state", -1), ("fuse_ticks", 0), ("fuse_time", 30)):
            setattr(self, key, int(packet.get(key, getattr(self, key, default))))
        for key in ("powered", "climbing"):
            setattr(self, key, bool(packet.get(key, getattr(self, key, False))))
        self.screaming = bool(packet.get("screaming", getattr(self, "screaming", False)))
        self.carried_block = packet.get("carried_block", getattr(self, "carried_block", None))
        self.teleport_revision = int(packet.get("teleport_revision", getattr(self, "teleport_revision", 0)))
        old_attack_animation_ticks = self.attack_animation_ticks
        new_x = float(packet.get("x", self.x))
        new_y = float(packet.get("y", self.y))

        self.entity_id = packet.get("entity_id", self.entity_id)
        self.x = new_x
        self.y = new_y
        self.z = int(packet.get("z", self.z))
        self.width = float(packet.get("width", self.width))
        self.height = float(packet.get("height", self.height))
        motion = packet.get("motion", {})
        self.motion.x = float(motion.get("x", self.motion.x))
        self.motion.y = float(motion.get("y", self.motion.y))
        self.facing = int(packet.get("facing", self.facing))
        self.body_facing = int(packet.get("body_facing", self.facing))
        self.front_view = packet.get("front_view") is True
        self.sneaking = bool(packet.get("sneaking", self.sneaking))
        self.sprinting = bool(packet.get("sprinting", self.sprinting))
        self.on_ground = bool(packet.get("on_ground", self.on_ground))
        self.health = float(packet.get("health", self.health))
        self.max_health = float(packet.get("max_health", self.max_health))
        self.absorption_amount = float(
            packet.get("absorption_amount", self.absorption_amount)
        )
        if "active_effects" in packet:
            effects = {}
            for entry in packet.get("active_effects", []):
                if not isinstance(entry, dict):
                    continue
                try:
                    instance = StatusEffectInstance.from_dict(entry)
                except (TypeError, ValueError):
                    continue
                effect = get_status_effect(instance.effect_id)
                if effect is not None and instance.duration != 0:
                    effects[effect.id] = instance
            self.active_effects = effects
        if "attributes" in packet and packet["attributes"] != getattr(self, "_last_attribute_payload", None):
            self.attributes.apply_sync_snapshot(packet["attributes"])
            self._last_attribute_payload = packet["attributes"]
        self.hurt_time = int(packet.get("hurt_time", self.hurt_time))
        self.aggressive = bool(packet.get("aggressive", self.aggressive))
        self.look_angle = float(packet.get("look_angle", self.look_angle))
        self.attack_animation_ticks = int(
            packet.get("attack_animation_ticks", self.attack_animation_ticks)
        )
        self.attackable = bool(packet.get("attackable", self.attackable))
        self.gamemode = str(packet.get("gamemode", self.gamemode))
        self.experience_value = max(
            1, int(packet.get("experience_value", self.experience_value))
        )
        self.orb_age = max(0, int(packet.get("orb_age", self.orb_age)))
        self.orb_count = max(1, int(packet.get("orb_count", self.orb_count)))
        self.is_baby = bool(packet.get("is_baby", self.is_baby))
        if "profession" in packet:
            self.profession = int(packet["profession"])
        if "converting" in packet:
            self.converting = bool(packet["converting"])
        self.age_scale = float(packet.get("age_scale", self.age_scale))
        self.flap_speed = float(packet.get("flap_speed", self.flap_speed))
        self.sheared = bool(packet.get("sheared", self.sheared))
        self.wool_color = packet.get("wool_color", self.wool_color)
        self.eat_animation_ticks = int(
            packet.get("eat_animation_ticks", self.eat_animation_ticks)
        )
        self.saddled = bool(packet.get("saddled", self.saddled))
        self.projectile_age = max(
            0, int(packet.get("projectile_age", self.projectile_age))
        )
        self.owner_uuid = packet.get("owner_uuid", self.owner_uuid)
        self.in_ground = bool(packet.get("in_ground", self.in_ground))
        self.fire_ticks = max(0, int(packet.get("fire_ticks", self.fire_ticks)))
        self.has_visual_fire = bool(packet.get("has_visual_fire", self.has_visual_fire))
        self.critical = bool(packet.get("critical", self.critical))
        self.flame = bool(packet.get("flame", self.flame))
        self.shake_time = max(0, int(packet.get("shake_time", self.shake_time)))
        self.breaking = bool(packet.get("breaking", self.breaking))
        self.eating = bool(packet.get("eating", self.eating))
        self.blocking = bool(packet.get("blocking", self.blocking))
        self.using_bow = bool(packet.get("using_bow", self.using_bow))
        self.bow_draw_ticks = max(
            0, int(packet.get("bow_draw_ticks", self.bow_draw_ticks))
        )
        self.sleeping = bool(packet.get("sleeping", self.sleeping))
        if "sleeping_bed" in packet:
            self.sleeping_bed = packet.get("sleeping_bed")
        self.break_progress = float(packet.get("break_progress", self.break_progress))
        if "break_target" in packet:
            raw_break_target = packet.get("break_target")
            self.break_target = (
                tuple(raw_break_target[:3])
                if isinstance(raw_break_target, (list, tuple))
                and len(raw_break_target) >= 3
                else None
            )
        elif not self.breaking:
            self.break_target = None
        self.fuse = int(packet.get("fuse", self.fuse))
        self.initial_fuse = int(packet.get("initial_fuse", self.initial_fuse))
        self.name = packet.get("name", self.name)

        block_data = packet.get("block_data")
        if block_data:
            block = get_block_by_id(block_data["id"])
            block.write_nbt(block_data.get("nbt", {}))
            block.location = Location(
                self.client.client_world,
                math.floor(self.x),
                math.floor(self.y),
                self.z,
            )
            self.block = block
        if self.entity_id == "item_frame":
            self.frame_rotation = int(packet.get("frame_rotation", getattr(self, "frame_rotation", 0)))
        item_data = packet.get("item_data")
        if item_data and item_data != self._item_payload:
            self.item = ItemStack(
                get_material_by_id(item_data.get("id", "air")),
                int(item_data.get("amount", 1)),
                item_data.get("nbt", {}),
            )
            self._item_payload = item_data
        held_item_data = packet.get("held_item_data")
        if held_item_data is not None and held_item_data != self._held_item_payload:
            self.held_item = ItemStack(
                get_material_by_id(held_item_data.get("id", "air")),
                int(held_item_data.get("amount", 0)),
                held_item_data.get("nbt", {}),
            )
            self._held_item_payload = held_item_data
        equipment_data = packet.get("equipment_data")
        if isinstance(equipment_data, dict):
            for slot in self.equipment:
                entry = equipment_data.get(slot)
                if not isinstance(entry, dict) or entry == self._equipment_payload.get(slot):
                    continue
                self.equipment[slot] = ItemStack(
                    get_material_by_id(entry.get("id", "air")),
                    int(entry.get("amount", 0)),
                    entry.get("nbt", {}),
                )
                self._equipment_payload[slot] = entry
        self._ensure_skeleton()
        if isinstance(self.skeleton, AquaticSkeleton):
            # self.puff_ticks = int(packet.get("puff_ticks", 0))  # Java 1.13 pufferfish.
            if "squid_pose" in packet:
                self.squid_pose = packet["squid_pose"]
                self.squid_received_at = time.perf_counter()
            self.spikes = packet.get("spikes", False)
            self.beam = packet.get("beam")
            if "beam" in packet:
                self.skeleton.update_sound(self.beam)
        if (
            self.entity_id == "player"
            and self.skeleton is not None
            and (
                (initial and self.attack_animation_ticks > 0)
                or self.attack_animation_ticks > old_attack_animation_ticks
            )
        ):
            self.skeleton.trigger_swing()

    def get_damage_parts(self):
        if self.entity_id == "ender_dragon":
            from src.server.dragon_geometry import dragon_parts
            return dragon_parts(self)
        return (self,)

    def _ensure_skeleton(self):
        if self.skeleton is not None:
            return
        from src.server.entity_registry import get_entity_type
        entity_type = get_entity_type(self.entity_id)
        renderer = getattr(entity_type, "client_renderer", None)
        if renderer is not None:
            self.skeleton = renderer(self)
            return
        render_id = self.entity_id
        if entity_type is not None and ":" in render_id:
            # A Mod subclass of an existing mob can reuse its builtin renderer.
            for base in entity_type.__mro__[1:]:
                inherited_id = vars(base).get("entity_id")
                if isinstance(inherited_id, str) and inherited_id and ":" not in inherited_id:
                    render_id = inherited_id
                    break
        if render_id in AQUATIC_TEXTURES:
            self.skeleton = AquaticSkeleton(self, client=self.client)
        elif render_id == "player":
            self.skeleton = PlayerSkeleton(self, pinned=False)
        elif render_id == "falling_block":
            self.skeleton = FallingBlockSkeleton(self)
        elif render_id == "item":
            self.skeleton = ItemEntityRenderer(self)
        elif render_id == "experience_orb":
            self.skeleton = ExperienceOrbRenderer(self)
        elif render_id == "zombie":
            self.skeleton = ZombieSkeleton(self)
        elif render_id == "creeper":
            self.skeleton = CreeperSkeleton(self)
        elif render_id == "spider":
            self.skeleton = SpiderSkeleton(self)
        elif render_id == "enderman":
            self.skeleton = EndermanSkeleton(self)
        elif render_id == "endermite":
            self.skeleton = EndermiteSkeleton(self)
        elif render_id == "zombie_pigman":
            self.skeleton = PigmanSkeleton(self)
        elif render_id == "wither_skeleton":
            self.skeleton = NetherSkeleton(self)
        elif render_id == "skeleton":
            self.skeleton = RegularSkeleton(self)
        elif render_id in {"ghast", "blaze", "magma_cube", "slime", "fireball", "small_fireball"}:
            self.skeleton = NetherMobSkeleton(self)
        elif render_id == "chicken":
            self.skeleton = ChickenSkeleton(self)
        elif render_id == "cow":
            self.skeleton = CowSkeleton(self)
        elif render_id == "pig":
            self.skeleton = PigSkeleton(self)
        elif render_id == "sheep":
            self.skeleton = SheepSkeleton(self)
        elif render_id == "primed_tnt":
            self.skeleton = PrimedTNTSkeleton(self)
        elif render_id == "snowball":
            self.skeleton = SnowBallSkeleton(self)
        elif render_id == "egg":
            self.skeleton = EggSkeleton(self)
        elif render_id == "ender_pearl":
            self.skeleton = EnderPearlSkeleton(self)
        elif render_id == "ender_eye":
            self.skeleton = EnderEyeSkeleton(self)
        elif render_id in {"ender_crystal", "ender_dragon"}:
            from src.client.end_entities import EnderCrystalSkeleton, EnderDragonSkeleton
            self.skeleton = (EnderCrystalSkeleton(self) if render_id == "ender_crystal"
                             else EnderDragonSkeleton(self))
        elif render_id == "arrow":
            self.skeleton = ArrowSkeleton(self)
