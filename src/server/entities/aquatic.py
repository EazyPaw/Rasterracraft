"""Water mobs. Swimming uses the ordinary collision, current and drag integrator."""

import math
import random
from typing import ClassVar

from src.server.damange_type import (
    DROWN,
    INDIRECT_MAGIC,
    MOB_ATTACK,
    PLAYER_ATTACK,
    # STING,  # Java 1.13 pufferfish.
    THORNS,
)
from src.server.entities.nether import loot
# from src.server.entities.nether import visible  # Java 1.13 pufferfish.
from src.server.entity import Entity
from src.server.entity_AI import HostileMobAI
from src.server.entity_registry import register_entity
from src.server.status_effects import StatusEffectInstance


def vulnerable(mob, player):
    return (
        player.world is mob.world
        and player.health > 0
        and not player.removed
        and player.gamemode.name_id in ("survival", "adventure")
    )


class Swimmer(Entity):
    size = (0.5, 0.3)
    hp = 3
    speed = 0.075
    experience_reward = 1
    sounds: ClassVar = {"hurt": "game.neutral.swim", "death": "game.neutral.swim.splash"}
    sound_pitch = 1.35
    ambient_sound_interval = (240, 460)
    breathes_air = False
    flop_sound = "game.neutral.swim"

    def __init__(self, x, y, world, z=0):
        super().__init__(x, y, world)
        self.z = z
        self.width, self.height = self.size
        self.max_health = self.health = self.hp
        self.turn_in = 0
        self.swim_x = self.swim_y = 0.0
        self.flop_delay = 0

    def _sound_options(self):
        return {"pitch": self.sound_pitch, "volume": 1.0 if self.breathes_air else 0.55}

    def play(self, sound, volume=0.6):
        if not self.silent:
            self.world.server.broadcast_sound(
                sound, self.x, self.y, self.z, world=self.world, volume=volume, pitch=self.sound_pitch
            )

    def tick_air_supply(self):
        if self.in_water or self.breathes_air:
            self.air_supply = self.MAX_AIR_SUPPLY
        else:
            self.air_supply -= 1
            if self.air_supply <= -20:
                self.air_supply = 0
                self.apply_damage(2, DROWN)
        return self.in_water

    def update_ai(self):
        if self.no_ai:
            return
        if not self.in_water:
            self.flop_delay -= 1
            if self.on_ground and self.flop_delay <= 0:
                self.motion.y = 0.36
                self.motion.x = random.uniform(-0.16, 0.16)
                self.flop_delay = 10
                self.play(self.flop_sound)
            return
        self.turn_in -= 1
        if self.turn_in <= 0 or self.horizontal_collision or self.vertical_collision:
            self.choose_course()
        self.facing = self.body_facing = int(self.swim_x > 0)
        self.motion.x += (self.swim_x - self.motion.x) * 0.28
        self.motion.y += (self.swim_y - self.motion.y) * 0.28 + 0.02

    def choose_course(self):
        self.turn_in = random.randint(24, 75)
        self.swim_x = random.choice((-1, 1)) * self.speed
        self.swim_y = random.uniform(-0.055, 0.055)
        if self.horizontal_collision:
            self.swim_x = -self.speed if self.facing else self.speed
        if self.vertical_collision:
            self.swim_y = 0.055 if self.on_ground else -0.055

    # Java 1.13 fish entities are disabled.
    # def get_drops(self):
    #     cooked = self.is_burning() and self.entity_id in ("cod", "salmon")
    #     return loot((("cooked_" if cooked else "") + self.entity_id, 1))


# Java 1.13 fish entities.
# @register_entity
# class Cod(Swimmer):
#     entity_id = "cod"

#     def choose_course(self):
#         super().choose_course()
#         # Follow one stable leader per nearby shoal, without chains of targets.
#         if self.horizontal_collision or self.vertical_collision:
#             return
#         leader = min(
#             (
#                 e
#                 for e in tuple(self.world.entities.values())
#                 if type(e) is type(self)
#                 and e.z == self.z
#                 and abs(e.x - self.x) < 7
#                 and abs(e.y - self.y) < 4
#             ),
#             key=lambda e: e.uuid.int,
#             default=self,
#         )
#         if leader is not self:
#             self.swim_x = leader.swim_x + 0.009 * (leader.x - self.x)
#             self.swim_y = leader.swim_y + 0.009 * (leader.y - self.y)


# @register_entity
# class Salmon(Cod):
#     entity_id = "salmon"
#     sound_pitch = 1.1
#     size = (0.72, 0.4)
#     speed = 0.10


# @register_entity
# class TropicalFish(Cod):
#     entity_id = "tropical_fish"
#     sound_pitch = 1.65
#     size = (0.42, 0.36)


# @register_entity
# class Pufferfish(
#     Swimmer):
#     entity_id = "pufferfish"
#     sound_pitch = 1.5
#     speed = 0.04

