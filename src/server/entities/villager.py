"""Villager lifecycle and 1.8.9 behavior in the side-scrolling world."""

import math
import random

from src.server.blocks.farming import Crop
from src.server.blocks.paired_blocks import DoorBlock
from src.server.blocks import get_block_by_id
from src.server.entities.animal import Ageable
from src.server.entity_AI import (
    FloatGoal, Goal, GoalFlag, LookAtPlayerGoal, PassiveMobAI, RandomLookAroundGoal,
    RandomStrollGoal,
)
from src.server.entity_registry import register_entity
from src.server.game_rules import game_rule_enabled
from src.server.inventory import Inventory, close_open_inventory_containers, restore_inventory, serialize_inventory
from src.server.item_class import EmptyItemStack, ItemStack
from src.server.location import Location
from src.server.materials import get_material_by_id
from src.server.merchant import CAREERS, MERCHANT_LOCK, MerchantInventory, TradeOffer, create_offer
from src.server.status_effects import StatusEffectInstance


FOOD = {"bread": 3, "carrot": 12, "potato": 12}
PLANTING = {"wheat_seeds": "wheat", "carrot": "carrots", "potato": "potatoes"}
PICKUP = frozenset((*FOOD, *PLANTING, "wheat"))


class AvoidZombieGoal(Goal):
    flags = frozenset({GoalFlag.MOVE, GoalFlag.LOOK})

    def can_use(self):
        return self.ai.zombie is not None

    def tick(self):
        direction = 1 if self.entity.x >= self.ai.zombie.x else -1
        self.ai.move_control.move_to(self.entity.x + 8 * direction, 0.6)


class TradeWithPlayerGoal(Goal):
    flags = frozenset({GoalFlag.MOVE, GoalFlag.LOOK})

    def can_use(self):
        return self.entity.trade_session is not None

    def tick(self):
        session = self.entity.trade_session
        if session is None:
            return
        player = session.player
        self.ai.look_control.look_at(player.x + player.width / 2, player.y + player.height * 0.85)


class ShelterGoal(Goal):
    flags = frozenset({GoalFlag.MOVE})

    def can_use(self):
        return self.ai.shelter is not None

    def tick(self):
        self.ai.move_control.move_to(self.ai.shelter, 0.6)


class VillagerBreedGoal(Goal):
    flags = frozenset({GoalFlag.MOVE, GoalFlag.LOOK})

    def __init__(self, ai):
        super().__init__(ai)
        self.mate = None
        self.remaining = 0

    def can_use(self):
        v = self.entity
        if v.age_ticks or v.mating_partner or random.randrange(250) or not self.ai.has_room():
            return False
        villagers = (other for other in self.ai.nearby if isinstance(other, Villager))
        self.mate = next((other for other in sorted(villagers, key=v.calc_entity_distance)
                          if abs(v.y - other.y) <= 3 and not other.age_ticks
                          and not other.mating_partner and not other.trade_session
                          and not other.no_ai and other.calc_entity_distance(v) <= 8
                          and other.can_become_willing()), None)
        return self.mate is not None and v.can_become_willing()

    def start(self):
        self.entity.become_willing()
        self.mate.become_willing()
        self.entity.mating_partner = self.mate
        self.mate.mating_partner = self.entity
        self.remaining = 300

    def can_continue(self):
        return (
            self.remaining > 0 and self.mate is not None and not self.mate.removed
            and self.mate.health > 0 and not self.mate.trade_session
            and not self.entity.age_ticks and self.ai.has_room()
        )

    def tick(self):
        v, mate = self.entity, self.mate
        self.remaining -= 1
        self.ai.look_control.look_at(mate.x + mate.width / 2, mate.y + mate.height * 0.85)
        self.ai.move_control.move_to(mate.x + mate.width / 2, 0.25)
        if random.randrange(35) == 0:
            v.spawn_heart_particles()
            mate.spawn_heart_particles()
        if self.remaining == 0 and v.calc_entity_distance(mate) <= 1.5:
            child = Villager(v.x, v.y, v.world, v.z)
            child.set_age(-v.baby_growth_ticks)
            for parent in (v, mate):
                parent.set_age(v.breeding_cooldown_ticks)
                parent.willing = False
            v.world.spawn_entity(child)
            child.spawn_heart_particles()

    def stop(self):
        self.entity.mating_partner = None
        if self.mate is not None and self.mate.mating_partner is self.entity:
            self.mate.mating_partner = None
        self.mate = None


