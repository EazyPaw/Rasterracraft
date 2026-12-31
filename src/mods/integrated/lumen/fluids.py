"""Native water frames animated on GPU without rebuilding shaded sections."""
import pygame

from .lighting import block_at


# Green channel of wetTexture. Keep the wall and the depth of the
# water surface distinguishable without a second full-resolution layer.
WALLS = {"prismarine", "prismarine_bricks", "dark_prismarine", "sea_lantern", "gold_block", "wet_sponge"}


ANIMATED = {"sea_lantern": 1, "prismarine": 2}
PATHS = ("blocks.water_still", "blocks.sea_lantern", "blocks.prismarine_rough")


def material_code(front, back, mask=0):
    if front is None or front.block_id == "air":
        return ANIMATED.get(getattr(back, "block_id", None), 0)
    if mask and mask != 255:
        return ANIMATED.get(back.block_id, 3)
    return ANIMATED.get(front.block_id, 0)


def water_mask(world, x, y):
    if x is None or y is None:
        return 0
    front, back = block_at(world,x,y), block_at(world,x,y,1)
    if front is not None and front.block_id == "water" and back is not None and back.block_id in WALLS:
        if not (front.level or front.falling or front.flow_direction):
            above = block_at(world, x, y+1)
            if above is not None and (above.block_id == "water" or above.solid):
                return 200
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
        above = block_at(world, x, y+1, int(block is back))
        if above is None or above.block_id != "water":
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
        # Compute the height pair once. Full water sections share one
        # reference tile, including when these probes run during prefetch.
        heights = []
        for z, block in enumerate((front, back)):
            above = block_at(render.client_world, x, y+1, z)
            heights.append(size if above and above.block_id == "water"
                           else max(1, round(size*block.fluid_height_ratio())))
        key = (size, *heights)
        result = self.composed.get(key)
        if result is None:
            resources = render.client.resources_manager
            current = resources.get_texture_img(PATHS[0])
            entry = resources.textures.get((PATHS[0], False, False, False))
            base = entry["textures"][0] if isinstance(entry, dict) else current
            texture = pygame.transform.scale(base, (size,size))
            h = max(heights)
            result = pygame.Surface((size,h), pygame.SRCALPHA, 32)
            for height in reversed(heights):
                result.blit(texture, (0,h-height), (0,size-height,size,height))
            if len(self.composed)>128:
                self.composed.clear()
            self.composed[key] = result
        return result

    def animation(self, render, sx, sy, version, paths, intervals):
        if not any(p in PATHS or p == "blocks.water_flow" for p in paths):
            return None
        key = (id(render.client_world), sx, sy, version, paths)
        filtered = self.sections.get(key)
        if filtered is None:
            info = render.block_section_animation_cache.get((sx, sy, version))
            if not info:
                return None
            world = render.client_world

            def supported(path, x, y):
                mask = water_mask(world, x, y)
                if path in (PATHS[0], "blocks.water_flow"):
                    return bool(mask)
                code = material_code(block_at(world, x, y), block_at(world, x, y, 1), mask)
                return code == PATHS.index(path)

            filtered = tuple(p for p in paths if (p not in PATHS and p != "blocks.water_flow") or
                             not all(supported(p, x, y) for x, y in info[2][p]))
            if len(self.sections) > 512:
                self.sections.clear()
            self.sections[key] = filtered
        return filtered, intervals

    def texture(self, render, block, texture, x, y, z=0):
        if x is None or y is None:
            return None
        world = render.client_world
        code = ANIMATED.get(block.block_id, 0)
        mask = water_mask(world, x, y)
        if code:
            if z and material_code(block_at(world, x, y), block, mask) != code:
                return None
        elif not mask:
            return None
        elif mask != 255:
            # Store the undisturbed, shaded rear wall. The GPU composites
            # water once, without trying to invert a quantized alpha blend.
            key = ("clear", texture.get_size())
            if key not in self.textures:
                self.textures[key] = pygame.Surface(texture.get_size(), pygame.SRCALPHA, 32)
            return self.textures[key]
        resources = render.client.resources_manager
        entry = resources.textures.get((PATHS[code], False, False, False))
        if not isinstance(entry, dict):
            return None
        base = entry["textures"][0]
        key = (base, render.block_size, texture.get_height())
        result = self.textures.get(key)
        if result is None:
            result = pygame.transform.scale(base, (render.block_size, render.block_size))
            if texture.get_height() < render.block_size:
                result = result.subsurface((0, render.block_size-texture.get_height(),
                                           render.block_size, texture.get_height())).copy()
            if len(self.textures) > 128:
                self.textures.clear()
            self.textures[key] = result
        return result
