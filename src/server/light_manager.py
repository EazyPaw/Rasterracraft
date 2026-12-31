# Commented and arranged by ChatGPT
from collections import deque
from collections.abc import Collection, Iterable, Mapping
from typing import List, Tuple, cast

import numpy as np

from src.server.block_class import Block


def _light_inputs(front: Block, back: Block) -> tuple[bool, int, int]:
    return (
        bool(front.solid),
        int(front.light_attenuation),
        int(front.light_source) + int(back.light_source),
    )


_LIGHT_INPUTS = np.frompyfunc(_light_inputs, 2, 3)


def light_chunk_spans(
    regions: Collection[int], dirty_chunks: Iterable[int], padding: int = 1,
) -> list[list[int]]:
    affected = {
        candidate
        for rx in dirty_chunks
        for candidate in range(rx - padding, rx + padding + 1)
        if candidate in regions
    }
    spans: list[list[int]] = []
    for rx in sorted(affected):
        if not spans or rx != spans[-1][-1] + 1:
            spans.append([])
        spans[-1].append(rx)
    return spans


def calculate_chunk_light_span(
    regions: Mapping[int, np.ndarray], span: list[int], *, has_sky: bool,
) -> dict[int, tuple[np.ndarray, np.ndarray]]:
    # Read an extra chunk at each end so relighting a neighbor retains the
    # light it receives from the other side of the span.
    inputs = [rx for rx in range(span[0] - 1, span[-1] + 2) if rx in regions]
    blocks = np.concatenate([regions[rx] for rx in inputs], axis=0)
    sky, block = calculate_light_layers_2d(blocks, has_sky=has_sky)
    width = regions[span[0]].shape[0]
    result = {}
    for rx in span:
        start = (rx - inputs[0]) * width
        result[rx] = (sky[start:start + width].copy(), block[start:start + width].copy())
    return result


def calculate_light_layers_2d(
    region_array: np.ndarray, *, has_sky: bool = True,
) -> tuple[np.ndarray, np.ndarray]:
    solid, attenuation, emission = _LIGHT_INPUTS(region_array[:, :, 0], region_array[:, :, 1])
    solid = solid.astype(np.bool_)
    attenuation = attenuation.astype(np.int16)

    light = np.zeros((2, *solid.shape), dtype=np.int16)
    if has_sky:
        sky_exposed = ~np.logical_or.accumulate(solid[:, ::-1], axis=1)[:, ::-1]
        light[0, sky_exposed] = 15
    light[1] = np.minimum(15, emission.astype(np.int16))

    while True:
        propagating = np.where(light > 1, light, 0)
        neighbor = np.zeros_like(light)
        neighbor[:, 1:, :] = np.maximum(neighbor[:, 1:, :], propagating[:, :-1, :])
        neighbor[:, :-1, :] = np.maximum(neighbor[:, :-1, :], propagating[:, 1:, :])
        neighbor[:, :, 1:] = np.maximum(neighbor[:, :, 1:], propagating[:, :, :-1])
        neighbor[:, :, :-1] = np.maximum(neighbor[:, :, :-1], propagating[:, :, 1:])
        updated = np.maximum(light, np.maximum(0, neighbor - attenuation[None, :, :]))
        if np.array_equal(updated, light):
            break
        light = updated

    return light[0].astype(np.uint8), light[1].astype(np.uint8)


def flood_fill_light_2d(
    light: np.ndarray,
    region_array: np.ndarray,
    z: int,
    sources: List[Tuple[int, int, int]],
) -> None:
    """
    基于 BFS 的二维光照扩散，支持固体阻挡与衰减。
    :param light: 要更新的光照数组（2D, uint8）
    :param region_array: 3D 方块数组 (x, y, z)
    :param z: 当前计算的层（通常为 0）
    :param sources: 光源列表 [(x, y, level), ...]
    """
    SX, SY = light.shape
    queue = deque()

    # 预处理：对于每个光源，若其位置光照更高则更新并入队
    for x, y, lvl in sources:
        if 0 <= x < SX and 0 <= y < SY and lvl > light[x, y]:
            light[x, y] = lvl
            queue.append((x, y, lvl))

    dirs = ((0, 1), (0, -1), (1, 0), (-1, 0))

    while queue:
        x, y, cur_level = queue.popleft()
        for dx, dy in dirs:
            nx, ny = x + dx, y + dy
            if 0 <= nx < SX and 0 <= ny < SY:
                blk: Block = cast(Block, region_array[nx, ny, z])
                new_level = cur_level - blk.light_attenuation
                if new_level > light[nx, ny]:
                    light[nx, ny] = new_level
                    # 剩余亮度 > 1 时才继续传播（剪枝优化）
                    if new_level > 1:
                        queue.append((nx, ny, new_level))