class FollowMateGoal(Goal):
    flags = frozenset({GoalFlag.MOVE, GoalFlag.LOOK})

    def can_use(self):
        return self.entity.mating_partner is not None

    def tick(self):
        mate = self.entity.mating_partner
        self.ai.look_control.look_at(mate.x + mate.width / 2, mate.y + mate.height * 0.85)
        if self.entity.calc_entity_distance(mate) > 1.2:
            self.ai.move_control.move_to(mate.x + mate.width / 2, 0.25)


class PlayGoal(Goal):
    flags = frozenset({GoalFlag.MOVE})

    def __init__(self, ai):
        super().__init__(ai)
        self.playmate = None
        self.wanted_x = 0.0
        self.remaining = 0

    def can_use(self):
        v = self.entity
        if not v.is_baby or random.randrange(200):
            return False
        self.playmate = min((e for e in self.ai.nearby
                             if isinstance(e, Villager) and e.is_baby
                             and v.calc_entity_distance(e) <= 6),
                            key=v.calc_entity_distance, default=None)
        self.wanted_x = v.x + random.choice((-1, 1)) * random.uniform(2, 6)
        self.remaining = 100
        return True

    def can_continue(self):
        return (self.remaining > 0 and self.entity.is_baby
                and (self.playmate is None or not self.playmate.removed))

    def tick(self):
        self.remaining -= 1
        if self.playmate is not None:
            self.wanted_x = self.playmate.x + self.playmate.width / 2
        self.ai.move_control.move_to(self.wanted_x, 0.32)


class FarmGoal(Goal):
    flags = frozenset({GoalFlag.MOVE, GoalFlag.LOOK})

    def __init__(self, ai):
        super().__init__(ai)
        self.target = None
        self.remaining = 0
        self.search_delay = 0

    def can_use(self):
        v = self.entity
        if v.profession != 0 or v.is_baby or not game_rule_enabled(v.world, "mobGriefing"):
            return False
        if self.ai._tick_count < self.search_delay:
            return False
        self.search_delay = self.ai._tick_count + random.randint(100, 199)
        x, y = math.floor(v.x + v.width / 2), math.floor(v.y + 0.2)
        for dx in sorted(range(-16, 17), key=abs):
            for dy in (0, 1, -1):
                for z in (v.z, 1 - v.z):
                    if self.action(x + dx, y + dy, z):
                        self.target = x + dx, y + dy, z
                        self.remaining = 160
                        return True
        return False

    def action(self, x, y, z):
        v = self.entity
        if v.world.get_block(x, y - 1, z).block_id != "farmland":
            return None
        crop = v.world.get_block(x, y, z)
        if isinstance(crop, Crop) and crop.is_mature and not v.has_food(5):
            return "harvest"
        if crop.block_id == "air" and any(stack.material.name_id in PLANTING for stack in v.food_inventory):
            return "plant"
        return None

    def can_continue(self):
        return self.remaining > 0 and game_rule_enabled(self.entity.world, "mobGriefing")

    def tick(self):
        v = self.entity
        x, y, z = self.target
        self.remaining -= 1
        self.ai.move_control.move_to(x + 0.5, 0.6)
        self.ai.look_control.look_at(x + 0.5, y + 0.5)
        if abs(v.x + v.width / 2 - x - 0.5) > 0.65 or abs(v.y - y) > 0.65:
            return
        self.remaining = 0
        self.search_delay = self.ai._tick_count + 10
        location = Location(v.world, x, y, z)
        action = self.action(x, y, z)
        if action == "harvest":
            v.world.break_block(location)
        elif action == "plant":
            seed = next(stack for stack in v.food_inventory if stack.material.name_id in PLANTING)
            v.world.set_block(get_block_by_id(PLANTING[seed.material.name_id]), location)
            seed.reduce_amount(1)


