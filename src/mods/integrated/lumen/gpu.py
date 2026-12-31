"""Bounded native GL atmosphere/occlusion/scattering passes; no frame readback."""

from pathlib import Path
from collections import OrderedDict
from time import perf_counter_ns

import numpy as np
import pygame

from .scenery_world import CEILING
from .settings import BUDGETS
from .fluids import PATHS


VERTEX = """#version 330
in vec2 position;
out vec2 uv;
void main() { uv = position * 0.5 + 0.5; gl_Position = vec4(position, 0.0, 1.0); }
"""


def _occupied(values, axis, mask):
    # Alpha is the high byte on SDL BGRA surfaces. Unsigned maximum then
    # tests the entire row with SIMD, without allocating an alpha plane.
    reduction = np.maximum if mask == 0xff000000 else np.bitwise_or
    return np.flatnonzero(reduction.reduce(values, axis=axis) & np.uint32(mask))


def alpha_bounds(surface):
    pixels = pygame.surfarray.pixels2d(surface).view(np.uint32)
    mask = surface.get_masks()[3]
    rows = _occupied(pixels, 0, mask)
    if not rows.size:
        return pygame.Rect(0, 0, 0, 0)
    columns = _occupied(pixels[:, rows[0]:rows[-1]+1], 1, mask)
    return pygame.Rect(int(columns[0]), int(rows[0]), int(columns[-1]-columns[0]+1),
                       int(rows[-1]-rows[0]+1))


