"""Server-resolved splash effects using the shared projectile collisions."""

from math import hypot

from src.server.brewing import PotionContents, SPLASH
from src.server.entities.projectile import Projectile
from src.server.entity_registry import register_entity
from src.server.particles import MOB_EFFECT


def render_splash_potion(entity):
    from src.client.client_entity import ItemEntityRenderer

    return ItemEntityRenderer(entity)


@register_entity(persistent=False, summonable=False, renderer=render_splash_potion)
class SplashPotion(Projectile):
    entity_id = "splash_potion"
    default_speed = 0.5
    default_inaccuracy = 0.0075

    def __init__(self, x, y, world, z=0, *, owner=None, contents=None):
        super().__init__(x, y, world, z, owner=owner)
        self.gravity = 0.05
        self.contents = contents if contents is not None else PotionContents(SPLASH)
        self.item = self.contents.make_stack()

    def on_hit(self, result):
        world = self.world
        x = result.x + self.width * 0.5
        y = result.y + self.height * 0.5
        hit = getattr(result.target, "parent", result.target) if result.kind == "entity" else None
        owner = self.get_owner() or self
        if self.contents.definition is not None:
            targets = dict.fromkeys((*world.entities.values(), *world.server.players))
            for target in targets:
                if (target.world is not world or not target.receives_damage
                        or target.removed or target.health <= 0
                        or getattr(getattr(target, "gamemode", None), "name_id", "") == "spectator"):
                    continue
                dy = target.y - result.y
                if target is not hit and (dy >= 2.25 or dy + target.height <= -2):
                    continue
                distance = hypot(target.x - result.x, dy, getattr(target, "z", 0) - self.z)
                if distance < 4 or target is hit:
                    strength = 1 if target is hit else 1 - distance / 4
                    self.contents.apply(target, intensity=strength, source=owner)
        world.spawn_particle(MOB_EFFECT(
            x, y, self.z, count=24,
            data={"color": self.contents.color, "position_spread": (0.35, 0.2),
                  "motion_spread": (0.11, 0.1)},
        ))
        world.server.broadcast_sound("game.potion.smash", x, y, self.z, world=world)
        self.discard()
