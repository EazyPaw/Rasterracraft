# Commented and arranged by ChatGPT
"""
主渲染器
========
Render 类是整个渲染系统的核心，通过多重继承组合以下 Mixin：
  - SkyMixin：天空背景、昼夜循环、天体渲染
  - BlockRenderMixin：方块绘制、光照/AO 计算

负责：窗口管理、主循环、GUI 调度、玩家绘制、文本渲染。
"""

import logging
import math as _math
import os
import time
import threading
from queue import SimpleQueue
from collections import OrderedDict
from weakref import WeakKeyDictionary
from typing import TYPE_CHECKING

import pygame

from src.client.GUI.gui import GUI
from src.client.camera import Camera
# from src.client.bubble_columns import draw_columns  # Java 1.13 bubble columns.
from src.client.render.submerged import draw_swimming_animals
from src.client.status_effect_shader import StatusEffectShader
from src.server.biome import get_biome_by_id
from src.server.block_class import PlacementContext
from src.server.targeting import (
    block_placement_context, pick_entity, pick_hovered_block, player_eye,
)
from src.server.text import (
    Text,
    darken_text_color,
    gradient_text_color_at,
    is_gradient_text_color,
    normalize_text_color,
)

from .block import BlockRenderMixin
from .constants import BLOCK_TINT_COLOR_STEP
from .crosshair import Crosshair
from .render_utils import (
    cyclic_lerp_color,
    lerp_color,
    quantize_color,
    draw_dashed_rect,
)
from .sky import SkyMixin
from .weather import WeatherMixin
from .extensions import RenderBackendError, RenderExtensions
from .frame_profile import FrameProfile
from .surface_cache import SurfaceCache
from src.mods.bootstrap import preferred_shader_mode

if TYPE_CHECKING:
    from src.client.client_main import Client


# 临时调试入口：改成 False 即可完整禁用 Ctrl + 滚轮缩放。
ENABLE_DEBUG_CTRL_WHEEL_ZOOM = True


