"""Interpolate piston transactions on the render side only."""
import pygame

from src.server.blocks import get_block_by_id
from src.server.blocks.redstone import OFFSETS, Mounted
from src.server.utils import client_method


class MotionCell(Mounted):
    block_id = "moving_piston"

    def __init__(self, position, start):
        super().__init__()
        self.position = position
        self.start = start
        self.parts = []
        self.progress = 0.
        self._sample = None

    @client_method
    def get_texture(self, size, client=None):
        size = max(1, round(size))
        if self._sample == (size, self.progress):
            return self._tile
        tile = pygame.Surface((size, size), pygame.SRCALPHA)
        x, y, _ = self.position
        for block, (sx, sy, _), (ex, ey, _) in self.parts:
            dx = round((sx - x + (ex - sx) * self.progress) * size)
            dy = round((y - sy - (ey - sy) * self.progress) * size)
            sprite = block.get_texture(size, client=client)
            if sprite is not None:
                tile.blit(sprite, (dx, dy))
        self._sample = size, self.progress
        self._tile = tile
        return tile


def start_motion(world, event):
    start = pygame.time.get_ticks()
    base = tuple(event["base"])
    face = event["facing"]
    dx, dy, _ = OFFSETS[face]
    head = base[0] + dx, base[1] + dy, base[2]
    cells = {}

    def slide(block, src, dst):
        for p in dict.fromkeys((src, dst)):
            if p[0] // 16 in world._regions:
                if p not in cells:
                    cells[p] = MotionCell(p, start)
                cells[p].parts.append((block, src, dst))

    extending = event["extending"]
    sign = 1 if extending else -1
    for x, y, z in event["moved"]:
        block = world.get_block(x, y, z)
        if block is not None:
            slide(block, (x - sign * dx, y - sign * dy, z), (x, y, z))
    cap = get_block_by_id("piston_head")
    cap.facing, cap.inverted = face, event["sticky"]
    if extending:
        slide(cap, base, head)
    else:
        slide(cap, head, base)
    body = get_block_by_id("sticky_piston" if event["sticky"] else "piston")
    body.facing, body.extended = face, True
    slide(body, base, base)
    world._piston_cells.update(cells)


def advance_motion(world):
    now = pygame.time.get_ticks()
    with world._chunk_state_lock:
        dirty = set()
        for p, cell in tuple(world._piston_cells.items()):
            progress = min(1., (now - cell.start) / 100)
            if progress >= 1:
                del world._piston_cells[p]
                dirty.add(p[0] // 16)
            elif cell.progress != progress:
                cell.progress = progress
                world._mark_sprite_dirty(p[0], p[1])
        for rx in dirty:
            world._mark_render_chunk_dirty(rx)
