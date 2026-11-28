"""Runtime-only pixel materials; original resource surfaces are never changed."""

from collections import OrderedDict

import numpy as np
import pygame

from .scenery_world import hash64


class RockMaterials:
    MAX_BYTES = 16 * 1024 * 1024

    def __init__(self):
        self.cache = OrderedDict()
        self.bytes = 0

    def clear(self):
        self.cache.clear()
        self.bytes = 0

    def netherrack(self, source, x, y, seed, layer=0, contrast=.48):
        # 32 dihedral/phase variants remove the repeated 16x16 motif. Hashing
        # world coordinates keeps them fixed across camera motion and reloads.
        variant = hash64(hash64(seed, int(x), 141 + layer), int(y), 142) % 32
        key = (source, variant, contrast)
        if key in self.cache:
            self.cache.move_to_end(key)
            return self.cache[key]
        pixels = pygame.surfarray.array3d(source).astype(np.float32)
        mean = pixels.mean(axis=(0, 1), keepdims=True)
        # Compress local contrast around the original red material mean,
        # retaining its hues and hard pixel boundaries (no spatial filtering).
        pixels = np.clip(mean + (pixels-mean)*contrast, 0, 255).astype(np.uint8)
        pixels = np.rot90(pixels, variant % 4, axes=(0, 1))
        alpha = pygame.surfarray.array_alpha(source)
        alpha = np.rot90(alpha, variant % 4, axes=(0, 1))
        if variant & 4:
            pixels, alpha = pixels[::-1], alpha[::-1]
        dx = (variant // 8 % 2) * max(1, source.get_width()//4)
        dy = (variant // 16) * max(1, source.get_height()//4)
        pixels = np.roll(pixels, (dx, dy), axis=(0, 1))
        alpha = np.roll(alpha, (dx, dy), axis=(0, 1))
        image = source.copy()
        pygame.surfarray.blit_array(image, pixels)
        target = pygame.surfarray.pixels_alpha(image)
        target[:] = alpha
        del target
        size = image.get_width()*image.get_height()*4
        # Both the source key and transformed image are retained by this LRU.
        cost = size*2
        while self.cache and self.bytes + cost > self.MAX_BYTES:
            _, old = self.cache.popitem(last=False)
            self.bytes -= old.get_width()*old.get_height()*8
        if cost <= self.MAX_BYTES:
            self.cache[key] = image
            self.bytes += cost
        return image