class Compositor:
    def __init__(self, render):
        import moderngl
        import struct

        self.ctx = render._status_effect_shader.ctx
        renderer = self.ctx.info.get("GL_RENDERER", "")
        if any(name in renderer.lower() for name in ("llvmpipe", "softpipe", "swiftshader", "gdi generic", "basic render driver", "software rasterizer")):
            raise RuntimeError(f"OpenGL is using a software renderer ({renderer})")
        self.size = render.screen.get_size()
        self.foreground = pygame.Surface(self.size, pygame.SRCALPHA, 32)
        self.textures = {}
        self.upload_buffers = {}
        self.uploaded_atlas = None
        self.uploaded_scenery = None
        self.scenery_identity = None
        self.scenery_tiles = OrderedDict()
        self.scenery_layers = []
        self.scenery_layer_keys = [None] * 4
        self.scenery_fbo = self.scenery_target = None
        self.scenery_bytes = 0
        self.scenery_program = self.scenery_vao = None
        self.scenery_mix_program = self.scenery_mix_vao = None
        self.uploaded_gui = {}
        self.gui_rect = (0, 0, 0, 0)
        self.batch_key = self.static_batch = None
        self.batch_hit = False
        self.sections = []
        self.section_cache = OrderedDict()
        self.section_bytes = 0
        import math
        sw,sh,bs = render.BLOCK_SECTION_WIDTH,render.BLOCK_SECTION_HEIGHT,render.block_size
        working_set = (math.ceil(self.size[0]/(sw*bs))+2)*(math.ceil(self.size[1]/(sh*bs))+2)*(sw*bs)*(sh*bs)*4
        self.section_limit = max(48*1024*1024,min(192*1024*1024,working_set))
        self.block_program = self.block_vao = self.block_target = None
        self.block_sampler = None
        self.drawn_sections = None
        self.atmosphere_program = self.shaft_program = None
        self.atmosphere_vao = self.shaft_vao = None
        self.atmosphere_target = self.shaft_target = None
        self.atmosphere_fbo = self.shaft_fbo = None
        self.occlusion_program = self.occlusion_vao = self.occlusion_target = self.occlusion_fbo = None
        self.water_target = self.corner_target = self.bloom = None
        self.fluid_target = None
        self.fog_target = None
        self.fog_seed = None
        self.fog_shapes = self.fog_motions = ()
        self.fluid_identity = None
        self.occluders = None
        self.occluder_rect = pygame.Rect(0, 0, 0, 0)
        self.shafts_active = False
        self.player_surface = None
        self.cloud_seed = None
        self.underlay_rect = (0, 0, 0, 0)
        self.framebuffer = None
        self.program = self.buffer = self.vao = None
        try:
            self.program = self.ctx.program(vertex_shader=VERTEX,
                                           fragment_shader=Path(__file__).with_name("lumen.frag").read_text(encoding="utf-8"))
            self.buffer = self.ctx.buffer(struct.pack("8f", -1, -1, 1, -1, -1, 1, 1, 1))
            self.vao = self.ctx.vertex_array(self.program, [(self.buffer, "2f", "position")])
            for unit, name in enumerate(("terrainTexture", "sceneryTexture", "shadowTexture", "bloomTexture", "guiTexture", "blocksTexture")):
                self.program[name].value = unit
            for name, unit in (("atmosphereTexture", 6), ("shaftsTexture", 7), ("waterTexture", 11), ("accessTexture", 13), ("underlayTexture", 14), ("wetTexture", 15)):
                self.program[name].value = unit
            self.program["fluidFrames"].value = 8
            self.program["fogTexture"].value = 9
            from .bloom import Bloom
            self.bloom = Bloom(self.ctx, VERTEX, self.buffer)
            self.program["emitterTexture"].value = 10
            self.program["cornerTexture"].value = 12
            self.atmosphere_program = self.ctx.program(vertex_shader=VERTEX,
                fragment_shader=Path(__file__).with_name("atmosphere.frag").read_text(encoding="utf-8"))
            self.shaft_program = self.ctx.program(vertex_shader=VERTEX,
                fragment_shader=Path(__file__).with_name("shafts.frag").read_text(encoding="utf-8"))
            self.occlusion_program = self.ctx.program(vertex_shader=VERTEX,
                fragment_shader=Path(__file__).with_name("occlusion.frag").read_text(encoding="utf-8"))
            self.uniforms = tuple({name: stage[name] for name in stage} for stage in
                                  (self.program, self.atmosphere_program, self.shaft_program))
            for stage in self.uniforms:
                stage["resolution"].value = self.size
            self.occlusion_program["resolution"].value = self.size
            self.atmosphere_vao = self.ctx.vertex_array(self.atmosphere_program, [(self.buffer, "2f", "position")])
            self.shaft_vao = self.ctx.vertex_array(self.shaft_program, [(self.buffer, "2f", "position")])
            self.occlusion_vao = self.ctx.vertex_array(self.occlusion_program, [(self.buffer, "2f", "position")])
            for name, unit in (("sunTexture", 8), ("moonTexture", 9), ("cloudTexture", 10)):
                self.atmosphere_program[name].value = unit
            for name, unit in (("atmosphereTexture", 6), ("sceneryTexture", 1), ("blocksTexture", 5),
                               ("occluderTexture", 12), ("underlayTexture", 14)):
                self.occlusion_program[name].value = unit
            self.shaft_program["occlusionTexture"].value = 12
            for attr, divisor in (("atmosphere", 2), ("occlusion", 4)):
                size = tuple(max(1, (v + divisor - 1) // divisor) for v in self.size)
                texture = self.ctx.texture(size, 4 if attr == "atmosphere" else 1)
                texture.filter = (moderngl.NEAREST, moderngl.NEAREST) if attr == "atmosphere" else (moderngl.LINEAR, moderngl.LINEAR)
                texture.repeat_x = texture.repeat_y = False
                setattr(self, attr + "_target", texture)
                setattr(self, attr + "_fbo", self.ctx.framebuffer(color_attachments=[texture]))
            self.upload(8, render.sun_texture)
            moon = pygame.Surface((128, 64), pygame.SRCALPHA, 32)
            for phase, texture in enumerate(render.moon_phase_textures):
                moon.blit(texture, ((phase % 4) * 32, (phase // 4) * 32))
            self.upload(9, moon)
            self.block_program = self.ctx.program(vertex_shader="""#version 330
                in vec2 position; out vec2 uv; uniform vec4 rect; uniform vec2 resolution;
                void main() { vec2 q=position*.5+.5; uv=vec2(q.x,1-q.y);
                vec2 pixel=rect.xy+vec2(q.x,1-q.y)*rect.zw;
                gl_Position=vec4(pixel/resolution*vec2(2,-2)+vec2(-1,1),0,1); }
                """, fragment_shader="""#version 330
                in vec2 uv; out vec4 color; uniform sampler2D image;
                void main() { color=texture(image,uv); }
                """)
            self.block_vao = self.ctx.vertex_array(self.block_program, [(self.buffer, "2f", "position")])
            self.block_program["resolution"].value = self.size
            self.block_program["image"].value = 0
            self.block_target = self.ctx.texture(self.size, 4)
            self.block_target.repeat_x = self.block_target.repeat_y = False
            self.block_sampler = self.ctx.sampler(texture=self.block_target, filter=(moderngl.LINEAR, moderngl.LINEAR))
            self.blocks_framebuffer = self.ctx.framebuffer(color_attachments=[self.block_target])
            self.scenery_program = self.ctx.program(vertex_shader="""#version 330
                in vec2 position;
                uniform vec4 rect;
                uniform vec2 canvasSize;
                void main() {
                    vec2 pixel=rect.xy+(position*.5+.5)*rect.zw;
                    gl_Position=vec4(pixel/canvasSize*2-1,0,1);
                }
                """, fragment_shader=Path(__file__).with_name("scenery.frag").read_text(encoding="utf-8"))
            self.scenery_vao = self.ctx.vertex_array(self.scenery_program, [(self.buffer, "2f", "position")])
            self.scenery_program["materialTexture"].value = 0
            self.scenery_program["fieldsTexture"].value = 2
            self.scenery_program["ceiling"].value = CEILING
            self.scenery_mix_program = self.ctx.program(vertex_shader=VERTEX, fragment_shader="""#version 330
                out vec4 fragmentColor;
                uniform sampler2D layer0, layer1, layer2, layer3;
                ivec4 blendPixel(ivec4 back, vec4 sampleValue) {
                    ivec4 front=ivec4(round(sampleValue*255));
                    if(front.a==0) return back;
                    if(back.a==0 || front.a==255) return front;
                    ivec3 rgb=back.rgb+(((front.rgb-back.rgb)*front.a+front.rgb)>>8);
                    return ivec4(rgb,front.a+back.a-front.a*back.a/255);
                }
                void main() {
                    ivec2 p=ivec2(gl_FragCoord.xy);
                    ivec4 color=ivec4(0);
                    color=blendPixel(color,texelFetch(layer0,p,0));
                    color=blendPixel(color,texelFetch(layer1,p,0));
                    color=blendPixel(color,texelFetch(layer2,p,0));
                    color=blendPixel(color,texelFetch(layer3,p,0));
                    fragmentColor=vec4(color)/255;
                }
                """)
            self.scenery_mix_vao = self.ctx.vertex_array(self.scenery_mix_program, [(self.buffer, "2f", "position")])
            for index in range(4):
                self.scenery_mix_program[f"layer{index}"].value = index
        except BaseException:
            self.release()
            raise

    def upload(self, unit, surface, *, linear=False):
        import moderngl
        texture = self.textures.get(unit)
        if texture is None or texture.size != surface.get_size():
            if texture is not None:
                texture.release()
            texture = self.textures[unit] = self.ctx.texture(surface.get_size(), 4)
            texture.swizzle = "BGRA"
            texture.repeat_x = texture.repeat_y = False
            texture.filter = (moderngl.LINEAR, moderngl.LINEAR) if linear else (moderngl.NEAREST, moderngl.NEAREST)
        texture.write(surface.get_view("1"))

    def write_layer(self, unit, texture, data, size, viewport=None):
        # Orphan the staging buffer before each upload. The driver can keep
        # using the previous storage without blocking the render thread.
        if size < 131072:
            texture.write(data, viewport=viewport)
            return
        buffer = self.upload_buffers.get(unit)
        if buffer is None:
            buffer = self.upload_buffers[unit] = self.ctx.buffer(reserve=size, dynamic=True)
        else:
            buffer.orphan(size)
        buffer.write(data)
        texture.write(buffer, viewport=viewport)

    def update_gui(self, surface):
        # The FPS counter and hotbar are usually separated by an empty
        # screen. Keep them in independent native-resolution rectangles.
        import moderngl
        pixels = pygame.surfarray.pixels2d(surface).view(np.uint32)
        mask = surface.get_masks()[3]
        rows = _occupied(pixels, 0, mask)
        spans = []
        if rows.size:
            gaps = np.flatnonzero(np.diff(rows) > 24)
            for band in np.split(rows, gaps+1) if gaps.size < 8 else (rows,):
                y, end = int(band[0]), int(band[-1])+1
                cols = _occupied(pixels[:, y:end], 1, mask)
                spans.append((int(cols[0]), y, int(cols[-1]-cols[0]+1), end-y))
        del pixels
        texture = self.textures.get(4)
        if texture is None:
            texture = self.textures[4] = self.ctx.texture(self.size, 4)
            texture.swizzle = "BGRA"
            texture.filter = (moderngl.NEAREST, moderngl.NEAREST)
            texture.write(bytes(self.size[0]*self.size[1]*4))
        for rect in self.uploaded_gui.keys() - set(spans):
            texture.write(bytes(rect[2]*rect[3]*4), viewport=rect)
        current = {}
        for rect in spans:
            tile = surface if rect[2:] == self.size else surface.subsurface(rect).copy()
            data = tile.get_view("1").raw
            if data != self.uploaded_gui.get(rect):
                self.write_layer(4, texture, data, len(data), rect)
            current[rect] = data
        self.uploaded_gui = current
        self.gui_rect = (0, 0, *self.size) if spans else (0,0,0,0)

    def upload_layer(self, unit, surface, rect=None):
        """Upload the used pixels of an RGBA layer into stable texture storage."""
        import moderngl

        if rect is None:
            rect = alpha_bounds(surface)
        if rect:
            texture = self.textures.get(unit)
            if texture is None:
                texture = self.textures[unit] = self.ctx.texture(self.size, 4)
                texture.swizzle = "BGRA"
                texture.filter = (moderngl.NEAREST, moderngl.NEAREST)
            image = surface if rect == surface.get_rect() else surface.subsurface(rect).copy()
            self.write_layer(unit, texture, image.get_view("1"), rect.w*rect.h*4, (0, 0, rect.w, rect.h))
        return tuple(rect)

    def save_underlay(self, bounds=None):
        """Keep background entities behind the GPU's cached voxel sections."""
        rect = alpha_bounds(self.foreground) if bounds is None else bounds
        self.underlay_rect = self.upload_layer(14, self.foreground, rect)
        if rect:
            self.foreground.fill((0, 0, 0, 0), rect)

    def has_scenery_tile(self, identity, key):
        return identity == self.scenery_identity and key in self.scenery_tiles

    def draw_scenery(self, scene_key, size, plans):
        import moderngl

        if scene_key == self.uploaded_scenery:
            return
        identity = scene_key[0] if plans else scene_key
        if self.scenery_identity != identity:
            for image, fields in self.scenery_tiles.values():
                image.release()
                fields.release()
            self.scenery_tiles.clear()
            self.scenery_bytes = 0
            self.scenery_identity = identity
            self.scenery_layer_keys = [None] * 4
        if self.scenery_fbo is None or self.scenery_target.size != size:
            if self.scenery_fbo is not None:
                self.scenery_fbo.release()
                self.scenery_target.release()
                for image, fbo in self.scenery_layers:
                    fbo.release()
                    image.release()
            self.scenery_target = texture = self.ctx.texture(size, 4)
            texture.repeat_x = texture.repeat_y = False
            texture.filter = (moderngl.NEAREST, moderngl.NEAREST)
            self.scenery_fbo = self.ctx.framebuffer(color_attachments=[texture])
            self.scenery_layers = []
            self.scenery_layer_keys = [None] * 4
            for _ in range(4):
                layer = self.ctx.texture(size, 4)
                self.scenery_layers.append((layer, self.ctx.framebuffer(color_attachments=[layer])))
        old_texture = self.textures.pop(1, None)
        if old_texture is not None:
            old_texture.release()
        if not plans:
            self.scenery_fbo.clear(0, 0, 0, 0)
            self.uploaded_scenery = scene_key
            return

        program = self.scenery_program
        program["canvasSize"].value = size
        self.ctx.disable(moderngl.BLEND)
        for index, (_, fbo) in enumerate(self.scenery_layers):
            layer_key = scene_key[2][index] if index < len(plans) else ()
            if self.scenery_layer_keys[index] == layer_key:
                continue
            fbo.use()
            fbo.clear(0, 0, 0, 0)
            self.scenery_layer_keys[index] = layer_key
            if index >= len(plans):
                continue
            pixel, palette, tiles = plans[index]
            day, fog, lower, upper, nether, storm = palette
            program["tileSize"].value = pixel
            program["fog"].value = fog
            program["storm"].value = storm
            program["lowerFog"].value = lower
            program["upperFog"].value = upper
            program["light"].value = (.66,.36,.27) if nether else (.22+day*.78,.26+day*.74,.35+day*.65)
            for key, material, (x, y) in tiles:
                cached = self.scenery_tiles.get(key)
                if cached is None:
                    surface, data = material
                    image = self.ctx.texture(surface.get_size(), 4, data=surface.get_view("1"))
                    image.swizzle = "BGRA"
                    fields = self.ctx.texture((data.shape[1], data.shape[0]), 2, data=data, dtype="f4")
                    cached = self.scenery_tiles[key] = image, fields
                    self.scenery_bytes += image.width*image.height*4 + data.nbytes
                self.scenery_tiles.move_to_end(key)
                image, fields = cached
                if x + image.width <= 0 or x >= size[0] or y >= size[1]:
                    continue
                image.use(0)
                fields.use(2)
                program["rect"].value = (x, y, image.width, size[1] - y)
                self.scenery_vao.render(mode=moderngl.TRIANGLE_STRIP)
        visible = {key for _, _, tiles in plans for key, _, _ in tiles}
        for key in tuple(self.scenery_tiles):
            if self.scenery_bytes <= 48*1024*1024:
                break
            if key in visible:
                continue
            image, fields = self.scenery_tiles.pop(key)
            self.scenery_bytes -= image.width*image.height*4 + fields.width*fields.height*8
            image.release()
            fields.release()
        self.scenery_fbo.use()
        for index, (image, _) in enumerate(self.scenery_layers):
            image.use(index)
        self.scenery_mix_vao.render(mode=moderngl.TRIANGLE_STRIP)
        self.uploaded_scenery = scene_key

    def save_occluders(self):
        # Snapshot only entities drawn before particles and selection outlines.
        self.occluder_rect = alpha_bounds(self.foreground)
        self.occluders = self.foreground.subsurface(self.occluder_rect).copy() if self.occluder_rect else None

    def player_occluder(self, render, before):
        if before:
            if self.player_surface is None:
                self.player_surface = pygame.Surface(self.size,pygame.SRCALPHA,32)
            self.player_surface.fill((0,0,0,0))
            render._set_draw_surface(self.player_surface)
        else:
            render._set_draw_surface(self.foreground)
            player = alpha_bounds(self.player_surface)
            if player:
                self.foreground.blit(self.player_surface, player, player)
                rect = self.occluder_rect.union(player) if self.occluder_rect else player
                layer = pygame.Surface(rect.size, pygame.SRCALPHA, 32)
                if self.occluders is not None:
                    layer.blit(self.occluders, (self.occluder_rect.x-rect.x, self.occluder_rect.y-rect.y))
                layer.blit(self.player_surface, (player.x-rect.x, player.y-rect.y), player)
                self.occluder_rect = rect
                self.occluders = layer

    def fluid_frames(self, render):
        import moderngl
        resources = render.client.resources_manager
        current = tuple(resources.get_texture_img(path) for path in PATHS)
        entries = (resources.textures.get((path, False, False, False)) for path in PATHS)
        base = tuple(e["textures"][0] if isinstance(e, dict) else image for e, image in zip(entries, current))
        identity = (base, current)
        if identity != self.fluid_identity:
            size = max(image.get_width() for image in base)
            atlas = pygame.Surface((size*2, size*len(PATHS)), pygame.SRCALPHA, 32)
            for row, pair in enumerate(zip(base, current)):
                for col, image in enumerate(pair):
                    if image.get_size() != (size, size):
                        image = pygame.transform.scale(image, (size, size))
                    atlas.blit(image, (col*size, row*size))
            if self.fluid_target is None or self.fluid_target.size != atlas.get_size():
                if self.fluid_target is not None:
                    self.fluid_target.release()
                self.fluid_target = self.ctx.texture(atlas.get_size(),4)
                self.fluid_target.swizzle = "BGRA"
                self.fluid_target.filter = (moderngl.NEAREST,moderngl.NEAREST)
            self.fluid_target.write(atlas.get_view("1"))
            self.fluid_identity = identity

    def present(self, render, visual, strengths, *, capture=False, include_gui=True):
        import moderngl
        budget = BUDGETS[visual.settings["quality"]]
        profile = getattr(render, "frame_profile", None)
        started = perf_counter_ns() if profile else 0
        # A first presentation or screenshot can run before world stages (or
        # immediately after a resize/settings invalidation). Prepare their
        # bounded input buffers here too, rather than permanently abandoning
        # GL because an ordinary initialization dependency was not ready.
        seed = visual.landscape.ensure_seed(render,visual.settings)
        if visual.landscape.scene_key is None or self.scenery_target is None:
            visual.landscape.draw(render,visual.settings,visual.preset,visual.seconds,gpu=True,compositor=self)
        if visual.lighting.shadow_low is None:
            visual.lighting.prepare(render,visual.settings,visual.preset,gpu=True)
        if profile:
            started = profile.detail("lumen.prepare_inputs", started)
        self.draw_sections(render)
        if profile:
            started = profile.detail("lumen.gl_sections", started)
        terrain_rect = self.upload_layer(0, self.foreground)
        lighting = visual.lighting
        if self.uploaded_atlas != lighting.key:
            self.upload(2, lighting.shadow_low)
            self.upload(13, lighting.access_low, linear=True)
            self.upload(15, lighting.wet_low)
            self.upload(16, lighting.glow_low)
            self.uploaded_atlas = lighting.key
            water = lighting.water_data
            size = (water.shape[1], water.shape[0])
            if self.water_target is None or self.water_target.size != size:
                if self.water_target is not None:
                    self.water_target.release()
                self.water_target = self.ctx.texture(size, 4, dtype="f4")
                self.water_target.filter = (moderngl.NEAREST, moderngl.NEAREST)
                self.water_target.repeat_x = self.water_target.repeat_y = False
            self.water_target.write(water)
            dims = (size[0]-1, size[1]-1)
            if self.corner_target is None or self.corner_target.size != dims:
                if self.corner_target is not None:
                    self.corner_target.release()
                self.corner_target = self.ctx.texture(dims, 2)
                self.corner_target.repeat_x = self.corner_target.repeat_y = False
            self.corner_target.write(lighting.corners)
        if include_gui:
            self.update_gui(render._gui_surface)
        if self.shafts_active and self.occluders is not None:
            self.upload_layer(12, self.occluders, self.occluders.get_rect())
        # Startup/capture/resize may present before the first scenery draw.
        # Resolve independently; late arrival of a real seed also refreshes it.
        cloud_identity = (seed, visual.settings["cloud_style"])
        environment = render.client_world.environment
        if environment == 0 and self.cloud_seed != cloud_identity:
            from .cloud_model import cloud_atlas
            self.upload(10, cloud_atlas(*cloud_identity))
            self.cloud_seed = cloud_identity
        self.scenery_target.use(1)
        for unit, texture in self.textures.items():
            if unit < 16:
                texture.use(unit)
        self.block_target.use(5)
        self.water_target.use(11)
        if profile:
            started = profile.detail("lumen.gl_upload_layers", started)
        state = render.current_sky_state or render.get_sky_state()
        from .atmosphere import moon_illumination
        from .weather import storm_strength
        from .landscape import scenery_brightness
        weather = state["lumen_weather"] if "lumen_weather" in state else storm_strength(render)
        thunder = getattr(render, "thunder_intensity", 0)
        storm_enabled = environment == 0 and budget.detail > 0 and visual.settings["storm_effects"]
        motion = visual.weather_motion.advance(visual.seconds, thunder if storm_enabled else 0)
        uniforms = {
            "timeSeconds": visual.seconds,
            "cloudTravel": motion.cloud,
            "rainbowStrength": visual.rainbow_strength*float(visual.settings["rainbow"]),
            "rainTravel": (motion.rain_x,motion.rain_y),
            "skyUpper": tuple(c / 255 for c in state["upper"]),
            "skyLower": tuple(c / 255 for c in state["lower"]),
            "sunColor": tuple(c / 255 for c in state["twilight_color"]),
            "daylight": state["daylight"], "night": state["night"],
            "twilight": state["twilight"], "weather": weather,
            "rainStrength": getattr(render, "weather_intensity", 0),
            "windStrength": .22+thunder*.42 if storm_enabled else .22,
            "thunderStrength": thunder*weather if storm_enabled else 0,
            "rainWaterEnabled": float(visual.settings["rain_water_reflections"]),
            "voxelShafts": float(visual.settings["shaft_style"] == "voxel"),
            "cameraPixel": (render.camera.x*render.block_size,-render.camera.y*render.block_size),
            "environment": environment,
            "nauseaStrength": strengths[0], "blindnessStrength": strengths[1], "nightVisionStrength": strengths[2],
            "atlasOrigin": lighting.position(render),
            "atlasSize": (lighting.shadow_low.get_width() * render.block_size,
                          lighting.shadow_low.get_height() * render.block_size),
            "cameraX": render.camera.x * render.block_size,
            "cameraY": render.camera.y,
            "underlayRect": self.underlay_rect,
            "terrainRect": terrain_rect,
            "guiRect": self.gui_rect,
            "detail": budget.detail,
            "lightWeight": state["sky_light_weight"] if state.get("defer_block_light") else -1.,
            "caustics": float(visual.settings["caustics"] and budget.detail > 0),
            "shaftStrength": visual.settings["shaft_strength"],
            "silverRim": visual.settings["silver_rim"],
            "bloomActive": float(not visual.settings["screen_bloom"] and lighting.has_emitters and visual.settings["bloom"] > 0),
            "shaftsActive": float(self.shafts_active),
            "vignette": visual.settings["vignette"],
            "blockSize": render.block_size,
            "rimWidth": render.block_size * visual.settings["rim_width"] / 16,
            "shadowStrength": visual.settings["shadows"],
            "sceneryBrightness": scenery_brightness(visual.settings, state, render.client_world.environment == -1),
            "gradeSaturation": visual.settings["saturation"], "gradeContrast": visual.settings["contrast"],
            "gradeExposure": visual.settings["exposure"], "gradeTemperature": visual.settings["temperature"],
            "gradeTint": visual.settings["tint"], "gradeToneMapping": visual.settings["tone_mapping"],
            "waterEnabled": float(visual.settings["water_reflections"]),
            "bloomStrength": visual.settings["bloom"],
            "guiStrength": float(include_gui),
            "moonPhase": float(render.get_moon_phase()),
            "moonIllumination": moon_illumination(render),
            "shaftSamples": budget.shaft_samples,
            "bowScale": getattr(render, "_bow_view_zoom", 1.0),
            "bowPivot": render._bow_zoom_pivot(),
        }
        if environment == 1:
            player = render.client.client_player
            uniforms["endFogOrigin"] = render.trans_world_location((player.x, player.y + player.height * .5))
        from .atmosphere import celestial_position
        sun, sun_lift = celestial_position(render, render.SUN_RISE_TICK)
        moon, moon_lift = celestial_position(render, render.MOON_RISE_TICK)
        uniforms.update(sunPosition=sun, moonPosition=moon,
                        sunElevation=sun_lift,
                        sunVisibility=render.get_body_visibility(sun_lift),
                        moonVisibility=render.get_body_visibility(moon_lift))
        for stage in self.uniforms:
            for name in stage.keys() & uniforms.keys():
                stage[name].value = uniforms[name]
        self.ctx.disable(moderngl.BLEND)
        sky_size = tuple((v+budget.sky_divisor-1)//budget.sky_divisor for v in self.size)
        if self.atmosphere_target.size != sky_size:
            self.atmosphere_fbo.release()
            self.atmosphere_target.release()
            self.atmosphere_target = self.ctx.texture(sky_size, 4)
            self.atmosphere_target.repeat_x = self.atmosphere_target.repeat_y = False
            self.atmosphere_target.filter = (moderngl.NEAREST, moderngl.NEAREST)
            self.atmosphere_fbo = self.ctx.framebuffer([self.atmosphere_target])
        self.atmosphere_fbo.use()
        self.ctx.viewport = (0, 0, *self.atmosphere_target.size)
        self.atmosphere_vao.render(mode=moderngl.TRIANGLE_STRIP)
        self.atmosphere_target.use(6)
        if profile:
            started = profile.detail("lumen.gl_atmosphere_and_uniforms", started)
        if self.shafts_active:
            self.occlusion_program["underlayRect"].value = self.underlay_rect
            self.occlusion_program["occluderRect"].value = tuple(self.occluder_rect)
            self.occlusion_program["maskSize"].value = self.occlusion_target.size
            voxel = visual.settings["shaft_style"] == "voxel"
            divisor = max(8, budget.shaft_divisor) if voxel else budget.shaft_divisor
            size = tuple((v + divisor - 1) // divisor for v in self.size)
            if self.shaft_target is None or self.shaft_target.size != size or self.shaft_voxel != voxel:
                if self.shaft_fbo is not None:
                    self.shaft_fbo.release()
                    self.shaft_target.release()
                self.shaft_target = self.ctx.texture(size, 3, dtype="f2")
                self.shaft_target.repeat_x = self.shaft_target.repeat_y = False
                mode = moderngl.NEAREST if voxel else moderngl.LINEAR
                self.shaft_target.filter = (mode, mode)
                self.shaft_fbo = self.ctx.framebuffer(color_attachments=[self.shaft_target])
                self.shaft_voxel = voxel
            self.occlusion_fbo.use()
            self.ctx.viewport = (0, 0, *self.occlusion_target.size)
            self.block_sampler.use(5)
            self.occlusion_vao.render(mode=moderngl.TRIANGLE_STRIP)
            self.block_sampler.clear(5)
            self.occlusion_target.build_mipmaps(max_level=min(3, min(self.occlusion_target.size).bit_length()-1))
            self.occlusion_target.use(12)
            self.shaft_fbo.use()
            self.ctx.viewport = (0, 0, *self.shaft_target.size)
            self.shaft_vao.render(mode=moderngl.TRIANGLE_STRIP)
            self.shaft_target.use(7)
            if profile:
                started = profile.detail("lumen.gl_volumetric_light", started)
        self.fluid_frames(render)
        self.fluid_target.use(8)
        if uniforms["thunderStrength"]>.001:
            if self.fog_seed != seed:
                from .weather import fog_atlas, fog_puffs
                image = fog_atlas(seed)
                self.fog_shapes, self.fog_motions = fog_puffs(seed)
                if self.fog_target is None:
                    self.fog_target = self.ctx.texture(image.get_size(),4)
                    self.fog_target.swizzle = "BGRA"
                    self.fog_target.filter = (moderngl.NEAREST,moderngl.NEAREST)
                    self.fog_target.repeat_x = self.fog_target.repeat_y = True
                self.fog_target.write(image.get_view("1"))
                self.fog_seed = seed
            # Cull puffs whose periodic bounds cannot reach any visible pixel.
            # Coordinates are in blocks, with offsets relative to this frame.
            screen_w, screen_h = (v / render.block_size for v in self.size)
            visible = []
            for i, ((x, y, w, h), (depth, speed)) in enumerate(zip(self.fog_shapes, self.fog_motions)):
                x += motion.fog * speed * depth - render.camera.x * depth
                y += render.camera.y * depth
                dx = (x - screen_w / 2 + 144) % 288 - 144
                dy = (y - screen_h / 2 + 72) % 144 - 72
                if abs(dx) <= (w + screen_w) / 2 + 1 and abs(dy) <= (h + screen_h) / 2 + 1:
                    visible.append(((dx + screen_w / 2, dy + screen_h / 2, 1 / w, 1 / h), (i, .50+.50*depth)))
            self.program["fogCount"].value = len(visible)
            if visible:
                shapes, sources = zip(*visible)
                padding = 32 - len(visible)
                self.program["fogShapes"].value = shapes + ((0, 0, 0, 0),) * padding
                self.program["fogSources"].value = sources + ((0, 0),) * padding
            self.fog_target.use(9)
        # Unit 10 holds clouds during the sky pass and emission sprites here.
        self.textures[16].use(10)
        self.corner_target.use(12)
        post = visual.settings["screen_bloom"] and uniforms["bloomStrength"] > 0
        if post:
            # Render the entire graded world, including entities, effects and
            # atmospheric light. HUD is composited once after the filter.
            self.program["guiStrength"].value = 0.
            self.bloom.begin_scene(self.size)
            self.vao.render(mode=moderngl.TRIANGLE_STRIP)
            if profile:
                started = profile.detail("lumen.gl_scene", started)
        if post or uniforms["bloomActive"]:
            self.bloom.draw(self.size, budget, uniforms, visual.settings["bloom_radius"],
                            visual.settings["bloom_threshold"] if post else None)
            if profile:
                started = profile.detail("lumen.gl_bloom", started)
        if capture:
            if self.framebuffer is None:
                self.framebuffer = self.ctx.simple_framebuffer(self.size, components=4)
            self.framebuffer.use()
        else:
            self.ctx.screen.use()
        self.ctx.viewport = (0, 0, *self.size)
        self.ctx.disable(moderngl.BLEND)
        if post:
            self.bloom.finish_scene(uniforms)
        else:
            self.vao.render(mode=moderngl.TRIANGLE_STRIP)
        if profile:
            started = profile.detail("lumen.gl_composite", started)
        if capture:
            raw = self.framebuffer.read(components=3, alignment=1)
            image = pygame.transform.flip(pygame.image.frombytes(raw, self.size, "RGB"), False, True)
            if profile:
                profile.detail("lumen.gl_capture_readback", started)
            return image

    def draw_sections(self, render):
        import moderngl
        section_positions = tuple((key, round(x), round(y), tuple(bounds) if bounds is not None else None)
                                  for _, (x, y), bounds, key in self.sections)
        if self.drawn_sections == section_positions:
            return
        self.blocks_framebuffer.use()
        self.ctx.viewport = (0, 0, *self.size)
        self.blocks_framebuffer.clear(0, 0, 0, 0)
        self.ctx.enable(moderngl.BLEND)
        self.ctx.blend_func = (moderngl.SRC_ALPHA, moderngl.ONE_MINUS_SRC_ALPHA,
                               moderngl.ONE, moderngl.ONE_MINUS_SRC_ALPHA)
        for surface, (x, y), bounds, key in self.sections:
            x, y = round(x), round(y)
            if bounds is None:
                bounds = surface.get_rect()
            if x + bounds.right < 0 or y + bounds.bottom < 0 or x + bounds.x > self.size[0] or y + bounds.y > self.size[1]:
                continue
            # Retain a single GPU allocation across animation frames. Only
            # transfer the changed subrectangle when bounds and lighting match.
            world, sx, sy, bs, lighting, frames, version = key
            slot = (world, sx, sy, bs, lighting, version, tuple(bounds))
            cached = self.section_cache.get(slot)
            dirty = bounds
            if cached is None:
                texture = self.ctx.texture(bounds.size, 4)
                texture.swizzle = "BGRA"
                texture.filter = (moderngl.NEAREST, moderngl.NEAREST)
                incoming = bounds.w * bounds.h * 4
                while self.section_cache and self.section_bytes + incoming > self.section_limit:
                    _, (old, _) = self.section_cache.popitem(last=False)
                    self.section_bytes -= old.width * old.height * 4
                    old.release()
                self.section_bytes += incoming
            else:
                texture, previous = cached
                if previous == frames:
                    dirty = None
                elif cells := render.changed_animation_cells(sx, sy, version, previous, frames):
                    xs, ys = zip(*cells)
                    left = (min(xs) - sx * render.BLOCK_SECTION_WIDTH) * bs
                    top = ((sy + 1) * render.BLOCK_SECTION_HEIGHT - 1 - max(ys)) * bs
                    dirty = bounds.clip((left, top, (max(xs)-min(xs)+1)*bs, (max(ys)-min(ys)+1)*bs))
            if dirty:
                cropped = surface.subsurface(dirty).copy()
                texture.write(cropped.get_view("1"), viewport=tuple(dirty.move(-bounds.x, -bounds.y)))
            self.section_cache[slot] = texture, frames
            self.section_cache.move_to_end(slot)
            texture.use(0)
            self.block_program["rect"].value = (x + bounds.x, y + bounds.y, bounds.w, bounds.h)
            self.block_vao.render(mode=moderngl.TRIANGLE_STRIP)
        self.ctx.disable(moderngl.BLEND)
        self.drawn_sections = section_positions

    def release(self):
        for resource in (*self.textures.values(), *self.upload_buffers.values(), *(v[0] for v in self.section_cache.values()), self.framebuffer,
                         *(resource for pair in self.scenery_tiles.values() for resource in pair),
                         *(resource for pair in self.scenery_layers for resource in pair),
                         self.scenery_fbo, self.scenery_target, self.scenery_program, self.scenery_vao,
                         self.scenery_mix_program, self.scenery_mix_vao,
                         getattr(self, "blocks_framebuffer", None), self.block_sampler, self.block_target,
                         self.atmosphere_fbo, self.shaft_fbo, self.atmosphere_target, self.shaft_target,
                         self.atmosphere_vao, self.shaft_vao, self.atmosphere_program, self.shaft_program,
                         self.occlusion_fbo, self.occlusion_target, self.occlusion_vao, self.occlusion_program,
                         self.water_target, self.corner_target, self.bloom,
                         self.fluid_target,
                         self.fog_target,
                         self.block_vao, self.block_program, self.vao, self.buffer, self.program):
            if resource is not None:
                try:
                    resource.release()
                except Exception:
                    pass
        self.textures.clear()
        self.section_cache.clear()
