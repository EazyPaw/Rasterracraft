"""The actor, position and orientation used to evaluate a command."""

from dataclasses import dataclass, replace
import math

from .coordinates import parse_axis


def look_elevation(entity):
    return getattr(entity, "look_angle", 0) * (1 if getattr(entity, "facing", 1) == 1 else -1)


def rotation(yaw, pitch, facing, elevation):
    yaw = parse_axis(yaw, -90 if facing == 1 else 90)
    pitch = parse_axis(pitch, -elevation)
    return int(math.sin(math.radians(yaw)) <= 0), -max(-90, min(90, pitch))


def look_towards(dx, dy, facing, elevation):
    if not (dx or dy):
        return facing, elevation
    return (int(dx > 0) if dx else facing), math.degrees(math.atan2(dy, abs(dx)))


@dataclass(frozen=True)
class CommandSource:
    sender: object
    entity: object
    world: object
    x: float = 0
    y: float = 0
    z: int = 0
    facing: int = 1
    look_angle: float = 0
    anchor: str = "feet"

    def at(self, entity):
        return replace(
            self, world=entity.world, x=entity.x, y=entity.y, z=getattr(entity, "z", 0),
            facing=getattr(entity, "facing", 1), look_angle=look_elevation(entity),
        )

    def anchored(self):
        if self.anchor == "eyes" and self.entity is not None:
            return replace(self, y=self.y + getattr(self.entity, "eye_height", self.entity.height * 0.85))
        return self
