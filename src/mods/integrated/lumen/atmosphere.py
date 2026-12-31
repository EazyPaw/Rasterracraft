"""Visual-only atmospheric colors and the software sky fallback."""

import math

import numpy as np
import pygame
from .weather import storm_strength, WeatherMotion


def mix(a, b, weight):
    return tuple(round(x + (y - x) * weight) for x, y in zip(a, b))


def smooth(start, end, value):
    t = max(0, min(1, (value-start)/(end-start)))
    return t*t*(3-2*t)


def sky_state(render):
    weather = storm_strength(render)
    state = dict(render.get_sky_state(weather_intensity=weather,
                                    thunder_intensity=getattr(render,"thunder_intensity",0)*weather))
    state["lumen_weather"] = weather
    if render.client_world.environment == 1:
        state.update(upper=(15, 8, 29), lower=(70, 36, 91))
    if render.client_world.environment != 0:
        return state
    time = render.day_time % 24000
    dawn = smooth(22100,23700,time) if time > 18000 else 1-smooth(0,2600,time)
    dusk = smooth(9500,12000,time)*(1-smooth(13500,15800,time))
    twilight = max(dawn,dusk)*(1-weather)
    # The moon is already above the horizon during sunset. Its astronomical
    # visibility must not overwrite the red afterglow with a fully blue sky.
    state["night"] = smooth(13300,15800,time)*(1-smooth(21800,23900,time))*(1-weather)
    state["twilight"] = twilight
    sunset = 6000 < time < 18000
    red = smooth(10400,13500,time)
    dawn_time = time+24000 if time < 6000 else time
    warm_lower = mix((255,173,92),(235,62,39),red) if sunset else mix((246,108,71),(255,189,112),smooth(22200,25200,dawn_time))
    warm_upper = mix((131,124,176),(111,57,94),red) if sunset else (127,139,199)
    state["upper"] = mix(state["upper"], warm_upper, twilight*.88)
    state["lower"] = mix(state["lower"], warm_lower, twilight)
    state["twilight_color"] = warm_lower
    state["upper"] = mix(state["upper"], (10, 22, 58), state["night"])
    state["lower"] = mix(state["lower"], (33, 64, 137), state["night"])
    # Keep the normal game light weight; only presentation colors change.
    state["sun_visibility"] = render.get_body_visibility(render.get_body_lift(render.day_time, render.SUN_RISE_TICK))
    state["moon_visibility"] = render.get_body_visibility(render.get_body_lift(render.day_time, render.MOON_RISE_TICK))
    light = .16 + .84*state["daylight"]
    state["upper"] = mix(state["upper"], tuple(round(c*light) for c in (53, 65, 83)), weather * .78)
    state["lower"] = mix(state["lower"], tuple(round(c*light) for c in (139, 151, 162)), weather * .72)
    thunder = getattr(render,"thunder_intensity",0)*weather
    state["upper"] = tuple(round(c*(1-.30*thunder)) for c in state["upper"])
    state["lower"] = tuple(round(c*(1-.25*thunder)) for c in state["lower"])
    return state


def moon_illumination(render):
    return (1 + math.cos(render.get_moon_phase()*math.pi/4)) * .5


def celestial_position(render, rise):
    """Presentation orbit, leaving authoritative world time untouched."""
    lift = render.get_body_lift(render.day_time, rise)
    y = .66 - max(0, lift)*.54 + max(0, -lift)*.13
    return (round(render.SCREEN_WIDTH*.5), round(render.SCREEN_HEIGHT*y)), lift