class Render(WeatherMixin, SkyMixin, BlockRenderMixin):
    """PyCraft2D 主渲染器。

    负责：
    - pygame 窗口生命周期管理
    - 主渲染循环（start 方法）
    - 屏幕坐标转换
    - GUI 调度
    - 文本与字体管理
    - 方块悬停高亮
    """

    def __init__(self, client: "Client"):
        """初始化渲染器。

        :param client: Client 主实例引用

        """
        # SDL2 默认隐藏原生输入法候选窗；必须在视频子系统初始化前启用。
        os.environ["SDL_IME_SHOW_UI"] = "1"
        pygame.init()
        pygame.mixer.init()

        # ---- 核心引用 ----
        self.client = client
        self.client_world = client.client_world
        self.extensions = RenderExtensions()
        self.frame_profile = None
        self._render_thread_id = threading.get_ident()
        # Session teardown must wait until the current world/GUI frame finishes.
        self.session_lock = threading.RLock()
        self._world_capture_requests = SimpleQueue()

        # ---- 屏幕与窗口 ----
        self.SCREEN_WIDTH: int = 800
        self.SCREEN_HEIGHT: int = 600
        self.screen: pygame.Surface
        self._window_surface: pygame.Surface | None = None
        self._world_surface: pygame.Surface | None = None
        self._gui_surface: pygame.Surface | None = None
        self._status_effect_shader: StatusEffectShader | None = None
        self._portal_effect_shader: StatusEffectShader | None = None
        self._shader_is_offscreen = False
        self._frame_uses_gui_layer = False
        shader_mode = os.environ.get("PYCRAFT_SHADER_MODE")
        if shader_mode is None:
            shader_mode = preferred_shader_mode(os.getcwd())
        shader_mode = shader_mode.strip().lower()
        if os.environ.get("PYCRAFT_DISABLE_SHADERS") == "1":
            shader_mode = "off"
        if shader_mode not in {"auto", "always", "off"}:
            logging.warning(
                "Unknown PYCRAFT_SHADER_MODE=%r; using auto", shader_mode
            )
            shader_mode = "auto"
        self._shader_mode = shader_mode
        self._shader_failed = False
        self._frame_effect_strengths = (0.0, 0.0, 0.0)
        self._crosshair = Crosshair(pygame.image.load(
            "assets/minecraft/textures/gui/sprites/hud/crosshair.png"
        ))
        self._configure_display(
            (self.SCREEN_WIDTH, self.SCREEN_HEIGHT),
            use_shader=shader_mode == "always",
        )
        pygame.display.set_caption("Rasterracraft - 0.0.1 SNAPSHOT")
        self.icon: pygame.Surface = pygame.image.load("icon.png").convert_alpha()
        pygame.display.set_icon(self.icon)

        # SDL 的文本输入 API 必须由窗口主线程驱动。GUI 事件在游戏线程
        # 消费，只更新下面的请求状态，真正的 start/stop 在渲染循环执行。
        self._text_input_requested = False
        self._text_input_active = False
        self._text_input_rect: pygame.Rect | None = None
        self._text_input_repeat = (0, 0)
        self._window_focused = True
        pygame.key.stop_text_input()
        pygame.key.set_repeat(0, 0)

        # ---- 渲染参数 ----
        self._block_size: int = 64
        self._block_size_float: float = float(self._block_size)
        self._target_block_size: int = self._block_size
        self._zoom_last_update: float = time.perf_counter()
        self._bow_view_zoom: float = 1.0
        self._bow_view_zoom_last_update: float = time.perf_counter()
        self.trans_scale: float = self._block_size / 16
        self.gui_scale: float = 3.5
        self.running: bool = False

        # ---- 相机 ----
        self.camera: Camera = Camera()

        # ---- 鼠标与交互 ----
        self.mouse_x: int = 0
        self.mouse_y: int = 0
        self.choosing_position: tuple[int | None, int | None] = (None, None)
        self.hovered_block = None
        self.hovered_cursor: tuple[float, float] | None = None

        # ---- 字体 ----
        self.font_path: str = "assets\\minecraft\\font\\Minecraft_AE.ttf"
        self.default_font: pygame.font.Font = pygame.font.Font(self.font_path, 36)
        self.font_cache: dict[int | tuple[int, bool], pygame.font.Font] = {}

        # ---- 事件队列 ----
        self.events: list[pygame.event.Event] = []

        # ---- 时间追踪 ----
        self.day_time: float = 0.0
        self.total_day_ticks: float = 0.0
        self._last_daytime_update: int = pygame.time.get_ticks()

        # ---- FPS 统计 ----
        self._fps_samples: list[float] = []
        self._fps_display_text: str = "avg. 0 max. 0 min. 0"
        self._last_fps_update: int = pygame.time.get_ticks()

        # ---- 天空渲染状态 ----
        self.sky_base = None
        self.sky_layer: pygame.Surface | None = None
        self.sky_cache_key = None
        self.current_sky_state = None
        self.stars: list[tuple[int, int, int]] = self.generate_stars()

        # ---- 天体纹理 ----
        self.sun_texture: pygame.Surface = self.load_environment_texture(
            "assets\\minecraft\\textures\\environment\\sun.png"
        )
        self.moon_phase_textures: list[pygame.Surface] = self.load_moon_phase_textures()
        self.init_weather_rendering()

        # ---- GUI 叠加层（半透明暗色背景） ----
        self.ig_gui_layer: pygame.Surface = pygame.Surface(
            (self.SCREEN_WIDTH, self.SCREEN_HEIGHT), pygame.SRCALPHA
        )
        self.ig_gui_layer.fill((0, 0, 0, 128))

        # ---- 渲染缓存（LRU 淘汰策略） ----
        self.gradient_cache: OrderedDict[tuple, pygame.Surface] = SurfaceCache()
        self.MAX_GRADIENT_CACHE: int = 512
        self.MAX_GRADIENT_CACHE_BYTES: int = 8 * 1024 * 1024
        self.lit_tex_cache: OrderedDict[tuple, pygame.Surface] = SurfaceCache()
        self.MAX_LIT_CACHE: int = 768
        self.MAX_LIT_CACHE_BYTES: int = 24 * 1024 * 1024
        self.corner_color_cache: OrderedDict[tuple, tuple[int, int, int]] = (
            OrderedDict()
        )
        self.MAX_CORNER_COLOR_CACHE: int = 4096
        self.celestial_cache: OrderedDict[tuple, pygame.Surface] = OrderedDict()
        self.MAX_CELESTIAL_CACHE: int = 128

        # ---- AO 系数 ----
        self.ao_multiple: float = 0.05

        # ---- GUI 列表 ----
        self.drawing_GUIs: list[GUI] = []

        # ---- 供外部使用的绘制方法引用 ----
        self.blit = self.screen.blit
        self.debug = False
        self.show_entity_hitboxes = False
        self.tinted_surface_cache: OrderedDict[tuple, pygame.Surface] = SurfaceCache()
        self.MAX_TINTED_SURFACE_CACHE: int = 768
        self.MAX_TINTED_SURFACE_CACHE_BYTES: int = 12 * 1024 * 1024
        self.block_section_cache: OrderedDict[tuple, pygame.Surface] = OrderedDict()
        self.block_section_bounds = WeakKeyDictionary()
        self.block_section_colors = WeakKeyDictionary()
        self.MAX_BLOCK_SECTION_CACHE: int = 192
        self.MAX_BLOCK_SECTION_CACHE_BYTES: int = 32 * 1024 * 1024
        self.block_section_surface_pool: dict[
            tuple[int, int], list[pygame.Surface]
        ] = {}
        self.MAX_BLOCK_SECTION_SURFACE_POOL: int = 16
        self.MAX_BLOCK_SECTION_SURFACE_POOL_BYTES: int = 8 * 1024 * 1024
        self.block_section_animation_cache: OrderedDict[
            tuple, tuple[tuple[str, ...], tuple[int, ...], dict[str, set[tuple[int, int]]]]
        ] = OrderedDict()
        self.MAX_BLOCK_SECTION_ANIMATION_CACHE: int = 256
        self.block_section_direct_cache: OrderedDict[tuple, bool] = OrderedDict()
        self.MAX_BLOCK_SECTION_DIRECT_CACHE: int = 256
        self.block_section_padding_cache: OrderedDict[tuple, int] = OrderedDict()
        self.MAX_BLOCK_SECTION_PADDING_CACHE: int = 256
        self.animated_texture_path_cache: dict[str, bool] = {}
        self.partial_alpha_surface_cache: dict[int, bool] = {}
        self.BLOCK_SECTION_WIDTH: int = 8
        self.BLOCK_SECTION_HEIGHT: int = 4
        self.MAX_BLOCK_SECTION_PREFETCH_PER_FRAME: int = 2
        self._last_block_cache_cam: tuple[float, float] | None = None
        self.biome_debug_colors: dict[str, tuple[int, int, int]] = {}
        self.ENTITY_CULL_MARGIN_BLOCKS: float = 3.0

    def _configure_display(
        self, size: tuple[int, int], *, use_shader: bool | None = None
    ) -> None:
        """Create an OpenGL post-process display, with a software fallback."""
        width = max(1, int(size[0]))
        height = max(1, int(size[1]))
        if use_shader is None:
            use_shader = self._shader_mode == "always"
        use_shader = bool(use_shader) and self._shader_mode != "off"
        use_shader = use_shader and not self._shader_failed

        self._crosshair.release()
        old_shader = self._status_effect_shader
        dragon_drawer = getattr(self, "_dragon_mesh_renderer", None)
        if dragon_drawer is not None:
            dragon_drawer.release()
            self._dragon_mesh_renderer = None
        self.extensions.run("display_reset", self)
        old_portal_shader = self._portal_effect_shader
        if old_portal_shader is not None:
            old_portal_shader.release()
        self._status_effect_shader = None
        self._portal_effect_shader = None
        self._shader_is_offscreen = False
        if old_shader is not None:
            old_shader.release()

        if use_shader:
            try:
                self._window_surface = pygame.display.set_mode(
                    (width, height),
                    pygame.OPENGL | pygame.DOUBLEBUF | pygame.RESIZABLE,
                )
                # The world is always opaque.  Giving this software target a
                # per-pixel alpha channel makes Pygame take slower blend paths
                # for the hundreds of world/entity blits performed each frame.
                self._world_surface = pygame.Surface((width, height), 0, 32)
                self._gui_surface = pygame.Surface(
                    (width, height), pygame.SRCALPHA, 32
                )
                self.screen = self._world_surface
                self.blit = self.screen.blit
                self._status_effect_shader = StatusEffectShader(
                    self._world_surface, self._gui_surface
                )
                self._configure_portal_shader()
                logging.info("GLSL status-effect renderer enabled")
                return
            except Exception as exc:
                logging.warning(
                    "GLSL renderer unavailable; using software effects: %s", exc
                )
                self._shader_failed = True
                try:
                    pygame.display.quit()
                    pygame.display.init()
                except pygame.error:
                    pass

        self._window_surface = pygame.display.set_mode(
            (width, height), pygame.RESIZABLE
        )
        self._world_surface = self._window_surface
        self._gui_surface = None
        self.screen = self._world_surface
        self.blit = self.screen.blit
        if self._shader_mode == "auto" and not self._shader_failed:
            try:
                self._world_surface = pygame.Surface((width, height), 0, 32)
                self._gui_surface = pygame.Surface(
                    (width, height), pygame.SRCALPHA, 32
                )
                self._status_effect_shader = StatusEffectShader(
                    self._world_surface,
                    self._gui_surface,
                    offscreen=True,
                )
                self._configure_portal_shader()
                self._shader_is_offscreen = True
                logging.info("Offscreen GLSL status-effect compositor ready")
            except Exception as exc:
                logging.warning(
                    "Offscreen GLSL unavailable; using software effects: %s", exc
                )
                self._shader_failed = True
                self._world_surface = self._window_surface
                self._gui_surface = None

    def _configure_portal_shader(self) -> None:
        # Share the live GL context; a portal compile failure must not disable
        # the independent potion compositor.
        try:
            self._portal_effect_shader = StatusEffectShader(
                self._world_surface, self._gui_surface, offscreen=True,
                fragment_shader="portal_effects.frag",
                context=self._status_effect_shader.ctx,
            )
        except Exception as exc:
            logging.warning("Portal GLSL unavailable; using software distortion: %s", exc)
            self._portal_effect_shader = None

    @property
    def shader_effects_enabled(self) -> bool:
        return self._status_effect_shader is not None

    @property
    def shader_mode(self) -> str:
        """Return the startup-selected ``auto``, ``always``, or ``off`` mode."""
        return self._shader_mode

    def set_shader_mode(self, mode: str) -> None:
        """Validate a mode request; backend changes apply on the next launch.

        SDL/Pygame cannot safely replace a live software display with an OpenGL
        display while ModernGL resources and other game threads are active.
        Backend-changing choices therefore take effect on the next launch.
        """
        normalized = str(mode).strip().lower()
        if normalized not in {"auto", "always", "off"}:
            raise ValueError("shader mode must be 'auto', 'always', or 'off'")
        if normalized == self._shader_mode:
            return
        raise RuntimeError(
            "changing shader mode requires a restart; "
            "set PYCRAFT_SHADER_MODE before launching"
        )

    def _set_draw_surface(self, surface: pygame.Surface) -> None:
        self.screen = surface
        self.blit = surface.blit

    def _begin_world_layer(self, effects_required: bool = False) -> None:
        if self._shader_is_offscreen and not effects_required:
            if self._window_surface is not None:
                self._set_draw_surface(self._window_surface)
            return
        if self._world_surface is not None:
            self._set_draw_surface(self._world_surface)

    def _begin_gui_layer(self) -> None:
        if self._gui_surface is None:
            return
        self._gui_surface.fill((0, 0, 0, 0))
        self._set_draw_surface(self._gui_surface)

    def _status_effect_strengths(self) -> tuple[float, float, float]:
        player = self.client.client_player
        effects = getattr(player, "active_effects", {}) if player is not None else {}
        nausea = effects.get("nausea")
        blindness = effects.get("blindness")
        night_vision = effects.get("night_vision")
        nausea_strength = (
            min(1.0, 0.68 + 0.08 * nausea.amplifier) if nausea is not None else 0.0
        )
        blindness_strength = (
            min(1.0, 0.88 + 0.04 * blindness.amplifier)
            if blindness is not None
            else 0.0
        )
        night_vision_strength = 1.0 if night_vision is not None else 0.0
        if night_vision is not None and 0 < night_vision.duration < 200:
            pulse = (_math.sin(pygame.time.get_ticks() * 0.012) + 1.0) * 0.5
            night_vision_strength = 0.55 + pulse * 0.45
        if blindness is not None:
            night_vision_strength = 0.0
        return nausea_strength, blindness_strength, night_vision_strength

    def _portal_effect_strength(self) -> tuple[float, float]:
        player = self.client.client_player
        strength = float(getattr(player, "portal_strength", 0.0)) if player else 0.0
        return max(0.0, min(1.0, strength)), 0.0

    def draw_portal_effect(self) -> None:
        strength, _ = self._portal_effect_strength()
        if strength <= 0.001:
            return
        frame = self.client.resources_manager.get_texture_img("blocks.portal")
        if frame is not None:
            size = self.screen.get_size()
            cache = getattr(self, "_portal_overlay_cache", None)
            if cache is None or cache[0] is not frame or cache[1] != size:
                overlay = pygame.transform.scale(frame, size)
                self._portal_overlay_cache = (frame, size, overlay)
            else:
                overlay = cache[2]
            # GuiIngame.renderPortal uses p^4 * 0.8 + 0.2 as opacity.
            overlay.set_alpha(round(255 * (strength ** 4 * 0.8 + 0.2)))
            self.blit(overlay, (0, 0))
        shader = self._portal_effect_shader
        # Portal strength is updated by the simulation thread. If it crossed
        # the activation threshold after this frame chose its draw surface,
        # the shader's bound world surface still holds an older frame.
        if shader is not None and shader.world_surface is not self.screen:
            shader = None
        if shader is not None:
            shader.set_uniforms(pygame.time.get_ticks() / 1000.0, 0.0, 0.0, 0.0, strength)
            processed = shader.present(include_gui=False)
            if processed is not None:
                self.blit(processed, (0, 0))
        else:
            # CPU equivalent of the rotating anisotropic stretch.
            angle = pygame.time.get_ticks() * 0.4 * strength
            scale = (5.0 / (strength * strength + 5.0) - strength * 0.04) ** 2
            source = pygame.transform.rotate(self.screen, angle)
            source = pygame.transform.smoothscale(source, (max(1, round(source.get_width() / scale)), source.get_height()))
            source = pygame.transform.rotate(source, -angle)
            self.blit(source, source.get_rect(center=self.screen.get_rect().center))

    def _present_shader_frame(
        self, strengths: tuple[float, float, float] | None = None
    ) -> None:
        if self.extensions.run("composite", self, strengths or self._status_effect_strengths()):
            self._begin_world_layer()
            return
        shader = self._status_effect_shader
        if shader is None:
            return
        nausea, blindness, night_vision = strengths or self._status_effect_strengths()
        shader.set_uniforms(
            pygame.time.get_ticks() / 1000.0,
            nausea,
            blindness,
            night_vision,
        )
        processed = shader.present(include_gui=self._frame_uses_gui_layer)
        if processed is not None and self._window_surface is not None:
            self._window_surface.blit(processed, (0, 0))
            self._set_draw_surface(self._window_surface)
        else:
            self._begin_world_layer()

    def queue_world_capture(self, callback, *, wait=False):
        """Read back on the SDL/GL owner, while the old world is still alive."""
        completed = threading.Event()
        self._world_capture_requests.put((self.client_world, callback, completed))
        if threading.get_ident() == self._render_thread_id:
            self._process_world_capture_requests()
        elif wait:
            if not completed.wait(2.0):
                logging.warning("Timed out waiting for world thumbnail capture")
        return completed

    def _process_world_capture_requests(self):
        frame = None
        while not self._world_capture_requests.empty():
            world, callback, completed = self._world_capture_requests.get_nowait()
            try:
                # Never stamp a new world's frame into an old save's icon.
                if world is not self.client_world or not self.client.in_game:
                    continue
                if frame is None:
                    frame = self.capture_frame_surface(include_gui=False)
                callback(frame)
            except Exception:
                logging.exception("World thumbnail capture failed")
            finally:
                completed.set()

    def capture_frame_surface(self, *, include_gui=True) -> pygame.Surface:
        previous = getattr(self, "_capture_include_gui", True)
        self._capture_include_gui = include_gui
        try:
            captured = self.extensions.run("capture", self)
        finally:
            self._capture_include_gui = previous
        if captured is not None:
            return captured
        shader = self._status_effect_shader
        if shader is None:
            return self.screen.copy()
        nausea, blindness, night_vision = self._status_effect_strengths()
        if self._shader_is_offscreen and self._portal_effect_strength()[0] <= 0.001 and not any(
            value > 0.001 for value in (nausea, blindness, night_vision)
        ):
            surface = self._window_surface or self.screen
            return surface.copy()
        shader.set_uniforms(
            pygame.time.get_ticks() / 1000.0,
            nausea,
            blindness,
            night_vision,
        )
        return shader.capture_surface(include_gui=include_gui and self._frame_uses_gui_layer)

    # ===================== 世界渲染缩放 =====================

    MIN_BLOCK_SIZE = 16
    MAX_BLOCK_SIZE = 128
    DEBUG_ZOOM_STEP = 4
    ZOOM_LERP_SPEED = 14.0
    MAX_ZOOM_FRAME_TIME = 0.1
    BOW_VIEW_MAX_SCALE = 1.18
    BOW_VIEW_RESTORE_SPEED = 28.0

    @property
    def block_size(self) -> int:
        return self._block_size

    @block_size.setter
    def block_size(self, value: int | float) -> None:
        # 保留直接赋值兼容性；赋值会平滑移动到新的目标尺寸。
        self.set_block_size(value)

    @property
    def target_block_size(self) -> int:
        return getattr(self, "_target_block_size", self.block_size)

    def set_block_size(self, value: int | float, *, immediate: bool = False) -> bool:
        """设置方块目标尺寸；必要时可用 ``immediate=True`` 跳过动画。"""
        new_size = max(
            self.MIN_BLOCK_SIZE,
            min(self.MAX_BLOCK_SIZE, int(round(value))),
        )
        old_target = getattr(self, "_target_block_size", self.block_size)
        current_float = getattr(self, "_block_size_float", float(self.block_size))
        changed = new_size != old_target or (
            immediate
            and (new_size != self.block_size or current_float != float(new_size))
        )
        if not changed:
            return False

        self._target_block_size = new_size
        if immediate:
            self._block_size_float = float(new_size)
            self._zoom_last_update = time.perf_counter()
            self._apply_block_size(new_size)
        return True

    def _apply_block_size(self, new_size: int) -> bool:
        """应用一个已经取整的渲染尺寸，并同步所有派生状态。"""
        old_size = self._block_size
        if new_size == old_size:
            return False

        self._block_size = new_size
        self.trans_scale = new_size / 16.0

        camera = getattr(self, "camera", None)
        if camera is not None:
            camera.rescale_lead_for_zoom(old_size, new_size)

        self._invalidate_world_scale_caches(old_size, new_size)
        return True

    def update_block_size(self, delta_time: float | None = None) -> bool:
        """按帧率无关的指数插值推进当前方块尺寸。"""
        now = time.perf_counter()
        if delta_time is None:
            delta_time = now - getattr(self, "_zoom_last_update", now)
        self._zoom_last_update = now
        delta_time = max(0.0, min(float(delta_time), self.MAX_ZOOM_FRAME_TIME))

        current = getattr(self, "_block_size_float", float(self.block_size))
        target = float(self.target_block_size)
        remaining = target - current
        if abs(remaining) <= 0.01:
            current = target
        elif delta_time > 0:
            alpha = 1.0 - _math.exp(-self.ZOOM_LERP_SPEED * delta_time)
            current += remaining * alpha

        self._block_size_float = current
        render_size = int(round(current))
        if current == target:
            render_size = int(target)
        return self._apply_block_size(render_size)

    def _bow_zoom_pivot(self) -> tuple[float, float]:
        """Return the on-screen eye position kept fixed by bow FOV zoom."""
        player = getattr(self.client, "client_player", None)
        if player is None:
            return self.SCREEN_WIDTH * 0.5, self.SCREEN_HEIGHT * 0.5
        center_x, center_y = self.camera.get_player_screen_center(
            (self.SCREEN_WIDTH, self.SCREEN_HEIGHT), self.block_size
        )
        skeleton = getattr(player, "skeleton", None)
        visual_center_y = float(
            getattr(skeleton, "_visual_center", (0.0, player.height * 0.5))[1]
        )
        eye_height = float(getattr(player, "eye_height", player.height * 0.85))
        return center_x, center_y - (eye_height - visual_center_y) * self.block_size

    def _update_bow_view_zoom(self) -> float:
        """Sample draw charge every render frame and update the visual FOV."""
        now = time.perf_counter()
        delta_time = max(
            0.0,
            min(now - self._bow_view_zoom_last_update, self.MAX_ZOOM_FRAME_TIME),
        )
        self._bow_view_zoom_last_update = now

        player = getattr(self.client, "client_player", None)
        game_mode = getattr(player, "game_mode", None)
        progress_getter = getattr(game_mode, "get_bow_draw_progress", None)
        drawing = bool(getattr(player, "using_bow", False))
        progress = (
            max(0.0, min(1.0, float(progress_getter())))
            if drawing and callable(progress_getter)
            else 0.0
        )
        target = 1.0 + (self.BOW_VIEW_MAX_SCALE - 1.0) * progress
        if drawing:
            # Charge itself is already continuous and Minecraft-shaped. Direct
            # sampling makes full draw coincide exactly with maximum zoom.
            self._bow_view_zoom = target
        else:
            alpha = 1.0 - _math.exp(-self.BOW_VIEW_RESTORE_SPEED * delta_time)
            self._bow_view_zoom += (1.0 - self._bow_view_zoom) * alpha
            if abs(self._bow_view_zoom - 1.0) <= 0.0005:
                self._bow_view_zoom = 1.0
        return self._bow_view_zoom

    def _apply_bow_view_zoom(self) -> None:
        """Scale the completed world around the player's eye, before GUI."""
        if self.extensions.run("world_transform", self):
            return
        scale = self._update_bow_view_zoom()
        if scale <= 1.0005:
            return
        snapshot = self.screen.copy()
        # Nearest-neighbour keeps Minecraft pixels crisp and is substantially
        # cheaper than filtering a full-screen frame while the bow stays held.
        scaled = pygame.transform.scale(
            snapshot,
            (
                max(1, round(self.SCREEN_WIDTH * scale)),
                max(1, round(self.SCREEN_HEIGHT * scale)),
            ),
        )
        pivot_x, pivot_y = self._bow_zoom_pivot()
        self.screen.blit(
            scaled,
            (
                round(pivot_x - pivot_x * scale),
                round(pivot_y - pivot_y * scale),
            ),
        )

    def _unzoom_screen_position(
        self, position: tuple[float, float]
    ) -> tuple[float, float]:
        """Map a displayed cursor point back into the pre-FOV world surface."""
        scale = max(1.0, float(getattr(self, "_bow_view_zoom", 1.0)))
        if scale <= 1.0005:
            return float(position[0]), float(position[1])
        pivot_x, pivot_y = self._bow_zoom_pivot()
        return (
            pivot_x + (float(position[0]) - pivot_x) / scale,
            pivot_y + (float(position[1]) - pivot_y) / scale,
        )

    def adjust_block_size(self, wheel_delta: int | float) -> bool:
        """按滚轮方向调整世界缩放；正值拉近，负值拉远。"""
        if wheel_delta == 0:
            return False
        return self.set_block_size(
            self.target_block_size + self.DEBUG_ZOOM_STEP * int(wheel_delta)
        )

    def _invalidate_world_scale_caches(self, old_size: int, new_size: int) -> None:
        """释放旧缩放下的大型 Surface，避免频繁调焦造成显存持续增长。"""
        cache_names = (
            "gradient_cache",
            "lit_tex_cache",
            "tinted_surface_cache",
            "partial_alpha_surface_cache",
            "block_section_cache",
            "block_section_geometry_cache",
            "block_section_bounds",
            "block_section_colors",
            "block_section_surface_pool",
            "block_section_padding_cache",
            "_weather_texture_cache",
            "_weather_lit_cache",
            "_cloud_surface_cache",
            "_cloud_tint_cache",
        )
        for name in cache_names:
            cache = getattr(self, name, None)
            if cache is not None:
                cache.clear()

        self._last_block_cache_cam = None
        # 云层滚动量以像素累计，按相同比例换算可避免插值期间反复跳回原点。
        if hasattr(self, "_cloud_vertical_scroll"):
            self._cloud_vertical_scroll *= new_size / max(old_size, 1)
        camera = getattr(self, "camera", None)
        if camera is not None:
            if hasattr(self, "_cloud_last_camera_x"):
                self._cloud_last_camera_x = float(camera.x)
            if hasattr(self, "_cloud_last_camera_y"):
                self._cloud_last_camera_y = float(camera.y)

    def _consume_debug_zoom_event(self, event: pygame.event.Event) -> bool:
        """临时 Ctrl + 滚轮调焦入口；返回 True 时不再切换快捷栏。"""
        if not ENABLE_DEBUG_CTRL_WHEEL_ZOOM or event.type != pygame.MOUSEWHEEL:
            return False
        if not self.client.in_game or self.client.client_player is None:
            return False
        if getattr(self.client.game_manager, "ing_mouse_lock", 0) > 0:
            return False
        if not pygame.key.get_mods() & pygame.KMOD_CTRL:
            return False

        self.adjust_block_size(event.y)
        # 即使已经到达缩放边界，也消费事件，避免 Ctrl + 滚轮误切快捷栏。
        return True

    # ===================== 坐标转换 =====================

    def transform_pos(self, pos: tuple[float, float]) -> tuple[float, float]:
        """将相对坐标 [0, 100] 转换为绝对屏幕坐标。

                用于处理窗口大小变化时的 GUI 自适应布局。

        :param pos: 相对坐标 (x, y)，范围 [0, 100]

        :return: 绝对像素坐标

        """
        x = pos[0] / 100 * self.SCREEN_WIDTH
        y = pos[1] / 100 * self.SCREEN_HEIGHT
        return x, y

    def trans_world_location(self, pos: tuple[float, float]) -> tuple[float, float]:
        """将世界坐标转换为屏幕坐标。

                坐标变换公式（等轴测正交投影）：
                  screen_x = (world_x - camera_x - 0.5) * block_size + screen_width / 2
                  screen_y = screen_height - ((world_y - camera_y + 0.5) * block_size + screen_height / 2)

        :param pos: 世界坐标 (world_x, world_y)

        :return: 屏幕像素坐标 (screen_x, screen_y)

        """
        world_x, world_y = pos
        screen_x = (
            world_x - self.camera.x - 0.5
        ) * self.block_size + self.SCREEN_WIDTH // 2
        screen_y = self.SCREEN_HEIGHT - (
            (world_y - self.camera.y + 0.5) * self.block_size + self.SCREEN_HEIGHT // 2
        )
        return screen_x, screen_y

    # ===================== Surface 工具方法（静态） =====================

    @staticmethod
    def create_surface(
        size: tuple[int, int], *, alpha: bool = False, convert: bool = False
    ) -> pygame.Surface:
        """创建 pygame Surface 的便捷方法。

        :param size: 尺寸 (width, height)
        :param alpha: 是否启用 Alpha 通道
        :param convert: 是否立即转换像素格式（提升 blit 性能）

        :return: 创建的 Surface

        """
        surface = pygame.Surface(size, pygame.SRCALPHA if alpha else 0)
        if convert:
            return surface.convert_alpha() if alpha else surface.convert()
        return surface

    @staticmethod
    def scale_surface(
        surface: pygame.Surface, size: tuple[int, int], *, smooth: bool = False
    ) -> pygame.Surface:
        """缩放 Surface 的便捷方法。

        :param surface: 原始 Surface
        :param size: 目标尺寸
        :param smooth: 是否使用平滑缩放（smoothscale）

        :return: 缩放后的 Surface

        """
        if smooth:
            return pygame.transform.smoothscale(surface, size)
        return pygame.transform.scale(surface, size)

    @staticmethod
    def fill_surface(
        surface: pygame.Surface,
        color: tuple[int, ...],
        rect=None,
        special_flags: int = 0,
    ) -> None:
        """填充 Surface 的便捷包装。"""
        surface.fill(color, rect, special_flags)

    @staticmethod
    def blit_to(
        target: pygame.Surface,
        source: pygame.Surface,
        dest,
        area=None,
        special_flags: int = 0,
    ) -> None:
        """blit 操作的便捷包装。"""
        target.blit(source, dest, area, special_flags)

    def get_world_light_tint(
        self, world_x: float, world_y: float
    ) -> tuple[int, int, int]:
        block_x = _math.floor(world_x)
        block_y = _math.floor(world_y)
        chunk_rx = block_x // 16
        local_x = block_x % 16

        sky_map = getattr(self.client_world, "sky_light_map", {}).get(chunk_rx)
        block_map = getattr(self.client_world, "block_light_map", {}).get(chunk_rx)
        if sky_map is None or block_map is None:
            return (255, 255, 255)
        if block_y < 0 or block_y >= self.client_world.y_max:
            return (255, 255, 255)

        sky_state = self.current_sky_state or self.get_sky_state()
        sky_level = (
            float(sky_map[local_x, block_y]) / 15.0 * sky_state["sky_light_weight"]
        )
        block_level = float(block_map[local_x, block_y]) / 15.0
        brightness = min(1.0, sky_level + block_level)
        if brightness <= 0.0 and getattr(self.client_world, "environment", 0) not in (-1, 1):
            return (0, 0, 0)

        night_tint = (36, 48, 128)
        sky_color = lerp_color(
            cyclic_lerp_color(self.SKY_LOWER_KEYFRAMES, self.day_time),
            sky_state["twilight_color"],
            sky_state["twilight"],
        )
        sky_color = lerp_color(sky_color, night_tint, sky_state["night"] * 0.85)
        sky_color = quantize_color(sky_color, BLOCK_TINT_COLOR_STEP)
        total = sky_level + block_level
        sky_ratio = sky_level / total if total > 0.001 else 0.5
        return self._compute_corner_color(brightness, sky_ratio, sky_color)

    def get_tinted_surface(
        self, surface: pygame.Surface, tint: tuple[int, int, int]
    ) -> pygame.Surface:
        if tint == (255, 255, 255):
            return surface
        key = (surface, tint)
        cache = self.tinted_surface_cache
        if key in cache:
            cache.move_to_end(key)
            return cache[key]

        tinted = surface.copy()
        mask = pygame.Surface(tinted.get_size())
        mask.fill(tint)
        tinted.blit(mask, (0, 0), special_flags=pygame.BLEND_RGB_MULT)
        cache[key] = tinted
        self._trim_surface_cache(
            cache,
            self.MAX_TINTED_SURFACE_CACHE,
            self.MAX_TINTED_SURFACE_CACHE_BYTES,
        )
        return tinted

    def draw_rect(
        self,
        color: tuple[int, ...],
        rect,
        width: int = 0,
        *,
        surface: pygame.Surface | None = None,
    ) -> None:
        """绘制矩形的便捷方法。

        :param color: 矩形颜色
        :param rect: 矩形区域
        :param width: 线宽（0 = 填充）
        :param surface: 目标 Surface（默认屏幕）

        """
        pygame.draw.rect(surface or self.screen, color, rect, width)

    def draw_line(
        self,
        color: tuple[int, ...],
        start_pos,
        end_pos,
        width: int = 1,
        *,
        surface: pygame.Surface | None = None,
    ) -> None:
        """绘制直线的便捷方法。

        :param color: 线条颜色
        :param start_pos: 起点坐标
        :param end_pos: 终点坐标
        :param width: 线宽
        :param surface: 目标 Surface（默认屏幕）

        """
        pygame.draw.line(surface or self.screen, color, start_pos, end_pos, width)

    # ===================== 主循环 =====================

    def draw_sky(self):
        if not self.extensions.run("sky", self):
            super().draw_sky()

    def start(self, *, profile_frames: bool = False) -> None:
        profile = FrameProfile() if profile_frames else None
        self.frame_profile = profile
        try:
            self._run_loop()
        finally:
            self.frame_profile = None
            if profile is not None:
                profile.close()

    def _run_loop(self) -> None:
        """启动渲染主循环。

        每帧执行：
        1. 处理事件（退出、窗口大小变化、游戏事件）
        2. 若在游戏中：绘制天空 → 更新相机 → 绘制方块 → 悬停高亮 → 绘制玩家 → GUI
        3. 若不在游戏中：填充黑屏 → 仅绘制 GUI
        4. 交换缓冲区（flip）
        """
        self.running = True
        self.sky_base = (120, 167, 255)
        clock = pygame.time.Clock()
        profile = self.frame_profile
        mark = profile.mark if profile is not None else None

        while self.running:
            if profile is not None:
                profile.begin()
            self.extensions.drain()
            # ---- 事件处理 ----
            self.events = pygame.event.get()
            self.extensions.run("events", self, self.events)
            for event in self.events:
                if event.type == pygame.QUIT:
                    self.running = False
                    self.client.shutdown()
                elif self._consume_debug_zoom_event(event):
                    continue
                elif event.type == pygame.VIDEORESIZE:
                    # 窗口大小变化：重建所有尺寸相关的资源
                    self.SCREEN_WIDTH, self.SCREEN_HEIGHT = event.size
                    self._configure_display(
                        event.size, use_shader=self._shader_mode == "always" or (
                            self._status_effect_shader is not None and not self._shader_is_offscreen
                        )
                    )
                    pygame.display.set_caption("Rasterracraft - 0.0.1 SNAPSHOT")
                    pygame.display.set_icon(self.icon)
                    self.sky_cache_key = None
                    self.stars = self.generate_stars()
                    self.celestial_cache.clear()
                    self._weather_texture_cache.clear()
                    self._weather_lit_cache.clear()
                    self._cloud_surface_cache.clear()
                    self._cloud_tint_cache.clear()
                    self.tinted_surface_cache.clear()
                    self.block_section_cache.clear()
                    self.block_section_surface_pool.clear()
                    self.block_section_animation_cache.clear()
                    self.block_section_direct_cache.clear()
                    self.block_section_padding_cache.clear()
                    self._last_block_cache_cam = None
                    self.ig_gui_layer = pygame.Surface(
                        (self.SCREEN_WIDTH, self.SCREEN_HEIGHT), pygame.SRCALPHA
                    )
                    self.ig_gui_layer.fill((0, 0, 0, 128))
                else:
                    if event.type == pygame.WINDOWFOCUSLOST:
                        self._window_focused = False
                    elif event.type == pygame.WINDOWFOCUSGAINED:
                        self._window_focused = True
                    # 键盘、鼠标等游戏事件转发给 GameManager
                    self.client.game_manager.event_queue.append(event)

            self._sync_text_input_state()
            self.update_block_size()
            if mark:
                mark("events_and_resize")

            # 退出检查
            if not self.running or self.client.is_shutting_down:
                self.client.capture_save_icon()
                break

            self.session_lock.acquire()
            try:
                if mark:
                    mark("session_lock_wait")
                shader_frame_presented = False
                self._frame_effect_strengths = (
                    self._status_effect_strengths()
                    if self.client.in_game and self.client.client_player is not None
                    else (0.0, 0.0, 0.0)
                )
                effects_required = any(
                    value > 0.001 for value in self._frame_effect_strengths
                ) or self._portal_effect_strength()[0] > 0.001
                effects_required = bool(self.extensions.run("requirements", self)) or effects_required
                self._begin_world_layer(effects_required)
                in_game = self.client.in_game and self.client.client_player is not None
                if mark:
                    mark("render_setup")
                if in_game:
                    # ---- 游戏内渲染流程 ----
                    self.client_world.flush_predicted_lighting()
                    self.draw_sky()  # 天空背景（来自 SkyMixin）
                    if mark:
                        mark("sky")
                    self.camera.update()
                    if mark:
                        mark("camera")
                    self.extensions.run("background", self)
                    if mark:
                        mark("scenery")
                    background_entities, foreground_entities = (
                        self._collect_visible_entities()
                    )
                    self.draw_structure_build_overlay()
                    self.draw_entities(z_filter=1, entities=background_entities)
                    self.extensions.run("pre_terrain", self, background_entities)
                    if mark:
                        mark("background_entities")
                    self.draw_block()  # 方块绘制（来自 BlockRenderMixin）
                    if mark:
                        mark("blocks")
                    self.extensions.run("terrain", self)
                    dry_entities = draw_swimming_animals(self, foreground_entities)
                    # draw_columns(self)
                    if mark:
                        mark("terrain_effects")
                    self.draw_structure_build_outline()
                    if self.debug and not getattr(self.client_world, "reduced_debug_info", False):
                        self.draw_biome_debug_overlay()
                    self.draw_precipitation()
                    if mark:
                        mark("weather_and_structure_overlay")
                    self.draw_entities(z_filter=0, entities=dry_entities)
                    self._entity_render_may_have_written = bool(foreground_entities)
                    self.extensions.run("occluders", self)
                    if mark:
                        mark("foreground_entities")

                    self.client.particle_manager.draw(self, z_filter=1)
                    self.client.particle_manager.draw(self, z_filter=0)
                    if mark:
                        mark("particles")
                    self.draw_hovered_block_outline()
                    self.draw_destroy_progress()
                    self.client.client_player.skeleton.update()
                    self.extensions.run("player_occluder", self, True)
                    self.draw_player()
                    self.extensions.run("player_occluder", self, False)
                    if mark:
                        mark("player_and_selection")
                    self.draw_lightning()
                    self.extensions.run("world", self)
                    self._apply_bow_view_zoom()
                    self.draw_portal_effect()
                    self.draw_sleep_overlay()
                    apparition = getattr(self.client_world, "elder_appearance_start", None)
                    if apparition is not None:
                        from src.client.aquatic import draw_apparition
                        draw_apparition(self, apparition)
                    if mark:
                        mark("world_effects")
                    # Escape/menu events originate on InGameThread. Defer
                    # native readback until this complete world frame, before
                    # pause/death screens or other GUI layers are painted.
                    self._process_world_capture_requests()
                    if mark:
                        mark("world_capture")
                    offscreen_effect_frame = (
                        self._shader_is_offscreen
                        and self.shader_effects_enabled
                        and effects_required
                    )
                    if offscreen_effect_frame:
                        # The standalone compositor only needs the world.  Draw
                        # the unaffected GUI straight onto the processed window
                        # afterwards, avoiding a second alpha Surface upload and
                        # a full-screen shader blend.  Pygame and GLSL alpha
                        # compositing differ by at most one 8-bit color step.
                        self._frame_uses_gui_layer = False
                        self._present_shader_frame(self._frame_effect_strengths)
                        if mark:
                            mark("composite")
                        shader_frame_presented = True
                    else:
                        self._frame_uses_gui_layer = (
                            self.shader_effects_enabled and effects_required
                        )
                    if self._frame_uses_gui_layer:
                        self._begin_gui_layer()
                    elif not offscreen_effect_frame:
                        self.draw_status_effect_overlay()
                    title_overlay = getattr(self.client, "title_overlay", None)
                    if title_overlay is not None:
                        title_overlay.draw(self)
                    self.draw_gui()
                    from src.client.bossbar import draw_boss_bars
                    draw_boss_bars(self)
                    self.extensions.run("overlay", self)

                    # 帧率统计（每秒更新一次）
                    current_ticks = pygame.time.get_ticks()
                    self._fps_samples.append(clock.get_fps())
                    if current_ticks - self._last_fps_update >= 1000:
                        if self._fps_samples:
                            avg_fps = sum(self._fps_samples) / len(self._fps_samples)
                            max_fps = max(self._fps_samples)
                            min_fps = min(self._fps_samples)
                            self._fps_display_text = f"avg. {int(avg_fps)} max. {int(max_fps)} min. {int(min_fps)}"
                        self._fps_samples.clear()
                        self._last_fps_update = current_ticks
                    if not any(gui.priority >= 90 for gui in self.drawing_GUIs):
                        self.render_text(
                            self._fps_display_text, (10, 10), (255, 255, 255), 36, True
                        )
                else:
                    # ---- 非游戏状态：黑屏 + GUI ----
                    self.stop_weather_audio()
                    self.screen.fill((0, 0, 0))
                    self._frame_uses_gui_layer = False
                    self.draw_gui()

                if mark:
                    mark("gui")
                if self.shader_effects_enabled and (
                    not self._shader_is_offscreen or effects_required
                ) and not shader_frame_presented:
                    self._present_shader_frame(self._frame_effect_strengths)
                    if mark:
                        mark("composite")
                self._draw_game_cursor(in_game)
                pygame.display.flip()
                if mark:
                    mark("display_flip")
                frame_ms = clock.tick(self.client.settings.max_fps)
                if mark:
                    mark("fps_limit")
                    scene = f"world:{self.client_world.environment}" if in_game else "menu"
                    camera = (self.camera.x, self.camera.y) if in_game else None
                    viewport = (self.SCREEN_WIDTH, self.SCREEN_HEIGHT)
                    block_size = self.block_size if in_game else None
                    backend = ("offscreen_gl" if self._shader_is_offscreen else "native_gl"
                               ) if self.shader_effects_enabled else "software"
                if self.client.trace_movement and self.client.in_game and frame_ms >= 50:
                    logging.debug(
                        "Movement trace slow frame ms=%d tick=%d camera=(%.3f, %.3f)",
                        frame_ms, self.client.client_ticks, self.camera.x, self.camera.y,
                    )

            except RenderBackendError:
                self.running = False
                self.client.shutdown()
                self._crosshair.release()
                self.extensions.run("display_reset", self)
                pygame.quit()
                raise
            except pygame.error as e:
                logging.debug(f"Pygame error during shutdown: {e}")
                break
            finally:
                self.session_lock.release()
            if profile is not None:
                profile.finish(scene, camera, viewport, block_size, backend)

        # 退出按钮会在后台继续完成存档和线程清理。pygame
        # 由创建并驱动窗口的渲染主线程关闭，避免跨线程退出死锁。
        self._crosshair.release()
        if self.client.is_shutting_down:
            self.extensions.drain()
            pygame.quit()

    # ===================== GUI 管理 =====================

    def request_text_input(
        self,
        enabled: bool,
        rect: pygame.Rect | None = None,
        repeat: tuple[int, int] = (0, 0),
    ) -> None:
        """线程安全地请求主线程启停 SDL 文本输入。"""
        self._text_input_requested = bool(enabled)
        self._text_input_rect = pygame.Rect(rect) if rect is not None else None
        self._text_input_repeat = repeat if enabled else (0, 0)

    def _sync_text_input_state(self) -> None:
        """只在渲染/窗口线程调用 SDL 键盘与 IME API。"""
        should_be_active = self._text_input_requested and self._window_focused
        if should_be_active and self._text_input_rect is not None:
            pygame.key.set_text_input_rect(self._text_input_rect)
        if should_be_active != self._text_input_active:
            if should_be_active:
                pygame.key.start_text_input()
            else:
                pygame.key.stop_text_input()
            self._text_input_active = should_be_active
        pygame.key.set_repeat(
            *(self._text_input_repeat if should_be_active else (0, 0))
        )

    def draw_gui(self) -> None:
        """按优先级顺序绘制所有活动 GUI。"""
        for gui in self.drawing_GUIs:
            gui.draw()

    def show_gui(self, gui: GUI) -> None:
        """打开一个 GUI 界面。

                GUI 按优先级排序绘制，优先级高的 GUI 绘制在上层。

        :param gui: 要打开的 GUI 实例

        """
        if gui in self.drawing_GUIs:
            return
        self.drawing_GUIs.append(gui)
        self.drawing_GUIs.sort(key=lambda gui_: gui_.priority)
        gui.on_open()

    def close_gui(self, gui: GUI) -> None:
        """关闭一个 GUI 界面。

        :param gui: 要关闭的 GUI 实例

        """
        if gui not in self.drawing_GUIs:
            return
        self.drawing_GUIs.remove(gui)
        gui.on_close()

    # ===================== 玩家与交互 =====================

    def _draw_game_cursor(self, in_game: bool) -> None:
        show_crosshair = (
            in_game
            and not self.client.world_loading
            and self.client.game_manager.ing_mouse_lock == 0
            and self._window_focused
            and pygame.mouse.get_focused()
        )
        show_system_cursor = not show_crosshair
        if pygame.mouse.get_visible() != show_system_cursor:
            pygame.mouse.set_visible(show_system_cursor)
        if not show_crosshair:
            return

        self._crosshair.set_scale(self.gui_scale * 0.75)
        position = pygame.mouse.get_pos()
        if self._status_effect_shader is not None and not self._shader_is_offscreen:
            self._crosshair.draw_gl(self._status_effect_shader.ctx, position)
        elif self._window_surface is not None:
            self._crosshair.draw(self._window_surface, position)

    def draw_player(self) -> None:
        """绘制玩家实体。"""
        player = self.client.client_player
        if getattr(getattr(player, "game_mode", None), "name_id", "") == "spectator":
            return
        if "invisibility" not in getattr(player, "active_effects", {}):
            player.skeleton.draw()
        player.skeleton.draw_fire_overlay()
        if getattr(self, "show_entity_hitboxes", False) and not getattr(self.client_world, "reduced_debug_info", False):
            self.draw_skeleton_hitbox(player, player.skeleton)

    def draw_sleep_overlay(self) -> None:
        player = self.client.client_player
        if not getattr(player, "sleeping", False):
            return
        age = max(0.0, time.perf_counter() - getattr(player, "_sleep_started_at", time.perf_counter()))
        overlay = getattr(self, "_sleep_overlay", None)
        if overlay is None or overlay.get_size() != self.screen.get_size():
            overlay = self._sleep_overlay = pygame.Surface(self.screen.get_size())
            overlay.fill((16, 16, 32))
        overlay.set_alpha(round(220 * min(1.0, age / 5.0)))
        self.blit(overlay, (0, 0))

    def _entity_is_visible(self, entity) -> bool:
        """Cheap world-space culling with room for limbs, armor, and interpolation."""
        local_mode = getattr(
            getattr(self.client.client_player, "game_mode", None),
            "name_id",
            "survival",
        )
        if (
            getattr(entity, "gamemode", "survival") == "spectator"
            and local_mode != "spectator"
        ):
            return False
        if getattr(entity, "beam", None):
            return True  # A beam can enter the viewport from off screen.
        if entity.entity_id == "ender_dragon":
            # The skeleton culls its complete wings, tail and death rays.
            return True
        block_size = self.block_size
        if block_size <= 0:
            return True
        margin = self.ENTITY_CULL_MARGIN_BLOCKS
        half_width = self.SCREEN_WIDTH / (2.0 * block_size)
        half_height = self.SCREEN_HEIGHT / (2.0 * block_size)
        view_left = self.camera.x + 0.5 - half_width - margin
        view_right = self.camera.x + 0.5 + half_width + margin
        view_bottom = self.camera.y - 0.5 - half_height - margin
        view_top = self.camera.y - 0.5 + half_height + margin
        try:
            left = float(entity.x)
            bottom = float(entity.y)
            right = left + max(0.0, float(getattr(entity, "width", 0.0)))
            top = bottom + max(0.0, float(getattr(entity, "height", 0.0)))
        except (TypeError, ValueError, OverflowError):
            return True
        return not (
            right < view_left
            or left > view_right
            or top < view_bottom
            or bottom > view_top
        )

    @staticmethod
    def _entity_uses_depth_layer(entity) -> bool:
        return entity.entity_id in {
            "falling_block",
            "item",
            "experience_orb",
            "zombie",
            "primed_tnt",
            "chicken",
            "cow",
            "pig",
            "sheep",
        }

    def _collect_visible_entities(self) -> tuple[list, list]:
        """Snapshot, cull, sort, and partition entities once for both draw passes."""
        entities = [
            entity
            for entity in self.client_world.iter_entities()
            if self._entity_is_visible(entity)
        ]
        entities.sort(key=lambda entity: entity.y)
        background = []
        foreground = []
        for entity in entities:
            if self._entity_uses_depth_layer(entity) and entity.z == 1:
                background.append(entity)
            else:
                foreground.append(entity)
        return background, foreground

    def draw_entities(
        self, z_filter: int | None = None, *, entities=None
    ) -> None:
        """绘制服务端同步的非本地实体。"""
        if entities is None:
            entities = self.client_world.iter_entities()
            entities.sort(key=lambda entity: entity.y)
        self._entity_render_may_have_written = bool(entities)
        for entity in entities:
            if self._entity_uses_depth_layer(entity):
                if entity.z != z_filter:
                    continue
            elif z_filter == 1:
                continue
            if entity.skeleton is not None:
                entity.skeleton.update()
                visible = "invisibility" not in getattr(entity, "active_effects", {})
                if visible:
                    entity.skeleton.draw()
                draw_fire = getattr(entity.skeleton, "draw_fire_overlay", None)
                if callable(draw_fire):
                    draw_fire()
                if visible and entity.entity_id == "player":
                    self.draw_player_name_tag(entity)
            if getattr(self, "show_entity_hitboxes", False) and not getattr(self.client_world, "reduced_debug_info", False):
                self.draw_skeleton_hitbox(entity, entity.skeleton)

    def draw_player_name_tag(self, entity) -> None:
        player = self.client.client_player
        if player is None or entity.health <= 0 or not entity.name:
            return
        max_distance = 32 if entity.sneaking else 64
        if _math.hypot(entity.x - player.x, entity.y - player.y) >= max_distance:
            return

        label = Text(entity.name, getattr(entity, "name_tag_color", (255, 255, 255)))
        font_size = max(1, round(self.block_size * 0.24))
        padding = max(1, round(self.block_size * 0.0267))
        width, height = self.get_font(font_size).size(label.to_plain_string())
        head_x, head_top = entity.skeleton.get_name_tag_position()

        background = pygame.Surface(
            (width + 2 * padding, height + 2 * padding), pygame.SRCALPHA
        )
        background.fill((0, 0, 0, 64))
        rect = background.get_rect(
            midbottom=(round(head_x), round(head_top - self.block_size * 0.2))
        )
        self.blit(background, rect)
        self.render_text(
            label,
            (rect.x + padding, rect.y + padding),
            font_size=font_size,
            alpha=32 if entity.sneaking else 255,
        )

    def draw_status_effect_overlay(self) -> None:
        """Render the Java-like full-screen parts of local status effects."""
        player = self.client.client_player
        effects = getattr(player, "active_effects", {}) if player is not None else {}
        if not effects:
            return
        screen_size = (self.SCREEN_WIDTH, self.SCREEN_HEIGHT)
        if "nausea" in effects:
            phase = pygame.time.get_ticks() / 420.0
            strength = 0.012 + 0.006 * (effects["nausea"].amplifier + 1)
            scale = 1.0 + abs(_math.sin(phase)) * min(0.08, strength)
            snapshot = self.screen.copy()
            scaled = pygame.transform.smoothscale(
                snapshot,
                (
                    max(1, round(self.SCREEN_WIDTH * scale)),
                    max(1, round(self.SCREEN_HEIGHT / scale)),
                ),
            )
            self.screen.blit(scaled, scaled.get_rect(center=self.screen.get_rect().center))
            tint = pygame.Surface(screen_size, pygame.SRCALPHA)
            tint.fill((96, 32, 112, 22))
            self.screen.blit(tint, (0, 0))
        if "night_vision" in effects and "blindness" not in effects:
            light = pygame.Surface(screen_size)
            light.fill((38, 48, 28))
            self.screen.blit(light, (0, 0), special_flags=pygame.BLEND_RGB_ADD)
        if "blindness" in effects:
            amplifier = effects["blindness"].amplifier
            radius_x = max(24, round(self.SCREEN_WIDTH * max(0.08, 0.24 - amplifier * 0.025)))
            radius_y = max(24, round(self.SCREEN_HEIGHT * max(0.10, 0.32 - amplifier * 0.03)))
            darkness = pygame.Surface(screen_size, pygame.SRCALPHA)
            darkness.fill((0, 0, 0, 245))
            pygame.draw.ellipse(
                darkness,
                (0, 0, 0, 0),
                pygame.Rect(
                    self.SCREEN_WIDTH // 2 - radius_x,
                    self.SCREEN_HEIGHT // 2 - radius_y,
                    radius_x * 2,
                    radius_y * 2,
                ),
            )
            self.screen.blit(darkness, (0, 0))

    def draw_skeleton_hitbox(self, entity, skeleton) -> None:
        """优先使用 Skeleton 当前帧坐标，无对应接口时回退到实体坐标。"""
        draw_hitbox = getattr(skeleton, "draw_hitbox", None)
        if callable(draw_hitbox):
            draw_hitbox()
            return
        self.draw_entity_hitbox(entity)

    def draw_entity_hitbox(self, entity, *, position=None, transform=None) -> None:
        """按给定渲染坐标绘制 Minecraft F3+B 风格判定框。"""
        try:
            width = float(entity.width)
            height = float(entity.height)
        except (AttributeError, TypeError, ValueError):
            return
        if position is None:
            position = (getattr(entity, "x", None), getattr(entity, "y", None))
        try:
            x = float(position[0])
            y = float(position[1])
        except (IndexError, TypeError, ValueError):
            return
        if not all(_math.isfinite(value) for value in (x, y, width, height)):
            return
        if width <= 0.0 or height <= 0.0:
            return

        transform = transform or self.trans_world_location
        left, bottom = transform((x, y))
        right, top = transform((x + width, y + height))
        outline = pygame.Rect(
            round(left),
            round(top),
            max(1, round(right - left)),
            max(1, round(bottom - top)),
        )
        line_width = max(1, round(self.block_size / 64))
        self.draw_rect((255, 255, 255), outline, line_width)

        # 原版判定框用红线标出眼睛高度，用蓝线显示实体注视方向。
        default_eye_height = height * (
            0.75 if getattr(entity, "sneaking", False) else 0.85
        )
        try:
            eye_height = float(getattr(entity, "eye_height", default_eye_height))
        except (TypeError, ValueError):
            eye_height = default_eye_height
        eye_height = max(0.0, min(height, eye_height))
        eye_y = y + eye_height
        eye_left = transform((x, eye_y))
        eye_right = transform((x + width, eye_y))
        self.draw_line((255, 0, 0), eye_left, eye_right, line_width)

        try:
            look_angle = float(getattr(entity, "look_angle", 0.0))
        except (TypeError, ValueError):
            look_angle = 0.0
        if not _math.isfinite(look_angle):
            look_angle = 0.0
        direction = 1.0 if int(getattr(entity, "facing", 1)) == 1 else -1.0
        angle = _math.radians(look_angle)
        eye_x = x + width * 0.5
        look_length = 2.0
        look_start = transform((eye_x, eye_y))
        look_end = transform(
            (
                eye_x + direction * _math.cos(angle) * look_length,
                eye_y + direction * _math.sin(angle) * look_length,
            )
        )
        self.draw_line((0, 0, 255), look_start, look_end, line_width)

    def get_mouse_world_position(self) -> tuple[float, float]:
        """将当前鼠标位置转换为世界坐标。"""
        self.mouse_x, self.mouse_y = pygame.mouse.get_pos()
        world_screen_x, world_screen_y = self._unzoom_screen_position(
            (self.mouse_x, self.mouse_y)
        )
        self._world_mouse_x = world_screen_x
        self._world_mouse_y = world_screen_y
        return (
            (world_screen_x - self.SCREEN_WIDTH // 2) / self.block_size
            + self.camera.x
            + 0.5,
            -(world_screen_y - self.SCREEN_HEIGHT // 2) / self.block_size
            + self.camera.y
            - 0.5,
        )

    def get_attack_direction(self):
        player = self.client.client_player
        mouse = self.get_mouse_world_position()
        eye = player_eye(player)
        return mouse[0] - eye[0], mouse[1] - eye[1]

    def get_attack_target(self):
        player = self.client.client_player
        if player is None:
            return None
        return pick_entity(player, self.client_world,
                           self.client_world.iter_entities(), self.get_attack_direction())

    def get_hovered_entity(self, *, include_non_attackable=False):
        player = self.client.client_player
        if player is None:
            return None
        mouse_x, mouse_y = self.get_mouse_world_position()
        player_center_x = player.x + player.width * 0.5
        player_center_y = player.y + player.height * 0.5
        reach_sq = max(0.0, float(player.interact_range)) ** 2
        candidates = []
        for entity in self.client_world.iter_entities():
            if getattr(entity, "health", 0) <= 0:
                continue
            if not (include_non_attackable or getattr(entity, "attackable", True)):
                continue
            if int(getattr(entity, "z", 0)) != int(getattr(player, "z", 0)):
                continue
            if not (
                entity.x <= mouse_x <= entity.x + entity.width
                and entity.y <= mouse_y <= entity.y + entity.height
            ):
                continue
            nearest_x = min(max(player_center_x, entity.x), entity.x + entity.width)
            nearest_y = min(max(player_center_y, entity.y), entity.y + entity.height)
            distance_sq = (nearest_x - player_center_x) ** 2 + (
                nearest_y - player_center_y
            ) ** 2
            if distance_sq <= reach_sq:
                candidates.append((distance_sq, entity))
        if not candidates:
            return None
        return min(candidates, key=lambda item: item[0])[1]

    def get_hovered_block_position(self) -> tuple[int | None, int | None]:
        """Update the projected cursor position and its block target."""
        cursor = self.get_mouse_world_position()
        player = self.client.client_player
        player_screen_x, player_screen_y = self.camera.get_player_screen_center(
            (self.SCREEN_WIDTH, self.SCREEN_HEIGHT), self.block_size
        )
        distance = _math.hypot(
            self._world_mouse_x - player_screen_x,
            self._world_mouse_y - player_screen_y,
        ) / self.block_size
        self.hovered_block = None
        self.hovered_cursor = None
        if distance > player.block_interaction_range:
            self.choosing_position = (None, None)
            return self.choosing_position

        x, y = map(_math.floor, cursor)
        self.choosing_position = (x, y)
        picked = pick_hovered_block(self.client_world, cursor, player.fore_place)
        if picked is not None:
            self.hovered_block = picked[0]
            self.hovered_cursor = cursor
        return self.choosing_position

    def get_placement_context(self, target, player=None) -> PlacementContext | None:
        location = getattr(target, "location", None)
        player = player or self.client.client_player
        if location is None or player is None:
            return None
        cursor = getattr(self, "hovered_cursor", None) or self.get_mouse_world_position()
        return block_placement_context(
            target, (location.x, location.y, location.z), player, cursor, player.fore_place
        )

    def draw_hovered_block_outline(self) -> None:
        """Draw the outline of the same shape used for picking."""
        x, y = self.get_hovered_block_position()
        block = self.hovered_block
        if block is None:
            return
        shape = block.get_selection_box()

        def project(point):
            return self.trans_world_location((x + point[0], y + point[1]))

        if self.client.client_player.fore_place:
            left, top = project((shape.min_x, shape.max_y))
            right, bottom = project((shape.max_x, shape.min_y))
            left, top, right, bottom = map(round, (left, top, right, bottom))
            tint = pygame.Surface(
                (max(1, right - left), max(1, bottom - top)), pygame.SRCALPHA
            )
            for box in shape:
                x0, y0 = map(round, project((box.min_x, box.max_y)))
                x1, y1 = map(round, project((box.max_x, box.min_y)))
                rect = pygame.Rect(
                    x0 - left, y0 - top, max(1, x1 - x0), max(1, y1 - y0)
                )
                tint.fill((255, 255, 255, 20), rect)
            self.screen.blit(tint, (left, top))

        if block.block_id in ("air", "water"):
            left, top = project((0, 1))
            outline = pygame.Rect(left, top, self.block_size, self.block_size)
            draw_dashed_rect(
                self.screen, (0, 0, 0), outline, dash_length=8, gap_length=4, width=1
            )
            return

        for start, end in shape.outline_segments():
            pygame.draw.line(self.screen, (0, 0, 0), project(start), project(end))

    def _structure_screen_rect(
        self, bounds: tuple[int, int, int, int]
    ) -> pygame.Rect:
        x_min, y_min, x_max, y_max = bounds
        left, top = self.trans_world_location((x_min, y_max + 1))
        right, bottom = self.trans_world_location((x_max + 1, y_min))
        return pygame.Rect(
            round(left),
            round(top),
            max(1, round(right - left)),
            max(1, round(bottom - top)),
        )

    def draw_structure_build_overlay(self) -> None:
        """Draw air/structure-void tint below real block sprites."""
        if not getattr(self.client, "structure_build_mode", False):
            return
        bounds = getattr(self.client, "structure_bounds", None)
        drag_start = self.client.game_manager.structure_drag_start
        drag_end = self.client.game_manager.structure_drag_end
        all_bounds = []
        if bounds is not None:
            all_bounds.append(tuple(bounds))
        if drag_start is not None and drag_end is not None:
            all_bounds.append(
                (
                    min(drag_start[0], drag_end[0]),
                    min(drag_start[1], drag_end[1]),
                    max(drag_start[0], drag_end[0]),
                    max(drag_start[1], drag_end[1]),
                )
            )
        if not all_bounds:
            return

        overlay = self.create_surface((self.SCREEN_WIDTH, self.SCREEN_HEIGHT), alpha=True)
        self.fill_surface(overlay, (0, 0, 0, 0))
        active_z = 0 if self.client.client_player.fore_place else 1
        void_cells = getattr(self.client, "structure_void_cells", set())
        if bounds is not None:
            x_min, y_min, x_max, y_max = bounds
            half_w = self.SCREEN_WIDTH / max(1, self.block_size) / 2
            half_h = self.SCREEN_HEIGHT / max(1, self.block_size) / 2
            x_min = max(x_min, _math.floor(self.camera.x + 0.5 - half_w) - 1)
            x_max = min(x_max, _math.ceil(self.camera.x + 0.5 + half_w) + 1)
            y_min = max(y_min, _math.floor(self.camera.y - 0.5 - half_h) - 1)
            y_max = min(y_max, _math.ceil(self.camera.y - 0.5 + half_h) + 1)
            for x in range(x_min, x_max + 1):
                for y in range(y_min, y_max + 1):
                    cell = self._structure_screen_rect((x, y, x, y))
                    if not cell.colliderect(overlay.get_rect()):
                        continue
                    color = (
                        (218, 184, 255, 74)
                        if (x, y, active_z) in void_cells
                        else (178, 226, 255, 48)
                    )
                    pygame.draw.rect(overlay, color, cell)

        if drag_start is not None and drag_end is not None:
            drag_bounds = all_bounds[-1]
            color = (
                (218, 184, 255, 90)
                if self.client.game_manager.structure_drag_kind == "structure_void"
                else (178, 226, 255, 75)
            )
            pygame.draw.rect(overlay, color, self._structure_screen_rect(drag_bounds))
        self.blit(overlay, (0, 0))

    def draw_structure_build_outline(self) -> None:
        if not getattr(self.client, "structure_build_mode", False):
            return
        active_layer = (
            "Foreground (z=0)" if self.client.client_player.fore_place else "Background (z=1)"
        )
        self.render_text(
            f"Structure Build | {active_layer} | Air: cyan | Void: purple",
            (12, 64),
            (225, 240, 255),
            max(14, min(20, round(self.SCREEN_HEIGHT * 0.022))),
            shadow=True,
        )
        self.render_text(
            "Empty hand: MMB toggle | X1+MMB drag Void | X2+MMB drag Air",
            (12, 88),
            (190, 215, 230),
            max(12, min(17, round(self.SCREEN_HEIGHT * 0.019))),
            shadow=True,
        )
        bounds = getattr(self.client, "structure_bounds", None)
        if bounds is not None:
            pygame.draw.rect(
                self.screen,
                (205, 235, 255),
                self._structure_screen_rect(tuple(bounds)),
                max(1, round(self.block_size / 16)),
            )
        start = self.client.game_manager.structure_drag_start
        end = self.client.game_manager.structure_drag_end
        if start is not None and end is not None:
            drag_bounds = (
                min(start[0], end[0]),
                min(start[1], end[1]),
                max(start[0], end[0]),
                max(start[1], end[1]),
            )
            pygame.draw.rect(
                self.screen,
                (235, 205, 255)
                if self.client.game_manager.structure_drag_kind == "structure_void"
                else (205, 240, 255),
                self._structure_screen_rect(drag_bounds),
                2,
            )

    def draw_destroy_progress(self) -> None:
        states = self.client_world.iter_break_progress()

        targets: dict[tuple[int, int, int], float] = {}
        for state in states:
            progress = max(0.0, min(1.0, float(state.get("progress", 0.0))))
            if progress <= 0.0:
                continue
            target = (int(state["x"]), int(state["y"]), int(state["z"]))
            targets[target] = max(progress, targets.get(target, 0.0))

        for (x, y, _z), progress in targets.items():
            stage = min(9, max(0, int(progress * 10)))
            texture = self.client.resources_manager.get_texture_img(
                f"blocks.destroy_stage_{stage}", gta=True
            )
            if texture is None:
                continue
            texture = pygame.transform.scale(
                texture, (self.block_size, self.block_size)
            )
            sx = (x - self.camera.x - 0.5) * self.block_size + self.SCREEN_WIDTH // 2
            sy = self.SCREEN_HEIGHT - (
                ((y + 1) - self.camera.y + 0.5) * self.block_size
                + self.SCREEN_HEIGHT // 2
            )
            self.blit(texture, (round(sx), round(sy)))

    # ===================== 调试 =====================

    def debug_mode(self) -> None:
        """切换调试模式（显示方块光照值）。"""
        self.debug = not self.debug

    def hitbox_mode(self) -> None:
        """切换实体判定框显示（对应 Minecraft Java 版 F3+B）。"""
        self.show_entity_hitboxes = not getattr(self, "show_entity_hitboxes", False)
        state = "已显示" if self.show_entity_hitboxes else "已隐藏"
        self.client.add_chat_message(f"实体判定框：{state}", (255, 255, 255))

    def draw_biome_debug_overlay(self) -> None:
        block_size = self.block_size
        if block_size <= 0:
            return

        x_blocks = _math.ceil(self.SCREEN_WIDTH / block_size)
        y_blocks = _math.ceil(self.SCREEN_HEIGHT / block_size)
        x_start = int(self.camera.x - x_blocks // 2 - 1)
        x_end = int(self.camera.x + x_blocks // 2 + 2)
        y_start = int(self.camera.y - y_blocks // 2 - 1)
        y_end = int(self.camera.y + y_blocks // 2 + 2)

        overlay = pygame.Surface(
            (self.SCREEN_WIDTH, self.SCREEN_HEIGHT), pygame.SRCALPHA
        )
        get_biome = self.client_world.get_biome
        for x in range(x_start, x_end + 1):
            for y in range(y_start, y_end + 1):
                biome_id = get_biome(x, y)
                if not biome_id or biome_id == "void":
                    continue
                color = self._biome_debug_color(biome_id)
                sx = (x - self.camera.x - 0.5) * block_size + self.SCREEN_WIDTH // 2
                sy = self.SCREEN_HEIGHT - (
                    ((y + 1) - self.camera.y + 0.5) * block_size
                    + self.SCREEN_HEIGHT // 2
                )
                pygame.draw.rect(
                    overlay, (*color, 58), (sx, sy, block_size, block_size)
                )
                pygame.draw.rect(
                    overlay, (*color, 105), (sx, sy, block_size, block_size), 1
                )

        self.screen.blit(overlay, (0, 0))
        self.draw_biome_hover_tooltip()

    def draw_biome_hover_tooltip(self) -> None:
        mouse_x, mouse_y = pygame.mouse.get_pos()
        world_x, world_y = self.get_mouse_world_position()
        block_x = _math.floor(world_x)
        block_y = _math.floor(world_y)
        biome_id = self.client_world.get_biome(block_x, block_y)
        if not biome_id:
            return

        biome = get_biome_by_id(biome_id)
        color = self._biome_debug_color(biome_id)
        text_lines = [
            f"Biome: {biome.name}",
            f"ID: {biome_id}",
            f"Block at {block_x}, {block_y}: {self.client_world.get_block(block_x, block_y, 0).block_id}",
        ]
        font_size = 18
        font = self.get_font(font_size)
        padding = 8
        line_gap = 2
        text_w = max(font.size(line)[0] for line in text_lines)
        text_h = len(text_lines) * font_size + (len(text_lines) - 1) * line_gap
        width = text_w + padding * 2 + 18
        height = text_h + padding * 2
        x = min(mouse_x + 14, self.SCREEN_WIDTH - width - 4)
        y = min(mouse_y + 14, self.SCREEN_HEIGHT - height - 4)
        rect = pygame.Rect(x, y, width, height)

        panel = pygame.Surface(rect.size, pygame.SRCALPHA)
        panel.fill((18, 18, 18, 215))
        pygame.draw.rect(panel, (*color, 255), (0, 0, 6, rect.height))
        pygame.draw.rect(panel, (255, 255, 255, 90), panel.get_rect(), 1)
        self.screen.blit(panel, rect.topleft)
        for index, line in enumerate(text_lines):
            text = font.render(line, True, (245, 245, 245))
            self.screen.blit(
                text, (x + padding + 12, y + padding + index * (font_size + line_gap))
            )

    def _biome_debug_color(self, biome_id: str) -> tuple[int, int, int]:
        palette = {
            "plains": (105, 181, 75),
            "sunflower_plains": (232, 202, 72),
            "meadow": (142, 202, 97),
            "forest": (47, 130, 59),
            "flower_forest": (238, 91, 166),
            "birch_forest": (126, 184, 82),
            "old_growth_birch_forest": (104, 158, 72),
            "dark_forest": (30, 82, 46),
            "taiga": (58, 126, 99),
            "snowy_taiga": (145, 194, 198),
            "snowy_plains": (220, 236, 245),
            "ice_spikes": (175, 221, 244),
            "grove": (128, 177, 176),
            "river": (55, 121, 220),
            "frozen_river": (142, 205, 240),
            "ocean": (44, 91, 183),
            "deep_ocean": (28, 59, 139),
            "frozen_ocean": (104, 177, 226),
            "deep_frozen_ocean": (77, 145, 203),
            "desert": (226, 196, 100),
            "savanna": (179, 168, 74),
            "jungle": (32, 150, 55),
            "sparse_jungle": (69, 165, 73),
            "bamboo_jungle": (40, 184, 74),
            "swamp": (83, 112, 73),
            "mangrove_swamp": (68, 96, 74),
        }
        if biome_id in palette:
            return palette[biome_id]
        if biome_id in self.biome_debug_colors:
            return self.biome_debug_colors[biome_id]
        h = abs(hash(biome_id))
        color = (
            70 + h % 150,
            70 + (h // 151) % 150,
            70 + (h // 22801) % 150,
        )
        self.biome_debug_colors[biome_id] = color
        return color

    # ===================== 文本与字体 =====================

    def get_font(self, size: int, bold: bool = False) -> pygame.font.Font:
        """获取指定大小的字体（带缓存）。

        :param size: 字体大小（像素）
        :param bold: 是否使用粗体

        :return: pygame.font.Font 实例

        """
        cache_key = (size, True) if bold else size
        if cache_key in self.font_cache:
            return self.font_cache[cache_key]
        font = pygame.font.Font(self.font_path, size)
        font.set_bold(bold)
        self.font_cache[cache_key] = font
        return font

    def _render_text_surface(
        self, font, text: str, color, fallback_color=(255, 255, 255)
    ):
        try:
            normalized_color = normalize_text_color(color)
        except (TypeError, ValueError):
            normalized_color = normalize_text_color(fallback_color)

        cache = getattr(self, "_colored_text_surface_cache", None)
        if cache is None:
            cache = OrderedDict()
            self._colored_text_surface_cache = cache
        cache_key = (id(font), text, normalized_color)
        cached = cache.get(cache_key)
        if cached is not None:
            cache.move_to_end(cache_key)
            return cached

        if is_gradient_text_color(normalized_color):
            mask = font.render(text, True, (255, 255, 255))
            width, height = mask.get_size()
            text_surface = pygame.Surface((width, height), pygame.SRCALPHA)
            denominator = max(1, width - 1)
            for x in range(width):
                text_surface.fill(
                    (*gradient_text_color_at(normalized_color, x / denominator), 255),
                    (x, 0, 1, height),
                )
            text_surface.blit(mask, (0, 0), special_flags=pygame.BLEND_RGBA_MULT)
        else:
            text_surface = font.render(text, True, normalized_color)

        cache[cache_key] = text_surface
        if len(cache) > 512:
            cache.popitem(last=False)
        return text_surface

    def render_text(
        self,
        text: str | Text,
        pos: tuple[float, float],
        color: tuple[int, int, int] = (255, 255, 255),
        font_size: int = 36,
        shadow: bool = False,
        shadow_strength=0.4,
        glow: bool = False,
        clip_rect=None,
        bold: bool = False,
        alpha: int = 255,
    ) -> None:
        """在屏幕上渲染文本。

        :param text: 文本内容；传入 Text 时会逐段应用颜色和粗体样式
        :param pos: 位置 (x, y)
        :param color: TextColor、RGB、十六进制颜色，或由这些颜色组成的渐变元组
        :param font_size: 字体大小
        :param shadow: 是否绘制阴影
        :param shadow_strength: 阴影亮度
        :param glow: 是否添加发光效果
        :param bold: 普通字符串是否使用粗体；传入 Text 时作为全局粗体开关
        :param alpha: 整体透明度（0-255）

        """
        old_clip = None
        if clip_rect is not None:
            old_clip = self.screen.get_clip()
            self.screen.set_clip(old_clip.clip(clip_rect))

        if isinstance(text, Text):
            segments = text.text
        else:
            segments = ({"text": str(text), "color": color, "bold": bold},)

        cursor_x = pos[0]
        alpha = max(0, min(255, int(alpha)))
        for segment in segments:
            segment_text = str(segment.get("text", ""))
            segment_color = segment.get("color", color)
            segment_bold = bold or bool(segment.get("bold", False))
            font = self.get_font(font_size, segment_bold)
            text_surface = self._render_text_surface(
                font, segment_text, segment_color, color
            )

            if shadow:
                # 阴影：深色版本偏移绘制在文本下方
                try:
                    shadow_color = darken_text_color(segment_color, shadow_strength)
                except (TypeError, ValueError):
                    shadow_color = darken_text_color(color, shadow_strength)
                shadow_surface = self._render_text_surface(
                    font, segment_text, shadow_color
                )
                if alpha < 255:
                    shadow_surface = shadow_surface.copy()
                    shadow_surface.set_alpha(alpha)
                self.screen.blit(
                    shadow_surface,
                    (cursor_x + font_size / 8, pos[1] + font_size / 8),
                )
            if alpha < 255:
                text_surface = text_surface.copy()
                text_surface.set_alpha(alpha)
            self.screen.blit(text_surface, (cursor_x, pos[1]))
            cursor_x += text_surface.get_width()

        if old_clip is not None:
            self.screen.set_clip(old_clip)
