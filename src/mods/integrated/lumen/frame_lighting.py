"""Small, versioned world fields for the GPU. Only rescan changed columns."""
from collections import OrderedDict
import math

import numpy as np
import pygame

from .fluids import material_code, water_mask
from .lighting import EmissionPalette, EMISSION, block_at, opaque
from .weather import wet_surface


class FrameLighting(EmissionPalette):
    def __init__(self):
        super().__init__()
        self.columns = OrderedDict()
        self.clear()

    def clear(self):
        self.key = None
        self.shadow_low = self.glow_low = self.wet_low = self.access_low = None
        self.water_data = self.corners = None
        self.origin = (0, 0)
        self.emitter_colors.clear()
        self.columns.clear()
        self.wet_faces = []
        self.has_emitters = False

    def _column(self, world, x, top, height, rain, rain_at):
        # Rows run downwards. Each water run inherits the actual surface,
        # including when the camera is many blocks below it.
        wet = np.zeros((height, 4), np.uint8)
        flags = np.zeros((height, 4), np.uint8)
        water = np.zeros((height, 4), np.float32)
        lights = []
        roof = world.get_precipitation_height(x, 0) if rain else None
        rear_roof = world.get_precipitation_height(x, 1) if rain else None
        chunk = world._regions.get(x // 16)
        if chunk is None:
            return wet, flags, water, lights
        column = chunk[x % 16]
        last_depth = None
        for row in range(height):
            y = top-row-1
            if roof is not None and y >= roof:
                wet[row, 2] = rain_at(x, y)
            if not 0 <= y < world.y_max:
                continue
            front, back = column[y]
            z = int(front is None or front.block_id == "air")
            block = back if z else front
            if block is None or block.block_id == "air":
                last_depth = None
                continue
            name = block.block_id
            flags[row, 1] = opaque(front)
            flags[row, 2] = 255 if not z else 0
            if rain and block.solid and (rear_roof if z else roof) == y+1 and name not in EMISSION:
                wet[row, 0] = 255 if wet_surface(world, x, y, z) else 0
            if block.light_source:
                lights.append((row, block, 1.0))
            elif not z and front.has_transparent_pixels and back is not None and back.light_source:
                # A submerged lantern remains visible through the front water.
                lights.append((row, back, .58 if name == "water" else .75))
            if name not in ("water", "flowing_water"):
                last_depth = None
                wet[row, 3] = material_code(front, back)
                continue
            mask = water_mask(world, x, y)
            wet[row, 1] = mask
            wet[row, 3] = material_code(front, back, mask)
            if last_depth != z:
                level, surface = y, block
                while level + 1 < world.y_max:
                    above = column[level+1, z]
                    if above is None or above.block_id not in ("water", "flowing_water"):
                        break
                    level, surface = level+1, above
                cap = block_at(world, x, level+1, z)
                # A solid roof is not a reflective water/air interface, even
                # when indirect skylight reaches the block above the water.
                open_surface = cap is None or cap.block_id == "air"
                # Absorption depends on ocean depth. An underwater ceiling
                # cuts the reflection but must not restart the depth gradient.
                if open_surface:
                    surface_y = level + surface.fluid_height_ratio()
                elif row == 0 or not water[:row,3].any():
                    surface_y = level + 1
                    for wy in range(level+1, world.y_max):
                        higher = column[wy, z]
                        if higher is None or higher.block_id == "air":
                            break
                        if higher.block_id == "water":
                            surface_y = wy+higher.fluid_height_ratio()
                else:
                    surface_y = float(water[np.argmax(water[:row,3]), 1])
                last_depth = z
            water[row] = (0, surface_y, float(open_surface), 1)
        return wet, flags, water, lights

    @staticmethod
    def _light_samples(world, left, top, flags, water):
        # A compact light packet changes these two planes only. Fetch the
        # paired server snapshot once per chunk, keeping geometry reusable.
        ny, nx = flags.shape[:2]
        low, high = max(0, top-ny), min(world.y_max, top)
        for rx in range(left//16, (left+nx-1)//16+1):
            _, sky, block = world.get_light_snapshot(rx)
            if sky is None:
                continue
            start = max(left, rx*16)
            end = min(left+nx, rx*16+16)
            cells = slice(start-left, end-left)
            local = slice(start-rx*16, end-rx*16)
            if high > low:
                target = flags[top-high:top-low, cells]
                target[:,:,0] = sky[local, low:high].T[::-1]*17
                if block is not None:
                    target[:,:,3] = block[local, low:high].T[::-1]*17
            if top > world.y_max:
                flags[:top-world.y_max, cells, 0] = 255
            # Only an air interface can reflect. Keep deep columns valid
            # even if their surface is outside the current view.
            span = water[:,cells]
            rows, xs = np.nonzero(span[:,:,2])
            if len(rows):
                heights = np.ceil(span[rows,xs,1]).astype(int)
                valid = heights < sky.shape[1]
                span[rows[valid], xs[valid], 2] = sky[local][xs[valid], heights[valid]]/15.

    def _emitters(self, render, settings, columns, field):
        # R indexes small emissive sprites. Thousands of identical lamps or
        # lava cells share one tile. The GPU extracts only visible fragments.
        sprites = {}
        atlas = pygame.Surface((256, 256), pygame.SRCALPHA, 32)
        for ix, column in enumerate(columns):
            for row, block, transmission in column[3]:
                power = (min(15, block.light_source)/15)**1.35 * transmission
                if not power:
                    continue
                sprite = block.get_texture(16)
                if sprite is None:
                    continue
                offset = block.render_offset_blocks
                key = (block.block_id, sprite, offset, power)
                if key not in sprites:
                    if len(sprites) == 255:
                        continue
                    index = sprites[key] = len(sprites)+1
                    tile = pygame.Surface((16, 16), pygame.SRCALPHA, 32)
                    tile.blit(sprite, (round(16*offset[0]), 16-sprite.get_height()-round(16*offset[1])))
                    alpha = pygame.surfarray.array_alpha(tile)/255.
                    intensity = pygame.surfarray.array3d(tile).max(axis=2)/255.
                    weight = alpha*(.12+.88*intensity**3)
                    # Preserve small flames at low zoom without making
                    # large flat emitters clip to white.
                    gain = min(1., .15/max(.001, weight.mean()))
                    color = self.emission_color(render, block, settings)
                    rgb = pygame.surfarray.pixels3d(tile)
                    rgb[:] = weight[:,:,None]*np.asarray(color)*power*gain if settings["bloom"] else 0
                    del rgb
                    atlas.blit(tile, ((index%16)*16, (index//16)*16))
                field[row, ix, 0] = sprites[key]
        self.has_emitters = bool(sprites) and settings["bloom"] > 0
        self.glow_low = atlas

    def prepare(self, render, settings, preset, *, gpu=True):
        world = render.client_world
        bs = render.block_size
        w, h = render.screen.get_size()
        nx, ny = math.ceil(w/bs)+20, math.ceil(h/bs)+20
        left = math.floor((render.camera.x-w/(2*bs))/4)*4-8
        top = math.ceil((render.camera.y+h/(2*bs))/4)*4+8
        rain = world.environment == 0 and render.weather_intensity > .01
        direction = 1 if (render.day_time+6000)%24000 < 12000 else -1
        revisions = tuple((world._render_chunk_versions.get(rx), world._emitter_versions.get(rx))
                          for rx in range((left-5)//16, (left+nx+5)//16+1))
        key = (id(world), left, top, nx, ny, rain, direction, revisions, settings["bloom"] > 0,
               settings["bloom_texture_color"], settings["bloom_temperature"],
               settings["bloom_temperature_strength"], preset)
        if key == self.key:
            return

        def revision(x):
            rx = x//16
            return (world._render_column_versions.get(rx, {}).get(x, world._render_full_versions.get(rx)),
                    world._emitter_versions.get(rx))

        # Adjacent rain kernels share eight of nine biome samples. Keep
        # these queries local to the current world revision.
        precipitation = {}

        def rain_at(x, y):
            def sample(wx):
                key = wx, y
                if key not in precipitation:
                    precipitation[key] = world.get_precipitation_type(wx, y)
                return precipitation[key]

            if sample(x) == "snow":
                return 0
            return round(255*sum(5-abs(dx) for dx in range(-4,5) if sample(x+dx) == "rain")/25)

        columns = []
        for x in range(left, left+nx):
            # Stagger vertical cache boundaries so swimming up four blocks
            # never invalidates a screen full of water columns at once.
            extra = 16
            skip = (x-top) % extra
            cache_top = top+skip
            token = (id(world), x, cache_top, ny, rain, revision(x-1), revision(x), revision(x+1))
            if rain:
                token += tuple(world._render_full_versions.get(rx) for rx in range((x-4)//16, (x+4)//16+1))
            if token not in self.columns:
                self.columns[token] = self._column(world, x, cache_top, ny+extra-1, rain, rain_at)
            self.columns.move_to_end(token)
            wet, flags, water, lights = self.columns[token]
            span = slice(skip, skip+ny)
            active = [(row-skip, b, t) for row,b,t in lights if skip <= row < skip+ny]
            columns.append((wet[span], flags[span], water[span], active))
        while len(self.columns) > max(256, nx*2):
            self.columns.popitem(last=False)

        wet = np.stack([c[0] for c in columns], axis=1)
        flags = np.stack([c[1] for c in columns], axis=1)
        water = np.stack([c[2] for c in columns], axis=1)
        self._light_samples(world, left, top, flags, water)
        self.wet_faces = [(left+int(x), top-1-int(y)) for y, x in zip(*np.nonzero(wet[:,:,0]))]
        if water[:,:,3].any():
            # Group adjacent columns by *actual* top face. Never create a
            # new sun reflection at every underwater arch.
            water[:,:,1] = top-water[:,:,1]
            levels = water[:,:,1]
            xs = np.arange(nx)
            edges = ((levels[:,1:] != levels[:,:-1]) | (water[:,1:,3] != water[:,:-1,3])
                     | ((water[:,1:,2] > 0) != (water[:,:-1,2] > 0)))
            left_edges = np.maximum.accumulate(np.where(np.pad(edges, ((0,0),(1,0))), xs, 0), axis=1)
            right_edges = np.minimum.accumulate(np.where(np.pad(edges, ((0,0),(0,1))), xs, nx-1)[:,::-1], axis=1)[:,::-1]
            water[:,:,0] = left_edges
            water[:,:,3] *= right_edges-left_edges+1
        self.water_data = water
        solid = flags[:,:,1].copy()
        shadow = np.zeros_like(flags)
        # The blue channel stores the emission floor independently of bloom.
        for ix, col in enumerate(columns):
            for row, block, _ in col[3]:
                shadow[row, ix, 2] = min(255, int(block.light_source*17))
        # Bilinear interpolation of these shared corners yields continuous
        # lighting on both sides of section boundaries.
        levels = flags[:,:,(0,3)].astype(np.uint16)
        corners = (levels[:-1,:-1]+levels[:-1,1:]+levels[1:,:-1]+levels[1:,1:]+2)//4
        self.corners = np.ascontiguousarray(corners, dtype=np.uint8)
        shadow[:,:,3] = flags[:,:,0]
        shadow[:,1:,1] = solid[:,:-1]
        shadow[1:,:,1] += 2*solid[:-1]
        shadow[:,:-1,1] += 4*solid[:,1:]
        shadow[:,:,1] *= 1-solid
        access = flags
        access[:,:,1] = 255
        for shift in (-1, 0, 1):
            blocked = np.zeros((ny, nx), bool)
            for step in range(1, 7):
                dy = math.ceil(step*.8)+shift
                dx = direction*step
                blocked |= np.roll(solid, (dy, -dx), axis=(0, 1)).astype(bool)
            access[:,:,1] -= blocked.astype(np.uint8)*85
        self._emitters(render, settings, columns, shadow)
        self.shadow_low = pygame.image.frombuffer(shadow, (nx, ny), "RGBA").convert_alpha()
        self.wet_low = pygame.image.frombuffer(wet, (nx, ny), "RGBA").convert_alpha()
        self.access_low = pygame.image.frombuffer(access, (nx, ny), "RGBA").convert_alpha()
        self.origin = left, top
        self.key = key

    @property
    def water(self):
        if self.water_data is None:
            return []
        left, top = self.origin
        return [(left+int(x), top-int(y)-1, top-float(self.water_data[y,x,1]), float(self.water_data[y,x,2]))
                for y,x in zip(*np.nonzero(self.water_data[:,:,3]))]
