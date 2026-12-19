"""Three orthographic views of the 1.8.9 villager and witch skeletons."""

import math
from functools import lru_cache

import numpy as np
import pygame

from src.client.block_model_projection import paint_textured_face
from src.client.dragon_model import transform
from src.client.entity_skeleton import BodyPart, EntitySkeleton, Pose
from src.server.entities.animal import AnimalSkeleton


FRONT = 2
VIEWS = {
    EntitySkeleton.LEFT: ((2, 1, 0), (1, 1, 1)),
    EntitySkeleton.RIGHT: ((2, 1, 0), (-1, 1, -1)),
    FRONT: ((0, 1, 2), (1, 1, -1)),
}
SAMPLES_PER_UNIT = 2
PROFESSION_TEXTURES = ("farmer", "librarian", "priest", "smith", "butcher")


def _box(origin, size, uv, joint=None, *, inflate=0, mirror=False):
    """ModelBox vertex positions and UV rectangles, including mirrored legs."""
    x, y, z = origin
    w, h, d = size
    x0, y0, z0 = x - inflate, y - inflate, z - inflate
    x1, y1, z1 = x + w + inflate, y + h + inflate, z + d + inflate
    if mirror:
        x0, x1 = x1, x0
    corners = np.array(((x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
                        (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)))
    if joint is not None:
        corners = corners @ joint[:3, :3].T + joint[:3, 3]
    u, v = uv
    # Each quad starts at the first vertex assigned (u2, v1) by TexturedQuad.
    faces = (
        ((5, 1, 2, 6), (u + d + w, v + d, d, h)),
        ((0, 4, 7, 3), (u, v + d, d, h)),
        ((5, 4, 0, 1), (u + d, v, w, d)),
        ((2, 3, 7, 6), (u + d + w, v + d, w, -d)),
        ((1, 0, 3, 2), (u + d, v + d, w, h)),
        ((4, 5, 6, 7), (u + 2 * d + w, v + d, w, h)),
    )
    for (a, b, c, e), (u, v, width, height) in faces:
        # The shared painter walks top-left, bottom-left, bottom-right, top-right.
        points = corners[[b, c, e, a]]
        texture = np.array(((u, v), (u, v + height), (u + width, v + height), (u + width, v)))
        yield points, texture, mirror


def _head(witch, drinking):
    yield from _box((-4, -10, -4), (8, 10, 8), (0, 0))
    nose = transform((0, 1, -1.5), (-0.9, 0, 0)) if drinking else transform((0, -2, 0))
    yield from _box((-1, -1, -6), (2, 4, 2), (24, 0), nose)
    if not witch:
        return
    wart = nose @ transform((0, -2, 0))
    yield from _box((0, 3, -6.75), (1, 1, 1), (0, 0), wart, inflate=-0.25)
    hat = transform((-5, -10.03125, -5))
    yield from _box((0, 0, 0), (10, 2, 10), (0, 64), hat)
    for i, (size, uv, offset) in enumerate((
        ((7, 4, 7), (0, 76), (1.75, -4, 2)),
        ((4, 4, 4), (0, 87), (1.75, -4, 2)),
        ((1, 2, 1), (0, 95), (1.75, -2, 2)),
    )):
        hat = hat @ transform(offset, (math.radians((-3, -6, -12)[i]), 0,
                                      math.radians((1.5, 3, 6)[i])))
        yield from _box((0, 0, 0), size, uv, hat, inflate=0.25 if i == 2 else 0)


def _torso():
    yield from _box((-4, 0, -3), (8, 12, 6), (16, 20))
    yield from _box((-4, 0, -3), (8, 18, 6), (0, 38), inflate=0.5)
    arms = transform((0, 3, -1), (-0.75, 0, 0))
    for x in (-8, 4):
        yield from _box((x, -2, -2), (4, 8, 4), (44, 22), arms)
    yield from _box((-4, 2, -2), (8, 4, 4), (40, 38), arms)


def _project(atlas, faces, view):
    axes, signs = VIEWS[view]
    visible = []
    for points, uv, mirrored in faces:
        points = points[:, axes] * signs
        right, down = points[3] - points[0], points[1] - points[0]
        signed_area = right[0] * down[1] - right[1] * down[0]
        if signed_area * (-1 if mirrored else 1) > 1e-8:
            visible.append((points * SAMPLES_PER_UNIT, uv / atlas.shape[:2]))
    bounds = np.concatenate([points[:, :2] for points, _ in visible])
    low = np.floor(bounds.min(axis=0)).astype(int)
    high = np.ceil(bounds.max(axis=0)).astype(int)
    width, height = map(int, high - low)
    canvas = np.zeros((width, height, 4), dtype=np.uint8)
    depth = np.full((width, height), -np.inf)
    for points, uv in visible:
        points[:, :2] -= low
        paint_textured_face(canvas, depth, atlas, points, uv)
    surface = pygame.image.frombytes(canvas.transpose(1, 0, 2).tobytes(), (width, height), "RGBA")
    return surface, (-int(low[0]), -int(low[1]))


@lru_cache(maxsize=32)
def _model_parts(texture, view, witch, drinking):
    atlas = np.dstack((pygame.surfarray.array3d(texture), pygame.surfarray.array_alpha(texture)))
    return {
        "head": _project(atlas, _head(witch, drinking), view),
        "torso": _project(atlas, _torso(), view),
        "right_leg": _project(atlas, _box((-2, 0, -2), (4, 12, 4), (0, 22)), view),
        "left_leg": _project(atlas, _box((-2, 0, -2), (4, 12, 4), (0, 22), mirror=True), view),
    }


class VillagerSkeleton(AnimalSkeleton):
    witch = False

    def __init__(self, entity):
        texture_key = self.texture_key(entity)
        super().__init__(entity, texture_key, client=entity.client)
        self._texture_key = texture_key
        self._visual_state = None
        self.apply_pose(0.0)
        self.conv_size()

    @staticmethod
    def texture_key(entity):
        profession = max(0, min(len(PROFESSION_TEXTURES) - 1, getattr(entity, "profession", 0)))
        return f"entity.villager.{PROFESSION_TEXTURES[profession]}"

    @property
    def texture_view(self):
        if getattr(self.entity, "front_view", False):
            return FRONT
        return getattr(self.entity, "body_facing", self.facing)

    def is_drinking(self):
        held = getattr(self.entity, "held_item", None)
        return self.witch and held is not None and not held.is_empty()

    def apply_pose(self, speed):
        view = self.texture_view
        state = (self.texture, view, self.is_drinking())
        view_changed = state != self._visual_state
        if view_changed:
            self._visual_state = state
            self._parts = _model_parts(self.texture, view, self.witch, state[2])
            near_leg = "left_leg" if view == self.LEFT else "right_leg"
            for name, (surface, pivot) in self._parts.items():
                part = self.body.get(name)
                if part is None:
                    part = self.body[name] = BodyPart(name, surface, (0, 0), pivot)
                else:
                    part.set_source_texture(surface)
                part.layer = {"head": 3, "torso": 2, near_leg: 1}.get(name, 0)
        unit = 0.9375 * self._age_scale / 16
        self.size = 16 * unit / SAMPLES_PER_UNIT
        center = self.entity.width / 2
        self._visual_center = center, 17 * unit
        direction = 1 if view == self.RIGHT else -1
        pitch = direction * self.entity.look_angle if view != FRONT else 0
        self.body["head"].set_pose(Pose((center, 24 * unit), self._parts["head"][1], pitch))
        self.body["torso"].set_pose(Pose((center, 24 * unit), self._parts["torso"][1]))

        # ModelVillager pitches the legs in opposite directions about the hip.
        swing = math.cos(self.walk_time * 0.6662) * 0.7 * min(1.0, speed * 4)
        for name, offset, leg_pitch in (("right_leg", -2, swing), ("left_leg", 2, -swing)):
            part = self.body[name]
            if view == FRONT:
                part.vertical_scale = math.cos(leg_pitch)
                part.set_pose(Pose((center + offset * unit, 12 * unit), self._parts[name][1]))
            else:
                part.vertical_scale = 1
                part.set_pose(Pose((center, 12 * unit), self._parts[name][1],
                                   -direction * math.degrees(leg_pitch)))
        if view_changed:
            for part in self.body.values():
                part.tick(1.0)

    def update(self):
        key = self.texture_key(self.entity)
        if key != self._texture_key:
            self._texture_key = key
            self.texture = self.client.resources_manager.get_texture_img(key)
        super().update()


class WitchSkeleton(VillagerSkeleton):
    witch = True

    @staticmethod
    def texture_key(entity):
        return "entity.witch"
