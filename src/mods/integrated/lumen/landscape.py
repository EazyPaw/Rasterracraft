"""Stream and render additional miniature voxel worlds behind the game world."""

from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
import math

import numpy as np
import pygame

from src.server.biome import get_biome_by_id, get_precipitation_type

from .scenery_world import CODES, NAMES, WIDTH, FLOOR, CEILING, SceneryWorld, resolve_seed
from .materials import RockMaterials


TEXTURES = {
    "grass_block": "grass_side", "snow_block": "snow", "nether_bricks": "nether_brick",
    "sandstone": "sandstone_normal", "cactus": "cactus_side", "mycelium": "mycelium_side",
    "water": "water_still", "lava": "lava_still", "red_mushroom_block": "mushroom_block_skin_red",
    "red_sandstone": "red_sandstone_normal", "dark_oak_log": "log_big_oak", "dark_oak_leaves": "leaves_big_oak",
    **{color+"_clay": "hardened_clay_stained_"+color for color in ("orange","red","yellow","white","brown")},
    **{wood + "_log": "log_" + wood for wood in ("oak", "spruce", "birch", "jungle", "acacia")},
    **{wood + "_leaves": "leaves_" + wood for wood in ("oak", "spruce", "birch", "jungle", "acacia")},
}


def scenery_brightness(settings, state, nether=False):
    twilight = 0 if nether else state["twilight"]
    return settings["scenery_brightness"] * (1-twilight+twilight*settings["scenery_twilight_brightness"])


