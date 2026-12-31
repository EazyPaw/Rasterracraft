"""World-anchored light atlases: rebuild on geometry/time bins, not every frame."""

import math

import numpy as np
import pygame


EMISSION = {
    "torch": (255, 169, 62), "fire": (255, 109, 30),
    "lava": (255, 96, 22), "flowing_lava": (255, 96, 22),
    "glowstone": (255, 205, 104), "lit_pumpkin": (255, 164, 52),
    "jack_o_lantern": (255, 164, 52), "sea_lantern": (111, 217, 226),
    "portal": (161, 83, 248), "nether_portal": (161, 83, 248),
    "end_portal": (89, 116, 174),
    "lit_redstone_lamp": (255, 182, 82), "redstone_torch": (237, 58, 34),
    "lit_furnace": (255, 130, 42),
    # "magma_block": (255, 87, 23),  # Java 1.10 magma block.
}

HALO_RADIUS = 5
ATLAS_STEP = 4
EMITTER_PIXELS = 16


def block_at(world, x, y, z=0):
    chunk = world._regions.get(x // 16)
    if chunk is None or y < 0 or y >= world.y_max:
        return None
    return chunk[x % 16, y, z]


def opaque(block):
    return block is not None and block.solid and block.light_attenuation >= 5


def exposed(world, x, y):
    """Use the server's skylight data; caves never acquire a fake sun."""
    light = world.sky_light_map.get(x // 16)
    if light is None or y < 0:
        return 0.0
    if y >= light.shape[1]:
        return 1.0
    return float(light[x % 16, y]) / 15


class EmissionPalette:
    """Shared source colors for the native compositor and CPU reference."""
    def __init__(self):
        self.emitter_colors = {}

    def emission_color(self, render, block, settings):
        resources = getattr(getattr(render,"client",None),"resources_manager",None)
        key = (id(resources), block.block_id, settings["bloom_texture_color"],
               settings["bloom_temperature"], settings["bloom_temperature_strength"])
        if key in self.emitter_colors:
            return self.emitter_colors[key]
        base = np.asarray(EMISSION.get(block.block_id,(255,172,81)),dtype=float)
        if settings["bloom_texture_color"] and resources is not None and block.block_id != "end_portal":
            image = block.get_texture(16)
            rgb = pygame.surfarray.array3d(image).astype(float)
            alpha = pygame.surfarray.array_alpha(image)/255 if image.get_masks()[3] else np.ones(rgb.shape[:2])
            energy = (rgb.max(axis=2)/255)**4*alpha
            if energy.sum()>.01:
                base = (rgb*energy[:,:,None]).sum(axis=(0,1))/energy.sum()
        temp = settings["bloom_temperature"]/100
        white = np.array((255 if temp<=66 else 329.698727446*(temp-60)**-.1332047592,
                          99.4708025861*math.log(temp)-161.1195681661 if temp<=66 else 288.1221695283*(temp-60)**-.0755148492,
                          255 if temp>=66 else 0 if temp<=19 else 138.5177312231*math.log(temp-10)-305.0447927307))
        gain = np.clip(white,0,255)/255
        base *= 1+(gain-1)*settings["bloom_temperature_strength"]
        color = tuple(np.clip(np.round(base*255/max(1,base.max())),0,255).astype(int))
        if len(self.emitter_colors)>128:
            self.emitter_colors.clear()
        self.emitter_colors[key] = color
        return color

    def position(self, render):
        x, y = render.trans_world_location(self.origin)
        return round(x), round(y)


class VoxelLighting(EmissionPalette):
    """CPU reference renderer for software lighting and atlas tests."""
    def __init__(self):
        self.key = None
        self.geometry_key = None
        self._sources = None
        self.shadow = self.glow = None
        self.origin = (0, 0)
        self.water = []
        self.rebuild_ms = 0.0
        self.shadow_low = self.glow_low = None
        self.access_low = None
        self.emitter_mask = None
        self.water_data = None
        self.wet_low = None
        self.wet_faces = []
        super().__init__()

    def clear(self):
        self.key = None
        self.geometry_key = None
        self._sources = None
        self.emitter_colors.clear()
        self.shadow = self.glow = None
        self.shadow_low = self.glow_low = None
        self.access_low = None
        self.emitter_mask = None
        self.water_data = None
        self.wet_low = None
        self.wet_faces.clear()
        self.water.clear()

    def _halo(self, color, ppb, strength):
        size = ppb * (HALO_RADIUS * 2 + 1)
        surface = pygame.Surface((size, size))
        pixels = pygame.surfarray.pixels3d(surface)
        axis = (np.arange(size, dtype=np.float32) + 0.5 - size * 0.5) / (ppb * (HALO_RADIUS + .5))
        falloff = np.maximum(0, 1 - np.sqrt(axis[:, None] ** 2 + axis[None, :] ** 2)) ** 3
        pixels[:] = np.asarray(color)[None, None, :] * (falloff[:, :, None] * strength * 0.44)
        del pixels
        return surface

    def _stamp_light(self, glow, x, y, color, occupancy, ppb, strength, halo_cache):
        key = (color, strength)
        stamp = halo_cache.get(key)
        if stamp is None:
            stamp = halo_cache[key] = self._halo(color, ppb, strength)
        nx, ny = glow.get_width() // ppb, glow.get_height() // ppb
        # Only geometry IN FRONT OF the source's depth plane can occlude it.
        # A torch on the front of a wall illuminates that wall's visible face;
        # its neighboring wall tiles must not clip the halo to a 3x3 square.
        if occupancy is not None:
            stamp = stamp.copy()
        for dx in range(-HALO_RADIUS, HALO_RADIUS + 1) if occupancy is not None else ():
            for dy in range(-HALO_RADIUS, HALO_RADIUS + 1):
                steps = max(abs(dx), abs(dy))
                blocked = False
                for step in range(1, steps):
                    tx, ty = x + round(dx * step / steps), y + round(dy * step / steps)
                    if 0 <= tx < nx and 0 <= ty < ny and occupancy[tx, ty]:
                        blocked = True
                        break
                if blocked:
                    stamp.fill((0, 0, 0), ((dx + HALO_RADIUS) * ppb, (HALO_RADIUS - dy) * ppb, ppb, ppb))
        glow.blit(stamp, ((x - HALO_RADIUS) * ppb, (ny - y - HALO_RADIUS - 1) * ppb), special_flags=pygame.BLEND_RGB_ADD)

    def _refresh_glow(self, render, settings, ppb, gpu):
        # Save geometry, water, static emitters and their exact alpha mask.
        # Switches only need a new emitter pass, including occlusion for rear lamps.
        static, mask, lamps, foreground = self._sources
        left, top = self.origin
        nx, ny = foreground.shape
        glow = self.glow_low
        glow.fill((0, 0, 0))
        emitters = static.copy()
        if lamps and mask is not None:
            mask = mask.copy()
        for ix, iy, depth in lamps:
            block = block_at(render.client_world, left + ix, top - ny + iy, depth)
            if not block or not block.light_source:
                continue
            color = self.emission_color(render, block, settings)
            emitters.append((ix, iy, color, depth, (block.light_source / 15) ** 1.35))
            if gpu:
                if mask is None:
                    mask = pygame.Surface((nx*EMITTER_PIXELS, ny*EMITTER_PIXELS), pygame.SRCALPHA, 32)
                sprite = block.get_texture(EMITTER_PIXELS)
                mask.blit(sprite, (ix*EMITTER_PIXELS, (ny-iy)*EMITTER_PIXELS - sprite.get_height()),
                          special_flags=pygame.BLEND_RGBA_MAX)
        emitters.sort(key=lambda e: ((e[0] - nx / 2) ** 2 + (e[1] - ny / 2) ** 2, e[0], e[1]))
        halos = {}
        for ix, iy, color, depth, power in emitters[:48 if ppb == 8 else 24]:
            self._stamp_light(glow, ix, iy, color, foreground if depth else None, ppb,
                              settings["bloom"] * power, halos)
        self.emitter_mask = (np.ascontiguousarray(pygame.surfarray.array_alpha(mask).T)
                             if mask is not None else np.zeros((1, 1), dtype=np.uint8))
        if not gpu:
            bs = render.block_size
            self.glow = pygame.transform.smoothscale(glow, (nx * bs, ny * bs))

    def prepare(self, render, settings, preset, *, gpu=False):
        from time import perf_counter

        w, h = render.screen.get_size()
        bs = render.block_size
        world = render.client_world
        # Keep a full halo's margin at both ends of each four-block camera bin.
        # Vignette is evaluated in screen space on the GPU, so it never drifts.
        margin = HALO_RADIUS + 1
        nx, ny = math.ceil(w / bs) + margin * 2, math.ceil(h / bs) + margin * 2
        left = math.floor(render.camera.x - w / (bs * 2)) - margin
        bottom = math.floor(render.camera.y - h / (bs * 2)) - margin
        if gpu:
            left = left // ATLAS_STEP * ATLAS_STEP
            bottom = bottom // ATLAS_STEP * ATLAS_STEP
            nx += ATLAS_STEP - 1
            ny += ATLAS_STEP - 1
        versions = tuple((x, world._render_chunk_versions.get(x, -1))
                         for x in range((left - 8) // 16, (left + nx + 8) // 16 + 1))
        overworld = world.environment == 0
        sun_bin = int(render.day_time // 120) if overworld else 0
        from .weather import storm_strength
        storm = storm_strength(render)
        key = (id(world), world.environment, left, bottom, nx, ny, bs, versions,
               sun_bin, round(getattr(render,"weather_intensity",0)*8) if overworld else 0, round(storm*8),
               preset, settings["shadows"], settings["bloom"], settings["vignette"], gpu,
               settings.get("bloom_texture_color",True),settings.get("bloom_temperature",6500),settings.get("bloom_temperature_strength",0))
        revisions = getattr(world, "_emitter_versions", {})
        emission = tuple(revisions.get(rx, 0) for rx, _ in versions)
        if self.geometry_key == key:
            if self.key[1] != emission and self._sources[2]:
                self._refresh_glow(render, settings, preset[1], gpu)
                self.key = key, emission
            return
        start = perf_counter()
        ppb = preset[1]
        shadow = pygame.Surface((nx * ppb, ny * ppb), pygame.SRCALPHA, 32)
        shadow.fill((255, 255, 255))
        glow = pygame.Surface(shadow.get_size())
        foreground = np.zeros((nx, ny), dtype=bool)
        occupancy = np.zeros((nx, ny), dtype=bool)
        source_mask = None
        front_plane = np.zeros((nx, ny), dtype=np.uint8)
        blocks = {}
        emitters = []
        lamps = []
        water = []
        water_levels = {}
        water_data = np.zeros((ny, nx, 4), dtype=np.float32)
        wet = pygame.Surface((nx, ny), pygame.SRCALPHA, 32)
        wet_faces = []
        raining = getattr(render, "weather_intensity", 0) > .01 and world.environment == 0
        from .weather import wet_surface, rain_coverage
        from .fluids import water_mask
        for ix in range(nx):
            x = left + ix
            roof = world.get_precipitation_height(x,0) if raining else None
            for iy in range(ny):
                y = bottom + iy
                if raining and roof is not None and y >= math.ceil(roof):
                    coverage = rain_coverage(world,x,y)
                    if coverage:
                        wet.set_at((ix,ny-1-iy),(0,0,round(coverage*255),255))
                front, back = block_at(world, x, y), block_at(world, x, y, 1)
                solid_front, solid_back = opaque(front), opaque(back)
                foreground[ix, iy] = solid_front
                occupancy[ix, iy] = solid_front or solid_back
                visible = front if front is not None and front.block_id != "air" else back
                if visible is None or visible.block_id == "air":
                    continue
                front_plane[ix, iy] = 255 if visible is front else 0
                blocks[ix, iy] = visible
                name = visible.block_id
                if raining and visible.solid and name not in EMISSION:
                    z = 0 if visible is front else 1
                    if wet_surface(world, x, y, z):
                        wet.set_at((ix, ny-1-iy), (255, 0, 0, 255))
                        wet_faces.append((x, y))
                light_level = visible.light_source
                if name in ("redstone_torch", "redstone_lamp") and settings["bloom"]:
                    lamps.append((ix, iy, 0 if visible is front else 1))
                elif light_level > 0 and settings["bloom"]:
                    if gpu:
                        sprite = visible.get_texture(EMITTER_PIXELS)
                        if sprite is not None:
                            if source_mask is None:
                                source_mask = pygame.Surface((nx*EMITTER_PIXELS, ny*EMITTER_PIXELS), pygame.SRCALPHA, 32)
                            offset_x, offset_y = visible.render_offset_blocks
                            dest = (ix*EMITTER_PIXELS + round(offset_x*EMITTER_PIXELS),
                                    (ny-iy)*EMITTER_PIXELS - sprite.get_height() - round(offset_y*EMITTER_PIXELS))
                            source_mask.blit(sprite, dest, special_flags=pygame.BLEND_RGBA_MAX)
                    above = block_at(world, x, y + 1, 0 if visible is front else 1)
                    # A lava ocean needs one source per few exposed tiles,
                    # rather than hundreds of identical overlapping lights.
                    if "lava" not in name or (above is None or above.block_id != name) and x % 2 == 0:
                        color = self.emission_color(render, visible, settings)
                        power = (min(light_level, 15) / 15) ** 1.35
                        # The continuous portal surface is rendered as several
                        # adjacent sources. Limit the sum of their wide halos.
                        if name == "end_portal":
                            power *= .28
                        emitters.append((ix, iy, color, 0 if visible is front else 1, power))
                if name in {"water", "flowing_water"}:
                    if gpu and (mask := water_mask(world, x, y)):
                        wet.set_at((ix,ny-1-iy),(0,mask,0,255))
                    z = 0 if visible is front else 1
                    level = water_levels.get((x, y, z))
                    if level is None:
                        top, top_block = y, visible
                        while top + 1 < world.y_max:
                            above = block_at(world, x, top + 1, z)
                            if above is None or above.block_id not in {"water", "flowing_water"}:
                                break
                            top, top_block = top + 1, above
                        getter = getattr(top_block, "fluid_height_ratio", None)
                        height = float(getter()) if callable(getter) else .875
                        level = (top + height, exposed(world, x, top + 1))
                        for wy in range(y, top + 1):
                            water_levels[x, wy, z] = level
                    surface, exposure = level
                    water_data[ny - 1 - iy, ix] = (1, bottom + ny - surface, exposure, 1)
                    water.append((x, y, surface, exposure))

        # Continuous bodies share reflection bounds, including across chunks.
        # The 2.5D top-plane projection keeps the highlight inside its banks.
        pools = {}
        for x, y, surface, exposure in water:
            pools.setdefault(surface, set()).add(x)
        spans = {}
        for surface, columns in pools.items():
            ordered = sorted(columns)
            start = previous = ordered[0]
            for end in ordered[1:] + [ordered[-1] + 2]:
                if end != previous + 1:
                    for x in range(start, previous + 1):
                        spans[x, surface] = (start-left, previous-start+1)
                    start = end
                previous = end
        for x, y, surface, exposure in water:
            water_data[ny-1-(y-bottom), x-left, 0], water_data[ny-1-(y-bottom), x-left, 3] = spans[x, surface]

        state = render.current_sky_state or render.get_sky_state()
        daylight = state["daylight"] * (1 - storm * 0.8)
        direction = 1 if render.day_time % 24000 < 6000 or render.day_time % 24000 >= 18000 else -1
        shadow_amount = settings["shadows"]
        nether = world.environment == -1
        solar_visibility = np.full((nx,ny), 255, dtype=np.uint8)
        for (ix, iy), block in blocks.items():
            x, y = left + ix, bottom + iy
            rect = pygame.Rect(ix * ppb, (ny - 1 - iy) * ppb, ppb, ppb)
            # Diffuse moonlight is composited through the real geometry alpha,
            # never stamped onto a full tile (which lights cutout air texels).
            if occupancy[ix, iy] and block.block_id not in EMISSION:
                if not foreground[ix,iy] and overworld and daylight > .05 and exposed(world,x,y) > .15:
                    blocked = 0
                    for offset in (-1,0,1):
                        for step in range(1,7):
                            tx, ty = x+direction*step, y+math.ceil(step*.8)+offset
                            if opaque(block_at(world,tx,ty)):
                                blocked += 1
                                break
                    solar_visibility[ix,iy] = 255-blocked*85
                # Contact creases preserve block pixels and give the two
                # depth planes a visible separation. They never affect logic.
                if ix > 0 and foreground[ix - 1, iy] and not foreground[ix, iy]:
                    width = max(2,ppb//3)
                    for edge in range(width):
                        shade = round(255-55*shadow_amount*(1-edge/width)**2)
                        pygame.draw.line(shadow, (shade,)*3, (rect.x+edge,rect.top), (rect.x+edge,rect.bottom-1))
                if iy + 1 < ny and foreground[ix, iy + 1] and not foreground[ix, iy]:
                    height = max(2,ppb//3)
                    for edge in range(height):
                        shade = round(255-65*shadow_amount*(1-edge/height)**2)
                        pygame.draw.line(shadow, (shade,)*3, (rect.left,rect.y+edge), (rect.right-1,rect.y+edge))

        size = (nx * bs, ny * bs)
        # Fuse grading, vignette, contact occlusion and voxel shadows into one
        # multiply atlas. This removes two full-resolution CPU passes. The
        # shallow vignette reuses the atlas across sub-block camera motion.
        twilight = state["twilight"] * (1 - storm)
        tint = (1.0, 0.975, 0.95) if nether else (1.0, .99 - twilight * .035, .98 - twilight * .10)
        pixels = pygame.surfarray.pixels3d(shadow)
        pixels[:] = pixels * np.asarray(tint, dtype=np.float32)
        if not gpu:
            x, y = render.trans_world_location((left, bottom + ny))
            axis_x = (np.arange(nx * ppb, dtype=np.float32) * bs / ppb + x) / w * 2 - 1
            axis_y = (np.arange(ny * ppb, dtype=np.float32) * bs / ppb + y) / h * 2 - 1
            vignette = 1 - settings["vignette"] * np.clip((axis_x[:, None] ** 2 + axis_y[None, :] ** 2) * .62 - .15, 0, 1)
            pixels[:] = pixels * vignette[:, :, None]
        del pixels
        access = pygame.surfarray.pixels_alpha(shadow)
        levels = np.zeros((nx, ny), dtype=np.uint8)
        for ix in range(nx):
            x = left+ix
            data = world.sky_light_map.get(x//16)
            if data is None:
                continue
            low, high = max(0,bottom), min(bottom+ny,data.shape[1])
            if high>low:
                levels[ix,low-bottom:high-bottom] = data[x%16,low:high]*17
            if bottom+ny>data.shape[1]:
                levels[ix,max(0,data.shape[1]-bottom):] = 255
        access[:] = np.repeat(np.repeat(levels[:,::-1],ppb,axis=0),ppb,axis=1)
        del access
        # Interpolate light, not the scene: one texel per world cell gives a
        # continuous illumination field without filtering any block texture.
        self.access_low = pygame.Surface((nx, ny), pygame.SRCALPHA, 32)
        field = pygame.surfarray.pixels3d(self.access_low)
        field[:,:,0] = levels[:,::-1]
        field[:,:,1] = solar_visibility[:,::-1]
        field[:,:,2] = front_plane[:,::-1]
        del field
        self.shadow_low = shadow
        self.glow_low = glow
        if not gpu:
            sunlight = pygame.Surface((nx,ny))
            pixels = pygame.surfarray.pixels3d(sunlight)
            pixels[:] = (255-(255-solar_visibility[:,::-1,None])*.23*shadow_amount*daylight)
            del pixels
            self.shadow = pygame.transform.smoothscale(shadow,size)
            self.shadow.blit(pygame.transform.smoothscale(sunlight,size),(0,0),special_flags=pygame.BLEND_RGB_MULT)
        else:
            self.shadow = None
        self.glow = None
        self.origin = (left, bottom + ny)
        self._sources = emitters, source_mask, lamps, foreground
        self._refresh_glow(render, settings, ppb, gpu)
        self.water = water
        self.water_data = water_data
        self.wet_low = wet
        self.wet_faces = wet_faces
        self.geometry_key = key
        self.key = key, emission
        self.rebuild_ms = (perf_counter() - start) * 1000

    def shade(self, render):
        if self.shadow is not None:
            render.screen.blit(self.shadow, self.position(render), special_flags=pygame.BLEND_RGB_MULT)

    def bloom(self, render):
        if self.glow is not None:
            render.screen.blit(self.glow, self.position(render), special_flags=pygame.BLEND_RGB_ADD)

    def wet_reflections(self, render):
        """Small sharp strips only; software fallback needs no full-frame pass."""
        strength = getattr(render, "weather_intensity", 0)
        if strength <= .01:
            return
        bs = round(render.block_size)
        state = render.current_sky_state or render.get_sky_state()
        sky = np.asarray(state["lower"], dtype=np.float32)
        for x, y in self.wet_faces:
            sx, sy = render.trans_world_location((x, y+1))
            rect = pygame.Rect(round(sx), round(sy), bs, max(1, round(bs*.25)))
            rect = rect.clip(render.screen.get_rect())
            if not rect:
                continue
            pixels = pygame.surfarray.pixels3d(render.screen.subsurface(rect))
            material = np.clip(pixels.mean(axis=2)/100, .25, 1.4)
            fade = 1-np.arange(rect.h, dtype=np.float32)/max(1,bs*.25)
            amount = strength*fade[None,:]*(.09+material*.12)
            pixels[:] = np.clip(pixels*(1-amount[:,:,None]) + (sky+np.array((12,16,21)))[None,None,:]*amount[:,:,None], 0, 255)
            del pixels

    def reflections(self, render, seconds):
        bs = render.block_size
        sky = render.current_sky_state or render.get_sky_state()
        if render.client_world.environment == -1:
            return
        from .atmosphere import celestial_position, moon_illumination
        sun, lift = celestial_position(render, render.SUN_RISE_TICK)
        lunar = lift < -.08
        if lunar:
            sun, lift = celestial_position(render, render.MOON_RISE_TICK)
        warm = sky["twilight"]
        from .weather import storm_strength
        rain_damping = 1-storm_strength(render)*.85
        tint = (150,196,255) if lunar else (255, round(237-65*warm), round(249-175*warm))
        # One world-anchored reflection corridor across whole water columns.
        for x, y, surface, exposure in self.water:
            if exposure < .05:
                continue
            sx, sy = render.trans_world_location((x, y + 1))
            top = render.trans_world_location((x, surface))[1]
            rect = pygame.Rect(round(sx), max(round(sy), math.ceil(top)), bs, bs)
            rect.height = max(0, round(sy + bs) - rect.y)
            if not rect.colliderect(render.screen.get_rect()):
                continue
            for row in range(rect.top, rect.bottom, max(2, bs // 24)):
                depth = row - top
                wave = math.sin((surface-y+row/bs)*11 + seconds*1.6)
                width = max(2, bs * (.18 + .12*wave) + depth*.09)
                data = self.water_data[math.floor(self.origin[1]-1-y), x-self.origin[0]]
                bank = self.position(render)[0] + data[0]*bs
                center = max(bank+data[3]*bs*.23,min(bank+data[3]*bs*.77,sun[0])) + wave*bs*.16
                left, right = max(rect.left, round(center-width)), min(rect.right, round(center+width))
                if right > left:
                    strength = exposure * render.get_body_visibility(lift) * math.exp(-depth/(bs*3.4)) * rain_damping
                    if lunar:
                        strength *= moon_illumination(render)*.65
                    color = tuple(round(c*strength*.75) for c in tint)
                    pygame.draw.line(render.screen, color, (left,row),(right-1,row),max(1,bs//40))