class VillagerAI(PassiveMobAI):
    front_view_when_idle = True

    def __init__(self, entity):
        self.nearby = ()
        self.doors = ()
        self.zombie = None
        self.shelter = None
        self.opened_door = None
        self.door_age = 0
        self.scan_delay = 1
        super().__init__(entity)

    def register_goals(self):
        self.goal_selector.add(0, FloatGoal(self))
        self.goal_selector.add(1, AvoidZombieGoal(self))
        self.goal_selector.add(2, TradeWithPlayerGoal(self))
        self.goal_selector.add(3, ShelterGoal(self))
        self.goal_selector.add(6, VillagerBreedGoal(self))
        self.goal_selector.add(6, FollowMateGoal(self))
        self.goal_selector.add(7, FarmGoal(self))
        self.goal_selector.add(8, PlayGoal(self))
        self.goal_selector.add(9, RandomStrollGoal(self))
        self.goal_selector.add(9, LookAtPlayerGoal(self))
        self.goal_selector.add(10, RandomLookAroundGoal(self))

    def can_look_at(self, player):
        return (player is not None and player.world is self.entity.world
                and getattr(player, "z", 0) == self.entity.z and player.health > 0
                and getattr(player.gamemode, "name_id", None) != "spectator"
                and self.distance_squared_to(player) <= 9)

    def tick(self):
        v = self.entity
        if v.no_ai:
            super().tick()
            return
        if self._tick_count % 10 == 0:
            with v.world._entities_lock:
                entities = tuple(v.world.entities.values())
            self.nearby = tuple(e for e in entities if e is not v
                                and (e.z == v.z or e.entity_id == "item")
                                and e.health > 0 and not e.removed
                                and abs(e.x - v.x) <= 32 and abs(e.y - v.y) <= 8)
            self.zombie = min(
                (e for e in self.nearby if e.entity_id in {"zombie", "zombie_villager"}
                 and v.calc_entity_distance(e) <= 8),
                key=v.calc_entity_distance, default=None,
            )
            session = v.trade_session
            if self.zombie is not None and session is not None:
                session.close()
        self.scan_delay -= 1
        if self.scan_delay <= 0:
            self.scan_delay = random.randint(70, 119)
            self.scan_doors()
        weather = getattr(v.world.weather, "value", v.world.weather)
        dark = v.world.world_time % 24000 >= 12000 or weather in ("rain", "thunder")
        self.shelter = None
        if self.doors:
            if dark:
                x, _, inside = min(self.doors, key=lambda door: abs(v.x - door[0]))
                self.shelter = x + 0.5 + inside * 2
            elif min(abs(v.x - door[0]) for door in self.doors) > 16:
                self.shelter = min(self.doors, key=lambda door: abs(v.x - door[0]))[0] + 0.5
        super().tick()
        self.close_door_after_passage()
        if self._tick_count % 10 == 0 and game_rule_enabled(v.world, "mobGriefing"):
            v.pick_up_food(self.nearby)
        if self._tick_count % 100 == 0:
            v.share_food(self.nearby)

    def scan_doors(self):
        v = self.entity
        x, y = math.floor(v.x), math.floor(v.y + 0.2)
        doors = []
        # The side-scrolling world has two layers. Compare five sky columns
        # on either side of each wooden door to determine its indoor side.
        for dx in range(-32, 33):
            for dy in range(-4, 5):
                bx, by = x + dx, y + dy
                block = v.world.get_block(bx, by, v.z)
                if not isinstance(block, DoorBlock) or block.half != "lower":
                    continue
                sky = [sum(v.world.get_sky_light(bx + i * side, by + 2) == 15
                           for i in range(1, 6)) for side in (-1, 1)]
                if sky[0] != sky[1]:
                    doors.append((bx, by, -1 if sky[0] < sky[1] else 1))
        self.doors = tuple(doors)

    def has_room(self):
        population = 1 + sum(isinstance(other, Villager) and not other.removed
                             for other in self.nearby)
        return population < int(len(self.doors) * 0.35)

    def can_move(self, direction):
        v = self.entity
        x = math.floor(v.x + v.width / 2 + direction * (v.width / 2 + 0.25))
        y = math.floor(v.y + 0.45)
        block = v.world.get_block(x, y, v.z)
        if isinstance(block, DoorBlock) and not block.open and self.opened_door is None:
            if block.on_right_click(None):
                self.opened_door, self.door_age = block, 0
        return super().can_move(direction)

    def close_door_after_passage(self):
        block = self.opened_door
        if block is None:
            return
        v = self.entity
        self.door_age += 1
        if self.door_age >= 20 and abs(v.x + v.width / 2 - block.location.x - 0.5) > 0.75:
            if block.open and v.world.get_block(block.location) is block:
                block.on_right_click(None)
            self.opened_door = None


def _villager_renderer(entity):
    from src.client.villager_model import VillagerSkeleton

    return VillagerSkeleton(entity)


