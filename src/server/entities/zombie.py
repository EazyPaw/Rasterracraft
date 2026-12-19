# Commented and arranged by ChatGPT
import math
import random
import time
from itertools import islice

import pygame

from src.client.entity_skeleton import BodyPart, EntitySkeleton, PlayerSkeleton
from src.server.entities.animal import Ageable
from src.server.entity import Entity
from src.server.entity_AI import ZombieAI
from src.server.entity_registry import register_entity
from src.server.item_class import ItemStack
from src.server.materials import ROTTEN_FLESH
from src.server.mob_rules import tick_sunlight_burning
from src.server.status_effects import StatusEffectInstance
from src.server.utils import client_method


@register_entity
class Zombie(Entity):
    undead = True
    entity_id = "zombie"
    translation_key = "entity.Zombie.name"
    sounds = {
        "ambient": "mob.zombie.say",
        "hurt": "mob.zombie.hurt",
        "death": "mob.zombie.death",
    }
    experience_reward = 5

    def __init__(self, x: float, y: float, world, z: int = 0):
        super().__init__(float(x), float(y), world)
        self.entity_id = "zombie"
        self.z = int(z)
        self.width = 0.6
        self.height = 1.95
        self.max_health = 20.0
        self.health = self.max_health

        self.move_speed = 0.1
        self.movement_acceleration = 0.05
        self.interact_range = 1.5
        self.attack_damage = 3.0
        rotten_flesh = random.randint(0, 2)
        self.drops = (
            [ItemStack(ROTTEN_FLESH(), rotten_flesh)] if rotten_flesh > 0 else []
        )
        self.ai = ZombieAI(self)

    def update_ai(self) -> None:
        if not getattr(self, "is_baby", False):
            tick_sunlight_burning(self)
        self.ai.tick()


class ZombieSkeleton(PlayerSkeleton):
    texture_path = "entity.zombie.zombie"
    # 僵尸复用玩家的动作计算，但当前模型没有玩家专用的盔甲渲染部件。
    ARMOR_SOURCE_PARTS = {}

    @client_method
    def __init__(self, entity, client=None):
        EntitySkeleton.__init__(self, client, self.texture_path, entity)
        self.size = self.VISUAL_HEIGHT_BLOCKS / self.AUTHORED_HEIGHT_BLOCKS
        self._pinned = False
        self._visual_center = (
            getattr(entity, "width", 0.6) * 0.5,
            self.VISUAL_HEIGHT_BLOCKS / 2,
        )
        self.walk_time = 0.0
        self._swing_time = -1.0
        self._smoothed_head_angle = 0.0
        self._last_facing = self.facing
        self._last_update_time = time.perf_counter()
        self._last_x = entity.x
        self._last_y = entity.y
        self._current_texture_side = None
        self._held_item_key = None
        self._held_item_pivot = (0.0, 0.0)
        self._held_item_anchor = (0.5, 0.5)
        self._held_item_offset = (0.0, 0.0)
        self._held_item_scale = 0.7
        self._held_item_rotation = 0.0
        self._held_item_textures = {}
        self._held_item_pivots = {}
        self._held_item_texture_side = None
        self._build_zombie_body()
        self._apply_pose(instant=True)
        self.conv_size()

    def _update_armor_textures(self):
        """僵尸没有盔甲渲染层，不进入 PlayerSkeleton 的盔甲缓存流程。"""

    def _build_zombie_body(self):
        self._part_textures = self._biped_textures()
        textures = self._part_textures[self.RIGHT]
        empty = pygame.Surface((1, 1), pygame.SRCALPHA)
        self.body = {
            "back_arm": BodyPart(
                "back_arm", textures["back_arm"], (0.50, 1.50), (2, 0), layer=0
            ),
            "back_leg": BodyPart(
                "back_leg", textures["back_leg"], (0.50, 0.75), (2, 0), layer=1
            ),
            "body": BodyPart("body", textures["body"], (0.50, 1.50), (2, 0), layer=2),
            "front_leg": BodyPart(
                "front_leg", textures["front_leg"], (0.50, 0.75), (2, 0), layer=3
            ),
            "front_arm": BodyPart(
                "front_arm", textures["front_arm"], (0.50, 1.50), (2, 0), layer=4
            ),
            "held_item": BodyPart(
                "held_item", empty, (0.50, 1.05), (0.5, 0.5), layer=3, show=False
            ),
            "head": BodyPart("head", textures["head"], (0.50, 1.50), (4, 8), layer=5),
            "head_overlay": BodyPart(
                "head_overlay", empty, (0.50, 1.50), (4, 8), layer=6, show=False
            ),
        }

    def _update_facing(self):
        EntitySkeleton._update_facing(self)
        if abs(getattr(self.entity.motion, "x", 0.0)) <= 0.02:
            self.facing = int(getattr(self.entity, "facing", self.facing))

    def _update_held_item_texture(self):
        self.body["held_item"].target_show = False

    def _calc_head_angle(self, direction: int) -> float:
        return direction * float(getattr(self.entity, "look_angle", 0.0))

    def _calc_walk_angles(self, direction: int) -> dict:
        angles = super()._calc_walk_angles(direction)
        if getattr(self.entity, "aggressive", False):
            attack_ticks = max(
                0, int(getattr(self.entity, "attack_animation_ticks", 0))
            )
            attack_pulse = (
                math.sin((8 - min(attack_ticks, 8)) / 8 * math.pi)
                if attack_ticks
                else 0.0
            )
            shamble = math.sin(self.walk_time * 0.75) * 7.0
            angles["front_arm_angle"] = direction * (
                82.0 + shamble - attack_pulse * 18.0
            )
            angles["back_arm_angle"] = direction * (
                76.0 - shamble - attack_pulse * 12.0
            )
        return angles


