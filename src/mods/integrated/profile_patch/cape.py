"""Client-only articulated cape, in the player's 32-pixel model space."""

import io
import math

import pygame

from src.client.entity_skeleton import BodyPart
from .profiles import validate_png


OUTSIDE = (1, 1, 10, 16)
LINING = (12, 1, 10, 16)


def decode_cape(data):
    """Keep cape alpha intact. Skin alpha repair would erase the trim."""
    try:
        validate_png(data)
        atlas = pygame.image.load(io.BytesIO(data), "cape.png")
        result = pygame.Surface((22, 17), pygame.SRCALPHA)
        result.blit(atlas, (0, 0))
        return result
    except (ValueError, pygame.error):
        return None


LINKS = 8
STEP = 1 / 120
V = pygame.Vector2


class Cape(BodyPart):
    """One independent chain per skeleton, including the inventory portrait."""

    def __init__(self, atlas):
        super().__init__("cape", atlas, (0, 0), (0, 0), layer=-1)
        self.remainder = None
        self.turn = None
        self.flow = None
        self.previous = None
        self.points = None
        self.atlas = atlas
        self.pixelate = True
        self._last_sample = None
        self.side = 0
        self.lean = 0.
        self.phase = 0.
        self.reset()

    def reset(self):
        # Local coordinates point aft and down, in skin pixels.
        self.points = [V(0, 16 * i / LINKS) for i in range(LINKS + 1)]
        self.previous = [p.copy() for p in self.points]
        self.flow = V()
        self.turn = self.side
        self.remainder = 0.

    def follow(self, model):
        settings = getattr(getattr(model, "client", None), "settings", None)
        self.pixelate = getattr(settings, "pixelate_capes", True)
        torso = model.body["body"]
        self.anchor = torso.anchor
        sign = model._facing_sign()
        self.side = 0 if model.texture_view == model.FRONT else sign
        # In three-quarter projection the far arm swings behind the cloth.
        self.layer = .8 if self.side else -1
        self.lean = max(0., -sign * torso.angle)
        # Same interpolated motion as walking. Camera lead and zoom are excluded.
        sample = (model._last_update_time, model._last_x, model._last_y,
                  getattr(model.entity, "teleport_revision", 0))
        last, self._last_sample = self._last_sample, sample
        if last == sample:
            return
        if last is None or sample[3] != last[3] or not 0 < sample[0] - last[0] <= .25:
            self.reset()
            return
        dt, dx, dy = (sample[i] - last[i] for i in range(3))
        # A low frame rate can put several blocks of normal fall in one frame.
        if abs(dx) > 2 or abs(dy) > max(2., 96 * dt):
            self.reset()
            return
        # Swing through the space behind the torso instead of snapping across it.
        self.turn += max(-dt * 14, min(dt * 14, self.side - self.turn))
        self.advance(dt, sign * dx / dt, dy / dt, model._animation_age * .05,
                     model._render_limb_swing)

    def advance(self, dt, forward, up, age, stride):
        # Verlet integration in the shoulder frame. Changes of frame velocity
        # cause a transient kick, while relative airflow supplies sustained drag.
        wind = V(forward, up) * 16
        self.remainder += dt
        self.phase = age
        while self.remainder >= STEP - 1e-9:
            self.remainder -= STEP
            self._step(wind, age - self.remainder, stride)

    def _step(self, wind, age, stride):
        points = self.points
        # Spread sudden velocity changes over the fabric's response time.
        # This keeps a hard landing from folding the entire sheet in one step.
        change = (wind - self.flow) * (1 - math.exp(-STEP * 24))
        self.flow += change
        impulse = change * (.43 * STEP)
        wind = self.flow
        run = max(0., wind.x / 90)
        for i in range(1, LINKS + 1):
            t = i / LINKS
            point = points[i]
            motion = point - self.previous[i]
            self.previous[i].update(point)
            # Less shelter from the torso at the hem. Alternating pressure on
            # the two faces travels down the cloth with the player's steps.
            gust = math.sin(12 * age - 7 * t) + .36 * math.sin(stride * .9 - 10 * t)
            pressure = run * (75 + 125 * t) * gust
            force = V(40 + 12 * math.sin(age * 2.4) + pressure, 530 - pressure * .78)
            force += wind * (6 + 3 * t)
            # Air flowing around the shoulders pushes the folding cloth clear
            # of the head. Farther along the sheet the flow is vertical again.
            if wind.y < 0:
                force.x += -wind.y * 5 * (1 - t)**4
            if point.x < 0:
                force.x -= point.x * 400
            point += motion * (1 - STEP * 10.5) + impulse + force * (STEP * STEP)

        # Limit sharp kinks during a hard stop or landing.
        for i in range(1, LINKS):
            points[i] += (points[i - 1] + points[i + 1] - 2 * points[i]) * .026

        # Resolve the length constraints in both directions. The collar has
        # zero inverse mass. Forward projection finishes with inextensible links.
        length = 16 / LINKS
        for _ in range(3):
            for i in range(LINKS, 0, -1):
                delta = points[i] - points[i - 1]
                delta *= (1 - length / max(delta.length(), 1e-6)) * (.5 if i > 1 else 1)
                points[i] -= delta
                if i > 1:
                    points[i - 1] += delta
        for i in range(1, LINKS + 1):
            parent = points[i - 1]
            delta = points[i] - parent
            # Only length is constrained. Links can pass through horizontal
            # and point straight up in sustained free fall.
            if not delta.length_squared():
                delta = self.previous[i] - self.previous[i - 1]
            delta.scale_to_length(length)
            points[i] = parent + delta

    def _sections(self):
        """Project the bent centreline and each local cross section into view."""
        side = self.side
        end = self.points[-1]
        # Use a continuous orientation through the +/- pi seam above the head.
        pitch = math.atan2(abs(end.x), end.y)
        lift = min(1., max(0., (pitch - .22) / .69))
        opened = lift * lift * (3 - 2 * lift)
        lean = math.radians(self.lean)
        # Anchor at the actual back corner, independent of speed or cloth width.
        root = V(-side * 2.35, .2).rotate(side * self.lean)
        centre = root
        tilt = lean * max(0., 1 - pitch / 1.5)
        directions = [math.atan2(b.x - a.x, b.y - a.y) for a, b in zip(self.points, self.points[1:])]
        sections = []
        for row in range(17):
            t = row / 16
            local = directions[min(LINKS - 1, row * LINKS // 16)]
            if row:
                theta = directions[(row - 1) * LINKS // 16] + tilt
                centre = centre + V(-self.turn * math.sin(theta), math.cos(theta))
            # The cloth gathers into a point at the neck. Local twist and
            # ripples change both the width and the relative lead of the edges.
            wave = 8.5 * t - self.phase * 2.3
            ripple = 15 * t + self.phase * 1.6
            flap = 8 * t - self.phase * 10
            slack = (1 - opened) * math.sqrt(t)
            wrinkle = slack * (.5 * math.sin(wave) + .22 * math.sin(ripple))
            wrinkle += opened * t * (.53 * math.sin(flap) + .23 * math.sin(1.65 * flap))
            twist = .22 * math.sin(local - pitch) + .16 * opened * t * math.sin(flap + 1)
            normal_angle = (pitch + tilt + twist) * side
            normal = V(math.cos(normal_angle), math.sin(normal_angle))
            axis = centre - normal * (self.turn * wrinkle)
            width = opened * (8.4 + .85 * math.sin(flap)) * t
            width += slack * abs(.45 * math.cos(wave) + .25 * math.cos(ripple))
            shade = min(1., .89 + .13 * math.cos(flap) * opened + .1 * math.sin(wave) * slack)
            # The two corners of the hem trail the middle by different amounts.
            sag = opened * t * t * (.35 + .65 * math.sin(flap - .8))
            sections.append((axis, normal, width, shade, sag))
        return sections

    def rebuild_texture(self, scale):
        if not self.side:
            # Face-on portrait sees the lining behind the player.
            size = (max(1, round(10 * scale)), max(1, round(16 * scale)))
            if self._last_transform_key != size:
                self._last_transform_key = size
                self.texture = self.base_texture = pygame.transform.scale(self.atlas.subsurface(LINING), size)
                self._render_pivot = (size[0] / 2, 0)
            return
        key = (scale, self.pixelate, self.side, self.lean, self.turn, self.phase, tuple(map(tuple, self.points)))
        if key == self._last_transform_key:
            return
        self._last_transform_key = key
        sections = self._sections()
        # Rasterize folds before sampling on a skin-pixel grid fixed to the
        # shoulder. Moving bounds must not shift the sampling phase.
        display_scale = scale
        if self.pixelate:
            scale = 3
        # Bound just the swept strip, including thickness and hem curvature.
        left = math.floor(min(p.x - w / 2 - 1.5 for p, _, w, _, _ in sections) * scale)
        top = math.floor(min(p.y - w / 2 - 1.5 for p, _, w, _, _ in sections) * scale)
        right = math.ceil(max(p.x + w / 2 + 1.5 for p, _, w, _, _ in sections) * scale)
        bottom = math.ceil(max(p.y + w / 2 + 1.5 for p, _, w, _, _ in sections) * scale)
        if self.pixelate:
            left -= left % scale
            top -= top % scale
            right += scale - right % scale
            bottom += scale - bottom % scale
        else:
            right += 1
            bottom += 1
        origin = V(-left, -top)
        canvas = pygame.Surface((right - left, bottom - top), pygame.SRCALPHA)
        previous = None
        for row, (axis, normal, width, shade, sag) in enumerate(sections):
            # The narrow side uses the actual atlas edge. Unroll the decorated
            # face between the edge and the opposite seam as the cloth lifts.
            step = normal * scale
            centre = axis * scale + origin
            outer = centre - step * (self.side * (.5 + width / 2))
            edge = outer + step * self.side
            start = edge if self.side > 0 else edge - step * width
            # Shared vertices keep neighbouring voxel faces watertight. A
            # folded edge samples only the trim, never a squeezed ten-pixel logo.
            if width < .75:
                vertices = [start, start + step * width]
            else:
                bow = V(-step.y, step.x) * sag
                vertices = [start + step * (width * u / 10) + bow * (u * (10 - u) / 25)
                            for u in range(11)]
            if previous is not None:
                old_outer, old_edge, old_face = previous
                color = self.atlas.get_at((0 if self.side > 0 else 11, row))
                if not color.a:
                    color = self.atlas.get_at((1 if self.side > 0 else 10, row))
                self._quad(canvas, color, shade * .82, old_outer, old_edge, edge, outer)
                if len(vertices) == 2 or len(old_face) == 2:
                    trim = self.atlas.get_at((1 if self.side > 0 else 10, row))
                    self._quad(canvas, trim, shade, old_face[0], old_face[-1], vertices[-1], vertices[0])
                else:
                    for u in range(10):
                        color = self.atlas.get_at((1 + u, row))
                        self._quad(canvas, color, shade, old_face[u], old_face[u + 1],
                                   vertices[u + 1], vertices[u])
                    if row == 16:
                        # The dark underside follows the curl of the free edge.
                        depth = V(-step.y, step.x) * .5
                        for u in range(10):
                            a, b = vertices[u:u + 2]
                            self._quad(canvas, self.atlas.get_at((11 + u, 0)), .55,
                                       a, b, b + depth, a + depth)
            previous = outer, edge, vertices
        if self.pixelate:
            grid = ((right - left) // scale, (bottom - top) // scale)
            pixels = pygame.transform.scale(canvas, grid)
            size = tuple(max(1, round(n * display_scale)) for n in grid)
            canvas = pygame.transform.scale(pixels, size)
            origin *= display_scale / scale
        self.texture = self.base_texture = canvas
        self._render_pivot = origin

    @staticmethod
    def _quad(canvas, color, light, *points):
        if color.a:
            pygame.draw.polygon(canvas, (int(color.r * light), int(color.g * light),
                                         int(color.b * light), color.a), points)