@register_entity(renderer=_villager_renderer)
class Villager(Ageable):
    entity_id = "villager"
    translation_key = "entity.Villager.name"
    sounds = {"ambient": "mob.villager.idle", "hurt": "mob.villager.hit", "death": "mob.villager.death"}

    def __init__(self, x, y, world, z=0, *, profession=None):
        super().__init__(x, y, world, z)
        self.width, self.height = 0.6, 1.95
        self.front_view = True
        self.set_adult_dimensions()
        self.max_health = self.health = 20
        self.move_speed = 0.18
        self.movement_acceleration = 0.055
        self.profession = random.randrange(len(CAREERS)) if profession is None else profession
        self.career = 0
        self.career_level = 0
        self.offers = []
        self.restock_ticks = 0
        self.wealth = 0
        self.willing = False
        self.mating_partner = None
        self.food_inventory = Inventory(8)
        self.trade_session = None
        self.ai = VillagerAI(self)

    def get_synced_data(self):
        return {"profession": self.profession, "is_baby": self.is_baby,
                "age_scale": 0.5 if self.is_baby else 1.0}

    def get_persistent_data(self):
        return {"profession": self.profession, "career": self.career, "career_level": self.career_level,
                "age_ticks": self.age_ticks, "restock_ticks": self.restock_ticks,
                "wealth": self.wealth, "willing": self.willing,
                "food": serialize_inventory(self.food_inventory),
                "offers": [offer.to_dict() for offer in self.offers]}

    def read_persistent_data(self, data):
        x = self.x
        self.set_age(int(data.get("age_ticks", 0)))
        self.x = x
        self.profession = max(0, min(len(CAREERS) - 1, int(data.get("profession", self.profession))))
        self.career = max(0, min(len(CAREERS[self.profession]), int(data.get("career", 0))))
        self.career_level = max(0, int(data.get("career_level", 0))) if self.career else 0
        self.restock_ticks = max(0, int(data.get("restock_ticks", 0)))
        self.wealth = max(0, int(data.get("wealth", 0)))
        self.willing = bool(data.get("willing", False))
        restore_inventory(self.food_inventory, data.get("food"))
        self.offers = []
        for entry in data.get("offers", []):
            try:
                self.offers.append(TradeOffer.from_dict(entry))
            except (KeyError, TypeError, ValueError):
                continue

    def apply_summon_nbt(self, nbt):
        super().apply_summon_nbt(nbt)
        self.read_persistent_data({
            "profession": nbt.get("Profession", self.profession),
            "career": nbt.get("Career", 0),
            "career_level": nbt.get("CareerLevel", 0),
            "age_ticks": nbt.get("Age", 0),
            "wealth": nbt.get("Riches", 0),
            "willing": nbt.get("Willing", False),
        })

    def get_display_name_data(self):
        if self.career and not getattr(self, "name", None):
            return {"translate": "entity.Villager." + CAREERS[self.profession][self.career - 1][0]}
        return super().get_display_name_data()

    def unlock_next_tier(self):
        careers = CAREERS[self.profession]
        if not self.career:
            self.career = random.randint(1, len(careers))
        tiers = careers[self.career - 1][1]
        # Skip a tier when all its items are unavailable in this checkout.
        while self.career_level < len(tiers):
            rules = tiers[self.career_level]
            self.career_level += 1
            unlocked = [offer for rule in rules if (offer := create_offer(rule, random))]
            if unlocked:
                self.offers.extend(unlocked)
                break

    def interact(self, player, held_stack):
        with MERCHANT_LOCK:
            if (self.removed or self.health <= 0 or self.is_baby or player.sleeping
                    or player.health <= 0 or player.gamemode.name_id == "spectator"
                    or self.in_fluid or self.calc_entity_distance(player) > 4):
                return False
            if self.trade_session is not None and not self.trade_session.can_use():
                self.trade_session.close()
            if self.trade_session is not None:
                return self.trade_session.player is player
            if not self.offers:
                self.unlock_next_tier()
            if self.offers:
                close_open_inventory_containers(player)
                session = MerchantInventory(self, player)
                self.trade_session = session
                player.register_inventory_container(session.container_id, session)
                session.send("MerchantOpen")
            return True

    def complete_trade(self, offer):
        offer.uses += 1
        xp = random.randint(3, 6)
        if offer.uses == 1 or random.randrange(5) == 0:
            self.restock_ticks = 40
            self.willing = True
            xp += 5
        if offer.payment.material.name_id == "emerald":
            self.wealth += offer.payment.amount
        if offer.reward_exp:
            self.world.spawn_experience(self.x + self.width / 2, self.y + 0.5, self.z, xp)
        self.trade_sound("yes")

    def trade_sound(self, sound):
        if not self.silent:
            self.world.server.broadcast_sound("mob.villager." + sound, self.x, self.y, self.z,
                                              world=self.world)
        self._ambient_sound_cooldown = self._new_ambient_sound_delay()

    def get_sound(self, event):
        if event == "ambient" and self.trade_session is not None:
            return "mob.villager.haggle"
        return super().get_sound(event)

    def update(self):
        self.tick_age()
        session = self.trade_session
        if session is not None and not session.can_use():
            session.close()
        if self.restock_ticks > 0 and not self.trade_session and not self.no_ai:
            self.restock_ticks -= 1
            if not self.restock_ticks:
                for offer in self.offers:
                    if offer.disabled:
                        offer.max_uses += random.randint(0, 5) + random.randint(0, 5) + 2
                self.unlock_next_tier()
                self.add_status_effect(StatusEffectInstance("regeneration", 200))
        super().update()

    def update_ai(self):
        self.ai.tick()

    def on_damage_applied(self, actual_damage, raw_damage, damage_type, source):
        session = self.trade_session
        if session is not None:
            session.close()
        super().on_damage_applied(actual_damage, raw_damage, damage_type, source)

    def die(self):
        session = self.trade_session
        if session is not None:
            session.close()
        if self.try_infection():
            return
        super().die()

    def on_struck_by_lightning(self, lightning):
        from src.server.entities.witch import Witch

        if self.removed or self.health <= 0:
            return
        session = self.trade_session
        if session is not None:
            session.close()
        witch = Witch(self.x, self.y, self.world, self.z)
        witch.facing, witch.no_ai = self.facing, self.no_ai
        if getattr(self, "name", None):
            witch.name = self.name
        self.world.remove_entity(self)
        self.world.spawn_entity(witch)

    def try_infection(self):
        from src.server.entities.zombie import Zombie, ZombieVillager

        if self.removed or not isinstance(self.last_damage_source, Zombie):
            return False
        difficulty = getattr(self.world, "difficulty", getattr(self.world.server, "difficulty", "normal"))
        difficulty = getattr(difficulty, "value", difficulty)
        if difficulty not in (2, 3, "normal", "hard"):
            return False
        if difficulty in (2, "normal") and random.randrange(2):
            return False
        zombie = ZombieVillager(self.x, self.y, self.world, self.z)
        if self.is_baby:
            zombie.set_age(-24000)
            zombie.x = self.x
        zombie.facing, zombie.no_ai = self.facing, self.no_ai
        if getattr(self, "name", None):
            zombie.name = self.name
        self.world.remove_entity(self)
        self.world.spawn_entity(zombie)
        self.world.server.broadcast_sound("mob.zombie.infect", zombie.x, zombie.y, zombie.z, world=self.world)
        return True

    def has_food(self, multiplier):
        return any(self.food_threshold(stack) and stack.amount >= multiplier * self.food_threshold(stack)
                   for stack in self.food_inventory)

    def food_threshold(self, stack):
        item = stack.material.name_id
        return 9 if item == "wheat" and self.profession == 0 else FOOD.get(item, 0)

    def willingness_slot(self):
        return next((i for i, stack in enumerate(self.food_inventory)
                     if stack.material.name_id in FOOD and stack.amount >= FOOD[stack.material.name_id]), None)

    def can_become_willing(self):
        return self.willing or self.willingness_slot() is not None

    def become_willing(self):
        if self.willing:
            return
        slot = self.willingness_slot()
        if slot is not None:
            stack = self.food_inventory[slot]
            stack.reduce_amount(FOOD[stack.material.name_id])
            if stack.is_empty():
                self.food_inventory[slot] = EmptyItemStack()
            self.willing = True

    def pick_up_food(self, nearby):
        for item in nearby:
            if (item.entity_id != "item" or item.removed or item.pickup_delay > 0
                    or item.item.material.name_id not in PICKUP
                    or self.calc_entity_distance(item) > 1.2):
                continue
            if self.food_inventory.insert_stack(item.item) and item.item.is_empty():
                self.world.remove_entity(item)

    def share_food(self, nearby):
        if self.trade_session or not self.has_food(2):
            return
        recipient = next((other for other in nearby if isinstance(other, Villager)
                          and self.calc_entity_distance(other) <= 2
                          and not other.has_food(5 if other.profession == 0 else 1)), None)
        if recipient is None:
            return
        for stack in self.food_inventory:
            threshold = self.food_threshold(stack)
            if threshold and stack.amount >= threshold * 2:
                amount = stack.amount // 2
                wheat = stack.material.name_id == "wheat"
                consumed = amount - amount % 3 if wheat else amount
                food = ItemStack(get_material_by_id("bread") if wheat else stack.material,
                                 consumed // 3 if wheat else consumed)
                item = self.drop_item_stack(food, speed=0.2, pickup_delay=10)
                if item is not None:
                    item.motion.x = 0.2 if recipient.x > self.x else -0.2
                    stack.reduce_amount(consumed)
                break