class Landscape:
    MAX_RASTER_BYTES = 48 * 1024 * 1024

    def __init__(self):
        self.identity = None
        self.seed = None
        self.seed_identity = None
        self.seed_source = ""
        self.worlds = []
        self.executor = None
        self.pending = {}
        self.data = OrderedDict()
        self.rasters = OrderedDict()
        self.material_rasters = OrderedDict()
        self.material_bytes = 0
        self.previous = {}
        self.raster_bytes = 0
        self.textures = {}
        self.materials = RockMaterials()
        self.canvas = self.scene = None
        self.scene_key = None
        self.ready = False

    def clear(self):
        self.rasters.clear()
        self.material_rasters.clear()
        self.material_bytes = 0
        self.previous.clear()
        self.raster_bytes = 0
        self.textures.clear()
        self.materials.clear()
        self.canvas = self.scene = None
        self.scene_key = None

    def close(self):
        if self.executor is not None:
            self.executor.shutdown(wait=False, cancel_futures=True)
        self.executor = None
        self.pending.clear()
        self.data.clear()
        self.worlds.clear()
        self.identity = None
        self.clear()

    def _worlds(self, render, settings, count):
        world = render.client_world
        seed = self.ensure_seed(render,settings)
        identity = (id(world), world.environment, seed, count)
        if identity == self.identity:
            return
        self.close()
        self.identity = identity
        self.worlds = [SceneryWorld(self.seed, index, world.environment == -1) for index in range(count)]
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="LumenScenery")

    def ensure_seed(self, render, settings):
        client, world = render.client, render.client_world
        identity = (id(world),getattr(world,"seed",None),getattr(client,"seed",None),
                    getattr(world,"id_name",None),getattr(client,"connection_target",None),
                    getattr(client,"integrated_session",False),getattr(client,"current_save_id",None),
                    settings.get("world_seed"))
        if self.seed is None or identity != self.seed_identity:
            self.seed,self.seed_source = resolve_seed(client,settings.get("world_seed"))
            self.seed_identity = identity
        return self.seed

    def _texture(self, render, code, pixel, biome, top=False, leaf_effect=None):
        key = (code, pixel, biome, top, leaf_effect)
        if key in self.textures:
            return self.textures[key]
        name = NAMES[code]
        resources = render.client.resources_manager
        texture = {"grass_block": "grass_top", "mycelium": "mycelium_top", "sandstone": "sandstone_top"}.get(name) if top else None
        image = resources.get_texture_img("blocks." + (texture or TEXTURES.get(name, name))).copy()
        if image.get_height() > image.get_width():
            image = image.subsurface((0, 0, image.get_width(), image.get_width())).copy()
        profile = get_biome_by_id(biome)
        if "leaves" in name or name == "tallgrass":
            image.fill((*getattr(profile, "foliage_color", (90, 140, 60)), 255), special_flags=pygame.BLEND_RGBA_MULT)
        elif name == "grass_block" and top:
            image.fill((*getattr(profile, "grass_color", (100, 156, 65)), 255), special_flags=pygame.BLEND_RGBA_MULT)
        elif name == "grass_block":
            overlay = resources.get_texture_img("blocks.grass_side_overlay").copy()
            overlay.fill((*getattr(profile, "grass_color", (100, 156, 65)), 255), special_flags=pygame.BLEND_RGBA_MULT)
            image.blit(overlay, (0, 0))
        if leaf_effect == "rear":
            # Match Leaves.get_texture: the rear leaf layer swaps its upper
            # and lower halves, preventing identical alpha holes from lining up.
            half = image.get_height()//2
            shifted = pygame.Surface(image.get_size(),pygame.SRCALPHA,32)
            shifted.blit(image,(0,-half))
            shifted.blit(image,(0,image.get_height()-half))
            image = shifted
        elif leaf_effect == "front":
            # Core Leaves darkens the front leaf layer when leaves are behind
            # it; multiply RGB only so cutout alpha is never filled with white.
            image.fill((50,50,50,255),special_flags=pygame.BLEND_RGBA_MULT)
        result = pygame.transform.scale(image, (pixel, pixel))
        self.textures[key] = result
        if len(self.textures) > 384:
            self.textures.pop(next(iter(self.textures)))
        return result

    def _raster(self, render, chunk, layer, pixel, palette):
        day, fog, fog_color, fog_top, nether = palette[:5]
        storm = palette[5] if len(palette) > 5 else 0
        base, fields = self._material(render, chunk, layer, pixel, nether)
        surface = base.copy()
        height = CEILING - 1 - np.arange(surface.get_height(), dtype=np.float32) / pixel
        vertical = np.clip((height - 66) / 105, 0, 1)
        lower = np.asarray(fog_color, dtype=np.float32)
        upper = np.asarray(fog_top, dtype=np.float32)
        haze = lower[None, :] * (1-vertical[:, None]) + upper[None, :] * vertical[:, None]
        amount = np.clip(fog + (1-vertical) * .07, 0, .91)[None, :]
        light = np.asarray((.66, .36, .27) if nether else
                           (.22 + day*.78, .26 + day*.74, .35 + day*.65), dtype=np.float32)
        if storm:
            climate = np.repeat(fields[0, :, 1], pixel)
            amount = 1 - (1-amount) * (1-climate[:, None]*storm*(.64+fog*.30))
        pixels = pygame.surfarray.pixels3d(surface)
        facets = np.repeat(np.repeat(fields[:, :, 0].T, pixel, axis=0), pixel, axis=1)
        pixels[:] = np.clip(pixels * (facets[:, :, None]*light) * (1-amount[:, :, None])
                            + haze[None, :, :] * amount[:, :, None] + .00001, 0, 255)
        del pixels
        return surface

    def _material(self, render, chunk, layer, pixel, nether):
        key = (layer, chunk.x, pixel, nether)
        material = self.material_rasters.get(key)
        if material is None:
            material = self._raster_material(render, chunk, layer, pixel, nether)
            cost = sum(item.nbytes if isinstance(item, np.ndarray) else item.get_pitch()*item.get_height()
                       for item in material)
            while self.material_rasters and self.material_bytes + cost > self.MAX_RASTER_BYTES:
                _, (_, old_cost) = self.material_rasters.popitem(last=False)
                self.material_bytes -= old_cost
            self.material_rasters[key] = (material, cost)
            self.material_bytes += cost
        else:
            self.material_rasters.move_to_end(key)
            material, _ = material
        return material

    def _raster_material(self, render, chunk, layer, pixel, nether):
        surface = pygame.Surface((WIDTH * pixel, (CEILING - FLOOR) * pixel), pygame.SRCALPHA)
        blits = []
        for lx in range(WIDTH):
            biome = chunk.biomes[lx]
            for ly in np.flatnonzero(chunk.blocks[lx] | chunk.foliage[lx]):
                code = int(chunk.blocks[lx, ly])
                front = int(chunk.foliage[lx,ly])
                if code:
                    top = not nether and 69 <= ly + FLOOR <= chunk.heights[lx]
                    image = self._texture(render, code, pixel, biome, top,
                                          "rear" if front == code and NAMES[code].endswith("_leaves") else None)
                    if code == CODES["netherrack"]:
                        image = self.materials.netherrack(image, chunk.x*WIDTH+lx, ly+FLOOR, self.seed, layer,
                                                        contrast=.24 if pixel <= 3 else .32)
                    blits.append((image, (lx * pixel, (CEILING - FLOOR - 1 - ly) * pixel)))
                if front:
                    image = self._texture(render,front,pixel,biome,leaf_effect="front" if NAMES[code].endswith("_leaves") else None)
                    blits.append((image,(lx*pixel,(CEILING-FLOOR-1-ly)*pixel)))
        surface.blits(blits, doreturn=False)
        climate = np.array([{"rain": 1., "snow": .75}.get(get_precipitation_type(biome, int(height)), 0.)
                            for biome, height in zip(chunk.biomes, chunk.heights)], dtype=np.float32)
        # Pixel-quantized diffuse faces from the projected depth heightfield.
        # This is cached per chunk/palette; no depth sampling occurs per frame.
        normals = chunk.normals[:, ::-1].astype(np.float32)
        if nether:
            # Lava bounce lights the underside of the roof and cliff faces.
            # There is no directional sunlight in this dimension. Emissive
            # curtains/glowstone keep their own light, independent of normals.
            diffuse = np.maximum(0, normals @ np.asarray((-.38, -.76, -.52)))
            side = np.maximum(0, normals @ np.asarray((.72, .12, -.68)))
            facets = .40 + diffuse*.85 + side*.18
            emissive = np.isin(chunk.blocks[:, ::-1], (CODES["lava"], CODES["glowstone"]))
            facets[emissive] = 1.8
        else:
            diffuse = np.maximum(0, normals @ np.asarray((-.58, .68, -.45)))
            facets = .48 + diffuse*.72
        facets = np.round(facets*16)/16
        fields = np.empty((*facets.T.shape, 2), dtype=np.float32)
        fields[:, :, 0] = facets.T
        fields[:, :, 1] = climate
        return surface, fields

    def _put_raster(self, key, image):
        size = image.get_width() * image.get_height() * 4
        while self.rasters and self.raster_bytes + size > self.MAX_RASTER_BYTES:
            old_key, old = self.rasters.popitem(last=False)
            self.raster_bytes -= old.get_width() * old.get_height() * 4
            if self.previous.get(old_key[:3]) == old_key:
                self.previous.pop(old_key[:3], None)
        self.rasters[key] = image
        self.previous[key[:3]] = key
        self.raster_bytes += size

    def draw(self, render, settings, preset, seconds, *, gpu=False, compositor=None):
        self.ensure_seed(render,settings)
        count = preset[0]
        w, h = render.screen.get_size()
        size = (max(1, (w + 1) // 2), max(1, (h + 1) // 2))
        if not settings["scenery_enabled"] or render.client_world.environment == 1:
            identity = ("disabled", id(render.client_world), render.client_world.environment, self.seed)
            if self.identity != identity:
                self.close()
                self.identity = identity
            if self.canvas is None:
                self.canvas = pygame.Surface((1, 1), pygame.SRCALPHA, 32)
                self.canvas.fill((0,0,0,0))
            self.scene_key = identity
            if compositor is not None:
                compositor.draw_scenery(self.scene_key, size, ())
            self.ready = True
            return
        self._worlds(render, settings, count)
        if compositor is None and (self.canvas is None or self.canvas.get_size() != size):
            self.canvas = pygame.Surface(size, pygame.SRCALPHA)
            self.scene_key = None
        state = render.current_sky_state or render.get_sky_state()
        day = round(max(state["daylight"], state["sky_light_weight"] * .85) * 8) / 8
        nether = render.client_world.environment == -1
        brightness = scenery_brightness(settings, state, nether)
        tw = round(state["twilight"] * 8) / 8
        from .atmosphere import mix
        fog_color = (78, 30, 36) if nether else mix(state["lower"], (255, 181, 113), tw * .50)
        fog_top = (67, 24, 36) if nether else mix(mix(state["upper"], state["lower"], .48), (160, 137, 171), tw * .65)
        fog_color = tuple(int(c) // 8 * 8 for c in fog_color)
        fog_top = tuple(int(c) // 8 * 8 for c in fog_top)
        cw, ch = size
        plans, requests = [], []
        for layer in range(count):
            factor = (0.055, 0.085, 0.125, 0.18)[layer + 4 - count]
            pixel = max(2, round(render.block_size * factor / 2))
            scroll = render.camera.x * pixel * settings["parallax"]
            # Each layer is an independent world, rendered around the same
            # camera coordinates at a smaller block size. Perspective follows
            # naturally from that scale; it is not a repeating painted strip.
            left = scroll - cw / 2
            first = math.floor(left / (WIDTH * pixel)) - 1
            last = math.floor((left + cw) / (WIDTH * pixel)) + 1
            baseline = ch * (0.76 + layer * 0.050) + (render.camera.y - 66) * pixel * 0.45
            top = round(baseline - (CEILING - 68) * pixel)
            fog = (0.66, 0.52, 0.37, 0.23)[layer + 4 - count]
            palette = (day, fog, fog_color, fog_top, nether,
                       0 if nether else round(getattr(render, "weather_intensity", 0)*8)/8)
            entries = []
            for rx in range(first, last + 1):
                raw_key = (layer, rx)
                dest = (round(rx * WIDTH * pixel - left), top)
                entries.append((raw_key, dest))
                requests.append((abs((rx + .5) * WIDTH * pixel - scroll), layer, rx))
            plans.append((layer, pixel, palette, entries))

        for key, future in tuple(self.pending.items()):
            if future.done():
                self.data[key] = future.result()
                del self.pending[key]
        for _, layer, rx in sorted(requests):
            key = (layer, rx)
            if key not in self.data and key not in self.pending and len(self.pending) < 8:
                self.pending[key] = self.executor.submit(self.worlds[layer].generate, rx)
        while len(self.data) > 192:
            self.data.popitem(last=False)

        if compositor is not None:
            gpu_plans = []
            budget = 2
            self.ready = True
            for layer, pixel, palette, entries in plans:
                tiles = []
                for raw_key, dest in entries:
                    key = (*raw_key, pixel, nether)
                    if compositor.has_scenery_tile(self.identity, key):
                        material = None
                    elif key in self.material_rasters:
                        self.material_rasters.move_to_end(key)
                        material, _ = self.material_rasters[key]
                    elif raw_key in self.data and budget:
                        material = self._material(render, self.data[raw_key], layer, pixel, nether)
                        budget -= 1
                    else:
                        self.ready = False
                        continue
                    tiles.append((key, material, dest))
                gpu_plans.append((pixel, palette, tiles))
            self.scene_key = (self.identity, size, tuple(
                (pixel, palette, tuple((key, dest) for key, _, dest in tiles))
                for pixel, palette, tiles in gpu_plans
            ))
            compositor.draw_scenery(self.scene_key, size, gpu_plans)
            return

        # At most two raster uploads per frame. Generation is numeric work on a
        # worker; every pygame operation stays on the render thread.
        budget = 2
        images = []
        self.ready = True
        for layer, pixel, palette, entries in plans:
            layer_images = []
            for raw_key, dest in entries:
                raster_key = (*raw_key, pixel, palette)
                image = self.rasters.get(raster_key)
                if image is None and raw_key in self.data and budget:
                    image = self._raster(render, self.data[raw_key], layer, pixel, palette)
                    self._put_raster(raster_key, image)
                    budget -= 1
                if image is None:
                    self.ready = False
                    old_key = self.previous.get(raster_key[:3])
                    image = self.rasters.get(old_key)
                    if image is not None:
                        self.rasters.move_to_end(old_key)
                else:
                    self.rasters.move_to_end(raster_key)
                if image is not None:
                    layer_images.append((image, dest))
            images.append(layer_images)
        scene_key = (gpu, self.identity, day, fog_color, fog_top, render.block_size,
                     None if gpu else brightness,
                     tuple(tuple((id(image), dest) for image, dest in layer) for layer in images))
        if self.scene_key != scene_key:
            self.canvas.fill((0, 0, 0, 0))
            for layer_images in images:
                self.canvas.blits(layer_images, doreturn=False)
                for image, (x, y) in layer_images:
                    if y + image.get_height() < ch:
                        color = image.get_at((0, image.get_height() - 1))
                        pygame.draw.rect(self.canvas, color, (x, y + image.get_height(), image.get_width(), ch))
            if not gpu:
                source = self.canvas.copy()
                pixels = pygame.surfarray.pixels3d(source)
                pixels[:] = np.clip(pixels * brightness, 0, 255)
                del pixels
                self.scene = pygame.transform.scale(source, (w, h))
            self.scene_key = scene_key
        if not gpu and self.scene is not None:
            render.screen.blit(self.scene, (0, 0))
