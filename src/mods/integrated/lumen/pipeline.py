"""Render-stage orchestration, live controls, and bounded frame-local resources."""

from collections import deque
import logging
from queue import SimpleQueue
from time import perf_counter

import pygame
from src.client.render.extensions import RenderBackendError

from .landscape import Landscape
from .frame_lighting import FrameLighting
from .materials import RockMaterials
from .weather import PixelRain, WeatherMotion, RainRainbow
from .fluids import WaterAnimation
from .atmosphere import sky_state
from .settings import DEFAULTS, PRESETS, NUMERIC_RANGES, numeric_value, read, write


class Lumen:
    def __init__(self, settings_path, translate=lambda key, *args: key):
        self.settings_path = settings_path
        self.translate = translate
        self.message = translate("lumen.toast.enabled")
        self.message_until = perf_counter() + 9
        try:
            self.settings = read(settings_path)
            if not settings_path.exists():
                write(settings_path, self.settings)
        except (OSError, ValueError, TypeError):
            logging.exception("Lumen: invalid preferences; using defaults")
            self.settings = dict(DEFAULTS)
        self.landscape = Landscape()
        self.lighting = FrameLighting()
        self.materials = RockMaterials()
        self.material_render = None
        self.material_seed_key = self.material_seed = None
        self.rain = PixelRain()
        self.weather_motion = WeatherMotion()
        self.rainbow = RainRainbow()
        self.rainbow_strength = 0.0
        self.water_animation = WaterAnimation()
        self.panel = False
        self.grade = None
        self.grade_key = None
        self.world_id = None
        self.seconds = 0.0
        self.costs = {}
        self.frame_samples = deque(maxlen=120)
        self.last_frame = None
        self.rows = []
        self.panel_rect = pygame.Rect(0, 0, 0, 0)
        self.requests = SimpleQueue()
        self.gpu = None

    @property
    def preset(self):
        return PRESETS[self.settings["quality"]]

    def release(self, render=None):
        self.materials.clear()
        self.rain.clear()
        self.water_animation.clear()
        if self.gpu is not None:
            self.gpu.release()
            self.gpu = None
        self.invalidate()
        if render is None:
            self.landscape.close()

    def requirements(self, render):
        if not self.active or not render.client.in_game:
            return False
        if self.gpu is None:
            if render.shader_mode == "off":
                raise RenderBackendError("Lumen requires GPU OpenGL compositing. Enable shaders and restart PyCraft2D.")
            for attempt in range(2):
                try:
                    if attempt or render._status_effect_shader is None or render._shader_is_offscreen:
                        render._shader_failed = False
                        render._configure_display(render.screen.get_size(), use_shader=True)
                    if render._status_effect_shader is None or render._shader_is_offscreen:
                        raise RuntimeError("SDL could not create a native OpenGL display")
                    from .gpu import Compositor
                    self.gpu = Compositor(render)
                    logging.info("Lumen native GPU compositor: %s", self.gpu.ctx.info.get("GL_RENDERER"))
                    break
                except Exception as error:
                    if attempt:
                        raise RenderBackendError("Lumen could not initialize GPU OpenGL compositing after two attempts.") from error
                    logging.warning("Lumen: retrying GPU initialization: %s", error)
        return True

    def sky(self, render):
        if not self.active:
            return False
        if self.gpu is None:
            self.requirements(render)
        render.update_day_time()
        environment = render.client_world.environment
        if environment == 1:
            render._weather_intensity = render._thunder_intensity = 0.0
            render._lightning_frame_active = False
        else:
            render.update_weather()
        render.current_sky_state = sky_state(render)
        render.current_sky_state["defer_block_light"] = environment == 0 and not render.debug
        self.rainbow_strength = self.rainbow.update(render, pygame.time.get_ticks()/1000)
        self.gpu.shafts_active = (self.settings["volumetric_light"] and self.settings["shaft_strength"] > 0
                                  and environment == 0 and render.current_sky_state["lumen_weather"] < .99)
        self.gpu.occluders = None
        self.gpu.occluder_rect = pygame.Rect(0, 0, 0, 0)
        self.gpu.foreground.fill((0, 0, 0, 0))
        self.gpu.batch_hit = False
        self.gpu.batch_checked = False
        self.gpu.sections = []
        render._set_draw_surface(self.gpu.foreground)
        return True

    def block_batch(self, render, batch_key):
        """Reuse a wholly static visible set until a render dependency changes."""
        gpu = self.gpu
        if gpu is None or not self.active:
            return False
        previous = gpu.batch_key
        gpu.batch_checked = True
        gpu.batch_key = batch_key
        gpu.batch_hit = False
        if previous != batch_key or not gpu.static_batch or render.debug:
            gpu.static_batch = None
            return False
        # Section bounds are stored in world space. Reproject from the current
        # camera to avoid accumulating fractional deltas on long traversals.
        gpu.batch_hit = True
        dx, dy = render.trans_world_location((0, 0))
        gpu.sections = [(surface, (dx+sx, dy+sy), bounds, key)
                        for surface, sx, sy, bounds, key in gpu.static_batch]
        return True

    def block_section(self, render, surface, destination, bounds, key):
        if self.gpu is None or not self.active:
            return False
        if bounds is None or bounds:
            self.gpu.sections.append((surface, destination, bounds, key))
        return True

    def precipitation(self, render, kind, x, clip):
        if self.active:
            if self.gpu is not None and kind == "rain":
                return True
            return self.rain.draw_column(render, kind, x, clip)
        return False

    def block_texture(self, render, block, texture, x, y, z):
        self.material_render = render
        if self.active and self.gpu is not None and not render.debug and block.block_id in ("water", "sea_lantern", "prismarine"):
            return self.water_animation.texture(render, block, texture, x, y, z)
        if not self.active or block.block_id != "netherrack":
            return None
        from .scenery_world import resolve_seed
        key = (id(render.client_world), getattr(render.client_world, "seed", None),
               self.settings.get("world_seed"))
        if key != self.material_seed_key:
            self.material_seed, _ = resolve_seed(render.client, self.settings.get("world_seed"))
            self.material_seed_key = key
        return self.materials.netherrack(texture, x or 0, y or 0, self.material_seed, z)

    def pre_terrain(self, render, background_entities):
        if self.gpu is not None and self.active:
            if render.client.structure_build_mode or len(render.extensions._stages["background"]) > 1:
                self.gpu.save_underlay()
            else:
                # Entity bounds are already known: never scan a full empty
                # RGBA window just to discover there is no background content.
                bounds = pygame.Rect(0,0,0,0)
                for entity in background_entities:
                    sx,sy = render.trans_world_location((entity.x,entity.y))
                    pad = render.block_size*2
                    rect = pygame.Rect(round(sx-pad),round(sy-entity.height*render.block_size-pad),
                                       round(entity.width*render.block_size+pad*2),
                                       round(entity.height*render.block_size+pad*2))
                    bounds = bounds.union(rect) if bounds else rect
                self.gpu.save_underlay(bounds.clip(self.gpu.foreground.get_rect()))

    def block_animation(self, render, sx, sy, version, paths, intervals):
        if self.active and self.gpu is not None:
            return self.water_animation.animation(render,sx,sy,version,paths,intervals)

    def block_precompose(self, render, front, back, size, x, y):
        if self.active and self.gpu is not None and not render.debug:
            return self.water_animation.precompose(render,front,back,size,x,y)

    def occluders(self, render):
        if self.active and self.gpu is not None and self.gpu.shafts_active:
            if (not render._block_render_wrote_to_surface and not render._entity_render_may_have_written
                    and render.weather_intensity <= .01 and not render.debug
                    and not render.client.structure_build_mode and len(render.extensions._stages["terrain"]) == 1):
                return
            self.gpu.save_occluders()

    def player_occluder(self, render, before):
        if self.active and self.gpu is not None and self.gpu.shafts_active and self.settings["player_occlusion"]:
            self.gpu.player_occluder(render,before)

    def transform(self, render):
        if self.gpu is not None and self.active:
            render._update_bow_view_zoom()
            return True
        return False

    def composite(self, render, strengths):
        if self.gpu is None or not self.active or not render.client.in_game:
            return False
        try:
            start = perf_counter()
            self.gpu.present(render, self, strengths)
            self._record("world", start)
            return True
        except Exception as error:
            self.release()
            raise RenderBackendError("Lumen GPU compositing failed.") from error

    def capture(self, render):
        if self.gpu is not None and self.active and render.client.in_game:
            try:
                return self.gpu.present(render, self, render._status_effect_strengths(), capture=True,
                                        include_gui=getattr(render,"_capture_include_gui",True))
            except Exception as error:
                raise RenderBackendError("Lumen GPU capture failed.") from error

    def request(self, action, value=None):
        # GUI input runs on the simulation thread; resource changes must run
        # on the render thread, including when configured at the main menu.
        self.requests.put((action, value))

    def _drain_requests(self):
        pending_values = False
        while not self.requests.empty():
            action, value = self.requests.get_nowait()
            if action != "value" and pending_values:
                self.save()
                pending_values = False
            if action == "quality":
                self.change_quality(value)
            elif action == "toggle":
                self._toggle(value)
            elif action == "reload":
                self.reload()
            elif action == "reset":
                self.settings = dict(DEFAULTS)
                self.invalidate()
                self.save()
            elif action == "value":
                key, number = value
                if key in NUMERIC_RANGES:
                    self.settings = {**self.settings, key: numeric_value(key, number)}
                    pending_values = True
            elif action == "shaft_style":
                self.settings = {**self.settings, "shaft_style": "voxel" if self.settings["shaft_style"] == "smooth" else "smooth"}
                self.save()
            elif action == "cloud_style":
                self.settings = {**self.settings, "cloud_style": "voxel" if self.settings["cloud_style"] == "reference" else "reference"}
                self.save()
            elif action == "seed":
                self.settings = {**self.settings, "world_seed": value.strip() or None}
                self.landscape.close()
                self.invalidate()
                self.save()

        if pending_values:
            self.save()

    @property
    def active(self):
        return self.settings["quality"] != "off"

    def invalidate(self):
        if self.material_render is not None:
            self.material_render.extensions.invalidate_materials()
        self.landscape.scene_key = None
        self.lighting.clear()
        self.grade = None
        self.grade_key = None

    def toast(self, key, *args):
        self.message = self.translate("lumen.toast." + key, *args)
        self.message_until = perf_counter() + 4

    def save(self):
        try:
            write(self.settings_path, self.settings)
        except OSError as error:
            logging.warning("Lumen: cannot save settings: %s", error)
            self.toast("saveFailed")

    def change_quality(self, quality=None):
        names = tuple(PRESETS)
        was_active = self.active
        quality = quality or names[(names.index(self.settings["quality"]) + 1) % len(names)]
        self.settings = {**self.settings, "quality": quality}
        if was_active != self.active:
            self.invalidate()
        if not self.active and self.gpu is not None:
            self.release()
        self.toast("quality", self.translate("lumen.quality." + self.settings["quality"]))
        self.save()

    def reload(self):
        try:
            settings = read(self.settings_path)
        except (OSError, ValueError, TypeError) as error:
            self.toast("reloadFailed")
            logging.warning("Lumen settings reload failed: %s", error)
            return
        self.settings = settings
        self.invalidate()
        self.toast("reloaded")

    def events(self, render, events):
        self._drain_requests()

    def _record(self, name, start):
        elapsed = (perf_counter() - start) * 1000
        self.costs[name] = self.costs.get(name, elapsed) * 0.9 + elapsed * 0.1

    def background(self, render):
        now = perf_counter()
        if self.last_frame is not None:
            self.frame_samples.append(now - self.last_frame)
        self.last_frame = now
        self.seconds = pygame.time.get_ticks() / 1000
        identity = (id(render.client_world), render.client_world.environment)
        if identity != self.world_id:
            self.invalidate()
            self.world_id = identity
        if not self.active:
            return
        self.landscape.draw(render, self.settings, self.preset, self.seconds, gpu=True, compositor=self.gpu)
        self._record("background", now)

    def terrain(self, render):
        if not self.active:
            return
        start = perf_counter()
        gpu = self.gpu
        if not gpu.batch_hit:
            gpu.static_batch = None
            if (not render._block_render_wrote_to_surface and gpu.batch_checked
                    and all(not key[5] for _, _, _, key in gpu.sections)):
                dx, dy = render.trans_world_location((0, 0))
                gpu.static_batch = [(surface, round(x-dx), round(y-dy), bounds, key)
                                    for surface, (x,y), bounds, key in gpu.sections]
        self.lighting.prepare(render, self.settings, self.preset, gpu=True)
        self._record("terrain", start)

    def world(self, render):
        pass

    def _toggle(self, name):
        if name in ("bloom", "shadows"):
            self.settings[name] = 0.0 if self.settings[name] else DEFAULTS[name]
        else:
            self.settings[name] = not self.settings[name]
        self.save()

    def overlay(self, render):
        pass
