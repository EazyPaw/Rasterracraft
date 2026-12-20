"""Render server-synchronized source-water bubbles without scanning the ocean."""

# Disabled for the Java 1.8.9 gameplay baseline.
# import math
# import time
# from functools import lru_cache

# import pygame


# @lru_cache(maxsize=48)
# def _bubble(texture, size, rear):
#     image = pygame.transform.scale(texture, (size, size))
#     if rear:
#         image.set_alpha(120)
#     return image


# def draw_columns(render):
#     world = render.client_world
#     bs = render.block_size
#     cx, cy = render.camera.x, render.camera.y
#     dx = render.SCREEN_WIDTH / (2 * bs) + 2
#     dy = render.SCREEN_HEIGHT / (2 * bs) + 2
#     now = time.perf_counter()
#     texture = None
#     for rx in range(math.floor((cx - dx) / 16), math.floor((cx + dx) / 16) + 1):
#         cells = world.bubble_cells.get(rx)
#         if not cells:
#             continue
#         for x, y, z in tuple(cells):
#             if abs(x - cx) > dx or abs(y - cy) > dy:
#                 continue
#             if z and not world.get_block(x, y, 0).has_transparent_pixels:
#                 continue
#             direction = getattr(world.get_block(x, y, z), "bubble_direction", 0)
#             if not direction:
#                 continue
#             if texture is None:
#                 texture = render.client.resources_manager.get_texture_img("particle.bubble")
#             top = world.get_block(x, y + 1, z).block_id == "air"
#             seed = (x * 73 + z * 13) % 29
#             for i in range(3 if direction > 0 else 2):
#                 phase = now * (1.6 + 0.27 * i) + seed + 0.38 * i
#                 level = (phase * direction) % 1
#                 swirl = phase * 3.4 + i * 2 if direction < 0 else (y + level) * 2 + seed + i * 2
#                 px = x + 0.5 + (0.32 if direction < 0 else 0.24) * math.sin(swirl)
#                 py = y + level * (0.89 if top else 1)
#                 if top and i == 0:
#                     # Small splash where the moving column meets open air.
#                     py = y + 0.89 + 0.22 * math.sin(level * math.pi)
#                 size = max(2, round(bs * (0.08 + 0.024 * i)))
#                 sprite = _bubble(texture, size, z)
#                 render.screen.blit(
#                     sprite, sprite.get_rect(center=render.trans_world_location((px, py)))
#                 )
