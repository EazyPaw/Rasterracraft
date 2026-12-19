"""Witches produced when a villager is struck by lightning."""

import random

from src.server.brewing import PotionContents
from src.server.damange_type import GENERIC, INDIRECT_MAGIC, MAGIC
from src.server.entities.splash_potion import SplashPotion
from src.server.entity import Entity
from src.server.entity_AI import Goal, GoalFlag, HostileMobAI
from src.server.entity_registry import register_entity
from src.server.item_class import EmptyItemStack, ItemStack
from src.server.materials import get_material_by_id
from src.server.particles import MOB_EFFECT


class ThrowPotionGoal(Goal):
    flags = frozenset({GoalFlag.MOVE, GoalFlag.LOOK})

    def can_use(self):
        return self.ai.can_target(self.ai.get_target())

    def tick(self):
        witch = self.entity
        target = self.ai.get_target()
        if target is None:
            return
        tx = target.x + target.width / 2
        self.ai.look_control.look_at(tx, target.y + target.height * 0.78)
        distance = witch.calc_entity_distance(target)
        if distance > 10 and not witch.drink_ticks:
            self.ai.move_control.move_to(tx)
        if distance <= 10 and not witch.shot_ticks and not witch.drink_ticks:
            witch.throw_potion(target, distance)


class WitchAI(HostileMobAI):
    attack_goal_type = ThrowPotionGoal
    front_view_when_idle = True

    def can_move(self, direction):
        return not self.entity.drink_ticks


def _witch_renderer(entity):
    from src.client.villager_model import WitchSkeleton

    return WitchSkeleton(entity)


@register_entity(renderer=_witch_renderer)
class Witch(Entity):
    entity_id = "witch"
    translation_key = "entity.Witch.name"
    experience_reward = 5

    def __init__(self, x, y, world, z=0):
        super().__init__(x, y, world)
        self.z = z
        self.width, self.height = 0.6, 1.95
        self.front_view = True
        self.max_health = self.health = 26
        self.move_speed = 0.1
        self.movement_acceleration = 0.05
        self.follow_range = 16
        self.ai = WitchAI(self)
        self.drink_ticks = 0
        self.shot_ticks = 0
        self.held_item = EmptyItemStack()

    def update_ai(self):
        self.shot_ticks = max(0, self.shot_ticks - 1)
        if self.drink_ticks:
            self.drink_ticks -= 1
            if not self.drink_ticks:
                PotionContents.from_stack(self.held_item).apply(self)
                self.held_item = EmptyItemStack()
        elif not self.no_ai:
            flags = self.choose_drink()
            if flags:
                self.held_item = PotionContents(flags).make_stack()
                self.drink_ticks = 32
        if not self.no_ai and random.random() < 0.00075:
            self.world.spawn_particle(MOB_EFFECT(
                self.x + self.width / 2, self.y + self.height + 0.5, self.z,
                count=random.randint(10, 44), data={"color": 0x7F3FBF},
            ))
        self.ai.tick()

    def choose_drink(self):
        effects = self.active_effects
        if random.random() < 0.15 and self.in_fluid and "water_breathing" not in effects:
            return 8237
        if random.random() < 0.15 and self.is_burning() and "fire_resistance" not in effects:
            return 16307
        if random.random() < 0.05 and self.health < self.max_health:
            return 16341
        target = self.get_target()
        if target is not None and "speed" not in effects and self.calc_entity_distance(target) > 11:
            if random.random() < 0.25 or random.random() < 0.25:
                return 16274
        return 0

    def throw_potion(self, target, distance):
        if distance >= 8 and "slowness" not in target.active_effects:
            flags = 32698
        elif target.health >= 8 and "poison" not in target.active_effects:
            flags = 32660
        elif distance <= 3 and "weakness" not in target.active_effects and random.random() < 0.25:
            flags = 32696
        else:
            flags = 32732
        shot = SplashPotion(self.x + self.width / 2, self.y + 1.62, self.world,
                            self.z, owner=self, contents=PotionContents(flags))
        dx = target.x + target.width / 2 + target.motion.x - shot.x
        dy = target.y + target.height * 0.5 - shot.y + abs(dx) * 0.2
        shot.shoot(dx, dy if dx or dy else 0.01, speed=0.75, inaccuracy=0.06)
        self.world.spawn_entity(shot)
        self.shot_ticks = 60

    def apply_damage(self, amount, damage_type=GENERIC, source=None, knockback=None, **kwargs):
        if source is self:
            return 0.0
        if damage_type in (MAGIC, INDIRECT_MAGIC):
            amount *= 0.15
        return super().apply_damage(amount, damage_type, source, knockback, **kwargs)

    def get_drops(self):
        pool = ("glowstone_dust", "sugar", "redstone", "spider_eye", "glass_bottle", "gunpowder", "stick", "stick")
        source = self.last_damage_source
        looting = (source.inventory[source.selected_slot].get_enchantment_level("looting")
                   if getattr(source, "entity_id", None) == "player" else 0)
        drops = []
        for _ in range(random.randint(1, 3)):
            material = get_material_by_id(random.choice(pool))
            count = random.randint(0, 2) + random.randint(0, looting)
            if count and material.name_id != "air":
                drops.append(ItemStack(material, count))
        return drops
