"""Native water frames animated on GPU without rebuilding shaded sections."""
import pygame

from .lighting import block_at


# Green channel of wetTexture. Keep the wall and the depth of the
# water surface distinguishable without a second full-resolution layer.
WALLS = {"prismarine", "prismarine_bricks", "dark_prismarine", "sea_lantern", "gold_block", "wet_sponge"}


def water_mask(world, x, y):
    if x is None or y is None:
        return 0
    front, back = block_at(world,x,y), block_at(world,x,y,1)
    if front is not None and front.block_id == "water" and back is not None and back.block_id in WALLS:
        if front.get_texture_path() != "blocks.water_still":
            return 0
        # Encode the covered fraction, reserving 255 for plain water.
        return round(200 * front.fluid_height_ratio())
    water = [b for b in (front,back) if b is not None and b.block_id != "air"]
    if not water or any(b.block_id != "water" for b in water):
        return False
    for block in water:
        if block.level or block.falling or block.flow_direction:
            return False
        if not block._has_same_fluid_above():
            left,right = block.get_surface_edge_ratios()
            if abs(left-right) > .001:
                return False
    return 255


def eligible(world, x, y):
    return bool(water_mask(world, x, y))


class WaterAnimation:
    def __init__(self):
        self.sections = {}
        self.textures = {}
        self.composed = {}

    def clear(self):
        self.sections.clear()
        self.textures.clear()
        self.composed.clear()

    def precompose(self, render, front, back, size, x, y):
        if front.block_id != "water" or back.block_id != "water" or not eligible(render.client_world,x,y):
            return None
        f = self.texture(render,front,front.get_texture(size),x,y)
        b = self.texture(render,back,back.get_texture(size),x,y)
        if f is None or b is None:
            return None
        key = (f,b)
        result = self.composed.get(key)
        if result is None:
            result = pygame.Surface((size,max(f.get_height(),b.get_height())),pygame.SRCALPHA,32)
            result.blit(b,(0,result.get_height()-b.get_height()))
            result.blit(f,(0,result.get_height()-f.get_height()))
            if len(self.composed)>128:
                self.composed.clear()
            self.composed[key] = result
        return result

    def animation(self, render, sx, sy, version, paths, intervals):
        if "blocks.water_still" not in paths:
            return None
        key = (id(render.client_world),sx,sy,version)
        safe = self.sections.get(key)
        if safe is None:
            safe = True
            for x in range(sx*render.BLOCK_SECTION_WIDTH,(sx+1)*render.BLOCK_SECTION_WIDTH):
                for y in range(sy*render.BLOCK_SECTION_HEIGHT,(sy+1)*render.BLOCK_SECTION_HEIGHT):
                    front,back = block_at(render.client_world,x,y),block_at(render.client_world,x,y,1)
                    visible = (front,back) if front is None or front.has_transparent_pixels else (front,)
                    if any(b is not None and b.block_id == "water" and b.get_texture_path() == "blocks.water_still" for b in visible):
                        if not eligible(render.client_world,x,y):
                            safe = False
                            break
                if not safe:
                    break
            if len(self.sections)>512:
                self.sections.clear()
            self.sections[key] = safe
        return (tuple(p for p in paths if p != "blocks.water_still"),intervals) if safe else None

    def texture(self, render, block, texture, x, y):
        if not eligible(render.client_world,x,y) or block.get_texture_path() != "blocks.water_still":
            return None
        resources = render.client.resources_manager
        resources.get_texture_img("blocks.water_still")
        entry = resources.textures.get(("blocks.water_still",False,False,False))
        if not isinstance(entry,dict):
            return None
        base = entry["textures"][0]
        key = (base,render.block_size,texture.get_height())
        result = self.textures.get(key)
        if result is None:
            result = pygame.transform.scale(base,(render.block_size,render.block_size))
            result = result.subsurface((0,render.block_size-texture.get_height(),render.block_size,texture.get_height())).copy()
            if len(self.textures)>128:
                self.textures.clear()
            self.textures[key] = result
        return result
