"""Client-only precipitation, climate-local atmosphere and exposed wet ground."""

import math
from collections import OrderedDict

import pygame


def fog_atlas(seed):
    """32 separate seeded voxel silhouettes, packed into an 8 by 4 atlas."""
    import random
    import numpy as np
    rng = random.Random(int(seed)^0x517C9DA3)
    xx, yy = np.meshgrid(np.linspace(-1,1,64),np.linspace(-1,1,64),indexing="ij")
    field = np.zeros((512,256),dtype=np.float32)
    for i in range(32):
        puff = np.zeros((64,64),dtype=np.float32)
        for _ in range(rng.randrange(3,6)):
            cx,cy = rng.uniform(-.38,.38),rng.uniform(-.24,.24)
            rx,ry = rng.uniform(.27,.58),rng.uniform(.30,.62)
            distance = np.sqrt(((xx-cx)/rx)**2+((yy-cy)/ry)**2)
            edge = np.clip((1-distance)/.65,0,1)
            lobe = np.floor(edge*edge*(3-2*edge)*5)/5*rng.uniform(.16,.30)
            puff = 1-(1-puff)*(1-lobe)
        field[(i%8)*64:(i%8+1)*64,(i//8)*64:(i//8+1)*64] = np.minimum(puff,.38)
    image = pygame.Surface((512,256),pygame.SRCALPHA,32)
    pixels = pygame.surfarray.pixels3d(image)
    pixels[:] = np.round(field[:,:,None]*255)
    del pixels
    image.set_alpha(None)
    return image


class RainRainbow:
    """Presentation-only rain episode tracking; camera climate changes never trigger it."""
    def __init__(self):
        self.world = None
        self.last = None
        self.rained = False
        self.age = None

    def update(self, render, seconds):
        world = render.client_world
        if self.world is not world:
            self.world = world
            self.last = seconds
            self.rained = False
            self.age = None
        dt = max(0,min(.25,seconds-self.last))
        self.last = seconds
        overworld = world.environment == 0
        strength = getattr(render,"weather_intensity",0)
        if strength > .20:
            self.age = None
            self.rained = self.rained or overworld
        elif strength < .06 and self.rained:
            self.age = 0.0 if overworld else None
            self.rained = False
        if self.age is not None:
            self.age += dt
            if self.age >= 75:
                self.age = None
        if self.age is None or not overworld:
            return 0.0
        fade_in = min(1,self.age/3)
        fade_out = max(0,1-self.age/75)
        return fade_in*fade_out*fade_out*(1-strength)


def fog_puffs(seed):
    """Fixed volumes; depth and speed are independent, all velocities positive."""
    import random
    rng = random.Random(int(seed)^0x137AF1)
    shapes, motions = [], []
    for _ in range(32):
        shapes.append((rng.random()*288,rng.random()*144,rng.uniform(27,81),rng.uniform(9,27)))
        motions.append((rng.uniform(.22,1),rng.uniform(.40,1.35)))
    return tuple(shapes),tuple(motions)


class WeatherMotion:
    """Integrate positive velocities; never multiply absolute time by a gust."""
    def __init__(self):
        self.last = None
        self.cloud = self.fog = self.rain_x = self.rain_y = 0.0

    def advance(self, seconds, thunder):
        dt = 0 if self.last is None else max(0,min(.15,seconds-self.last))
        self.last = seconds
        thunder = max(0,min(1,thunder))
        gust = 1 + .14*math.sin(seconds*.63)+.07*math.sin(seconds*1.17)
        self.cloud += dt*(.0017+thunder*.004*gust)
        self.fog += dt*(.55+thunder*1.65)*gust
        fall = dt*(8+thunder*4)*gust
        self.rain_x += fall*(.22+thunder*.42)
        self.rain_y += fall
        return self


def storm_strength(render):
    """Dry biomes retain clear horizons; snow regions still get storm clouds.

    Blend across nearby columns instead of popping at a biome boundary. The
    server's precipitation classification also accounts for altitude.
    """
    strength = getattr(render, "weather_intensity", 0)
    world = render.client_world
    if strength <= .001 or world.environment != 0:
        return 0.0
    y = max(0, min(world.y_max - 1, math.floor(render.camera.y)))
    x = math.floor(render.camera.x)
    fraction = render.camera.x-x
    def coverage(center):
        return sum((13-abs(dx)) for dx in range(-12,13)
                   if world.get_precipitation_type(center+dx,y) in ("rain","snow"))/169
    return strength*(coverage(x)*(1-fraction)+coverage(x+1)*fraction)


def rain_coverage(world,x,y):
    """Short spatial feather into dry climates; snow remains snow."""
    kind = world.get_precipitation_type(x,y)
    if kind == "snow":
        return 0.0
    return sum((5-abs(dx)) for dx in range(-4,5)
               if world.get_precipitation_type(x+dx,y) == "rain")/25


def wet_surface(world, x, y, z):
    """Only exposed solid top faces receive rain, including the front plane."""
    if world.environment != 0 or world.get_precipitation_type(x, y + 1) != "rain":
        return False
    surface = world.get_precipitation_height(x, z)
    if surface is None or abs(surface - (y + 1)) > .01:
        return False
    # Foreground roofs shelter rear terrain, but rear walls do not magically
    # shelter a surface in front of them.
    roof = world.get_precipitation_height(x, 0) if z else surface
    return roof is not None and roof <= y + 1.01


class PixelRain:
    def __init__(self):
        self.tiles = OrderedDict()
        self.tile_bytes = 0

    def clear(self):
        self.tiles.clear()
        self.tile_bytes = 0

    def draw_column(self, render, kind, x, clip):
        if kind != "rain" or render.client_world.environment != 0:
            return False
        bs = max(1, round(render.block_size))
        strength = round(render.weather_intensity * 16) / 16
        sky = getattr(render,"current_sky_state",None) or {"daylight":1}
        light = .12+.65*sky["daylight"]
        getter = getattr(render,"get_world_light_tint",None)
        if getter is not None:
            light *= max(getter(x,render.camera.y))/255
        tint = round(max(.06,light)*16)/16
        slope = .7 if getattr(render,"thunder_intensity",0)>.5 else .22
        # Small repeating world-space cells, with separate deterministic
        # patterns per column. No particle objects or per-frame allocations.
        key = (bs, x % 17, strength, tint,slope)
        tile = self.tiles.get(key)
        if tile is None:
            tile = pygame.Surface((bs, bs * 6), pygame.SRCALPHA, 32)
            pixel = max(1, round(bs / 96))
            for i in range(15):
                value = ((x % 17) * 1103515245 + i * 2654435761 + 12345) & 0xffffffff
                px = value % max(1, bs - pixel * 6)
                py = ((value >> 9) + i * 29) % (bs * 6)
                length = max(8,round(bs*(.32+(value >> 19)%31/50)))
                alpha = round((18 + (value >> 23) % 29) * strength)
                # Integer staircase pixels, never an antialiased smooth line.
                for dy in range(length):
                    dx = round(dy*slope)
                    tail = .55 + .45 * dy/max(1,length-1)
                    pygame.draw.rect(tile, (round(235*tint), round(244*tint), round(255*tint), round(alpha*tail)),
                                     (px + dx, (py + dy) % tile.get_height(), pixel, 1))
            size = tile.get_width()*tile.get_height()*4
            while self.tiles and self.tile_bytes + size > 8*1024*1024:
                _, old = self.tiles.popitem(last=False)
                self.tile_bytes -= old.get_width()*old.get_height()*4
            self.tiles[key] = tile
            self.tile_bytes += size
        self.tiles.move_to_end(key)
        top = render.camera.y + render.SCREEN_HEIGHT / (2 * bs) - .5
        # Reuse the native precipitation clock (pause and time handling).
        scroll = render.day_time * .30 + abs(x * 17) * .07
        anchor = math.floor((top + scroll) / 6) * 6 - scroll
        sy = round(render.trans_world_location((x, anchor))[1])
        sx = round((x - render.camera.x - .5)*bs + render.SCREEN_WIDTH/2)
        drift = round((render.day_time * .10 * bs) % bs)
        while sy > clip.top:
            sy -= tile.get_height()
        for row in range(sy, clip.bottom, tile.get_height()):
            render.screen.blit(tile, (sx + drift, row))
            render.screen.blit(tile, (sx + drift - bs, row))
        return True