class SoftwareSky:
    def __init__(self):
        self.key = None
        self.layer = None
        self.clouds = None
        self.cloud_identity = None
        self.cloud_tints = {}
        self.weather_motion = WeatherMotion()
        self.rainbow_key = None
        self.rainbow_layer = None

    def draw(self, render, settings, rainbow=None):
        render.update_day_time()
        render.update_weather()
        state = render.current_sky_state = sky_state(render)
        rainbow_strength = rainbow.update(render,pygame.time.get_ticks()/1000) if rainbow is not None else 0
        if render.client_world.environment == -1:
            render.screen.fill(state["lower"])
            return
        w, h = render.screen.get_size()
        weather = storm_strength(render)
        key = (w, h, int(render.day_time // 45), render.get_moon_phase(), round(weather * 16),
               round(getattr(render,"thunder_intensity",0)*weather*16), settings["bloom"])
        if key != self.key:
            size = (max(1, w // 4), max(1, h // 4))
            layer = pygame.Surface(size)
            xx, yy = np.meshgrid(np.arange(size[0]) * 4, np.arange(size[1]) * 4, indexing="ij")
            t = np.clip(yy / h, 0, 1)[..., None]
            colors = np.array(state["upper"])[None, None, :] * (1-t) + np.array(state["lower"])[None, None, :] * t
            sun, _ = celestial_position(render, render.SUN_RISE_TICK)
            dist = np.sqrt(((xx-sun[0])/h)**2 + ((yy-sun[1])/h)**2)
            warmth = np.array(mix((255, 246, 215), state["twilight_color"], state["twilight"]))
            energy = (np.exp(-dist*7)*.28 + np.exp(-dist*23)*.56) * state["sun_visibility"] * (1-weather) * settings["bloom"]
            colors += energy[..., None] * warmth[None, None, :]
            moon, _ = celestial_position(render, render.MOON_RISE_TICK)
            dist = np.sqrt(((xx-moon[0])/h)**2 + ((yy-moon[1])/h)**2)
            lunar = (np.exp(-dist*9)*.23 + np.exp(-dist*27)*.45) * state["moon_visibility"] * moon_illumination(render) * settings["bloom"] * (1-weather)
            colors += lunar[..., None] * np.array((68, 108, 255))[None, None, :]
            pixels = pygame.surfarray.pixels3d(layer)
            pixels[:] = np.clip(colors, 0, 255)
            del pixels
            self.layer = pygame.transform.smoothscale(layer, (w, h))
            if state["night"] > .08:
                render.draw_stars_on_layer(self.layer, round(150*state["night"]))
            self.key = key
        render.screen.blit(self.layer, (0, 0))
        # Original sprites, including the actual eight moon phases.
        for kind, rise, texture, size, visibility in (
            ("sun", render.SUN_RISE_TICK, render.sun_texture, .46, state["sun_visibility"]),
            ("moon", render.MOON_RISE_TICK, render.moon_phase_textures[render.get_moon_phase()], .38, state["moon_visibility"]),
        ):
            if visibility <= 0:
                continue
            body = dict(kind=kind, pos=celestial_position(render, rise)[0],
                        visibility=visibility * (1-weather), texture=texture,
                        tint=mix((255, 255, 245), (255, 230, 166), state["twilight"]) if kind == "sun" else None)
            render.draw_celestial_body(body, max(72, round(h * size)))
        if settings["rainbow"] and rainbow_strength > 0:
            self.draw_rainbow(render, rainbow_strength*state["daylight"]*state["sun_visibility"])
        self.draw_clouds(render, settings, state)

    def draw_rainbow(self, render, strength):
        w,h = render.screen.get_size()
        key = (w,h,round(strength*40))
        if key != self.rainbow_key:
            size = (max(1,math.ceil(w/4)),max(1,math.ceil(h/4)))
            xx,yy = np.meshgrid(np.arange(size[0])*4+2,np.arange(size[1])*4+2,indexing="ij")
            x,y = (xx-w*.5)/h,(yy-h*.81)/h
            band = np.floor((.57-np.sqrt(x*x+y*y))/.008).astype(int)
            valid = (y<-.025)&(band>=0)&(band<7)
            spectrum = np.array(((255,74,66),(255,153,61),(255,224,97),(99,219,122),
                                 (79,173,255),(110,110,242),(184,110,227)),dtype=np.uint8)
            layer = pygame.Surface(size,pygame.SRCALPHA,32)
            rgb = pygame.surfarray.pixels3d(layer)
            rgb[:] = spectrum[np.clip(band,0,6)]
            del rgb
            alpha = pygame.surfarray.pixels_alpha(layer)
            edge = np.clip((-y-.025)/.105,0,1)
            alpha[:] = np.round(valid*edge*edge*(3-2*edge)*(key[2]/40)*.32*255)
            del alpha
            self.rainbow_layer = pygame.transform.scale(layer,(size[0]*4,size[1]*4))
            self.rainbow_key = key
        render.screen.blit(self.rainbow_layer,(0,0))

    def draw_clouds(self, render, settings, state):
        identity = (id(render.client_world),getattr(render.client_world,"seed",None),
                    getattr(render.client,"seed",None),settings.get("world_seed"),settings["cloud_style"])
        if self.cloud_identity != identity:
            from .scenery_world import resolve_seed
            from .cloud_model import cloud_atlas
            seed, _ = resolve_seed(render.client, settings.get("world_seed"))
            self.clouds = cloud_atlas(seed, settings["cloud_style"])
            self.cloud_tints.clear()
            self.cloud_identity = identity
        w, h = render.screen.get_size()
        seconds = pygame.time.get_ticks()/1000
        motion = self.weather_motion.advance(seconds,getattr(render,"thunder_intensity",0) if settings["storm_effects"] else 0)
        places = ((.10,.10),(.70,.17),(.95,.23),(.30,.29),(.51,.36),(.08,.41),(.81,.43),(.39,.47))
        scales = (1.25,1.05,.95,.70,.58,.60,.47,.35)
        tint = mix((245,250,255), mix((255,222,180),state["twilight_color"],.45), state["twilight"])
        tint = mix(tint, (49,76,153), state["night"])
        tint = mix(tint, tuple(round(c * max(.22, state["daylight"])) for c in (68, 77, 90)), storm_strength(render)*.90)
        tint = tuple(c//8*8 for c in tint)
        for index, ((x,y), depth) in enumerate(zip(places, scales)):
            size = max(1, round(h*.40*depth))
            key = (index, size, tint)
            image = self.cloud_tints.get(key)
            if image is None:
                image = self.clouds.subsurface((index*128,0,128,128)).copy()
                image.fill((*tint,255),special_flags=pygame.BLEND_RGBA_MULT)
                image = pygame.transform.scale(image,(size,size))
                if len(self.cloud_tints)>32:
                    self.cloud_tints.clear()
                self.cloud_tints[key] = image
            cx = ((x+motion.cloud*depth-render.camera.x*render.block_size*.000008*depth+.24)%1.48)-.24
            cy = y+max(-30,min(30,render.camera.y-72))*.0003*depth
            render.screen.blit(image,(round(cx*w-size/2),round(cy*h-size/2)))