#     def __init__(self, *args, **kwargs):
#         super().__init__(*args, **kwargs)
#         self.puff_ticks = self.sting_delay = 0

#     def update_ai(self):
#         super().update_ai()
#         if self.no_ai:
#             return
#         self.sting_delay = max(0, self.sting_delay - 1)
#         nearby = [
#             p
#             for p in tuple(self.world.server.players)
#             if vulnerable(self, p)
#             and getattr(p, "z", 0) == self.z
#             and abs(p.x - self.x) < 2.5
#             and abs(p.y + p.height / 2 - self.y) < 2.5
#             and visible(self, p)
#         ]
#         if nearby and not self.puff_ticks:
#             self.play("game.neutral.swim.splash")
#         self.puff_ticks = min(60, self.puff_ticks + 3) if nearby else max(0, self.puff_ticks - 1)
#         if self.puff_ticks >= 30 and not self.sting_delay:
#             for p in nearby:
#                 if (
#                     abs(p.x - self.x) < 0.85
#                     and p.y - 0.45 < self.y < p.y + p.height + 0.45
#                     and p.apply_damage(3, STING, source=self)
#                 ):
#                     p.add_status_effect(StatusEffectInstance("poison", 120))
#                     self.sting_delay = 20
#                     self.play("game.neutral.hurt")
#                     break

#     def get_synced_data(self):
#         return {"puff_ticks": self.puff_ticks}


