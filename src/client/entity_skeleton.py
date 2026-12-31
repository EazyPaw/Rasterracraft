# Commented and arranged by ChatGPT
import math
import time
import weakref
from abc import ABC
from collections import OrderedDict
from copy import copy
from dataclasses import dataclass
from typing import Iterable

import pygame

from src.server.utils import client_method


def _approach(current: float, target: float, strength: float) -> float:
    """普通数值缓动：每帧向目标值靠近一小段，避免动作突然跳变。"""
    return current + (target - current) * strength


def _shortest_angle_delta(current: float, target: float) -> float:
    """计算两个角度之间最短的旋转差值，避免从 359 度绕远路转到 0 度。"""
    return (target - current + 180.0) % 360.0 - 180.0


def _approach_angle(current: float, target: float, strength: float) -> float:
    """角度专用缓动，内部使用最短旋转路径。"""
    return current + _shortest_angle_delta(current, target) * strength


@dataclass(frozen=True)
class Pose:
    """某个身体部件在当前动画帧中应该达到的姿态。"""

    # anchor 是"关节"在实体坐标中的位置，例如肩膀、髋部、脖子。
    anchor: tuple[float, float]
    # pivot 是这张贴图内部的旋转中心，单位是皮肤像素。
    pivot: tuple[float, float]
    # angle 是围绕 pivot 旋转的角度。
    angle: float = 0.0
    visible: bool = True
    flip_x: bool = False


class BodyPart:
    """带贴图、关节锚点和旋转枢轴的身体部件。"""

    def __init__(
        self,
        name: str,
        texture: pygame.Surface,
        anchor: tuple[float, float],
        pivot: tuple[float, float],
        angle: float = 0.0,
        layer: int | float = 0,
        show: bool = True,
    ):
        self.name = name
        # original_texture 永远保存未缩放、未旋转的原始皮肤切片。
        self.original_texture = texture.copy()

        # 当前姿态与目标姿态分开保存，tick() 会在二者之间做平滑过渡。
        self.anchor = anchor
        self.target_anchor = anchor
        self.pivot = pivot
        self.target_pivot = pivot
        self.angle = angle
        self.target_angle = angle
        self.layer = layer
        self.show = show
        self.target_show = show
        self.flip_x = False
        self.target_flip_x = False

        self.render_scale = 1.0
        self.vertical_scale = 1.0
        # ModelBox expands each face without moving the model's joint.
        self.inflate = 0.0
        # Optional high-resolution scaling along an authored visual axis. Sword
        # pixels are diagonal inside their square canvas, so the blade must be
        # aligned before scaling instead of blindly compressing the canvas X axis.
        self.local_axis_scale = 1.0
        self.local_axis_alignment_angle = 0.0

        # base_texture 是缩放后的贴图；texture 是在 base_texture 基础上旋转后的贴图。
        self.base_texture = self.original_texture
        self.texture = self.original_texture
        self.original_overlay_texture: pygame.Surface | None = None
        self.base_overlay_texture: pygame.Surface | None = None
        self.overlay_texture: pygame.Surface | None = None
        self.size = self.original_texture.get_size()
        # 用这个 key 避免每帧重复缩放/旋转同一张贴图。
        self._last_transform_key = None
        self._local_axis_cache_key = None
        self._local_axis_cache = None
        self._render_pivot = pivot

    def set_source_texture(self, texture: pygame.Surface):
        """切换身体部件使用的皮肤切片，主要用于左右朝向时换侧面贴图。"""
        if texture is self.original_texture:
            return
        self.original_texture = texture.copy()
        self._last_transform_key = None
        self._local_axis_cache_key = None

    def set_overlay_texture(self, texture: pygame.Surface | None):
        """Set a texture rendered additively after the base texture's world tint."""
        self.original_overlay_texture = (
            texture.copy() if texture is not None else None
        )
        self._last_transform_key = None
        self._local_axis_cache_key = None

    @staticmethod
    def _clip_overlay_to_base_alpha(
        base: pygame.Surface, overlay: pygame.Surface
    ) -> None:
        """Clear rotation padding because RGB additive blending ignores alpha."""
        if not base.get_flags() & pygame.SRCALPHA:
            return
        base_alpha = pygame.surfarray.array_alpha(base)
        overlay_rgb = pygame.surfarray.pixels3d(overlay)
        overlay_rgb[base_alpha == 0] = 0
        del overlay_rgb

    def set_pose(self, pose: Pose):
        """设置目标姿态；真正显示出来的姿态会在 tick() 里缓动过去。"""
        self.target_anchor = pose.anchor
        self.target_pivot = pose.pivot
        self.target_angle = pose.angle
        self.target_show = pose.visible
        self.target_flip_x = pose.flip_x

    def tick(self, smoothness: float):
        """每帧更新部件姿态，让关节位置和角度平滑接近目标值。"""
        self.anchor = (
            _approach(self.anchor[0], self.target_anchor[0], smoothness),
            _approach(self.anchor[1], self.target_anchor[1], smoothness),
        )
        self.pivot = (
            _approach(self.pivot[0], self.target_pivot[0], smoothness),
            _approach(self.pivot[1], self.target_pivot[1], smoothness),
        )
        self.angle = _approach_angle(self.angle, self.target_angle, smoothness)
        self.show = self.target_show
        self.flip_x = self.target_flip_x

    @staticmethod
    def _point_after_rotation(
        point: pygame.Vector2,
        source_size: tuple[int, int],
        target_size: tuple[int, int],
        angle: float,
    ) -> pygame.Vector2:
        offset = pygame.Vector2(point) - pygame.Vector2(source_size) * 0.5
        return pygame.Vector2(target_size) * 0.5 + offset.rotate(-angle)

    @classmethod
    def _scale_surface_along_axis(
        cls,
        surface: pygame.Surface,
        point: pygame.Vector2,
        scale_x: float,
        alignment_angle: float,
    ) -> tuple[pygame.Surface, pygame.Vector2]:
        aligned = pygame.transform.rotate(surface, alignment_angle)
        mapped_point = cls._point_after_rotation(
            point, surface.get_size(), aligned.get_size(), alignment_angle
        )

        aligned_width = aligned.get_width()
        scaled_width = max(1, round(aligned_width * scale_x))
        actual_scale_x = scaled_width / aligned_width
        scaled = pygame.transform.scale(
            aligned, (scaled_width, aligned.get_height())
        )
        mapped_point.x *= actual_scale_x

        restored = pygame.transform.rotate(scaled, -alignment_angle)
        mapped_point = cls._point_after_rotation(
            mapped_point,
            scaled.get_size(),
            restored.get_size(),
            -alignment_angle,
        )
        return restored, mapped_point

    def rebuild_texture(self, scale: float):
        """按当前渲染缩放和实体大小生成最终贴图。"""
        effective_scale = scale * self.render_scale
        vertical_scale = effective_scale * self.vertical_scale
        width = max(1, round((self.original_texture.get_width() + 2 * self.inflate) * effective_scale))
        height = max(1, round((self.original_texture.get_height() + 2 * self.inflate) * vertical_scale))
        # 普通肢体的 pivot 只改变贴图相对关节的位置，不改变缩放/旋转后的
        # 像素。把它从像素变换键中拿掉，避免大量实体在姿态插值期间仅因
        # pivot 小幅变化就重复 scale + rotate。沿局部轴压缩的手持物仍走
        # 完整键，因为该路径需要同步映射 pivot。
        simple_pivot = self.local_axis_scale == 1.0
        pivot_key = (
            None
            if simple_pivot
            else (round(self.pivot[0], 4), round(self.pivot[1], 4))
        )
        key = (
            width,
            height,
            round(self.angle, 2),
            self.flip_x,
            round(self.render_scale, 4),
            round(self.inflate, 4),
            round(self.vertical_scale, 4),
            round(self.local_axis_scale, 4),
            round(self.local_axis_alignment_angle, 2),
            pivot_key,
        )
        if key == self._last_transform_key:
            if simple_pivot:
                pivot_x = (self.pivot[0] + self.inflate) * effective_scale
                if self.flip_x:
                    pivot_x = self.base_texture.get_width() - pivot_x
                self._render_pivot = (pivot_x, (self.pivot[1] + self.inflate) * vertical_scale)
            return

        prepared_key = (
            id(self.original_texture),
            id(self.original_overlay_texture),
            width,
            height,
            self.flip_x,
            round(self.local_axis_scale, 4),
            round(self.local_axis_alignment_angle, 2),
            pivot_key,
        )
        if prepared_key != self._local_axis_cache_key:
            base = pygame.transform.scale(self.original_texture, (width, height))
            overlay = (
                pygame.transform.scale(
                    self.original_overlay_texture, (width, height)
                )
                if self.original_overlay_texture is not None
                else None
            )
            pivot_x = (self.pivot[0] + self.inflate) * effective_scale
            pivot = pygame.Vector2(pivot_x, (self.pivot[1] + self.inflate) * vertical_scale)
            if self.flip_x:
                base = pygame.transform.flip(base, True, False)
                if overlay is not None:
                    overlay = pygame.transform.flip(overlay, True, False)
                pivot.x = base.get_width() - pivot.x

            if self.local_axis_scale != 1.0:
                base, pivot = self._scale_surface_along_axis(
                    base,
                    pivot,
                    self.local_axis_scale,
                    self.local_axis_alignment_angle,
                )
                content_rect = base.get_bounding_rect(min_alpha=1)
                if content_rect.width > 0 and content_rect.height > 0:
                    base = base.subsurface(content_rect).copy()
                    pivot -= pygame.Vector2(content_rect.topleft)
                    if overlay is not None:
                        overlay, _ = self._scale_surface_along_axis(
                            overlay,
                            pygame.Vector2(),
                            self.local_axis_scale,
                            self.local_axis_alignment_angle,
                        )
                        overlay = overlay.subsurface(content_rect).copy()

            self._local_axis_cache_key = prepared_key
            self._local_axis_cache = (base, overlay, tuple(pivot))

        base, overlay, pivot = self._local_axis_cache
        if simple_pivot:
            pivot_x = (self.pivot[0] + self.inflate) * effective_scale
            if self.flip_x:
                pivot_x = base.get_width() - pivot_x
            pivot = (pivot_x, (self.pivot[1] + self.inflate) * vertical_scale)
        self.base_texture = base
        self.base_overlay_texture = overlay
        self._render_pivot = pivot
        self.texture = pygame.transform.rotate(base, self.angle)
        if overlay is None:
            self.overlay_texture = None
        else:
            self.overlay_texture = pygame.transform.rotate(overlay, self.angle)
            self._clip_overlay_to_base_alpha(self.texture, self.overlay_texture)
        self.size = self.texture.get_size()
        self._last_transform_key = key

    def get_rotated_pivot_offset(self) -> pygame.Vector2:
        """Return the rendered pivot offset after the part's local transforms."""
        source_center = pygame.Vector2(
            self.base_texture.get_width() * 0.5,
            self.base_texture.get_height() * 0.5,
        )
        pivot_from_center = pygame.Vector2(self._render_pivot) - source_center
        return pivot_from_center.rotate(-self.angle)

    def draw(
        self,
        render,
        entity_pos: tuple[float, float],
        scale: float,
        tint=(255, 255, 255),
    ):
        """把身体部件画到屏幕上，并保证 pivot 精确贴到 anchor。"""
        if not self.show:
            return

        self.rebuild_texture(scale)

        anchor_world = (entity_pos[0] + self.anchor[0], entity_pos[1] + self.anchor[1])
        anchor_screen = pygame.Vector2(render.trans_world_location(anchor_world))
        # pygame.transform.rotate 会围绕贴图中心旋转，但我们需要围绕关节 pivot 旋转。
        # 这里先算出"pivot 相对贴图中心"的向量，旋转后再反推出整张贴图的左上角。
        # 注意：Pygame 的屏幕 y 轴向下，所以这里用 -self.angle 来匹配世界坐标的视觉方向。
        rotated_pivot_from_center = self.get_rotated_pivot_offset()
        rotated_center = pygame.Vector2(
            self.texture.get_width() * 0.5,
            self.texture.get_height() * 0.5,
        )
        top_left = anchor_screen - rotated_center - rotated_pivot_from_center

        texture = render.get_tinted_surface(self.texture, tint)
        draw_pos = (round(top_left.x), round(top_left.y))
        render.blit(texture, draw_pos)
        if self.overlay_texture is not None:
            render.blit(
                self.overlay_texture,
                draw_pos,
                special_flags=pygame.BLEND_RGB_ADD,
            )


