"""Aquatic mob models, full-bright guardian beam and elder apparition."""

import math
import time

import pygame

from src.client.entity_skeleton import EntitySkeleton
# Java 1.13 fish entity models are disabled.
# from src.client.fish_models import fish_model, tropical_atlas
from src.server.utils import client_method

TEXTURES = {
    "guardian": "entity.guardian",
    "elder_guardian": "entity.guardian_elder",
    "squid": "entity.squid",
    # "cod": "entity.fish.cod",
    # "salmon": "entity.fish.salmon",
    # "tropical_fish": "entity.fish.tropical_a",
    # "pufferfish": "entity.fish.pufferfish",
}


def stamp(surface, image, center, size, angle=0):
    part = pygame.transform.scale(image, (max(1, round(size[0])), max(1, round(size[1]))))
    if angle:
        part = pygame.transform.rotate(part, angle)
    surface.blit(part, part.get_rect(center=center))


def guardian_model(atlas, t, gaze, spread, pitch=0, apparition=False):
    # One model unit spans two pixels. Project the atlas's face, eyelid,
    # side plates, moving pupil, hinged spines and articulated tail separately.
    model = pygame.Surface((112, 80), pygame.SRCALPHA)
    cx, cy = 56, 40
    uv = atlas.subsurface
    if not apparition:
        x, y = cx - 12, cy
        for i, (rect, length, height) in enumerate(
            (((40, 8, 8, 4), 15, 8), ((0, 61, 7, 3), 12, 6), ((25, 28, 9, 9), 14, 17))
        ):
            angle = 0.32 * math.sin(t * 6 - i * 0.8)
            dx, dy = -math.cos(angle) * length, math.sin(angle) * length
            stamp(model, uv(rect), (x + dx / 2, y + dy / 2), (length + 2, height), math.degrees(angle))
            x, y = x + dx, y + dy
    for i in range(8):
        angle = (i + 0.5) * math.pi / 4
        reach = 12 + spread * (8 + math.cos(t * 4 + i))
        stamp(
            model,
            uv((2, 2, 2, 9)),
            (cx + reach * math.cos(angle), cy + reach * math.sin(angle)),
            (4, 18),
            -90 - math.degrees(angle),
        )
    face_h = 24 * math.cos(pitch)
    face_y = cy + 12 * math.sin(pitch)
    if pitch:
        top = uv((16, 0, 12, 16))
        stamp(
            model, top, (cx, cy - math.copysign(face_h / 2, pitch)), (25, 24 * abs(math.sin(pitch)) + 1)
        )
    for sign in (-1, 1):
        stamp(model, uv((12, 40, 2, 12)), (cx + sign * 14, cy), (4, 25))
        stamp(model, uv((28, 52, 12, 2)), (cx, cy + sign * 14), (25, 4))
    stamp(model, uv((16, 16, 12, 12)), (cx, face_y), (24, face_h + 1))
    stamp(model, uv((9, 1, 2, 2)), (cx + gaze[0] * 3, face_y + gaze[1] * 2), (4, 4 * math.cos(pitch)))
    return model


def draw_apparition(render, start):
    phase = (time.perf_counter() - start) / 1.5
    if not 0 <= phase < 1:
        render.client_world.elder_appearance_start = None
        return
    atlas = render.client.resources_manager.get_texture_img("entity.guardian_elder")
    pitch = math.radians(60 - 150 * phase)
    glow = math.sin(math.pi * phase)
    model = guardian_model(atlas, phase * 2, (0, 0), 1, pitch, True)
    size = round(render.SCREEN_HEIGHT * (0.53 + 0.42 * glow))
    ghost = pygame.transform.scale(model.subsurface((24, 8, 64, 64)), (size, size))
    ghost.set_alpha(round(255 * (0.05 + 0.5 * glow)))
    center = render.SCREEN_WIDTH // 2, round(render.SCREEN_HEIGHT * (0.5 - 0.86 * math.sin(pitch)))
    # A soft halo peaks as the face passes the camera. Keep the HUD clear.
    halo = pygame.Surface((96, 96), pygame.SRCALPHA)
    for r in range(48, 0, -1):
        alpha = round(86 * glow**4 * (1 - r / 48) ** 2)
        pygame.draw.circle(halo, (185, 246, 239, alpha), (48, 48), r)
    light = pygame.transform.smoothscale(halo, (size, size))
    render.blit(light, light.get_rect(center=center))
    render.blit(ghost, ghost.get_rect(center=center))