def _zombie_villager_renderer(entity):
    return ZombieVillagerSkeleton(entity)


@register_entity(renderer=_zombie_villager_renderer)
class ZombieVillager(Zombie, Ageable):
    entity_id = "zombie_villager"
    translation_key = "entity.Zombie.name"

    def __init__(self, x, y, world, z=0):
        super().__init__(x, y, world, z)
        self.entity_id = type(self).entity_id
        self.set_adult_dimensions()
        self.persistence_required = False
        self.conversion_ticks = 0

    def set_age(self, ticks):
        was_baby = self.is_baby
        super().set_age(ticks)
        if was_baby != self.is_baby:
            self.move_speed *= 1.5 if self.is_baby else 1 / 1.5

    def get_synced_data(self):
        return {"is_baby": self.is_baby, "age_scale": 0.5 if self.is_baby else 1,
                "converting": self.conversion_ticks > 0}

    def get_persistent_data(self):
        return {"baby": self.is_baby, "conversion_ticks": self.conversion_ticks}

    def read_persistent_data(self, data):
        x, move_speed = self.x, self.move_speed
        self.set_age(-24000 if data.get("baby") else 0)
        self.x, self.move_speed = x, move_speed
        self.conversion_ticks = max(0, int(data.get("conversion_ticks", 0)))
        if self.conversion_ticks:
            self.persistence_required = True

    def apply_summon_nbt(self, nbt):
        super().apply_summon_nbt(nbt)
        if nbt.get("IsBaby"):
            self.set_age(-24000)
        if int(nbt.get("ConversionTime", 0)) > 0:
            self.start_conversion(int(nbt["ConversionTime"]))

    def interact(self, player, held_stack):
        if (held_stack.is_empty() or held_stack.material.name_id != "golden_apple"
                or "weakness" not in self.active_effects or self.conversion_ticks):
            return False
        if player.gamemode.name_id != "creative" and not player.remove_item_stack(held_stack, 1):
            return False
        self.start_conversion(random.randint(3600, 6000))
        return True

    def start_conversion(self, ticks):
        self.conversion_ticks = ticks
        self.persistence_required = True
        self.remove_status_effect("weakness")
        self.add_status_effect(StatusEffectInstance("strength", ticks))
        if not self.silent:
            self.world.server.broadcast_sound("mob.zombie.remedy", self.x, self.y, self.z, world=self.world)

    def _conversion_boost(self):
        if random.random() >= 0.01:
            return 1
        blocks = (
            self.world.get_block(x, y, z)
            for x in range(math.floor(self.x) - 4, math.floor(self.x) + 4)
            for y in range(math.floor(self.y) - 4, math.floor(self.y) + 4)
            for z in (0, 1)
        )
        nearby = (b for b in blocks if b.block_id in ("iron_bars", "bed"))
        return 1 + sum(random.random() < 0.3 for _ in islice(nearby, 14))

    def update(self):
        if self.health > 0 and self.conversion_ticks:
            self.conversion_ticks = max(0, self.conversion_ticks - self._conversion_boost())
            if not self.conversion_ticks:
                from src.server.entities.villager import Villager

                villager = Villager(self.x, self.y, self.world, self.z)
                if self.is_baby:
                    villager.set_age(-villager.baby_growth_ticks)
                    villager.x = self.x
                villager.facing, villager.no_ai = self.facing, self.no_ai
                if getattr(self, "name", None):
                    villager.name = self.name
                villager.add_status_effect(StatusEffectInstance("nausea", 200))
                self.world.remove_entity(self)
                self.world.spawn_entity(villager)
                self.world.server.broadcast_sound("mob.zombie.unfect", self.x, self.y, self.z, world=self.world)
                return
        # Zombie babies retain their age until cured.
        super().update()

    def get_experience_reward(self):
        return 12 if self.is_baby else super().get_experience_reward()


class ZombieVillagerSkeleton(ZombieSkeleton):
    texture_path = "entity.zombie.zombie_villager"

    def _biped_textures(self, *, player=False):
        parts = super()._biped_textures(player=player)
        head = pygame.Surface((12, 11), pygame.SRCALPHA)
        skull = self._box_side((0, 32), (8, 10, 8))
        face = self._box_front((0, 32), (8, 10, 8))
        head.blit(pygame.transform.scale(skull, (5, 10)), (0, 0))
        head.blit(pygame.transform.scale(face, (5, 10)), (5, 0))
        head.blit(self._box_side((24, 32), (2, 4, 2)), (9, 7))
        parts[self.RIGHT]["head"] = head
        parts[self.LEFT]["head"] = pygame.transform.flip(head, True, False)
        return parts

    def _apply_pose(self, instant=False):
        scale = 0.9375 * getattr(self.entity, "age_scale", 1)
        if self.size != scale:
            self.size = scale
            self.last_size = None
        self._visual_center = self.entity.width / 2, scale * 17 / 16
        super()._apply_pose(instant)
        head = self.body["head"]
        head.target_pivot = (7 if self.facing == self.LEFT else 5, 10)
        if instant:
            head.pivot = head.target_pivot

    def _calc_head_angle(self, direction):
        shake = math.sin(time.perf_counter() * 30) * 8 if getattr(self.entity, "converting", False) else 0
        return super()._calc_head_angle(direction) + shake
