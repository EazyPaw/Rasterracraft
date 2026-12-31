# Commented and arranged by ChatGPT
"""
方块渲染 Mixin
==============
提供世界中方块的批量绘制功能，包括光照计算、环境光遮蔽 (AO)、
纹理着色与缓存等。
"""

import math as _math
import os
from time import perf_counter_ns
from typing import TYPE_CHECKING, Optional

import pygame
import numpy as np

from .constants import (
    BLOCK_LIGHT_LEVELS,
    BLOCK_LIGHT_TINT,
    BLOCK_RATIO_LEVELS,
    BLOCK_SECTION_LIGHT_LEVELS,
    BLOCK_SECTION_TINT_COLOR_STEP,
    BLOCK_TINT_COLOR_STEP,
)
from .render_utils import cyclic_lerp_color, lerp_color, quantize_color, quantize_unit

if TYPE_CHECKING:
    from src.server.block_class import Block


class BlockRenderMixin:
    """方块渲染 Mixin，提供光照+AO 方块绘制能力。

    需要宿主类提供以下属性：
        - screen: pygame 主 Surface
        - block_size: 方块渲染尺寸
        - camera: 相机对象（含 x, y 属性）
        - client_world: 世界对象（含 light_map, get_block 等）
        - current_sky_state: 当前天空状态
        - day_time: 当前游戏时间
        - gradient_cache, lit_tex_cache, corner_color_cache: 渲染缓存
        - MAX_GRADIENT_CACHE, MAX_LIT_CACHE, MAX_CORNER_COLOR_CACHE: 缓存上限
        - ao_multiple: AO 系数
        - debug: 调试开关
        - default_font: 默认字体
        - SKY_LOWER_KEYFRAMES: 天空下层颜色关键帧
    """

    @staticmethod
    def _make_corner_gradient(width, height, tl, tr, bl, br):
        """Sample shared vertex light at pixel centers, avoiding tile-edge jumps."""
        x = ((np.arange(width,dtype=np.float32)+.5)/width)[:,None]
        y = ((np.arange(height,dtype=np.float32)+.5)/height)[None,:,None]
        tl, tr, bl, br = (np.asarray(c,dtype=np.float32) for c in (tl,tr,bl,br))
        top, bottom = tl+(tr-tl)*x, bl+(br-bl)*x
        surface = pygame.Surface((width,height),pygame.SRCALPHA,32)
        surface.fill((0,0,0,255))
        pixels = pygame.surfarray.pixels3d(surface)
        pixels[:] = np.rint(top[:,None,:]*(1-y)+bottom[:,None,:]*y).astype(np.uint8)
        del pixels
        return surface

    @staticmethod
    def _surface_memory_bytes(surface: pygame.Surface) -> int:
        """返回 Surface 像素缓冲区的近似内存占用。"""
        width, height = surface.get_size()
        return width * height * surface.get_bytesize()

    def _trim_surface_cache(
        self,
        cache,
        max_entries: int,
        max_bytes: int | None = None,
        entry_bytes: int | None = None,
    ) -> None:
        """同时按条目数和像素字节数收紧 Surface LRU。"""
        if max_bytes is not None and entry_bytes is not None:
            max_entries = min(max_entries, max(1, max_bytes // entry_bytes))
        while len(cache) > max_entries:
            cache.popitem(last=False)
        if max_bytes is None or entry_bytes is not None:
            return
        total = getattr(cache, "byte_size", None)
        if total is None:
            total = sum(self._surface_memory_bytes(surface) for surface in cache.values())
        while cache and total > max_bytes:
            _, surface = cache.popitem(last=False)
            total -= self._surface_memory_bytes(surface)

    def _get_block_section_lighting_state(
        self,
        sky_light_weight: float,
        sky_color: tuple[int, int, int],
    ) -> tuple[float, tuple[int, int, int], tuple]:
        """将连续昼夜状态压缩为可复用的有限分区光照档位。"""
        weight_key, quantized_weight = quantize_unit(
            sky_light_weight, BLOCK_SECTION_LIGHT_LEVELS
        )
        quantized_color = quantize_color(
            sky_color, BLOCK_SECTION_TINT_COLOR_STEP
        )
        return quantized_weight, quantized_color, (weight_key, quantized_color)

    def _recycle_block_section_surface(self, surface: pygame.Surface) -> None:
        """在全局数量/字节预算内复用被淘汰的分区 Surface。"""
        pools = self.block_section_surface_pool
        max_entries = getattr(self, "MAX_BLOCK_SECTION_SURFACE_POOL", 0)
        max_bytes = getattr(self, "MAX_BLOCK_SECTION_SURFACE_POOL_BYTES", 0)
        if max_entries <= 0 or max_bytes <= 0:
            return

        pooled_surfaces = [item for pool in pools.values() for item in pool]
        if len(pooled_surfaces) >= max_entries:
            return
        used_bytes = sum(self._surface_memory_bytes(item) for item in pooled_surfaces)
        if used_bytes + self._surface_memory_bytes(surface) > max_bytes:
            return
        pools.setdefault(surface.get_size(), []).append(surface)

    def _compute_corner_color(
        self,
        brightness: float,
        sky_ratio: float,
        sky_color: tuple[int, int, int],
        occlusion: float = 1.0,
    ) -> tuple[int, int, int]:
        """根据亮度和天空/方块光源比例计算角落着色颜色。

                算法：
                - brightness=0 → (0,0,0)，brightness=1 → (255,255,255)
                - 中间亮度时混入光源色调（天空色或方块光源暖色）
                - 色调强度在亮度 0.5 时最大，两端收敛为纯灰阶

        :param brightness: 亮度值 [0, 1]
        :param sky_ratio: 天空光照占比 [0, 1]（0=纯方块光源，1=纯天空光源）
        :param sky_color: 天空颜色 RGB

        :return: 着色后的 RGB 颜色元组

        """
        environment = getattr(self.client_world, "environment", 0)
        if environment in (-1, 1):
            # No sky contribution, including at zero where a 0.5 fallback
            # would otherwise switch the ambient tint at the dark boundary.
            sky_ratio = 0.0
        b_key, b = quantize_unit(brightness, BLOCK_LIGHT_LEVELS)
        r_key, sky_ratio = quantize_unit(sky_ratio, BLOCK_RATIO_LEVELS)
        key = (b_key, r_key, sky_color if r_key else None, environment, occlusion)

        cache = self.corner_color_cache
        if key in cache:
            cache.move_to_end(key)
            return cache[key]

        if environment == 1:
            # EntityRenderer's End lightmap starts at (0.22, 0.28, 0.25)
            # even without skylight, and adds 0.75 times the local block light.
            result = tuple(min(255, round((ambient + .75 * b) * 255 * occlusion))
                           for ambient in (.22, .28, .25))
            cache[key] = result
            if len(cache) > self.MAX_CORNER_COLOR_CACHE:
                cache.popitem(last=False)
            return result
        if environment == -1:
            # WorldProviderHell: minimum ambient brightness 0.1.
            b = 0.1 + 0.9 * b / (4.0 - 3.0 * b)
        b *= occlusion
        base = int(b * 255)
        # 色调强度：亮度 0 和 1 时为 0，亮度 0.5 时最大（二次函数 b*(1-b)*4）
        tint_amount = b * (1.0 - b) * 4.0

        if tint_amount < 0.005:
            # 色调可忽略，直接返回灰阶
            result = (base, base, base)
        else:
            tint = lerp_color(BLOCK_LIGHT_TINT, sky_color, sky_ratio)
            # 保持亮度不变，只改变色相（通过缩放保持亮度分量）
            tint_lum = tint[0] * 0.299 + tint[1] * 0.587 + tint[2] * 0.114
            if tint_lum > 0:
                scale = base / tint_lum
                scaled = (
                    min(255, int(tint[0] * scale)),
                    min(255, int(tint[1] * scale)),
                    min(255, int(tint[2] * scale)),
                )
            else:
                scaled = (base, base, base)
            result = lerp_color((base, base, base), scaled, tint_amount)

        # 写入缓存并维持 LRU 淘汰
        cache[key] = result
        if len(cache) > self.MAX_CORNER_COLOR_CACHE:
            cache.popitem(last=False)
        return result

    def _get_block_section_version_key(
        self, section_x: int, section_y: int | None = None
    ) -> tuple[tuple[int, int], ...]:
        section_w = self.BLOCK_SECTION_WIDTH
        x0 = section_x * section_w
        x1 = x0 + section_w - 1
        first_rx = (x0 - 1) // 16
        last_rx = (x1 + 1) // 16
        versions = getattr(self.client_world, "_render_chunk_versions", {})
        revision = getattr(getattr(self, "extensions", None), "material_revision", 0)
        world = self.client_world
        if (section_y is not None and hasattr(world, "_render_full_versions")
                and section_w == world.RENDER_SECTION_WIDTH
                and self.BLOCK_SECTION_HEIGHT == world.RENDER_SECTION_HEIGHT):
            section = section_x, section_y
            return tuple((rx, world._render_section_versions.get(rx, {}).get(
                section, world._render_full_versions.get(rx, 0)))
                for rx in range(first_rx, last_rx + 1)) + (("materials", revision),)
        return tuple((rx, versions.get(rx, 0)) for rx in range(first_rx, last_rx + 1)) + (("materials", revision),)

    def _section_lighting(self, sx, sy, lighting):
        # GPU consumers shade albedo using the current light map. For a
        # software bake include light changes inside this AO footprint.
        updates = getattr(self.client_world, "_render_light_versions", None)
        if not updates or lighting == ("deferred",):
            return lighting
        w = self.BLOCK_SECTION_WIDTH
        changes = tuple(updates.get(rx, {}).get((sx, sy), 0)
                        for rx in range((sx*w-1)//16, ((sx+1)*w)//16+1))
        return (lighting, changes) if any(changes) else lighting

    def _block_section_has_geometry(self, section_x, section_y, version_key):
        key = (section_x, section_y, version_key)
        cache = getattr(self, "block_section_geometry_cache", None)
        if cache is None:
            cache = self.block_section_geometry_cache = {}
        if key not in cache:
            if len(cache) >= 1024:
                cache.clear()
            x0 = section_x * self.BLOCK_SECTION_WIDTH
            y0 = section_y * self.BLOCK_SECTION_HEIGHT
            world = self.client_world
            get_block = world.render_block_at if getattr(world, "_piston_cells", None) else world.get_block
            cache[key] = any(
                block is not None and block.block_id != "air"
                for x in range(x0, x0 + self.BLOCK_SECTION_WIDTH)
                for y in range(y0, y0 + self.BLOCK_SECTION_HEIGHT)
                for block in (get_block(x, y, 0), get_block(x, y, 1))
            )
        return cache[key]

    def _texture_path_can_animate(self, texture_path: str | None) -> bool:
        if not texture_path:
            return False

        cache = self.animated_texture_path_cache
        if texture_path in cache:
            return cache[texture_path]

        resource_manager = self.client.resources_manager
        is_animated = getattr(resource_manager, "is_texture_animated", None)
        if callable(is_animated):
            animated = is_animated(texture_path)
            cache[texture_path] = animated
            return animated

        parts = texture_path.split(".")
        if len(parts) < 2:
            cache[texture_path] = False
            return False
        category = parts[0]
        file_path = "/".join(parts[1:])
        meta_path = f"assets/minecraft/textures/{category}/{file_path}.png.mcmeta"
        animated = os.path.exists(meta_path)
        cache[texture_path] = animated
        return animated

    def _block_can_animate(self, block: Optional["Block"]) -> bool:
        if block is None or block.block_id == "air":
            return False
        return self._texture_path_can_animate(self._get_block_texture_path(block))

    def _animated_texture_path(self, block: Optional["Block"]) -> str | None:
        if not self._block_can_animate(block):
            return None
        return self._get_block_texture_path(block)

    @staticmethod
    def _get_block_texture_path(block: Optional["Block"]) -> str | None:
        if block is None:
            return None
        path_getter = getattr(block, "get_texture_path", None)
        if callable(path_getter):
            return path_getter()
        return getattr(block, "_texture_path", None)

    def _surface_has_partial_alpha(self, surface: pygame.Surface | None) -> bool:
        if surface is None or not (surface.get_flags() & pygame.SRCALPHA):
            return False

        key = id(surface)
        cache = self.partial_alpha_surface_cache
        if key in cache:
            return cache[key]

        alpha = pygame.surfarray.pixels_alpha(surface)
        has_partial = bool(((alpha > 0) & (alpha < 255)).any())
        del alpha
        cache[key] = has_partial
        return has_partial

    def _block_has_partial_alpha(self, block: Optional["Block"]) -> bool:
        if block is None or block.block_id == "air" or not block.has_transparent_pixels:
            return False
        return self._surface_has_partial_alpha(block.get_texture(self.block_size))

    def _can_precompose_materials(self, front, back, size, x, y):
        if not front.can_precompose_with(back):
            return False
        extensions = getattr(self, "extensions", None)
        if extensions is not None and extensions.run("block_precompose",self,front,back,size,x,y) is not None:
            return True
        if extensions is not None and extensions._stages["block_texture"]:
            for z, block in ((0, front), (1, back)):
                texture = block.get_texture(size)
                material = extensions.run("block_texture", self, block, texture, x, y, z)
                if material is not None and material is not texture:
                    # Draw both layers independently so a raw precomposition
                    # cannot bypass a position-dependent material replacement.
                    return False
        return True

    def _precomposed_material(self, front, back, size, x, y):
        extensions = getattr(self,"extensions",None)
        material = extensions.run("block_precompose",self,front,back,size,x,y) if extensions is not None else None
        return material if material is not None else front.get_precomposed_texture(size,back)

    def _block_section_requires_direct_draw(
        self,
        section_x: int,
        section_y: int,
        version_key: tuple[tuple[int, int], ...],
    ) -> bool:
        probe_key = (section_x, section_y, version_key)
        cache = self.block_section_direct_cache
        if probe_key in cache:
            cache.move_to_end(probe_key)
            return cache[probe_key]

        section_w = self.BLOCK_SECTION_WIDTH
        section_h = self.BLOCK_SECTION_HEIGHT
        x0 = section_x * section_w
        y0 = section_y * section_h
        x1 = x0 + section_w - 1
        y1 = y0 + section_h - 1
        get_block = self.client_world.get_block
        requires_direct = False

        for x in range(x0, x1 + 1):
            for y in range(y0, y1 + 1):
                b0 = get_block(x, y, 0)
                if b0 is None or not b0.has_transparent_pixels:
                    continue
                b1 = get_block(x, y, 1)
                if b1 is None or b1.block_id == "air":
                    continue
                if self._block_has_partial_alpha(b0) and self._block_has_partial_alpha(
                    b1
                ):
                    if self._can_precompose_materials(b0, b1, self.block_size, x, y):
                        continue
                    requires_direct = True
                    break
            if requires_direct:
                break

        cache[probe_key] = requires_direct
        if len(cache) > self.MAX_BLOCK_SECTION_DIRECT_CACHE:
            cache.popitem(last=False)
        return requires_direct

    def _get_block_section_render_padding(
        self,
        section_x: int,
        section_y: int,
        version_key: tuple[tuple[int, int], ...],
    ) -> int:
        bs = self.block_size
        probe_key = (section_x, section_y, bs, version_key)
        cache = self.block_section_padding_cache
        if probe_key in cache:
            cache.move_to_end(probe_key)
            return cache[probe_key]

        section_w = self.BLOCK_SECTION_WIDTH
        section_h = self.BLOCK_SECTION_HEIGHT
        x0 = section_x * section_w
        y0 = section_y * section_h
        max_offset = 0.0
        get_block = self.client_world.get_block
        for x in range(x0, x0 + section_w):
            for y in range(y0, y0 + section_h):
                for z in (0, 1):
                    block = get_block(x, y, z)
                    offset_x, offset_y = getattr(block, "render_offset_blocks", (0.0, 0.0))
                    max_offset = max(max_offset, abs(offset_x), abs(offset_y),
                                     getattr(block, "render_padding_blocks", 0.0))

        padding = _math.ceil(max_offset * bs)
        cache[probe_key] = padding
        if len(cache) > self.MAX_BLOCK_SECTION_PADDING_CACHE:
            cache.popitem(last=False)
        return padding

    def _get_block_section_animation_key(
        self,
        section_x: int,
        section_y: int,
        version_key: tuple[tuple[int, int], ...],
    ):
        probe_key = (section_x, section_y, version_key)
        cache = self.block_section_animation_cache
        if probe_key in cache:
            cache.move_to_end(probe_key)
            texture_paths, animation_intervals, _ = cache[probe_key]
        else:
            section_w = self.BLOCK_SECTION_WIDTH
            section_h = self.BLOCK_SECTION_HEIGHT
            x0 = section_x * section_w
            y0 = section_y * section_h
            x1 = x0 + section_w - 1
            y1 = y0 + section_h - 1
            world = self.client_world
            get_block = world.render_block_at if getattr(world, "_piston_cells", None) else world.get_block
            paths: dict[str, set[tuple[int, int]]] = {}
            intervals: set[int] = set()

            def record_animation(block):
                if getattr(block, "local_sprite", False):
                    paths.setdefault("@circuit", set()).add((x, y))
                path = self._animated_texture_path(block)
                if path is not None:
                    paths.setdefault(path, set()).add((x, y))
                interval = getattr(block, "render_animation_interval_ms", 0)
                if interval > 0:
                    intervals.add(interval)

            for x in range(x0, x1 + 1):
                for y in range(y0, y1 + 1):
                    b0 = get_block(x, y, 0)
                    record_animation(b0)
                    b1 = get_block(x, y, 1)
                    if b0 is not None and b0.has_transparent_pixels:
                        record_animation(b1)

            texture_paths = tuple(sorted(path for path in paths if path != "@circuit"))
            animation_intervals = tuple(sorted(intervals))
            cache[probe_key] = (texture_paths, animation_intervals, paths)
            if len(cache) > self.MAX_BLOCK_SECTION_ANIMATION_CACHE:
                cache.popitem(last=False)

        circuits = cache[probe_key][2].get("@circuit")
        if not texture_paths and not animation_intervals and not circuits:
            return 0

        extensions = getattr(self,"extensions",None)
        override = extensions.run("block_animation", self, section_x, section_y,
                                  version_key, texture_paths, animation_intervals) if extensions is not None else None
        if override is not None:
            texture_paths, animation_intervals = override

        frame_keys = [(interval, pygame.time.get_ticks() // interval) for interval in animation_intervals]
        if circuits:
            revisions = getattr(self.client_world, "_circuit_frames", {})
            frame_keys.extend((("@circuit", x, y), revisions.get(x // 16, {}).get((x, y), 0))
                              for x, y in circuits)
        get_animation_key = self.client.resources_manager.get_texture_animation_key
        for texture_path in texture_paths:
            frame_key = get_animation_key(texture_path)
            if frame_key is not None:
                frame_keys.append(frame_key)
        return tuple(frame_keys) if frame_keys else 0

    def changed_animation_cells(self, sx, sy, version, old_frames, new_frames):
        """Return dirty world cells, or None when the entire section is needed."""
        if not old_frames or not new_frames:
            return None
        info = self.block_section_animation_cache.get((sx, sy, version))
        if not info or self._get_block_section_render_padding(sx, sy, version):
            return None
        previous, current = dict(old_frames), dict(new_frames)
        if previous.keys() != current.keys():
            return None
        cells = set()
        for key, frame in current.items():
            if previous[key] == frame:
                continue
            if isinstance(key, tuple) and key[0] == "@circuit":
                cells.add(key[1:])
                continue
            if not isinstance(key, tuple) or key[0] not in {
                "blocks.sea_lantern", "blocks.prismarine_rough", "blocks.water_still", "blocks.water_flow"
            }:
                return None
            positions = info[2].get(key[0])
            if not positions:
                return None
            cells.update(positions)
        return cells or None

    def _render_block_range(
        self,
        target: pygame.Surface,
        block_size: int,
        cam_x: float,
        cam_y: float,
        width: int,
        height: int,
        x_start: int,
        x_end: int,
        y_start: int,
        y_end: int,
        sky_light_weight: float,
        sky_color: tuple[int, int, int] | None,
        *,
        debug: bool = False,
        changed_cells=None,
        corner_cache=None,
    ) -> None:
        cw = self.client_world
        light_map = cw.light_map
        sky_light_map = getattr(cw, "sky_light_map", {})
        block_light_map = getattr(cw, "block_light_map", {})
        get_light_snapshot = getattr(cw, "get_light_snapshot", None)
        get_block = cw.render_block_at if getattr(cw, "_piston_cells", None) else cw.get_block
        ao_mul = self.ao_multiple
        font = self.default_font

        if changed_cells:
            origin_x, origin_y = x_start, y_end
            xs, ys = zip(*changed_cells)
            x_start, x_end = min(xs), max(xs)
            y_start, y_end = min(ys), max(ys)

        # 扩展一圈用于 AO / 光照邻域计算。
        x_min = x_start - 1
        x_max = x_end + 1
        y_min = y_start - 1
        y_max = y_end + 1

        x_len = x_max - x_min + 1
        y_len = y_max - y_min + 1

        block_info = [[0] * y_len for _ in range(x_len)]
        blocks0: list[list[Optional["Block"]]] = [[None] * y_len for _ in range(x_len)]
        blocks1: list[list[Optional["Block"]]] = [[None] * y_len for _ in range(x_len)]
        light_levels = [[0.0] * y_len for _ in range(x_len)]
        sky_levels = [[0.0] * y_len for _ in range(x_len)]
        block_light_levels = [[0.0] * y_len for _ in range(x_len)]

        for i in range(x_len):
            x = x_min + i
            chunk_light = light_map.get(x // 16)
            chunk_sky_light = sky_light_map.get(x // 16)
            chunk_block_light = block_light_map.get(x // 16)
            if callable(get_light_snapshot):
                chunk_light, chunk_sky_light, chunk_block_light = get_light_snapshot(
                    x // 16
                )
            local_x = x % 16
            for j in range(y_len):
                y = y_min + j
                b0 = get_block(x, y, 0)
                b1 = get_block(x, y, 1)
                solid0 = 1 if (b0 and b0.solid) else 0
                solid1 = 1 if (b1 and b1.solid) else 0
                block_info[i][j] = solid0 | (solid1 << 1)
                blocks0[i][j] = b0
                blocks1[i][j] = b1

                if chunk_sky_light is not None and chunk_block_light is not None:
                    if y >= chunk_sky_light.shape[1]:
                        sky_light = 15.0
                        block_light = 0.0
                    elif y >= 0:
                        sky_light = float(chunk_sky_light[local_x, y])
                        block_light = float(chunk_block_light[local_x, y])
                    else:
                        sky_light = 0.0
                        block_light = 0.0
                    sky_levels[i][j] = sky_light / 15.0 * sky_light_weight
                    block_light_levels[i][j] = block_light / 15.0
                    light_levels[i][j] = min(
                        1.0, sky_levels[i][j] + block_light_levels[i][j]
                    )
                elif chunk_light is not None and 0 <= y < chunk_light.shape[1]:
                    light_levels[i][j] = (
                        chunk_light[local_x, y] * sky_light_weight / 15.0
                    )
                    sky_levels[i][j] = light_levels[i][j]
                    block_light_levels[i][j] = 0.0

        def is_solid(x: int, y: int, z: int) -> bool:
            if x < x_min or x > x_max or y < y_min or y > y_max:
                return True
            i = x - x_min
            j = y - y_min
            return (block_info[i][j] & (1 << z)) != 0

        def get_light(x: int, y: int) -> float:
            if x < x_min or x > x_max or y < y_min or y > y_max:
                return 0.0
            return light_levels[x - x_min][y - y_min]

        def get_sky(x: int, y: int) -> float:
            if x < x_min or x > x_max or y < y_min or y > y_max:
                return 0.0
            return sky_levels[x - x_min][y - y_min]

        def get_block_l(x: int, y: int) -> float:
            if x < x_min or x > x_max or y < y_min or y > y_max:
                return 0.0
            return block_light_levels[x - x_min][y - y_min]

        if not debug and not changed_cells:
            first_block = blocks0[1][1] if x_len > 2 and y_len > 2 else None
            can_tile_section = (
                first_block is not None
                and first_block.block_id != "air"
                and first_block.render_offset_blocks == (0.0, 0.0)
            )
            first_tex = (
                first_block.get_texture(block_size) if can_tile_section else None
            )
            extensions = getattr(self, "extensions", None)
            if can_tile_section and first_tex is not None and extensions is not None:
                # A material hook may depend on each block's world position.
                # Probe with None coordinates before repeating a single tile.
                material = extensions.run("block_texture", self, first_block, first_tex, None, None, 0)
                if material is not None and material is not first_tex:
                    can_tile_section = False
            if (
                first_tex is None
                or first_tex.get_width() != block_size
                or first_tex.get_height() > block_size
            ):
                can_tile_section = False

            if can_tile_section:
                first_block_id = first_block.block_id
                first_tex_id = id(first_tex)
                sample_light = light_levels[0][0]
                sample_sky = sky_levels[0][0]
                sample_block_l = block_light_levels[0][0]

                for i in range(x_len):
                    for j in range(y_len):
                        if (
                            light_levels[i][j] != sample_light
                            or sky_levels[i][j] != sample_sky
                            or block_light_levels[i][j] != sample_block_l
                        ):
                            can_tile_section = False
                            break
                    if not can_tile_section:
                        break

            if can_tile_section:
                for x in range(x_start, x_end + 1):
                    i = x - x_min
                    for y in range(y_start, y_end + 1):
                        j = y - y_min
                        b0 = blocks0[i][j]
                        b1 = blocks1[i][j]
                        if (
                            b0 is None
                            or b0.block_id != first_block_id
                            or b0.light_source != first_block.light_source
                            or b0.has_transparent_pixels != first_block.has_transparent_pixels
                            or (b0.has_transparent_pixels and b1 is not None and b1.block_id != "air")
                            or b0.render_offset_blocks != (0.0, 0.0)
                            or id(b0.get_texture(block_size)) != first_tex_id
                        ):
                            can_tile_section = False
                            break
                    if not can_tile_section:
                        break

            if can_tile_section:
                tile = pygame.Surface(
                    (block_size, block_size), pygame.SRCALPHA
                ).convert_alpha()
                tile.fill((0, 0, 0, 0))
                self._draw_block_optimized(
                    tile,
                    block_size,
                    x_start,
                    y_start + 1,
                    block_size,
                    block_size,
                    x_start,
                    y_start,
                    0,
                    first_block,
                    light_levels,
                    block_info,
                    is_solid,
                    get_light,
                    get_sky,
                    get_block_l,
                    sky_color,
                    x_min,
                    y_min,
                    ao_mul,
                    False,
                    font,
                )
                blits = []
                for x in range(x_start, x_end + 1):
                    sx = (x - cam_x - 0.5) * block_size + width // 2
                    for y in range(y_start, y_end + 1):
                        sy = height - (
                            ((y + 1) - cam_y + 0.5) * block_size + height // 2
                        )
                        blits.append((tile, (sx, sy)))
                target.blits(blits, doreturn=False)
                return

        for x in range(x_start, x_end + 1):
            i = x - x_min
            for y in range(y_start, y_end + 1):
                j = y - y_min
                b0 = blocks0[i][j]
                b1 = blocks1[i][j]
                if changed_cells:
                    if (x, y) not in changed_cells:
                        continue
                    target.fill((0, 0, 0, 0), ((x - origin_x) * block_size,
                                (origin_y - y) * block_size, block_size, block_size))
                precomposed_texture = None

                if (
                    b1 is not None
                    and b1.block_id != "air"
                    and b0 is not None
                    and b0.has_transparent_pixels
                ):
                    if self._can_precompose_materials(b0, b1, block_size, x, y):
                        precomposed_texture = self._precomposed_material(b0, b1, block_size, x, y)
                    if precomposed_texture is None:
                        self._draw_block_optimized(
                            target,
                            block_size,
                            cam_x,
                            cam_y,
                            width,
                            height,
                            x,
                            y,
                            1,
                            b1,
                            light_levels,
                            block_info,
                            is_solid,
                            get_light,
                            get_sky,
                            get_block_l,
                            sky_color,
                            x_min,
                            y_min,
                            ao_mul,
                            debug,
                            font,
                            corner_cache=corner_cache,
                        )

                if b0 is not None and b0.block_id != "air":
                    self._draw_block_optimized(
                        target,
                        block_size,
                        cam_x,
                        cam_y,
                        width,
                        height,
                        x,
                        y,
                        0,
                        b0,
                        light_levels,
                        block_info,
                        is_solid,
                        get_light,
                        get_sky,
                        get_block_l,
                        sky_color,
                        x_min,
                        y_min,
                        ao_mul,
                        debug,
                        font,
                        texture_override=precomposed_texture,
                        corner_cache=corner_cache,
                    )

    def _get_block_section_surface(
        self,
        section_x: int,
        section_y: int,
        sky_light_weight: float,
        sky_color: tuple[int, int, int],
        lighting_key: tuple,
        version_key: tuple[tuple[int, int], ...],
        tick_key: int,
    ) -> pygame.Surface:
        bs = self.block_size
        section_w = self.BLOCK_SECTION_WIDTH
        section_h = self.BLOCK_SECTION_HEIGHT
        x0 = section_x * section_w
        y0 = section_y * section_h
        x1 = x0 + section_w - 1
        y1 = y0 + section_h - 1
        key = (
            section_x,
            section_y,
            bs,
            lighting_key,
            tick_key,
            version_key,
        )

        cache = self.block_section_cache
        if key in cache:
            cache.move_to_end(key)
            return cache[key]

        profile = getattr(self, "frame_profile", None)
        started = perf_counter_ns() if profile else 0
        padding = self._get_block_section_render_padding(
            section_x, section_y, version_key
        )
        surface_w = section_w * bs + padding * 2
        surface_h = section_h * bs + padding * 2
        pool_key = (surface_w, surface_h)

        # 一个世界分区只保留当前版本。昼夜、动画帧或区块版本变化时复用旧
        # Surface，避免连续光照状态把大图缓存灌满后再触发大量分配/回收。
        old_keys = [
            old_key
            for old_key in cache
            if old_key[0] == section_x
            and old_key[1] == section_y
            and old_key[2] == bs
        ]
        # A frame change of a tile-sized material needs only its own cells.
        # Repaint both layers there. Lighting, geometry or padding changes
        # still require the original full rebuild.
        changed_cells = None
        surface = None
        for old_key in old_keys:
            # A blinking lamp usually alternates between two illumination maps.
            # Keep one previous variant under the normal global memory limit.
            if (old_key == old_keys[-1] and old_key[5] == version_key
                    and old_key[3] != lighting_key and len(lighting_key) == 2
                    and isinstance(lighting_key[0], tuple) and old_key[3][0] == lighting_key[0]):
                continue
            old_surface = cache.pop(old_key)
            if not padding and old_key[3] == lighting_key and old_key[5] == version_key:
                changed_cells = self.changed_animation_cells(
                    section_x, section_y, version_key, old_key[4], tick_key
                )
                if changed_cells:
                    surface = old_surface
                    continue
            self._recycle_block_section_surface(old_surface)

        incoming_bytes = surface_w * surface_h * 4
        max_cache_bytes = getattr(
            self, "MAX_BLOCK_SECTION_CACHE_BYTES", incoming_bytes
        )
        # Keep the visible working set plus one section border resident.
        # A fixed 32 MiB limit thrashed at high zoom/resolution, rebuilding
        # even unchanged water sections every frame. Still bound total RAM.
        visible_sections = ((_math.ceil(self.SCREEN_WIDTH/(section_w*bs))+2) *
                            (_math.ceil(self.SCREEN_HEIGHT/(section_h*bs))+2))
        max_cache_bytes = max(max_cache_bytes,min(192*1024*1024,visible_sections*incoming_bytes))
        max_entries = max(self.MAX_BLOCK_SECTION_CACHE,min(768,visible_sections))
        cache_bytes = sum(self._surface_memory_bytes(item) for item in cache.values())
        while cache and (
            len(cache) >= max_entries
            or cache_bytes + incoming_bytes > max_cache_bytes
        ):
            _, old_surface = cache.popitem(last=False)
            cache_bytes -= self._surface_memory_bytes(old_surface)
            self._recycle_block_section_surface(old_surface)

        if surface is None:
            pool = self.block_section_surface_pool.get(pool_key)
            if pool:
                surface = pool.pop()
                if not pool:
                    self.block_section_surface_pool.pop(pool_key, None)
            else:
                surface = pygame.Surface(
                    (surface_w, surface_h), pygame.SRCALPHA
                ).convert_alpha()
            surface.fill((0, 0, 0, 0))

        # The same section surface can be recycled for another location.
        # Only a partial redraw guarantees unchanged light and geometry.
        colors = getattr(self, "block_section_colors", None)
        corner_cache = None
        if colors is not None:
            if not changed_cells:
                colors.pop(surface, None)
            if tick_key:
                corner_cache = colors.setdefault(surface, {})
        local_cam_x = x0 + section_w / 2 - 0.5
        local_cam_y = y0 + section_h / 2 + 0.5
        self._render_block_range(
            surface,
            bs,
            local_cam_x,
            local_cam_y,
            surface_w,
            surface_h,
            x0,
            x1,
            y0,
            y1,
            sky_light_weight,
            None if lighting_key == ("deferred",) else sky_color,
            debug=False,
            changed_cells=changed_cells,
            corner_cache=corner_cache,
        )

        cache[key] = surface
        bounds = getattr(self, "block_section_bounds", None)
        if bounds is not None:
            bounds[surface] = surface.get_bounding_rect()
        if profile:
            profile.detail("blocks.section_rebuild", started)
        return surface

    def _trim_distant_animated_sections(
        self,
        sx_start: int,
        sx_end: int,
        sy_start: int,
        sy_end: int,
    ) -> None:
        cache = self.block_section_cache
        if not cache:
            return

        min_x = sx_start - 1
        max_x = sx_end + 1
        min_y = sy_start - 1
        max_y = sy_end + 1
        for key in list(cache.keys()):
            section_x, section_y, _, _, tick_key, _ = key
            if tick_key == 0:
                continue
            if min_x <= section_x <= max_x and min_y <= section_y <= max_y:
                continue

            self._recycle_block_section_surface(cache.pop(key))

    def _prefetch_block_sections(
        self,
        sx_start: int,
        sx_end: int,
        sy_start: int,
        sy_end: int,
        dx: float,
        dy: float,
        sky_light_weight: float,
        sky_color: tuple[int, int, int],
        lighting_key: tuple,
    ) -> bool:
        budget = self.MAX_BLOCK_SECTION_PREFETCH_PER_FRAME
        if lighting_key == ("deferred",):
            budget = min(budget, 1)
        if budget <= 0:
            return False

        candidates: list[tuple[int, int]] = []
        if dx > 0.01:
            candidates.extend((sx_end + 1, sy) for sy in range(sy_start, sy_end + 1))
            candidates.extend((sx_end + 2, sy) for sy in range(sy_start, sy_end + 1))
        elif dx < -0.01:
            candidates.extend((sx_start - 1, sy) for sy in range(sy_start, sy_end + 1))
            candidates.extend((sx_start - 2, sy) for sy in range(sy_start, sy_end + 1))

        if dy > 0.01:
            candidates.extend((sx, sy_end + 1) for sx in range(sx_start, sx_end + 1))
            candidates.extend((sx, sy_end + 2) for sx in range(sx_start, sx_end + 1))
        elif dy < -0.01:
            candidates.extend((sx, sy_start - 1) for sx in range(sx_start, sx_end + 1))
            candidates.extend((sx, sy_start - 2) for sx in range(sx_start, sx_end + 1))

        built = 0
        seen: set[tuple[int, int]] = set()
        for section_x, section_y in candidates:
            candidate = (section_x, section_y)
            if candidate in seen:
                continue
            seen.add(candidate)

            version_key = self._get_block_section_version_key(section_x, section_y)
            if not self._block_section_has_geometry(section_x, section_y, version_key):
                continue
            if self._block_section_requires_direct_draw(
                section_x, section_y, version_key
            ):
                continue
            tick_key = self._get_block_section_animation_key(
                section_x, section_y, version_key
            )
            if tick_key != 0:
                continue
            local_light = self._section_lighting(section_x, section_y, lighting_key)
            key = (
                section_x,
                section_y,
                self.block_size,
                local_light,
                tick_key,
                version_key,
            )
            if key in self.block_section_cache:
                continue

            self._get_block_section_surface(
                section_x,
                section_y,
                sky_light_weight,
                sky_color,
                local_light,
                version_key,
                tick_key,
            )
            built += 1
            if built >= budget:
                return True
        return False

    def _draw_block_section_cached(self) -> bool:
        if self.debug:
            return False

        screen = self.screen
        block_size = self.block_size
        if block_size <= 0:
            return False

        cam_x = self.camera.x
        cam_y = self.camera.y
        width = self.SCREEN_WIDTH
        height = self.SCREEN_HEIGHT

        sky_state = self.current_sky_state or self.get_sky_state()
        sky_light_weight = sky_state["sky_light_weight"]
        night_tint = (36, 48, 128)
        sky_color = lerp_color(
            cyclic_lerp_color(self.SKY_LOWER_KEYFRAMES, self.day_time),
            sky_state["twilight_color"],
            sky_state["twilight"],
        )
        sky_color = lerp_color(sky_color, night_tint, sky_state["night"] * 0.85)
        sky_color = quantize_color(sky_color, BLOCK_TINT_COLOR_STEP)
        sky_light_weight, sky_color, lighting_key = (
            self._get_block_section_lighting_state(sky_light_weight, sky_color)
        )

        if sky_state.get("defer_block_light"):
            lighting_key = ("deferred",)

        x_blocks = _math.ceil(width / block_size)
        y_blocks = _math.ceil(height / block_size)
        x_start = int(cam_x - x_blocks // 2 - 1)
        x_end = int(cam_x + x_blocks // 2 + 2)
        y_start = int(cam_y - y_blocks // 2 - 1)
        y_end = int(cam_y + y_blocks // 2 + 2)

        section_w = self.BLOCK_SECTION_WIDTH
        section_h = self.BLOCK_SECTION_HEIGHT
        sx_start = x_start // section_w
        sx_end = x_end // section_w
        sy_start = y_start // section_h
        sy_end = y_end // section_h

        last_cam = self._last_block_cache_cam
        velocity_x = 0.0 if last_cam is None else cam_x - last_cam[0]
        velocity_y = 0.0 if last_cam is None else cam_y - last_cam[1]
        self._last_block_cache_cam = (cam_x, cam_y)
        extensions = getattr(self, "extensions", None)
        # Only an exclusive section consumer may short-circuit traversal.
        # Animations, direct drawing and multi-mod hooks keep normal dispatch.
        if (extensions is not None and extensions._stages.get("block_batch")
                and all(len(extensions._stages[name]) == 1 for name in
                        ("block_section", "block_animation", "block_precompose", "block_texture"))):
            key = (id(self.client_world), self.client_world._render_revision,
                   extensions.material_revision, block_size, lighting_key,
                   sx_start, sx_end, sy_start, sy_end)
            if extensions.run("block_batch", self, key):
                # Warm the next strip incrementally on cache hits as well.
                lookahead = (key, velocity_x > .01, velocity_x < -.01, velocity_y > .01, velocity_y < -.01)
                if getattr(self, "_prefetched_batch", None) != lookahead:
                    more = self._prefetch_block_sections(
                        sx_start, sx_end, sy_start, sy_end, velocity_x, velocity_y,
                        sky_light_weight, sky_color, lighting_key)
                    if not more:
                        self._prefetched_batch = lookahead
                return True
        visible_start = perf_counter_ns()

        for section_x in range(sx_start, sx_end + 1):
            x0 = section_x * section_w
            for section_y in range(sy_start, sy_end + 1):
                version_key = self._get_block_section_version_key(section_x, section_y)
                if not self._block_section_has_geometry(section_x, section_y, version_key):
                    continue
                y0 = section_y * section_h
                y1 = y0 + section_h - 1
                if self._block_section_requires_direct_draw(
                    section_x, section_y, version_key
                ):
                    self._block_render_wrote_to_surface = True
                    self._render_block_range(
                        screen,
                        block_size,
                        cam_x,
                        cam_y,
                        width,
                        height,
                        x0,
                        x0 + section_w - 1,
                        y0,
                        y1,
                        sky_light_weight,
                        sky_color,
                        debug=False,
                    )
                    continue
                tick_key = self._get_block_section_animation_key(
                    section_x, section_y, version_key
                )
                local_light = self._section_lighting(section_x, section_y, lighting_key)
                section = self._get_block_section_surface(
                    section_x,
                    section_y,
                    sky_light_weight,
                    sky_color,
                    local_light,
                    version_key,
                    tick_key,
                )
                dest_x = (x0 - cam_x - 0.5) * block_size + width // 2
                dest_y = height - (((y1 + 1) - cam_y + 0.5) * block_size + height // 2)
                padding = self._get_block_section_render_padding(
                    section_x, section_y, version_key
                )
                bounds_cache = getattr(self, "block_section_bounds", None)
                bounds = bounds_cache.get(section) if bounds_cache is not None else None
                extensions = getattr(self, "extensions", None)
                section_key = (id(self.client_world), section_x, section_y, block_size, local_light, tick_key, version_key)
                if extensions is not None and extensions.run("block_section", self, section, (dest_x - padding, dest_y - padding), bounds, section_key):
                    continue
                if bounds is None or bounds:
                    self._block_render_wrote_to_surface = True
                if bounds is None:
                    screen.blit(section, (dest_x - padding, dest_y - padding))
                elif bounds:
                    # Empty sky sections and transparent margins need no pixel
                    # blending. Retain fractional camera rounding from the
                    # original full-section destination (not round-to-nearest).
                    screen.blit(section, (int(dest_x - padding) + bounds.x,
                                          int(dest_y - padding) + bounds.y), bounds)

        profile = getattr(self, "frame_profile", None)
        started = perf_counter_ns() if profile else 0
        self._trim_distant_animated_sections(sx_start, sx_end, sy_start, sy_end)
        # Prefetch only while visible terrain has left time in this frame.
        if perf_counter_ns() - visible_start < 3_000_000:
            self._prefetch_block_sections(
                sx_start,
                sx_end,
                sy_start,
                sy_end,
                velocity_x,
                velocity_y,
                sky_light_weight,
                sky_color,
                lighting_key,
            )
        if profile:
            profile.detail("blocks.cache_maintenance_and_prefetch", started)
        return True

    def draw_block(self) -> None:
        """批量绘制所有可见方块，应用光照+AO。

        采用三步优化策略：
        1. 预取批次：一次性读取整个可见区域+邻域的区块数据
        2. 缓存纹理：基于光照参数构建缓存键，复用光照纹理
        3. 内联计算：关键路径使用内联辅助函数消除函数调用开销

        绘制顺序：先 z=1（背景），后 z=0（前景）。
        """
        self._block_render_wrote_to_surface = False
        if getattr(self.client_world, "_piston_cells", None):
            from src.client.render.piston import advance_motion
            advance_motion(self.client_world)
        if self._draw_block_section_cached():
            return
        self._block_render_wrote_to_surface = True

        # ---- 局部变量绑定，消除属性查找开销 ----
        screen = self.screen
        block_size = self.block_size
        cam_x = self.camera.x
        cam_y = self.camera.y
        cw = self.client_world
        light_map = cw.light_map
        sky_light_map = getattr(cw, "sky_light_map", {})
        block_light_map = getattr(cw, "block_light_map", {})
        get_light_snapshot = getattr(cw, "get_light_snapshot", None)
        NIGHT_TINT = (36, 48, 128)

        # 获取当前天空状态
        sky_state = self.current_sky_state or self.get_sky_state()
        sky_light_weight = sky_state["sky_light_weight"]

        # 计算当前天空颜色（含暮色和夜间色调）
        sky_color = lerp_color(
            cyclic_lerp_color(self.SKY_LOWER_KEYFRAMES, self.day_time),
            sky_state["twilight_color"],
            sky_state["twilight"],
        )
        sky_color = lerp_color(sky_color, NIGHT_TINT, sky_state["night"] * 0.85)
        sky_color = quantize_color(sky_color, BLOCK_TINT_COLOR_STEP)

        get_block = cw.render_block_at if getattr(cw, "_piston_cells", None) else cw.get_block
        width = self.SCREEN_WIDTH
        height = self.SCREEN_HEIGHT
        ao_mul = self.ao_multiple
        debug = self.debug
        font = self.default_font

        # ---- 计算可见方块范围 ----
        x_blocks = _math.ceil(width / block_size)
        y_blocks = _math.ceil(height / block_size)
        x_start = int(cam_x - x_blocks // 2 - 1)
        x_end = int(cam_x + x_blocks // 2 + 2)
        y_start = int(cam_y - y_blocks // 2 - 1)
        y_end = int(cam_y + y_blocks // 2 + 2)

        # 扩展一圈用于 AO / 光照邻域计算
        x_min = x_start - 1
        x_max = x_end + 1
        y_min = y_start - 1
        y_max = y_end + 1

        x_len = x_max - x_min + 1
        y_len = y_max - y_min + 1

        # ---- 预取区块数据（批量读取，减少属性访问） ----
        # block_info:   bit0 = z0固体, bit1 = z1固体
        # blocks0/1:    方块对象引用
        # light_levels: 归一化总光照 [0, 1]
        # sky_levels:   归一化天空光照贡献 [0, 1]
        # block_light_levels: 归一化方块光照贡献 [0, 1]
        block_info = [[0] * y_len for _ in range(x_len)]
        blocks0: list[list[Optional["Block"]]] = [[None] * y_len for _ in range(x_len)]
        blocks1: list[list[Optional["Block"]]] = [[None] * y_len for _ in range(x_len)]
        light_levels = [[0.0] * y_len for _ in range(x_len)]
        sky_levels = [[0.0] * y_len for _ in range(x_len)]
        block_light_levels = [[0.0] * y_len for _ in range(x_len)]

        for i in range(x_len):
            x = x_min + i
            # 按区块索引批量获取光照数据
            chunk_light = light_map.get(x // 16)
            chunk_sky_light = sky_light_map.get(x // 16)
            chunk_block_light = block_light_map.get(x // 16)
            if callable(get_light_snapshot):
                chunk_light, chunk_sky_light, chunk_block_light = get_light_snapshot(
                    x // 16
                )
            local_x = x % 16
            for j in range(y_len):
                y = y_min + j
                b0 = get_block(x, y, 0)
                b1 = get_block(x, y, 1)
                solid0 = 1 if (b0 and b0.solid) else 0
                solid1 = 1 if (b1 and b1.solid) else 0
                block_info[i][j] = solid0 | (solid1 << 1)
                blocks0[i][j] = b0
                blocks1[i][j] = b1

                # 分离天空光照和方块光照
                if chunk_sky_light is not None and chunk_block_light is not None:
                    if y >= chunk_sky_light.shape[1]:
                        sky_light = 15.0
                        block_light = 0.0
                    elif y >= 0:
                        sky_light = float(chunk_sky_light[local_x, y])
                        block_light = float(chunk_block_light[local_x, y])
                    else:
                        sky_light = 0.0
                        block_light = 0.0
                    sky_levels[i][j] = sky_light / 15.0 * sky_light_weight
                    block_light_levels[i][j] = block_light / 15.0
                    light_levels[i][j] = min(
                        1.0, sky_levels[i][j] + block_light_levels[i][j]
                    )
                elif chunk_light is not None and 0 <= y < chunk_light.shape[1]:
                    light_levels[i][j] = (
                        chunk_light[local_x, y] * sky_light_weight / 15.0
                    )
                    sky_levels[i][j] = light_levels[i][j]
                    block_light_levels[i][j] = 0.0

        # ---- 内联辅助函数（闭包捕获预取数据，消除重复边界检查） ----
        def is_solid(x: int, y: int, z: int) -> bool:
            """判断方块是否固体（超出边界视为固体用于 AO 计算）。"""
            if x < x_min or x > x_max or y < y_min or y > y_max:
                return True
            i = x - x_min
            j = y - y_min
            return (block_info[i][j] & (1 << z)) != 0

        def get_light(x: int, y: int) -> float:
            """安全获取总光照值。"""
            if x < x_min or x > x_max or y < y_min or y > y_max:
                return 0.0
            return light_levels[x - x_min][y - y_min]

        def get_sky(x: int, y: int) -> float:
            """安全获取天空光照值。"""
            if x < x_min or x > x_max or y < y_min or y > y_max:
                return 0.0
            return sky_levels[x - x_min][y - y_min]

        def get_block_l(x: int, y: int) -> float:
            """安全获取方块光照值。"""
            if x < x_min or x > x_max or y < y_min or y > y_max:
                return 0.0
            return block_light_levels[x - x_min][y - y_min]

        # ---- 主绘制循环 ----
        for x in range(x_start, x_end + 1):
            i = x - x_min
            for y in range(y_start, y_end + 1):
                j = y - y_min
                b0 = blocks0[i][j]
                b1 = blocks1[i][j]
                precomposed_texture = None

                if (
                    b1 is not None
                    and b1.block_id != "air"
                    and b0.has_transparent_pixels
                ):
                    if self._can_precompose_materials(b0, b1, block_size, x, y):
                        precomposed_texture = self._precomposed_material(b0, b1, block_size, x, y)
                    if precomposed_texture is None:
                        self._draw_block_optimized(
                            screen,
                            block_size,
                            cam_x,
                            cam_y,
                            width,
                            height,
                            x,
                            y,
                            1,
                            b1,
                            light_levels,
                            block_info,
                            is_solid,
                            get_light,
                            get_sky,
                            get_block_l,
                            sky_color,
                            x_min,
                            y_min,
                            ao_mul,
                            debug,
                            font,
                        )

                if b0 is not None and b0.block_id != "air":
                    self._draw_block_optimized(
                        screen,
                        block_size,
                        cam_x,
                        cam_y,
                        width,
                        height,
                        x,
                        y,
                        0,
                        b0,
                        light_levels,
                        block_info,
                        is_solid,
                        get_light,
                        get_sky,
                        get_block_l,
                        sky_color,
                        x_min,
                        y_min,
                        ao_mul,
                        debug,
                        font,
                        texture_override=precomposed_texture,
                    )

    def _block_corner_colors(
        self, x, y, z, block, is_solid, get_light, get_sky, get_block_l, sky_color, ao_mul
    ):
        # ---- 1. 四角总光照（四点平均平滑） ----
        if sky_color is None and z == 0:
            return ((255, 255, 255),)*4
        center = get_light(x, y)
        tl = (
            get_light(x - 1, y) + get_light(x - 1, y + 1) + get_light(x, y + 1) + center
        ) * 0.25
        tr = (
            get_light(x, y + 1) + get_light(x + 1, y + 1) + get_light(x + 1, y) + center
        ) * 0.25
        bl = (
            get_light(x - 1, y) + get_light(x - 1, y - 1) + get_light(x, y - 1) + center
        ) * 0.25
        br = (
            get_light(x, y - 1) + get_light(x + 1, y - 1) + get_light(x + 1, y) + center
        ) * 0.25

        # ---- 1b. 四角天空/方块光照分离 ----
        center_sky = get_sky(x, y)
        tl_sky = (
            get_sky(x - 1, y) + get_sky(x - 1, y + 1) + get_sky(x, y + 1) + center_sky
        ) * 0.25
        tr_sky = (
            get_sky(x, y + 1) + get_sky(x + 1, y + 1) + get_sky(x + 1, y) + center_sky
        ) * 0.25
        bl_sky = (
            get_sky(x - 1, y) + get_sky(x - 1, y - 1) + get_sky(x, y - 1) + center_sky
        ) * 0.25
        br_sky = (
            get_sky(x, y - 1) + get_sky(x + 1, y - 1) + get_sky(x + 1, y) + center_sky
        ) * 0.25

        center_bl = get_block_l(x, y)
        tl_bl = (
            get_block_l(x - 1, y)
            + get_block_l(x - 1, y + 1)
            + get_block_l(x, y + 1)
            + center_bl
        ) * 0.25
        tr_bl = (
            get_block_l(x, y + 1)
            + get_block_l(x + 1, y + 1)
            + get_block_l(x + 1, y)
            + center_bl
        ) * 0.25
        bl_bl = (
            get_block_l(x - 1, y)
            + get_block_l(x - 1, y - 1)
            + get_block_l(x, y - 1)
            + center_bl
        ) * 0.25
        br_bl = (
            get_block_l(x, y - 1)
            + get_block_l(x + 1, y - 1)
            + get_block_l(x + 1, y)
            + center_bl
        ) * 0.25

        # ---- 1c. 计算各角天空光照占比 ----
        def _sky_ratio(sky_v: float, block_v: float) -> float:
            """计算天空光照在总光照中的占比（用于色调混合）。"""
            total = sky_v + block_v
            return sky_v / total if total > 0.001 else 0.5

        sr_tl = _sky_ratio(tl_sky, tl_bl)
        sr_tr = _sky_ratio(tr_sky, tr_bl)
        sr_bl = _sky_ratio(bl_sky, bl_bl)
        sr_br = _sky_ratio(br_sky, br_bl)

        # ---- 2. AO 环境光遮蔽 ----
        # 仅 z=1 背景层受周围方块遮挡影响
        if z == 0:
            ao_tl = ao_tr = ao_bl = ao_br = 1.0
        else:
            # 统计各角 6 个邻域方块中的固体数量
            s_tl = (
                is_solid(x - 1, y, 1)
                + is_solid(x, y + 1, 1)
                + is_solid(x - 1, y + 1, 1)
                + is_solid(x - 1, y, 0)
                + is_solid(x, y + 1, 0)
                + is_solid(x - 1, y + 1, 0)
            )
            ao_tl = max(0.2, 1.0 - s_tl * ao_mul)

            s_tr = (
                is_solid(x + 1, y, 1)
                + is_solid(x, y + 1, 1)
                + is_solid(x + 1, y + 1, 1)
                + is_solid(x + 1, y, 0)
                + is_solid(x, y + 1, 0)
                + is_solid(x + 1, y + 1, 0)
            )
            ao_tr = max(0.2, 1.0 - s_tr * ao_mul)

            s_bl = (
                is_solid(x - 1, y, 1)
                + is_solid(x, y - 1, 1)
                + is_solid(x - 1, y - 1, 1)
                + is_solid(x - 1, y, 0)
                + is_solid(x, y - 1, 0)
                + is_solid(x - 1, y - 1, 0)
            )
            ao_bl = max(0.2, 1.0 - s_bl * ao_mul)

            s_br = (
                is_solid(x + 1, y, 1)
                + is_solid(x, y - 1, 1)
                + is_solid(x + 1, y - 1, 1)
                + is_solid(x + 1, y, 0)
                + is_solid(x, y - 1, 0)
                + is_solid(x + 1, y - 1, 0)
            )
            ao_br = max(0.2, 1.0 - s_br * ao_mul)

        # Defer light to the compositor, retaining static geometry AO.
        if sky_color is None:
            return tuple((round(255*ao),)*3 for ao in (ao_tl, ao_tr, ao_bl, ao_br))

        # Emissive foreground surfaces must not inherit dark seams from
        # neighboring opaque cells in the shared two-dimensional light map.
        emission = min(1.0, float(getattr(block, "light_source", 0)) / 15.0)
        tl, tr, bl, br = (max(v, emission) for v in (tl, tr, bl, br))
        # Apply occlusion after the Nether ambient floor/brightness curve.
        ftl, ftr, fbl, fbr = tl, tr, bl, br

        # ---- 3b. 离散化用于缓存键 ----
        q_ftl, ftl_q = quantize_unit(ftl, BLOCK_LIGHT_LEVELS)
        q_ftr, ftr_q = quantize_unit(ftr, BLOCK_LIGHT_LEVELS)
        q_fbl, fbl_q = quantize_unit(fbl, BLOCK_LIGHT_LEVELS)
        q_fbr, fbr_q = quantize_unit(fbr, BLOCK_LIGHT_LEVELS)
        q_sr_tl, sr_tl_q = quantize_unit(sr_tl, BLOCK_RATIO_LEVELS)
        q_sr_tr, sr_tr_q = quantize_unit(sr_tr, BLOCK_RATIO_LEVELS)
        q_sr_bl, sr_bl_q = quantize_unit(sr_bl, BLOCK_RATIO_LEVELS)
        q_sr_br, sr_br_q = quantize_unit(sr_br, BLOCK_RATIO_LEVELS)

        # ---- 3c. 计算着色后的角落 RGB ----
        color_tl = self._compute_corner_color(ftl_q, sr_tl_q, sky_color, ao_tl)
        color_tr = self._compute_corner_color(ftr_q, sr_tr_q, sky_color, ao_tr)
        color_bl = self._compute_corner_color(fbl_q, sr_bl_q, sky_color, ao_bl)
        color_br = self._compute_corner_color(fbr_q, sr_br_q, sky_color, ao_br)

        return color_tl, color_tr, color_bl, color_br

    def _draw_block_optimized(
        self,
        screen: pygame.Surface,
        bs: int,
        cam_x: float,
        cam_y: float,
        sw: float,
        sh: float,
        x: int,
        y: int,
        z: int,
        block: "Block",
        light_levels: list[list[float]],
        block_info: list[list[int]],
        is_solid,
        get_light,
        get_sky,
        get_block_l,
        sky_color: tuple[int, int, int],
        x_min: int,
        y_min: int,
        ao_mul: float,
        debug: bool,
        font: pygame.font.Font,
        texture_override: pygame.Surface | None = None,
        corner_cache=None,
    ) -> None:
        """绘制单个方块，应用四角光照 + AO + 纹理缓存。

        管线：
        1. 计算四角总光照（TL/TR/BL/BR 四点平均）
        2. 分离天空/方块光照贡献，计算天空占比
        3. AO 计算（仅 z=1 背景层受周围实体方块影响）
        4. 计算最终角颜色（含色调）
        5. 从缓存获取/生成光照纹理
        6. 绘制到屏幕

        参数较多以消除属性访问开销——这是每帧调用的热路径。
        """
        colors = corner_cache.get((x, y, z)) if corner_cache is not None else None
        if colors is None:
            colors = self._block_corner_colors(
                x, y, z, block, is_solid, get_light, get_sky, get_block_l, sky_color, ao_mul
            )
            if corner_cache is not None:
                corner_cache[x, y, z] = colors
        color_tl, color_tr, color_bl, color_br = colors

        # ---- 4. 屏幕坐标 ----
        # 方块占据世界坐标 [y, y+1]，用 y+1 定位顶部，纹理从顶部向下绘制
        sx = (x - cam_x - 0.5) * bs + sw // 2
        sy = sh - (((y + 1) - cam_y + 0.5) * bs + sh // 2)
        offset_x, offset_y = block.render_offset_blocks
        if offset_x or offset_y:
            sx += round(offset_x * bs)
            sy -= round(offset_y * bs)

        # ---- 5. 全黑快速路径 ----
        # 完全无光且无透明像素的方块直接绘制黑色矩形
        if (
            color_tl == (0, 0, 0)
            and color_tr == (0, 0, 0)
            and color_bl == (0, 0, 0)
            and color_br == (0, 0, 0)
            and not block.has_transparent_pixels
        ):
            pygame.draw.rect(screen, (0, 0, 0), (sx, sy, bs, bs))
            if debug:
                light_val = int(get_light(x, y) * 15)
                text = font.render(str(light_val), True, (255, 255, 255))
                text_rect = text.get_rect(center=(sx + bs // 2, sy + bs // 2))
                screen.blit(text, text_rect)
            return

        # ---- 6. 获取纹理 ----
        tex = (
            texture_override if texture_override is not None else block.get_texture(bs)
        )
        if tex is None:
            return

        extensions = getattr(self, "extensions", None)
        if extensions is not None and texture_override is None:
            material = extensions.run("block_texture", self, block, tex, x, y, z)
            if material is not None:
                tex = material

        tex_h = tex.get_height()

        if block.block_id == "end_portal" or (sky_color is None and z == 0):
            # Portals are unlit. Deferred front surfaces need only the raw
            # albedo, including bottom alignment for partial-height sprites.
            screen.blit(tex, (sx, sy + bs - tex_h))
            return

        # ---- 7. 光照纹理缓存 ----
        # Surface 本身作为缓存键会保留对象引用，避免旧纹理淘汰后 Python
        # 复用 id，导致静水/流水或不同裁切相位命中错误的光照纹理。
        key = (
            tex,
            bs,
            color_tl,
            color_tr,
            color_bl,
            color_br,
        )

        cache = self.lit_tex_cache
        if key in cache:
            lit_tex = cache[key]
            cache.move_to_end(key)
        else:
            # Brightness/tint have already been quantized. Dropping more RGB
            # bits here aliases dim gradients and introduces visible seams.
            grad_key = (
                bs,
                tex_h,
                color_tl,
                color_tr,
                color_bl,
                color_br,
            )
            grad_cache = self.gradient_cache
            if grad_key in grad_cache:
                grad = grad_cache[grad_key]
                grad_cache.move_to_end(grad_key)
            else:
                if tex_h < bs:
                    # A cropped water tile still samples the same vertical
                    # interval of the full gradient on each animation frame.
                    ratio = tex_h / bs
                    grad = self._make_corner_gradient(
                        bs, tex_h, lerp_color(color_bl, color_tl, ratio),
                        lerp_color(color_br, color_tr, ratio), color_bl, color_br
                    )
                else:
                    grad = self._make_corner_gradient(bs,bs,color_tl,color_tr,color_bl,color_br)
                if tex_h > bs:
                    # Overhanging models retain the block's gradient at their
                    # base, with top-edge lighting continued up to the book.
                    full_grad = pygame.Surface((bs, tex_h), pygame.SRCALPHA)
                    full_grad.blit(pygame.transform.scale(grad.subsurface((0, 0, bs, 1)),
                                                         (bs, tex_h - bs)), (0, 0))
                    full_grad.blit(grad, (0, tex_h - bs))
                    grad = full_grad
                grad_cache[grad_key] = grad
                self._trim_surface_cache(
                    grad_cache,
                    self.MAX_GRADIENT_CACHE,
                    getattr(self, "MAX_GRADIENT_CACHE_BYTES", None),
                    bs * bs * 4,
                )

            # 7b. 生成最终光照纹理（纹理 × 光照渐变）
            lit_tex = tex.copy()
            lit_tex.blit(grad, (0, 0), special_flags=pygame.BLEND_RGB_MULT)
            cache[key] = lit_tex
            self._trim_surface_cache(
                cache,
                self.MAX_LIT_CACHE,
                getattr(self, "MAX_LIT_CACHE_BYTES", None),
                bs * bs * 4,
            )

        # ---- 8. 绘制到屏幕（非满高方块底部对齐） ----
        screen.blit(lit_tex, (sx, sy + bs - tex_h))

        # ---- 9. 调试文本 ----
        if debug:
            light_val = int(get_light(x, y) * 15)
            text = font.render(str(light_val), True, (255, 255, 255))
            text_rect = text.get_rect(center=(sx + bs // 2, sy + bs // 2))
            screen.blit(text, text_rect)