class EntitySkeleton(ABC):
    """实体骨架基类：负责位置插值、缩放缓存、绘制顺序和朝向管理。"""

    LEFT = 0
    RIGHT = 1
    FIRE_TEXTURES = ("blocks.fire_layer_0", "blocks.fire_layer_1")
    MAX_FIRE_OVERLAY_CACHE = 512
    _fire_overlay_cache: OrderedDict[tuple, pygame.Surface] = OrderedDict()

    # Removed mobs must not keep their model, textures and ClientEntity alive.
    _instances = weakref.WeakSet()

    def __init__(self, client, texture: str, entity, *, register=True):
        self.client = client
        self.texture: pygame.Surface = client.resources_manager.get_texture_img(texture)
        self.entity = entity
        self.body: dict[str, BodyPart] = {}
        self.size = 1.0
        self.last_size = None

        # 朝向
        self.facing = self.RIGHT

        # 本地固定模式：绕过服务器位置插值，不走普通实体相机变换。
        self._pinned = False
        # 模型视觉中心（相对于实体坐标），子类在 __init__ 中覆写
        self._visual_center = (0.5, 0.5)

        # 游戏逻辑是固定 tick 更新，渲染帧率更高；下面这些值用于在两个 tick 之间插值。
        self._prev_x = entity.x
        self._prev_y = entity.y
        self._target_x = entity.x
        self._target_y = entity.y
        self._render_x = entity.x
        self._render_y = entity.y
        self._tick_start = time.perf_counter()
        self._tick_duration = 1.0 / max(getattr(client, "rate", 20), 1)

        if register:
            EntitySkeleton._instances.add(self)

    @classmethod
    def get_all_instances(cls):
        return list(cls._instances)

    def _parts_in_draw_order(self) -> Iterable[BodyPart]:
        """按 layer 从后到前绘制，保证后侧手脚在身体后面。"""
        return sorted(self.body.values(), key=lambda part: part.layer)

    # ---------- 朝向 ----------

    def _facing_sign(self) -> int:
        """把朝向转换成 -1/1，方便所有动作公式左右镜像。"""
        return 1 if self.facing == self.RIGHT else -1

    def _update_facing(self):
        """根据水平速度更新朝向。子类可覆写以加入额外逻辑（如鼠标指向）。"""
        motion_x = getattr(self.entity.motion, "x", 0.0)
        if abs(motion_x) > 0.02:
            self.facing = self.RIGHT if motion_x > 0 else self.LEFT

    # ---------- 插值 ----------

    def _update_interpolation(self):
        """自适应插值：根据实际 tick 间隔平滑位置，减少高速运动时的错位感。"""
        now = time.perf_counter()
        elapsed = now - self._tick_start
        progress = min(max(elapsed / self._tick_duration, 0.0), 1.0)
        self._render_x = self._prev_x + (self._target_x - self._prev_x) * progress
        self._render_y = self._prev_y + (self._target_y - self._prev_y) * progress

        x, y = self.entity.x, self.entity.y
        if x != self._target_x or y != self._target_y:
            if elapsed > 0.001:
                self._tick_duration = min(max(elapsed, 0.016), 0.2)
            # Start at the current point on the previous segment. Reusing the
            # last displayed frame would repeat a position at every packet.
            self._prev_x = self._render_x
            self._prev_y = self._render_y
            self._target_x = x
            self._target_y = y
            self._tick_start = now

        revision = getattr(self.entity, "teleport_revision", 0)
        if (revision != getattr(self, "_render_teleport_revision", revision)
                or abs(x - self._render_x) > 8
                or abs(y - self._render_y) > 8):
            self._prev_x = self._target_x = self._render_x = x
            self._prev_y = self._target_y = self._render_y = y
        self._render_teleport_revision = revision

    def conv_size(self):
        """渲染缩放或实体视觉大小变化时，重建所有部件贴图。"""
        scale = self.client.render.trans_scale * self.size
        for part in self.body.values():
            part.rebuild_texture(scale)
        self.last_size = self.client.render.trans_scale

    def _part_smoothness(self, part: BodyPart) -> float:
        return 0.28

    def update(self):
        """每帧更新骨架位置、缩放缓存和各部件姿态。"""
        self._update_interpolation()
        if self.last_size != self.client.render.trans_scale:
            self.conv_size()
        for part in self.body.values():
            part.tick(self._part_smoothness(part))

    # ---------- 绘制 ----------

    def _draw_part_at_screen(
        self, part: BodyPart, anchor_screen: tuple[float, float], tint=(255, 255, 255)
    ):
        """绕过世界坐标变换，直接在屏幕坐标绘制本地主玩家部件。"""
        if not part.show:
            return
        anchor = pygame.Vector2(anchor_screen)
        rotated_pivot_from_center = part.get_rotated_pivot_offset()
        rotated_center = pygame.Vector2(
            part.texture.get_width() * 0.5,
            part.texture.get_height() * 0.5,
        )
        top_left = anchor - rotated_center - rotated_pivot_from_center
        texture = self.client.render.get_tinted_surface(part.texture, tint)
        draw_pos = (round(top_left.x), round(top_left.y))
        self.client.render.blit(texture, draw_pos)
        if part.overlay_texture is not None:
            self.client.render.blit(
                part.overlay_texture,
                draw_pos,
                special_flags=pygame.BLEND_RGB_ADD,
            )

    def draw(self):
        """按层级绘制实体所有可见部件。_pinned 实体不使用服务器位置插值。"""
        scale = self.client.render.trans_scale * self.size
        render = self.client.render
        tint_x = self.entity.x + getattr(self.entity, "width", 1.0) * 0.5
        tint_y = self.entity.y + self._visual_center[1]
        tint = render.get_world_light_tint(tint_x, tint_y)

        if getattr(self.entity, "hurt_time", 0) > 0:
            tint = (255, 72, 72)

        if self._pinned:
            bs = render.block_size
            # 主玩家仍绕过服务器位置插值，但要与鼠标引导的镜头
            # 使用相反屏幕偏移；居中模式下该偏移始终为零。
            screen_cx, screen_cy = render.camera.get_player_screen_center(
                (render.SCREEN_WIDTH, render.SCREEN_HEIGHT), bs
            )
            vc_x, vc_y = self._visual_center
            for part in self._parts_in_draw_order():
                part.rebuild_texture(scale)
                ax = screen_cx + (part.anchor[0] - vc_x) * bs
                ay = screen_cy - (part.anchor[1] - vc_y) * bs
                self._draw_part_at_screen(part, (ax, ay), tint)
        else:
            entity_pos = (self._render_x, self._render_y)
            for part in self._parts_in_draw_order():
                part.draw(render, entity_pos, scale, tint)

    def _fire_overlay_screen_position(
        self, local_x: float, local_y: float
    ) -> tuple[float, float]:
        render = self.client.render
        if not self._pinned:
            return render.trans_world_location(
                (self._render_x + local_x, self._render_y + local_y)
            )
        screen_cx, screen_cy = render.camera.get_player_screen_center(
            (render.SCREEN_WIDTH, render.SCREEN_HEIGHT), render.block_size
        )
        visual_center_x, visual_center_y = self._visual_center
        return (
            screen_cx + (local_x - visual_center_x) * render.block_size,
            screen_cy - (local_y - visual_center_y) * render.block_size,
        )

    def draw_fire_overlay(self) -> None:
        """Draw the vanilla-style alternating, tapering fire billboards."""
        if getattr(self.entity, "health", 1) <= 0:
            return
        if (int(getattr(self.entity, "fire_ticks", 0)) <= 0
                and not getattr(self.entity, "has_visual_fire", False)):
            return
        try:
            entity_width = max(0.0, float(self.entity.width))
            entity_height = max(0.0, float(self.entity.height))
        except (AttributeError, TypeError, ValueError):
            return
        render = self.client.render
        block_size = float(render.block_size)
        flame_scale = entity_width * 1.4
        if flame_scale <= 0.0 or entity_height <= 0.0 or block_size <= 0.0:
            return

        resources = self.client.resources_manager
        frame_signature = tuple(
            resources.get_texture_animation_key(key) for key in self.FIRE_TEXTURES
        )
        sources = {
            key: resources.get_texture_img(key) for key in self.FIRE_TEXTURES
        }
        remaining_height = entity_height / flame_scale
        layer_width = flame_scale
        layer_height = flame_scale * 1.4
        layer_bottom = 0.0
        layer = 0
        while remaining_height > 0.0:
            texture_key = self.FIRE_TEXTURES[layer % len(self.FIRE_TEXTURES)]
            frame_key = frame_signature[layer % len(self.FIRE_TEXTURES)]
            source = sources[texture_key]
            width_px = max(1, round(layer_width * block_size))
            height_px = max(1, round(layer_height * block_size))
            flip = (layer // 2) % 2 == 0
            cache_key = (
                texture_key,
                frame_key,
                id(source),
                width_px,
                height_px,
                flip,
            )
            cache = EntitySkeleton._fire_overlay_cache
            texture = cache.get(cache_key)
            if texture is None:
                texture = pygame.transform.scale(source, (width_px, height_px))
                if flip:
                    texture = pygame.transform.flip(texture, True, False)
                cache[cache_key] = texture
                if len(cache) > self.MAX_FIRE_OVERLAY_CACHE:
                    cache.popitem(last=False)
            else:
                cache.move_to_end(cache_key)

            center_x, center_y = self._fire_overlay_screen_position(
                entity_width * 0.5,
                layer_bottom + layer_height * 0.5,
            )
            render.blit(
                texture,
                (
                    round(center_x - texture.get_width() * 0.5),
                    round(center_y - texture.get_height() * 0.5),
                ),
            )
            remaining_height -= 0.45
            layer_bottom += flame_scale * 0.45
            layer_width *= 0.9
            layer += 1

    def get_hitbox_render_position(self) -> tuple[float, float]:
        """返回与当前 Skeleton 帧完全一致的判定框世界坐标。"""
        return self._render_x, self._render_y

    def draw_hitbox(self) -> None:
        """沿用 Skeleton 的插值或本地固定坐标绘制实体判定框。"""
        render = self.client.render
        if self._pinned:
            block_size = render.block_size
            screen_cx, screen_cy = render.camera.get_player_screen_center(
                (render.SCREEN_WIDTH, render.SCREEN_HEIGHT), block_size
            )
            visual_center_x, visual_center_y = self._visual_center

            def pinned_transform(position: tuple[float, float]):
                return (
                    screen_cx + (position[0] - visual_center_x) * block_size,
                    screen_cy - (position[1] - visual_center_y) * block_size,
                )

            render.draw_entity_hitbox(
                self.entity,
                position=(0.0, 0.0),
                transform=pinned_transform,
            )
            return

        render.draw_entity_hitbox(
            self.entity,
            position=self.get_hitbox_render_position(),
        )


class PlayerSkeleton(EntitySkeleton):
    """基于 Minecraft Steve 皮肤的 2D 玩家骨架。"""

    # Steve 侧面视图总高 32 像素；皮肤里 16 像素对应一个方块，所以原始高度是 2 格。
    AUTHORED_HEIGHT_BLOCKS = 2.0
    # 玩家视觉模型高度（格），与碰撞体高度分离，保证模型在屏幕上有合理的大小。
    VISUAL_HEIGHT_BLOCKS = 1.8
    LIMB_DEPTH = 4
    FRONT = 2
    SKIN_OVERLAY_PARTS = {
        "head_overlay": "head", "body_overlay": "body",
        "front_arm_overlay": "front_arm", "back_arm_overlay": "back_arm",
        "front_leg_overlay": "front_leg", "back_leg_overlay": "back_leg",
    }

    # 盔甲不是一套独立骨架；每个渲染层都必须锁定到对应肢体的最终姿态。
    ARMOR_SOURCE_PARTS = {
        "armor_chest_back_arm": "back_arm",
        "armor_leggings_back_leg": "back_leg",
        "armor_boots_back_leg": "back_leg",
        "armor_leggings_body": "body",
        "armor_chest_body": "body",
        "armor_leggings_front_leg": "front_leg",
        "armor_boots_front_leg": "front_leg",
        "armor_chest_front_arm": "front_arm",
        "armor_head": "head",
    }

    @client_method
    def __init__(self, player, *, pinned: bool = True, client=None, register=True):
        super().__init__(client, "entity.steve", player, register=register)
        # 视觉模型高度与碰撞体高度分离：模型按固定 1.8 格绘制，
        # 脚底对齐 entity.y，模型向上延伸约 1.8 格。
        self.size = self.VISUAL_HEIGHT_BLOCKS / self.AUTHORED_HEIGHT_BLOCKS

        # 客户端主玩家：绕过服务器位置插值，只接受本地镜头引导偏移。
        self._pinned = pinned
        self._visual_center = (
            getattr(player, "width", 1.0) * 0.5,
            self.VISUAL_HEIGHT_BLOCKS / 2,
        )

        # 动画时钟：行走、挥手分别计时，使用正弦函数生成自然摆动。
        self.walk_time = 0.0
        self._swing_time = -1.0  # <0 表示不在挥臂，>=0 为动画进行中
        # 头部角度平滑差值：鼠标→头部不是瞬间跳变
        self._smoothed_head_angle = 0.0
        self._last_facing = self.facing
        self._last_update_time = time.perf_counter()
        self._last_x = player.x
        self._last_y = player.y
        self._current_texture_side = None
        self._held_item_key = None
        self._held_item_pivot = (0.0, 0.0)
        self._held_item_anchor = (0.5, 0.5)
        self._held_item_offset = (0.0, 0.0)
        self._held_item_scale = 0.7
        self._held_item_rotation = 0.0

        self._held_item_textures: dict[int, pygame.Surface] = {}
        self._held_item_glint_textures: dict[int, pygame.Surface | None] = {}
        self._held_item_pivots: dict[int, tuple[float, float]] = {}
        self._held_item_glint_key = None
        self._held_item_glint_source = None
        self._held_item_texture_side = None
        self._armor_key = None
        self._armor_glint_key = None
        self._armor_layers = {}
        self._armor_texture_side = None
        self._armor_part_textures = {}
        self._armor_part_glint_textures = {}
        self._armor_part_visible = {}
        self._build_player_body()
        self._apply_pose(instant=True)
        self.conv_size()

    def _skin(self, rect: tuple[int, int, int, int]) -> pygame.Surface:
        """UVs are in the model's 64-pixel atlas, including resource packs."""
        factor = self.texture.get_width() / 64
        x, y, w, h = rect
        crop = self.texture.subsurface((round(x * factor), round(y * factor),
                                       round(w * factor), round(h * factor)))
        return pygame.transform.scale(crop, (w, h))

    def _box_side(self, uv, size, *, positive=False, mirror=False):
        """ModelBox.quadList[1/0], including mirrored ModelBiped left limbs."""
        u, v = uv
        width, height, depth = size
        if positive != mirror:
            u += depth + width
        face = self._skin((u, v + depth, depth, height))
        return pygame.transform.flip(face, True, False) if mirror else face

    def _biped_textures(self, *, player=False):
        modern = player and self.texture.get_height() >= self.texture.get_width()
        depth = self.LIMB_DEPTH
        result = {}
        for facing in (self.RIGHT, self.LEFT):
            positive = facing == self.LEFT
            # Near limb is the right limb when looking right, left when looking left.
            parts = {
                "head": self._box_side((0, 0), (8, 8, 8), positive=positive),
                "body": self._box_side((16, 16), (8, 12, 4), positive=positive),
            }
            for kind, right_uv, left_uv in (("arm", (40, 16), (32, 48)),
                                             ("leg", (0, 16), (16, 48))):
                for position in ("front", "back"):
                    left = (position == "front") == positive
                    uv = left_uv if left and modern else right_uv
                    parts[f"{position}_{kind}"] = self._box_side(
                        uv, (depth, 12, depth), positive=positive,
                        mirror=left and not modern)
                    if modern:
                        overlay_uv = ((48, 48) if left else (40, 32)) if kind == "arm" else ((0, 48) if left else (0, 32))
                        parts[f"{position}_{kind}_overlay"] = self._box_side(
                            overlay_uv, (depth, 12, depth), positive=positive)
            if player:
                parts["head_overlay"] = self._box_side((32, 0), (8, 8, 8), positive=positive)
                if modern:
                    parts["body_overlay"] = self._box_side((16, 32), (8, 12, 4), positive=positive)
            result[facing] = parts
        return result

    @property
    def texture_view(self):
        if (getattr(self.entity, "entity_id", None) == "player"
                and getattr(self.entity, "front_view", False)
                and not getattr(self.entity, "sleeping", False)):
            return self.FRONT
        return self.facing

    def _box_front(self, uv, size, *, mirror=False):
        # ModelBox.quadList[4]: u + depth, v + depth, width, height.
        u, v = uv
        width, height, depth = size
        face = self._skin((u + depth, v + depth, width, height))
        return pygame.transform.flip(face, True, False) if mirror else face

    def _front_player_textures(self):
        modern = self.texture.get_height() >= self.texture.get_width()
        parts = {
            "head": self._box_front((0, 0), (8, 8, 8)),
            "head_overlay": self._box_front((32, 0), (8, 8, 8)),
            "body": self._box_front((16, 16), (8, 12, 4)),
        }
        for kind, right, left, right_wear, left_wear in (
                ("arm", (40, 16), (32, 48), (40, 32), (48, 48)),
                ("leg", (0, 16), (16, 48), (0, 32), (0, 48))):
            for position in ("front", "back"):
                is_left = position == "back"
                parts[f"{position}_{kind}"] = self._box_front(
                    left if is_left and modern else right, (4, 12, 4),
                    mirror=is_left and not modern)
                if modern:
                    parts[f"{position}_{kind}_overlay"] = self._box_front(
                        left_wear if is_left else right_wear, (4, 12, 4))
        if modern:
            parts["body_overlay"] = self._box_front((16, 32), (8, 12, 4))
        return parts

    def draw_inventory_preview(self, render, panel_rect, feet, model_scale):
        """Draw a full-bright GUI portrait using an independent front-facing pose."""
        portrait = copy(self.entity)
        portrait.front_view = True
        portrait.sleeping = portrait.sneaking = False
        portrait.blocking = portrait.using_bow = False
        portrait.look_angle = 0.0
        portrait.motion = pygame.Vector2()
        preview = getattr(self, "_inventory_model", None)
        if preview is None:
            preview = PlayerSkeleton(portrait, pinned=False, client=self.client, register=False)
            self._inventory_model = preview
        preview.entity = portrait
        if preview.texture is not self.texture:
            preview.texture = self.texture
            preview._build_player_body()
            preview._current_texture_side = None
            preview._armor_texture_side = None
            preview._held_item_texture_side = None
        preview.facing = self.RIGHT
        preview._animation_age = getattr(self, "_animation_age", 0.0)
        preview._apply_pose(instant=True)
        rect = pygame.Rect(panel_rect)
        canvas = getattr(self, "_inventory_canvas", None)
        if canvas is None or canvas.get_size() != rect.size:
            canvas = pygame.Surface(rect.size, pygame.SRCALPHA)
            self._inventory_canvas = canvas
        canvas.fill((0, 0, 0, 0))
        center_x = getattr(portrait, "width", 0.6) * 0.5
        for part in preview._parts_in_draw_order():
            if not part.show:
                continue
            part.rebuild_texture(model_scale / 16.0 * preview.size)
            anchor = pygame.Vector2(
                feet[0] - rect.x + (part.anchor[0] - center_x) * model_scale,
                feet[1] - rect.y - part.anchor[1] * model_scale,
            )
            top_left = (anchor - pygame.Vector2(part.texture.get_size()) * 0.5
                        - part.get_rotated_pivot_offset())
            position = (round(top_left.x), round(top_left.y))
            canvas.blit(part.texture, position)
            if part.overlay_texture is not None:
                canvas.blit(part.overlay_texture, position, special_flags=pygame.BLEND_RGB_ADD)
        render.blit(canvas, rect.topleft)

    def _build_player_body(self):
        self._part_textures = self._biped_textures(player=True)
        self._part_textures[self.FRONT] = self._front_player_textures()
        textures = self._part_textures[self.RIGHT]
        empty_item = pygame.Surface((1, 1), pygame.SRCALPHA)
        empty_armor = pygame.Surface((1, 1), pygame.SRCALPHA)
        self.body = {
            # anchor 只是初始化值，真正姿态会在 _apply_pose() 中按玩家高度重算。
            # pivot 的单位是皮肤像素：手脚 pivot=(2,0) 表示从顶部中点挂在肩膀/髋部。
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
                "held_item", empty_item, (0.50, 1.05), (0.5, 0.5), layer=3.7, show=False
            ),
            "head": BodyPart("head", textures["head"], (0.50, 1.50), (4, 8), layer=5),
            "head_overlay": BodyPart(
                "head_overlay", textures["head_overlay"], (0.50, 1.50), (4, 8), layer=6
            ),
            "armor_chest_back_arm": BodyPart(
                "armor_chest_back_arm",
                empty_armor,
                (0.50, 1.50),
                (2, 0),
                layer=0.5,
                show=False,
            ),
            "armor_leggings_back_leg": BodyPart(
                "armor_leggings_back_leg",
                empty_armor,
                (0.50, 0.75),
                (2, 0),
                layer=1.3,
                show=False,
            ),
            "armor_boots_back_leg": BodyPart(
                "armor_boots_back_leg",
                empty_armor,
                (0.50, 0.75),
                (2, 0),
                layer=1.6,
                show=False,
            ),
            "armor_leggings_body": BodyPart(
                "armor_leggings_body",
                empty_armor,
                (0.50, 1.50),
                (2, 0),
                layer=2.3,
                show=False,
            ),
            "armor_chest_body": BodyPart(
                "armor_chest_body",
                empty_armor,
                (0.50, 1.50),
                (2, 0),
                layer=2.6,
                show=False,
            ),
            "armor_leggings_front_leg": BodyPart(
                "armor_leggings_front_leg",
                empty_armor,
                (0.50, 0.75),
                (2, 0),
                layer=3.3,
                show=False,
            ),
            "armor_boots_front_leg": BodyPart(
                "armor_boots_front_leg",
                empty_armor,
                (0.50, 0.75),
                (2, 0),
                layer=3.6,
                show=False,
            ),
            "armor_chest_front_arm": BodyPart(
                "armor_chest_front_arm",
                empty_armor,
                (0.50, 1.50),
                (2, 0),
                layer=4.5,
                show=False,
            ),
            "armor_head": BodyPart(
                "armor_head", empty_armor, (0.50, 1.50), (4, 8), layer=7, show=False
            ),
        }
        for overlay_name, source_name in self.SKIN_OVERLAY_PARTS.items():
            if overlay_name not in textures:
                continue
            source = self.body[source_name]
            if overlay_name not in self.body:
                self.body[overlay_name] = BodyPart(
                    overlay_name, textures[overlay_name], source.anchor, source.pivot,
                    layer=source.layer + 0.1)
            self.body[overlay_name].inflate = 0.5 if source_name == "head" else 0.25
        for name, render_scale in {
            "armor_head": 1.15,
            "armor_leggings_back_leg": 1.05,
            "armor_leggings_body": 1.05,
            "armor_leggings_front_leg": 1.05,
            "armor_chest_back_arm": 1.20,
            "armor_chest_body": 1.20,
            "armor_chest_front_arm": 1.20,
            "armor_boots_back_leg": 1.20,
            "armor_boots_front_leg": 1.20,
        }.items():
            self.body[name].render_scale = render_scale

    def _set_facing_textures(self):
        """根据当前朝向切换左右侧面的皮肤切片。"""
        if self._current_texture_side == self.texture_view:
            return
        for name, texture in self._part_textures[self.texture_view].items():
            self.body[name].set_source_texture(texture)
        self._current_texture_side = self.texture_view

    def _armor_layer(self, stack, layer: int) -> pygame.Surface | None:
        if stack is None or stack.is_empty():
            return None
        texture_name = getattr(stack.material, "armor_texture", None)
        if texture_name is None:
            return None
        texture = self.client.resources_manager.get_texture_img(
            f"models.armor.{texture_name}_layer_{layer}"
        )
        if texture_name == "leather":
            texture = texture.copy()
            color_getter = getattr(stack.material, "get_dye_color", None)
            color = color_getter(stack) if callable(color_getter) else 0xA06540
            texture.fill(
                ((color >> 16) & 0xFF, (color >> 8) & 0xFF, color & 0xFF, 255),
                special_flags=pygame.BLEND_RGBA_MULT,
            )
            overlay = self.client.resources_manager.get_texture_img(
                f"models.armor.leather_layer_{layer}_overlay"
            )
            texture.blit(overlay, (0, 0))
        return texture

    @staticmethod
    def _combine_armor_crops(entries, rect) -> pygame.Surface:
        result = pygame.Surface((rect[2], rect[3]), pygame.SRCALPHA)
        for texture in entries:
            if texture is not None:
                result.blit(texture.subsurface(rect), (0, 0))
        return result

    def _front_armor_parts(self, layers, layout, *, optional=False):
        result = {}
        for name, (layer_key, _rect) in layout.items():
            texture = layers[layer_key]
            if texture is None and optional:
                result[name] = None
                continue
            if name == "armor_head":
                rect = (8, 8, 8, 8)
            elif name.endswith("body"):
                rect = (20, 20, 8, 12)
            elif name.endswith("arm"):
                rect = (44, 20, 4, 12)
            else:
                rect = (4, 20, 4, 12)
            crop = self._combine_armor_crops((texture,), rect)
            result[name] = pygame.transform.flip(crop, True, False) if "back_" in name else crop
        return result

    def _update_armor_textures(self):
        equipment = getattr(self.entity, "equipment", {})
        key = tuple(
            (
                slot,
                getattr(getattr(equipment.get(slot), "material", None), "name_id", "air"),
                repr(getattr(equipment.get(slot), "nbt", {})),
                (
                    equipment[slot].get_texture_state_key(
                        self.client, include_glint_frame=False
                    )
                    if equipment.get(slot) is not None
                    and not equipment[slot].is_empty()
                    else None
                ),
            )
            for slot in ("head", "chest", "legs", "feet")
        )
        if key != self._armor_key:
            layers = {
                (slot, layer): self._armor_layer(equipment.get(slot), layer)
                for slot, layer in (
                    ("head", 1),
                    ("chest", 1),
                    ("legs", 2),
                    ("feet", 1),
                )
            }
            part_layout = {
                "armor_head": (("head", 1), (0, 8, 8, 8)),
                "armor_chest_body": (("chest", 1), (16, 20, 4, 12)),
                "armor_chest_front_arm": (("chest", 1), (40, 20, 4, 12)),
                "armor_chest_back_arm": (("chest", 1), (40, 20, 4, 12)),
                "armor_leggings_body": (("legs", 2), (16, 20, 4, 12)),
                "armor_leggings_front_leg": (("legs", 2), (0, 20, 4, 12)),
                "armor_leggings_back_leg": (("legs", 2), (0, 20, 4, 12)),
                "armor_boots_front_leg": (("feet", 1), (0, 20, 4, 12)),
                "armor_boots_back_leg": (("feet", 1), (0, 20, 4, 12)),
            }
            base_parts = {
                name: self._combine_armor_crops((layers[layer_key],), rect)
                for name, (layer_key, rect) in part_layout.items()
            }
            self._armor_part_textures = {
                self.RIGHT: base_parts,
                self.FRONT: self._front_armor_parts(layers, part_layout),
                self.LEFT: {
                    name: pygame.transform.flip(texture, True, False)
                    for name, texture in base_parts.items()
                },
            }
            self._armor_layers = layers
            self._armor_part_layout = part_layout
            self._armor_part_visible = {
                name: bool(texture.get_bounding_rect().width)
                for name, texture in base_parts.items()
            }
            self._armor_key = key
            self._armor_glint_key = None
            self._armor_texture_side = None

        glint_key = tuple(
            (
                layer_key,
                id(texture),
                (
                    equipment[layer_key[0]].get_enchantment_glint_frame_key(
                        self.client
                    )
                    if texture is not None
                    else None
                ),
            )
            for layer_key, texture in self._armor_layers.items()
        )
        if glint_key != self._armor_glint_key:
            glint_layers = {
                layer_key: (
                    equipment[layer_key[0]].get_enchantment_glint_overlay(
                        texture, self.client
                    )
                    if texture is not None
                    else None
                )
                for layer_key, texture in self._armor_layers.items()
            }
            glint_parts = {
                name: (
                    glint_layers[layer_key].subsurface(rect).copy()
                    if glint_layers[layer_key] is not None
                    else None
                )
                for name, (layer_key, rect) in self._armor_part_layout.items()
            }
            self._armor_part_glint_textures = {
                self.RIGHT: glint_parts,
                self.FRONT: self._front_armor_parts(
                    glint_layers, self._armor_part_layout, optional=True),
                self.LEFT: {
                    name: (
                        pygame.transform.flip(texture, True, False)
                        if texture is not None
                        else None
                    )
                    for name, texture in glint_parts.items()
                },
            }
            self._armor_glint_key = glint_key
            if self._armor_texture_side == self.texture_view:
                for name, texture in self._armor_part_glint_textures[
                    self.texture_view
                ].items():
                    self.body[name].set_overlay_texture(texture)

        if self._armor_texture_side != self.texture_view:
            glint_textures = getattr(self, "_armor_part_glint_textures", {}).get(
                self.texture_view, {}
            )
            for name, texture in self._armor_part_textures.get(self.texture_view, {}).items():
                self.body[name].set_source_texture(texture)
                self.body[name].set_overlay_texture(glint_textures.get(name))
            self._armor_texture_side = self.texture_view

    def _update_held_item_texture(self):
        stack = None

        if hasattr(self.entity, "inventory"):
            try:
                slot = max(0, min(8, int(getattr(self.entity, "selected_slot", 0))))
                stack = self.entity.inventory[slot]
            except (AttributeError, TypeError, ValueError, IndexError):
                stack = None
        if stack is None:
            stack = getattr(self.entity, "held_item", None)

        item_id = getattr(getattr(stack, "material", None), "name_id", "air")
        texture_state_key = None
        if stack is not None and not stack.is_empty():
            texture_state_key = stack.get_texture_state_key(
                self.client, include_glint_frame=False
            )
            held_variant_getter = getattr(
                stack.material, "get_held_texture_variant_key", None
            )
            if callable(held_variant_getter):
                texture_state_key = (
                    texture_state_key,
                    held_variant_getter(stack, self.entity),
                )
        blocking = bool(
            getattr(self.entity, "blocking", False)
            and getattr(getattr(stack, "material", None), "tool_type", None) == "sword"
        )
        key = (
            item_id,
            bool(stack and not stack.is_empty()),
            texture_state_key,
            blocking,
        )
        part = self.body["held_item"]
        if key != self._held_item_key:
            texture = None
            anchor = (0.5, 0.5)
            offset = (0.0, 0.0)
            item_scale = 0.7
            item_rotation = 0.0
            if stack is not None and not stack.is_empty():
                held_texture_getter = getattr(
                    stack.material, "get_held_texture", None
                )
                texture = (
                    held_texture_getter(
                        stack, self.entity, 1.0, client=self.client
                    )
                    if callable(held_texture_getter)
                    else stack.get_base_texture(1.0, client=self.client)
                )
                try:
                    raw_pose = stack.material.get_anchor()
                    if isinstance(raw_pose, dict):
                        raw_item_anchor = raw_pose.get("anchor", anchor)
                        raw_offset = raw_pose.get("offset", offset)
                        if raw_item_anchor is not None and len(raw_item_anchor) >= 2:
                            anchor = (
                                float(raw_item_anchor[0]),
                                float(raw_item_anchor[1]),
                            )
                        if raw_offset is not None and len(raw_offset) >= 2:
                            offset = (float(raw_offset[0]), float(raw_offset[1]))
                        item_scale = max(0.1, float(raw_pose.get("scale", item_scale)))
                        item_rotation = float(raw_pose.get("rotation", item_rotation))
                    elif raw_pose is not None:
                        if len(raw_pose) >= 2:
                            anchor = (float(raw_pose[0]), float(raw_pose[1]))
                        if len(raw_pose) >= 3:
                            item_scale = max(0.1, float(raw_pose[2]))
                        if len(raw_pose) >= 4:
                            item_rotation = float(raw_pose[3])
                except (AttributeError, TypeError, ValueError):
                    pass
            if texture is None:
                texture = pygame.Surface((1, 1), pygame.SRCALPHA)

            self._held_item_anchor = anchor
            self._held_item_offset = offset
            self._held_item_scale = item_scale
            self._held_item_rotation = item_rotation
            part.render_scale = item_scale
            part.local_axis_scale = 0.5 if blocking else 1.0
            right_pivot = (
                texture.get_width() * anchor[0],
                texture.get_height() * anchor[1],
            )

            self._held_item_textures = {
                self.RIGHT: pygame.transform.flip(texture, True, False),
                self.LEFT: texture,
            }
            self._held_item_glint_source = texture
            self._held_item_glint_key = None
            self._held_item_pivots = {
                self.RIGHT: right_pivot,
                self.LEFT: (texture.get_width() - right_pivot[0], right_pivot[1]),
            }
            self._held_item_texture_side = None
            self._held_item_key = key

        glint_key = (
            id(self._held_item_glint_source),
            (
                stack.get_enchantment_glint_frame_key(self.client)
                if stack is not None and not stack.is_empty()
                else None
            ),
        )
        if glint_key != self._held_item_glint_key:
            glint_texture = (
                stack.get_enchantment_glint_overlay(
                    self._held_item_glint_source, self.client
                )
                if stack is not None and not stack.is_empty()
                else None
            )
            self._held_item_glint_textures = {
                self.RIGHT: (
                    pygame.transform.flip(glint_texture, True, False)
                    if glint_texture is not None
                    else None
                ),
                self.LEFT: glint_texture,
            }
            self._held_item_glint_key = glint_key
            if self._held_item_texture_side == self.facing:
                part.set_overlay_texture(
                    self._held_item_glint_textures[self.facing]
                )

        if self.texture_view == self.FRONT:
            edge_key = (self._held_item_key, glint_key, self.facing)
            if edge_key != getattr(self, "_held_edge_key", None):
                alignment = 45.0 if self.facing == self.RIGHT else -45.0
                source = self._held_item_textures[self.facing]
                pivot = self._held_item_pivots[self.facing]
                edge, edge_pivot = self._item_edge(source, pivot, alignment, self._held_item_scale)
                glow = self._held_item_glint_textures[self.facing]
                self._held_edge = (edge, self._item_edge(glow, pivot, alignment, self._held_item_scale)[0]
                                   if glow is not None else None, edge_pivot)
                self._held_edge_key = edge_key
            if self._held_item_texture_side != self.FRONT or edge_key != getattr(self, "_applied_edge_key", None):
                edge, glow, pivot = self._held_edge
                part.set_source_texture(edge)
                part.set_overlay_texture(glow)
                self._held_item_pivot = pivot
                self._applied_edge_key = edge_key
            part.render_scale = 1.0
            part.local_axis_scale = 1.0
            part.local_axis_alignment_angle = 0.0
            self._held_item_texture_side = self.FRONT
        elif self._held_item_texture_side != self.facing:
            part.set_source_texture(self._held_item_textures[self.facing])
            part.set_overlay_texture(self._held_item_glint_textures[self.facing])
            part.render_scale = self._held_item_scale
            part.local_axis_scale = 0.5 if blocking else 1.0
            part.local_axis_alignment_angle = (
                45.0 if self.facing == self.RIGHT else -45.0
            )
            self._held_item_pivot = self._held_item_pivots[self.facing]
            self._held_item_texture_side = self.facing

    @staticmethod
    def _item_edge(texture, pivot, alignment, item_scale):
        """Project textured item rows onto an edge one model pixel wide."""
        aligned = pygame.transform.rotate(texture, alignment)
        mapped = BodyPart._point_after_rotation(
            pygame.Vector2(pivot), texture.get_size(), aligned.get_size(), alignment)
        strip = pygame.Surface((1, aligned.get_height()), pygame.SRCALPHA)
        for y in range(aligned.get_height()):
            pixels = [aligned.get_at((x, y)) for x in range(aligned.get_width())]
            # Prefer the central opaque texel, retaining holes and texture colors.
            opaque = [(x, pixel) for x, pixel in enumerate(pixels) if pixel.a]
            if opaque:
                strip.set_at((0, y), min(opaque, key=lambda pair: abs(pair[0] - mapped.x))[1])
        height = max(1, round(strip.get_height() * item_scale))
        return (pygame.transform.scale(strip, (1, height)),
                (0.5, mapped.y * height / strip.get_height()))

    def get_name_tag_position(self) -> tuple[float, float]:
        """Return the screen position above the posed remote player's head."""
        render = self.client.render
        head = self.body["head"]
        anchor_x, anchor_y = render.trans_world_location(
            (self._render_x + head.anchor[0], self._render_y + head.anchor[1])
        )
        pivot = head.get_rotated_pivot_offset()
        return (
            anchor_x - pivot.x,
            anchor_y - pivot.y - head.texture.get_height() / 2,
        )

    def _update_facing(self):
        if getattr(self.entity, "sleeping", False):
            self.facing = int(self.entity.facing)
            return
        if self._pinned:
            update_mouse_look = getattr(self.entity, "update_mouse_look", None)
            if callable(update_mouse_look):
                update_mouse_look()
        facing = int(getattr(self.entity, "body_facing", getattr(self.entity, "facing", self.facing)))
        if facing in (self.LEFT, self.RIGHT):
            self.facing = facing

    # ---------- 公开触发方法 ----------

    def trigger_swing(self):
        if self._swing_time < 0 or self._swing_time >= 0.13:
            self._swing_time = 0.0

    # ---------- 内部动画更新 ----------

    def _is_moving_for_animation(
        self, horizontal_speed: float, normal_threshold: float = 0.025
    ) -> bool:
        # 格挡把实际移速压到正常的 20%；仍沿用普通阈值会把行走误判成站立。
        threshold = (
            0.005
            if getattr(self.entity, "blocking", False)
            else normal_threshold
        )
        return abs(horizontal_speed) > threshold

    def _update_animation_clocks(self):
        """更新动画计时器，并根据速度决定行走动画快慢。"""
        now = time.perf_counter()
        dt = min(now - self._last_update_time, 0.05)
        self._last_update_time = now
        self._animation_age = getattr(self, "_animation_age", 0.0) + dt * 20.0

        if self._pinned:
            # Use the same interpolated anchor as the world view, without
            # counting mouse lead or transient prediction replay as steps.
            camera = self.client.render.camera
            x = camera.x - camera.lead_x + 0.5 - self.entity.width / 2
            y = camera.y - camera.lead_y - 0.5 - self._visual_center[1]
        else:
            x, y = self._render_x, self._render_y
        dx = x - self._last_x
        dy = y - self._last_y
        self._last_x = x
        self._last_y = y

        # EntityLivingBase.moveEntityWithHeading: measured displacement per 20 Hz
        # tick, amount += (min(distance * 4, 1) - amount) * 0.4.
        self._limb_elapsed = getattr(self, "_limb_elapsed", 0.0) + dt
        self._limb_distance = getattr(self, "_limb_distance", 0.0) + abs(dx)
        self.limb_swing_amount = getattr(self, "limb_swing_amount", 0.0)
        self._previous_limb_amount = getattr(self, "_previous_limb_amount", 0.0)
        ticks = int((self._limb_elapsed + 1e-9) / 0.05)
        if ticks:
            target = min(self._limb_distance / ticks * 4.0, 1.0)
            for _ in range(ticks):
                self._previous_limb_amount = self.limb_swing_amount
                self.limb_swing_amount += (target - self.limb_swing_amount) * 0.4
                self.walk_time += self.limb_swing_amount
            self._limb_elapsed -= ticks * 0.05
            self._limb_distance = 0.0
        partial = self._limb_elapsed / 0.05
        self._render_limb_amount = self._previous_limb_amount + (
            self.limb_swing_amount - self._previous_limb_amount) * partial
        self._render_limb_swing = self.walk_time - self.limb_swing_amount * (1 - partial)
        horizontal_speed = abs(dx) / max(dt * 20, 0.001)

        # 挥臂动画计时：0→0.25s，结束后置 -1 标记停止
        if self._swing_time >= 0:
            self._swing_time += dt
            if self._swing_time > 0.25:
                self._swing_time = -1.0

        return dt, dx, dy, horizontal_speed

    def update(self):
        """玩家骨架每帧先计算目标姿态，再交给基类做平滑和绘制准备。"""
        self._update_facing()
        self._update_animation_clocks()
        if not self._pinned and (
            getattr(self.entity, "breaking", False)
            or getattr(self.entity, "eating", False)
        ):
            self.trigger_swing()

        # 检测潜行状态切换，变化时瞬间跳变到目标姿态
        is_sneaking = getattr(self.entity, "sneaking", False)
        was_sneaking = getattr(self, "_was_sneaking", False)
        sneaking_changed = was_sneaking != is_sneaking
        self._was_sneaking = is_sneaking

        is_sleeping = getattr(self.entity, "sleeping", False)
        was_sleeping = getattr(self, "_was_sleeping", False)
        sleeping_changed = was_sleeping != is_sleeping
        self._was_sleeping = is_sleeping

        self._apply_pose(instant=sneaking_changed or sleeping_changed)
        self._apply_death_pose()
        super().update()
        self._sync_armor_parts_to_body()

    def _apply_death_pose(self):
        if getattr(self.entity, "entity_id", "player") != "player":
            return
        if getattr(self.entity, "health", 20) > 0:
            self._death_started = None
            return
        now = time.perf_counter()
        if getattr(self, "_death_started", None) is None:
            self._death_started = now
        elapsed = now - self._death_started
        progress = min(1.0, elapsed / 0.5)
        angle = -self._facing_sign() * 90.0 * math.sqrt(progress)
        radians = math.radians(angle)
        co, si = math.cos(radians), math.sin(radians)
        cx, cy = self.entity.width * 0.5, 0.12
        for part in self.body.values():
            x, y = part.target_anchor[0] - cx, part.target_anchor[1] - cy
            part.target_anchor = (cx + x * co - y * si, cy + x * si + y * co)
            part.target_angle += angle
            if elapsed >= 1.25:
                part.target_show = False

    def _part_smoothness(self, part: BodyPart) -> float:
        # Vanilla interpolates limbSwing/limbSwingAmount, not the resulting angles.
        if part.name in ("front_leg", "back_leg", "front_arm", "back_arm", "held_item"):
            return 1.0
        return 0.28

    def _sync_armor_parts_to_body(self):
        """让盔甲使用肢体平滑后的实际姿态，避免两套缓动产生逐帧错位。"""
        for overlay_name, source_name in self.SKIN_OVERLAY_PARTS.items():
            if overlay_name not in self.body or overlay_name not in self._part_textures[self.texture_view]:
                continue
            overlay, source = self.body[overlay_name], self.body[source_name]
            for attr in ("anchor", "target_anchor", "pivot", "target_pivot", "angle",
                         "target_angle", "show", "target_show", "flip_x", "target_flip_x", "vertical_scale"):
                setattr(overlay, attr, getattr(source, attr))
        for armor_name, source_name in self.ARMOR_SOURCE_PARTS.items():
            armor = self.body[armor_name]
            source = self.body[source_name]
            equipped = self._armor_part_visible.get(armor_name, False)

            armor.anchor = source.anchor
            armor.target_anchor = source.target_anchor
            armor.pivot = source.pivot
            armor.target_pivot = source.target_pivot
            armor.angle = source.angle
            armor.target_angle = source.target_angle
            armor.show = equipped and source.show
            armor.target_show = equipped and source.target_show
            armor.flip_x = source.flip_x
            armor.target_flip_x = source.target_flip_x
            armor.vertical_scale = source.vertical_scale

    def _pose_part(
        self,
        name: str,
        anchor: tuple[float, float],
        pivot: tuple[float, float],
        angle: float,
        *,
        visible: bool = True,
        flip_x: bool | None = None,
    ):
        """给指定部件写入目标姿态，减少 _apply_pose() 里的重复代码。"""
        if flip_x is None:
            flip_x = self.facing == self.LEFT
        if name in ("front_arm", "back_arm", "front_leg", "back_leg") and self.texture_view != self.FRONT:
            pivot = (self.LIMB_DEPTH / 2, pivot[1])
        self.body[name].set_pose(Pose(anchor, pivot, angle, visible, flip_x))

    def _apply_pose(self, instant: bool = False):
        """编排各子方法，按优先级叠加：行走 → 飞行 → 攻击混合 → 写入部件。"""
        direction = self._facing_sign()
        self._set_facing_textures()
        self._update_held_item_texture()
        self._update_armor_textures()
        for part in self.body.values():
            part.vertical_scale = 1.0

        if getattr(self.entity, "sleeping", False):
            facing_changed = self._last_facing != self.facing
            self._last_facing = self.facing
            self._write_sleep_pose(instant or facing_changed)
            return

        # 1. 行走/站立基础姿态
        angles = self._calc_walk_angles(direction)

        # 逻辑角度始终精确命中鼠标；这里只平滑玩家看见的骨骼角度。
        facing_changed = self._last_facing != self.facing
        self._last_facing = self.facing
        if facing_changed or instant:
            self._smoothed_head_angle = angles["head_angle"]
        else:
            self._smoothed_head_angle = _approach_angle(
                self._smoothed_head_angle, angles["head_angle"], 0.12
            )
        angles["head_angle"] = self._smoothed_head_angle

        # 2. 潜行姿态覆盖
        if getattr(self.entity, "sneaking", False):
            angles = self._calc_sneak_angles(direction, angles)

        # 3. 使用弓时采用原版 BOW_AND_ARROW 的双手瞄准姿势。横版视图
        # 没有手臂的 Y 轴纵深，因此把原版两臂约 0.4rad 的夹角映射到平面。
        if self._is_drawing_bow():
            self._apply_bow_pose(direction, angles)
        elif self._swing_time >= 0:
            self._blend_attack_pose(direction, angles)

        if getattr(self.entity, "blocking", False):
            angles["front_arm_angle"] += direction * 45.0

        # 4. 计算锚点并写入全部部件
        view_changed = getattr(self, "_last_pose_view", None) != self.texture_view
        self._last_pose_view = self.texture_view
        if self.texture_view == self.FRONT:
            self._write_front_pose(angles, instant or view_changed)
        else:
            self._write_pose(angles, instant or view_changed, facing_changed)

    def _write_sleep_pose(self, instant: bool) -> None:
        """Lay the articulated player flat across the bed from head to foot."""
        visual_scale = self.size
        center_x = getattr(self.entity, "width", 1.0) * 0.5
        direction = self._facing_sign()
        angle = -direction * 90.0
        # Limb/body side textures are four skin pixels thick after rotation,
        # so their centre sits one eighth of a block above the mattress.
        bed_y = 0.125 * visual_scale
        head_y = 0.30 * visual_scale
        shoulder_x = center_x + direction * 0.05 * visual_scale
        hip_x = shoulder_x - direction * 0.72 * visual_scale

        self._pose_part(
            "back_arm",
            (shoulder_x - direction * 0.03 * visual_scale, bed_y + 0.03),
            (2, 0),
            angle,
            flip_x=False,
        )
        self._pose_part(
            "back_leg",
            (hip_x - direction * 0.03 * visual_scale, bed_y + 0.03),
            (2, 0),
            angle,
            flip_x=False,
        )
        self._pose_part(
            "body", (shoulder_x, bed_y), (2, 0), angle, flip_x=False
        )
        self._pose_part(
            "front_leg",
            (hip_x + direction * 0.03 * visual_scale, bed_y),
            (2, 0),
            angle,
            flip_x=False,
        )
        self._pose_part(
            "front_arm",
            (shoulder_x + direction * 0.03 * visual_scale, bed_y),
            (2, 0),
            angle,
            flip_x=False,
        )
        self._pose_part(
            "held_item", (shoulder_x, bed_y), (0, 0), angle, visible=False
        )
        self._pose_part(
            "head", (shoulder_x, head_y), (4, 8), angle, flip_x=False
        )
        self._pose_part(
            "head_overlay", (shoulder_x, head_y), (4, 8), angle, flip_x=False
        )

        for armor_name, source_name in self.ARMOR_SOURCE_PARTS.items():
            source = self.body[source_name]
            self.body[armor_name].set_pose(
                Pose(
                    source.target_anchor,
                    source.target_pivot,
                    source.target_angle,
                    self._armor_part_visible.get(armor_name, False)
                    and source.target_show,
                    False,
                )
            )
        if instant:
            for part in self.body.values():
                part.anchor = part.target_anchor
                part.pivot = part.target_pivot
                part.angle = part.target_angle
                part.show = part.target_show
                part.flip_x = part.target_flip_x
            self._sync_armor_parts_to_body()

    # ---------- 姿态计算子方法 ----------

    def _idle_arm_angles(self):
        age = getattr(self, "_animation_age", 0.0)
        # ModelBiped.setRotationAngles, also applied while aiming a bow.
        return (math.sin(age * 0.067) * 0.05,
                math.cos(age * 0.09) * 0.05 + 0.05)

    def _calc_walk_angles(self, direction: int) -> dict:
        """行走/站立/idle 姿态"""
        phase = getattr(self, "_render_limb_swing", self.walk_time) * 0.6662
        amount = getattr(self, "_render_limb_amount", 0.0)
        right_leg = math.cos(phase) * 1.4 * amount
        left_leg = math.cos(phase + math.pi) * 1.4 * amount
        right_arm = math.cos(phase + math.pi) * amount
        left_arm = math.cos(phase) * amount
        idle_x, _idle_z = self._idle_arm_angles()
        right_arm += idle_x
        left_arm -= idle_x
        near_right = self.facing == self.RIGHT
        project = lambda angle: -direction * math.degrees(angle)
        return {
            "bob": 0.0, "body_lean": 0.0,
            "head_angle": self._calc_head_angle(direction),
            "front_arm_angle": project(right_arm if near_right else left_arm),
            "back_arm_angle": project(left_arm if near_right else right_arm),
            "front_leg_angle": project(right_leg if near_right else left_leg),
            "back_leg_angle": project(left_leg if near_right else right_leg),
        }

    def _calc_head_angle(self, direction: int) -> float:
        """Read the exact synchronized logical angle for the visual pose target."""
        try:
            synced = float(getattr(self.entity, "look_angle", 0.0))
        except (TypeError, ValueError, OverflowError):
            return 0.0
        return synced if math.isfinite(synced) else 0.0

    def _calc_sneak_angles(self, direction: int, base: dict) -> dict:
        """ModelBiped sneak changes torso/arms; leg swing remains unchanged."""
        base["body_lean"] = -direction * math.degrees(0.5)
        base["front_arm_angle"] -= direction * math.degrees(0.4)
        base["back_arm_angle"] -= direction * math.degrees(0.4)
        return base

    def _blend_attack_pose(self, direction: int, angles: dict):
        """攻击/挥手动画混合：单次正弦波从 0 → 峰值 → 0，手臂向前挥动。"""
        t = self._swing_time / 0.25  # 0.25 秒动画
        swing = math.sin(t * math.pi)  # 0→1→0
        # 前臂向前（正方向）挥到 70°，不累加
        angles["front_arm_angle"] = direction * (
            angles["front_arm_angle"] * (1.0 - swing) + 70.0 * swing
        )

    def _is_drawing_bow(self) -> bool:
        return bool(
            getattr(self.entity, "using_bow", False)
            and self._held_item_key is not None
            and self._held_item_key[0] == "bow"
        )

    def _apply_bow_pose(self, direction: int, angles: dict) -> None:
        """Aim the bow arm at the logical cursor direction and pull with the other."""
        look_angle = self._calc_head_angle(direction)
        # Arms point down at zero degrees in this skeleton.  Rotating +/-90
        # makes the held arm horizontal, then look_angle follows the cursor.
        aim_angle = direction * 90.0 + look_angle
        idle_x, _ = self._idle_arm_angles()
        idle = -direction * math.degrees(idle_x)
        if self.facing == self.LEFT:
            idle = -idle
        angles["front_arm_angle"] = aim_angle + idle
        angles["back_arm_angle"] = aim_angle - direction * math.degrees(0.4) - idle

    def _write_front_pose(self, angles, instant):
        scale = self.size
        cx = getattr(self.entity, "width", 0.6) * 0.5
        crouch = -0.16 * scale if getattr(self.entity, "sneaking", False) else 0.0
        neck_y = 1.5 * scale + crouch
        hip_y = 0.75 * scale + crouch
        _idle_x, idle_z = self._idle_arm_angles()
        phase = getattr(self, "_render_limb_swing", self.walk_time) * 0.6662
        amount = getattr(self, "_render_limb_amount", 0.0)
        right_arm_x = math.cos(phase + math.pi) * amount + _idle_x
        left_arm_x = math.cos(phase) * amount - _idle_x
        right_leg_x = math.cos(phase) * 1.4 * amount
        left_leg_x = math.cos(phase + math.pi) * 1.4 * amount
        right_z = -math.degrees(idle_z)
        left_z = math.degrees(idle_z)
        # ModelBiped joints and the front quads, projected straight onto screen.
        self._pose_part("body", (cx, neck_y), (4, 0), 0, flip_x=False)
        self._pose_part("head", (cx, neck_y), (4, 8), 0, flip_x=False)
        self._pose_part("head_overlay", (cx, neck_y), (4, 8), 0, flip_x=False)
        # ModelPlayer's slim right arm starts at -2 instead of -3; its
        # shoulders sit half a skin pixel lower than the standard model.
        slim = getattr(self, "skin_model", "default") == "slim"
        shoulder_drop = 2.5 if slim else 2
        right_shoulder = (cx - 5 / 16 * scale, neck_y - shoulder_drop / 16 * scale)
        left_shoulder = (cx + 5 / 16 * scale, neck_y - shoulder_drop / 16 * scale)
        self._pose_part("front_arm", right_shoulder, (2 if slim else 3, 2), right_z, flip_x=False)
        self._pose_part("back_arm", left_shoulder, (1, 2), left_z, flip_x=False)
        self._pose_part("front_leg", (cx - 1.9 / 16 * scale, hip_y), (2, 0), 0, flip_x=False)
        self._pose_part("back_leg", (cx + 1.9 / 16 * scale, hip_y), (2, 0), 0, flip_x=False)
        # X-axis swing points into/out of the screen; project length, not sideways kick.
        for name, pitch in (("front_arm", right_arm_x), ("back_arm", left_arm_x),
                            ("front_leg", right_leg_x), ("back_leg", left_leg_x)):
            self.body[name].vertical_scale = max(0.05, math.cos(pitch))
        arm = self.body["front_arm"]
        arm_angle = math.radians(right_z)
        hand_length = 10 / 16 * scale * arm.vertical_scale
        hand = (right_shoulder[0] + math.sin(arm_angle) * hand_length,
                right_shoulder[1] - math.cos(arm_angle) * hand_length)
        visible = bool(self._held_item_key is not None and self._held_item_key[1])
        self._pose_part("held_item", hand, self._held_item_pivot, right_z,
                        visible=visible, flip_x=False)
        for armor_name, source_name in self.ARMOR_SOURCE_PARTS.items():
            source = self.body[source_name]
            self.body[armor_name].set_pose(Pose(
                source.target_anchor, source.target_pivot, source.target_angle,
                self._armor_part_visible.get(armor_name, False), False))
        if instant:
            for part in self.body.values():
                part.tick(1.0)
            self._sync_armor_parts_to_body()

    def _write_pose(self, angles: dict, instant: bool, facing_changed: bool):
        """计算锚点坐标并写入全部身体部件。"""
        visual_scale = self.size
        center_x = getattr(self.entity, "width", 1.0) * 0.5
        direction = self._facing_sign()
        bob = angles.get("bob", 0.0)

        center_y = bob * visual_scale
        sneaking = getattr(self.entity, "sneaking", False)

        crouch_y = -0.16 * visual_scale if sneaking else 0.0
        crouch_forward = direction * 0.10 * visual_scale if sneaking else 0.0
        upper_center_x = center_x + crouch_forward
        hip_y = (
            center_y
            + (0.67 * visual_scale if sneaking else 0.75 * visual_scale)
            + crouch_y
        )
        shoulder_y = (
            center_y
            + (1.35 * visual_scale if sneaking else 1.50 * visual_scale)
            + crouch_y
        )
        head_y = shoulder_y + (0.05 * visual_scale if sneaking else 0.0)

        shoulder_spread = (0.10 if sneaking else 0.04) * visual_scale
        hip_spread = 0.035 * visual_scale
        front_x = upper_center_x + direction * shoulder_spread
        back_x = upper_center_x - direction * shoulder_spread
        front_leg_x = center_x + direction * hip_spread
        back_leg_x = center_x - direction * hip_spread

        # 潜行时双腿整体向后偏移，营造蹲伏感
        if getattr(self.entity, "sneaking", False):
            leg_back = 0.25 * visual_scale
            front_leg_x -= direction * leg_back
            back_leg_x -= direction * leg_back

        self._pose_part(
            "back_arm",
            (back_x, shoulder_y),
            (2, 0),
            angles["back_arm_angle"],
            flip_x=False,
        )
        self._pose_part(
            "back_leg",
            (back_leg_x, hip_y),
            (2, 0),
            angles["back_leg_angle"],
            flip_x=False,
        )
        self._pose_part(
            "body",
            (upper_center_x, shoulder_y),
            (2, 0),
            angles["body_lean"],
            flip_x=False,
        )
        self._pose_part(
            "front_leg",
            (front_leg_x, hip_y),
            (2, 0),
            angles["front_leg_angle"],
            flip_x=False,
        )
        self._pose_part(
            "front_arm",
            (front_x, shoulder_y),
            (2, 0),
            angles["front_arm_angle"],
            flip_x=False,
        )

        hand_len = 0.68 * visual_scale
        arm_angle = math.radians(angles["front_arm_angle"])

        hand_x = front_x + math.sin(arm_angle) * hand_len
        hand_y = shoulder_y - math.cos(arm_angle) * hand_len

        offset_x, offset_y = self._held_item_offset
        hand_x += direction * offset_x
        hand_y += offset_y

        item_angle = angles["front_arm_angle"] + direction * self._held_item_rotation
        item_visible = self._held_item_key is not None and self._held_item_key[1]
        self._pose_part(
            "held_item",
            (hand_x, hand_y),
            self._held_item_pivot,
            item_angle,
            visible=item_visible,
            flip_x=False,
        )

        if facing_changed:
            part = self.body["held_item"]
            part.anchor = part.target_anchor
            part.pivot = part.target_pivot
            part.angle = part.target_angle
            part.show = part.target_show
            part.flip_x = part.target_flip_x
        self._pose_part(
            "head", (upper_center_x, head_y), (4, 8), angles["head_angle"], flip_x=False
        )
        self._pose_part(
            "head_overlay",
            (upper_center_x, head_y),
            (4, 8),
            angles["head_angle"],
            flip_x=False,
        )

        for armor_name, source_name in self.ARMOR_SOURCE_PARTS.items():
            source = self.body[source_name]
            self.body[armor_name].set_pose(
                Pose(
                    source.target_anchor,
                    source.target_pivot,
                    source.target_angle,
                    self._armor_part_visible.get(armor_name, False)
                    and source.target_show,
                    False,
                )
            )

        if instant:
            for part in self.body.values():
                part.anchor = part.target_anchor
                part.pivot = part.target_pivot
                part.angle = part.target_angle
                part.show = part.target_show
                part.flip_x = part.target_flip_x
            self._sync_armor_parts_to_body()