@register_entity
class Squid(Swimmer):
    entity_id = "squid"
    sound_pitch = 0.8
    translation_key = "entity.Squid.name"
    size = (0.8, 0.8)
    hp = 10
    speed = 0.055
    sounds: ClassVar = {**Swimmer.sounds, "ambient": "game.neutral.swim"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.stroke_phase = random.random() * math.tau
        self.stroke_rate = 0.2 / (1 + random.random())
        self.thrust = self.spin = self.spin_speed = self.pitch = 0.0

    def update_ai(self):
        if self.no_ai:
            return
        self.stroke_phase += self.stroke_rate
        if self.stroke_phase >= math.tau:
            self.stroke_phase -= math.tau
            if random.randrange(10) == 0:
                self.stroke_rate = 0.2 / (1 + random.random())
        if not self.in_water:
            self.pitch += (-90 - self.pitch) * 0.02
            self.motion.x = 0
            return
        if self.horizontal_collision or self.vertical_collision or not self.swim_x or random.randrange(50) == 0:
            self.swim_x = -self.swim_x if self.horizontal_collision and self.swim_x else random.choice((-.2, .2))
            self.swim_y = random.uniform(-.1, .1)
            if self.vertical_collision:
                self.swim_y = .1 if self.on_ground else -.1
            if self._get_block_at(self.x + .4, self.y + 1, self.z).block_id != "water":
                self.swim_y = -.1
            self.facing = self.body_facing = int(self.swim_x > 0)
        if self.stroke_phase < math.pi:
            if self.stroke_phase > .75 * math.pi:
                self.thrust = self.spin_speed = 1.0
            else:
                self.spin_speed *= .8
        else:
            self.thrust *= .9
            self.spin_speed *= .99
        self.motion.x = self.swim_x * self.thrust
        self.motion.y = self.swim_y * self.thrust
        self.spin = (self.spin + math.pi * self.spin_speed * 1.5) % 360
        target = -math.degrees(math.atan2(abs(self.motion.x), self.motion.y))
        self.pitch += (target - self.pitch) * .1

    def get_synced_data(self):
        return {"squid_pose": (self.stroke_phase, self.stroke_rate, self.pitch, self.spin, self.in_water)}

    def get_drops(self):
        return loot(("ink_sac", random.randint(1, 3)))


class BeamAI(HostileMobAI):
    def register_goals(self):
        # Swimmers handle locomotion themselves. No melee or float goal.
        self.target = None
        self.charge = -10

    def get_target(self):
        return self.target

    def valid(self, target, acquiring=False):
        return (
            self.can_target(target)
            and (not acquiring and self.entity.elder or self.distance_squared_to(target) > 9)
            and self.entity.has_clear_view(
                (self.entity.x + self.entity.width / 2, self.entity.y + self.entity.height / 2),
                (target.x + target.width / 2, target.y + target.height / 2),
            )
        )

    def reset(self):
        self.target = None
        self.charge = -10

    def tick(self):
        mob = self.entity
        if self.target is not None and (
            not self.valid(self.target)
            or (self.target.entity_id == "player" and self.target not in mob.world.server.players)
        ):
            self.reset()
            return
        if self.target is None:
            self._tick_count += 1
            if self._tick_count % 10 != 1:
                return
            candidates = list(mob.world.server.players)
            candidates.extend(e for e in tuple(mob.world.entities.values()) if isinstance(e, Squid))
            self.target = min(
                (p for p in candidates if self.valid(p, True)),
                key=self.distance_squared_to,
                default=None,
            )
            if self.target is None:
                return
        victim = self.target
        mob.facing = mob.body_facing = int(victim.x > mob.x)
        self.charge += 1
        if self.charge >= mob.duration:
            difficulty = getattr(
                mob.world, "difficulty", getattr(mob.world.server, "difficulty", "normal")
            )
            hard = getattr(difficulty, "value", difficulty) in (3, "hard", "HARD")
            magic = 1 + 2 * hard + 2 * mob.elder
            victim.apply_damage(magic, INDIRECT_MAGIC, source=mob)
            victim.apply_damage(mob.attack_damage, MOB_ATTACK, source=mob)
            self.reset()


@register_entity
class Guardian(Swimmer):
    entity_id = "guardian"
    sound_pitch = 1
    translation_key = "entity.Guardian.name"
    size = (0.85, 0.85)
    hp = 30
    experience_reward = 10
    elder = False
    duration = 80
    breathes_air = True
    flop_sound = "mob.guardian.flop"

    def __init__(self, x, y, world, z=0):
        super().__init__(x, y, world, z)
        self.ai = BeamAI(self)
        self.follow_range = 16
        self.attack_damage = 8 if self.elder else 6
        self.persistence_required = self.elder
        self.spikes = True

    def get_sound(self, event):
        suffix = {"ambient": "idle", "hurt": "hit", "death": "death"}.get(event)
        if suffix:
            variant = "land." if not self.in_water else ("elder." if self.elder else "")
            return "mob.guardian." + variant + suffix

    def update_ai(self):
        if self.no_ai:
            self.ai.reset()
            return
        self.ai.tick()
        self.spikes = self.ai.target is not None or not self.in_water
        if self.ai.target is not None and self.in_water:
            self.motion.x *= 0.5
            self.motion.y = (self.motion.y + 0.02) * 0.5
        else:
            super().update_ai()

    def on_damage_applied(self, actual_damage, raw_damage, damage_type, source):
        super().on_damage_applied(actual_damage, raw_damage, damage_type, source)
        if self.spikes and damage_type in (PLAYER_ATTACK, MOB_ATTACK) and source is not None:
            source.apply_damage(2, THORNS, source=self)

    @property
    def beam_active(self):
        return self.ai.target is not None and self.ai.charge >= 0

    def get_synced_data(self):
        beam = None
        if self.beam_active:
            target = self.ai.target
            beam = {
                "uuid": str(target.uuid),
                "x": target.x + target.width / 2,
                "y": target.y + target.height / 2,
                "progress": self.ai.charge / self.duration,
                "audible": not self.silent,
            }
        return {"beam": beam, "spikes": self.spikes}

    def get_drops(self):
        source = self.last_damage_source
        player_kill = getattr(source, "entity_id", None) == "player"
        level = (
            source.inventory[source.selected_slot].get_enchantment_level("looting")
            if player_kill
            else 0
        )
        drops = loot(
            ("prismarine_shard", random.randrange(3) + random.randint(0, level)),
            ("wet_sponge", int(self.elder and player_kill)),
        )
        if random.randrange(3 + level) > 1:
            drops.extend(loot(("cod", 1)))
        elif random.randrange(3 + level) > 1:
            drops.extend(loot(("prismarine_crystals", 1)))
        return drops


@register_entity
class ElderGuardian(Guardian):
    entity_id = "elder_guardian"
    translation_key = "entity.ElderGuardian.name"
    elder = True
    duration = 60
    size = (1.9975, 1.9975)
    hp = 80
    speed = 0.045

    def __init__(self, x, y, world, z=0):
        super().__init__(x, y, world, z)
        self.curse_in = 20
        self.home = (x, y)

    def choose_course(self):
        super().choose_course()
        if math.dist((self.x, self.y), self.home) > 12:
            self.swim_x = math.copysign(self.speed, self.home[0] - self.x)
            self.swim_y = math.copysign(0.04, self.home[1] - self.y)

    def get_persistent_data(self):
        return {"home": list(self.home), "curse_in": self.curse_in}

    def read_persistent_data(self, data):
        self.home = tuple(data.get("home", self.home))
        self.curse_in = int(data.get("curse_in", 20))

    def update_ai(self):
        super().update_ai()
        if self.no_ai:
            return
        self.curse_in -= 1
        if self.curse_in > 0:
            return
        self.curse_in = 1200
        for p in tuple(self.world.server.players):
            if not vulnerable(self, p) or self.ai.distance_squared_to(p) >= 2500:
                continue
            old = p.get_status_effect("mining_fatigue")
            if old and old.amplifier >= 2 and (old.infinite or old.duration >= 1200):
                continue
            if p.add_status_effect(StatusEffectInstance("mining_fatigue", 6000, 2)):
                self.world.server.send_client_socket(
                    p,
                    {
                        "__class__": "SoundEffect",
                        "sound_id": "mob.guardian.curse",
                        "global": True,
                        "volume": 0.0 if self.silent else 1.0,
                        "elder_appearance": True,
                    },
                    "Forward",
                )