def draw_beam(render, atlas, origin, target, progress, t):
    screen = render.screen
    delta = pygame.Vector2(target) - origin
    length = round(delta.length())
    scale = render.block_size
    # Local teleports can precede the cancellation packet by a frame.
    if length < 1 or length > 20 * scale:
        return
    power = progress**2
    color = (min(255, 64 + int(240 * power)), 32 + int(192 * power), 128 - int(64 * power))
    radius = max(2, round(0.2 * scale))
    strip = pygame.Surface((length, radius * 4), pygame.SRCALPHA)
    for i in range(radius * 2):
        alpha = round((30 + 50 * power) * (1 - i / (radius * 2)) ** 2)
        pygame.draw.line(strip, (255, 255, 255, alpha), (0, 2 * radius + i), (length, 2 * radius + i))
        pygame.draw.line(strip, (255, 255, 255, alpha), (0, 2 * radius - i), (length, 2 * radius - i))
    # Two rotating, independently projected planes. Right UV half is the
    # alternating impact sprite. The scrolling left half repeats 2.5 times/m.
    repeat = max(2, round(scale * 0.4))
    for i in range(2):
        width = max(1, round(radius * 2 * abs(math.sin(t * 1.5 + i * math.pi / 2))))
        tile = pygame.transform.rotate(atlas.subsurface((0, 0, 16, 32)), 90)
        tile = pygame.transform.scale(tile, (repeat, width))
        offset = int((t * 10 + i * 0.5) % 1 * repeat)
        for x in range(offset - repeat, length, repeat):
            strip.blit(tile, (x, 2 * radius - width // 2))
    strip.fill(color, special_flags=pygame.BLEND_RGB_MULT)
    stripe = pygame.transform.rotate(strip, -delta.as_polar()[1])
    screen.blit(stripe, stripe.get_rect(center=delta * 0.5 + origin))
    flash = atlas.subsurface((16, 16 * (int(t * 20) % 2), 16, 16)).copy()
    flash.fill(color, special_flags=pygame.BLEND_RGB_MULT)
    stamp(screen, flash, target, (radius * 3, radius * 3), t * 90)
    # Bubble spacing contracts as the attack charges.
    count = int(length / scale * (0.65 + power * 1.6))
    for i in range(count):
        point = origin + delta * ((i + t * 3) % count / count)
        point.y -= radius * math.sin(i + t * 6)
        pygame.draw.circle(screen, (144, 217, 242), point, max(1, radius // 4), 1)


class AquaticSkeleton(EntitySkeleton):
    @client_method
    def __init__(self, entity, client=None):
        super().__init__(client, TEXTURES[entity.entity_id], entity)
        self._visual_center = entity.width / 2, entity.height / 2
        self.channel = self.sound = None
        self.phase = sum(map(ord, entity.uuid)) % 17
        if entity.entity_id.endswith("guardian"):
            self.beam_texture = client.resources_manager.get_texture_img("entity.guardian_beam")
        # self.variant = sum((i + 1) * ord(c) for i, c in enumerate(entity.uuid)) % 72
        # if entity.entity_id == "tropical_fish":
        #     self.texture = tropical_atlas(client.resources_manager, self.variant)

    def stop_beam(self):
        if self.channel and self.channel.get_sound() is self.sound:
            self.channel.fadeout(60)
        self.channel = self.sound = None

    def update_sound(self, beam):
        if not beam or not beam["audible"]:
            self.stop_beam()
            return
        player = self.client.client_player
        if player is None:
            return
        e = self.entity
        gain, left, right = self.client.client_world.calculate_spatial_audio(
            e.x - player.x, e.y - player.y, e.z - getattr(player, "z", 0)
        )
        if self.channel and self.channel.get_sound() is not self.sound:
            self.channel = self.sound = None
        if self.channel is None and gain > 0:
            seconds = 3 if e.entity_id == "elder_guardian" else 4
            self.channel = self.client.resources_manager.play_sound(
                "mob.guardian.attack",
                volume=0,
                priority=4,
                pitch_sweep=(0.7, 1.2, seconds, beam["progress"]),
            )
            if self.channel:
                self.sound = self.channel.get_sound()
        if self.channel:
            volume = gain * beam["progress"] ** 2
            self.client.resources_manager.update_sound_gains(
                self.channel, self.sound, left * volume, right * volume
            )

    def guardian(self, render, center, t):
        e = self.entity
        gaze = pygame.Vector2(0.45 if e.facing else -0.45, 0)
        if e.beam:
            beam = e.beam
            if beam["uuid"] == str(getattr(self.client, "server_player_uuid", None)):
                target = render.camera.get_player_screen_center(
                    (render.SCREEN_WIDTH, render.SCREEN_HEIGHT), render.block_size
                )
            else:
                target = render.trans_world_location((beam["x"], beam["y"]))
            gaze = pygame.Vector2(target) - center
            if gaze.length_squared():
                gaze.normalize_ip()
            pupil = pygame.Vector2(center) + gaze * render.block_size * e.width * 0.09
            draw_beam(render, self.beam_texture, pupil, target, beam["progress"], t)
        if e.facing:
            face = guardian_model(self.texture, t, gaze, 1 if e.spikes else 0.25)
        else:
            face = guardian_model(self.texture, t, (-gaze.x, gaze.y), 1 if e.spikes else 0.25)
            face = pygame.transform.flip(face, True, False)
        return face, e.width * 3.5, e.height * 2.5

    def squid(self, render, center):
        e = self.entity
        phase, rate, pitch, spin, wet = getattr(e, "squid_pose", (0, 0, 0, 0, True))
        elapsed = time.perf_counter() - getattr(e, "squid_received_at", 0)
        phase = (phase + min(3, elapsed * 20) * rate) % math.tau
        spread = math.sin(phase * phase / math.pi) if phase < math.pi else 0
        spread = (spread if wet else abs(math.sin(phase))) * math.pi / 4
        model = pygame.Surface((42 * 3, 34 * 3), pygame.SRCALPHA)
        arm = self.texture.subsurface((50, 2, 2, 18))
        for i in range(8):
            radial = math.cos(i * math.pi / 4 + math.radians(spin))
            dx, dy = 18 * math.sin(spread) * radial, 18 * math.cos(spread)
            stamp(
                model,
                arm,
                ((21 + 5 * radial + dx / 2) * 3, (15 + dy / 2) * 3),
                (6, math.hypot(dx, dy) * 3),
                math.degrees(math.atan2(dx, dy)),
            )
        stamp(model, self.texture.subsurface((12, 12, 12, 16)), (63, 24), (36, 48))
        # RenderSquid rotates around feet + .5, followed by a local -1.2
        # translation. The model's centre is at pixel 17, not the hitbox centre.
        angle = pitch if e.facing else -pitch
        offset = (1.2 - (24 - 17) / 16) * render.block_size
        center = (
            center[0] + math.sin(math.radians(angle)) * offset,
            center[1]
            + math.cos(math.radians(angle)) * offset
            - (0.5 - e.height / 2) * render.block_size,
        )
        return model, 42 / 16, 34 / 16, center, angle

    def draw(self):
        render, e = self.client.render, self.entity
        t = time.perf_counter() + self.phase
        center = render.trans_world_location(
            (self._render_x + e.width / 2, self._render_y + e.height / 2)
        )
        angle = 65 if e.on_ground else max(-22, min(22, e.motion.y * 180)) * (1 if e.facing else -1)
        if e.entity_id.endswith("guardian"):
            image, w, h = self.guardian(render, center, t)
        # elif e.entity_id in {"cod", "salmon", "tropical_fish", "pufferfish"}:
        #     image, w, h = fish_model(self.texture, e.entity_id, self.variant, t, e.puff_ticks)
        #     if e.facing:
        #         image = pygame.transform.flip(image, True, False)
        else:
            image, w, h, center, angle = self.squid(render, center)
        tint = render.get_world_light_tint(self._render_x, self._render_y)
        image.fill((255, 100, 100) if e.hurt_time else tint, special_flags=pygame.BLEND_RGB_MULT)
        stamp(render, image, center, (w * render.block_size, h * render.block_size), angle)
