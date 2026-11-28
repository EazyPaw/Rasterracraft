"""Small voxel cloud meshes, shaped by the original Minecraft cloud map."""

import math

import pygame

from .scenery_world import hash64


def cloud_atlas(seed, style="reference"):
    source = pygame.image.load("assets/minecraft/textures/environment/clouds.png")
    atlas = pygame.Surface((1024, 128), pygame.SRCALPHA, 32)
    for index in range(8):
        tile = pygame.Surface((128, 128), pygame.SRCALPHA, 32)
        value = hash64(seed, index, 211)
        if style == "reference":
            _cumulus(tile, source, value)
            atlas.blit(tile, (index * 128, 0))
            continue
        length, depth = 16 + value % 9, 5 + (value >> 8) % 4
        # Each column is an extruded voxel stack with visible top/side faces.
        # Original cloud-map cells perturb the perimeter and summit heights.
        for z in range(depth - 1, -1, -1):
            for x in range(length):
                nx, nz = (x-length*.5)/(length*.52), (z-depth*.5)/(depth*.62)
                lobe = (nx*.92)**2 + nz**2
                sample = source.get_at(((int(value)+x*2) % 256, (int(value >> 16)+z*3) % 256)).a > 127
                if lobe > 1 or lobe > .70 and not sample:
                    continue
                height = 1 + round(max(0, 1-lobe) * 2) + int(sample and abs(nx) < .45)
                px = 64 + (x-length/2)*4 + (z-depth/2)*2
                py = 76 - z*1.1
                top = py-height*4
                pygame.draw.polygon(tile, (201,201,201,255), [(px,top),(px+4,top),(px+4,py),(px,py)])
                pygame.draw.polygon(tile, (225,225,225,255), [(px+4,top),(px+6,top-1),(px+6,py-1),(px+4,py)])
                pygame.draw.polygon(tile, (255,255,255,255), [(px,top),(px+2,top-1),(px+6,top-1),(px+4,top)])
        atlas.blit(tile, (index*128, 0))
    return atlas


def _cumulus(tile, source, value):
    """Stepped cumulus lobes over a broad, shaded horizontal base.

    Opaque pixels and rectangular steps preserve the source game's style;
    shading lives inside the silhouette, with no blurred cloud halo.
    """
    lobes = []
    for j in range(5):
        v = hash64(value, j, 219)
        center = 24 + j * 18 + (v % 9 - 4)
        radius = 14 + (v >> 8) % 9
        height = 6 + (v >> 16) % 17
        lobes.append((center, radius, height))
    for x in range(12, 116, 2):
        crown = max((height * max(0, 1 - ((x-center)/radius)**2)
                     for center, radius, height in lobes), default=0)
        taper = max(0, 1 - abs(x-64)/54)
        bottom = 80 + 2 * round(taper * 3)
        sample = source.get_at(((value+x*2) % 256, (value >> 16) % 256)).a > 127
        top = 76 - 2 * round((crown + int(sample) * 2) / 2)
        if crown < 1 and not sample:
            top = 78
        for y in range(top, bottom, 2):
            vertical = (y-top)/max(2, bottom-top)
            shade = 255 if vertical < .20 else 244 if vertical < .52 else 226 if vertical < .78 else 204
            # Broad local facets suggest puff volume without wafer sidewalls.
            if x > 66 and vertical < .70:
                shade -= 7
            pygame.draw.rect(tile, (shade, shade, shade, 255), (x, y, 2, 2))
