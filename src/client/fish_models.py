"""Side projection of the 32x32 fish atlases, in model pixels."""

# Disabled for the Java 1.8.9 gameplay baseline.
# import math

# import pygame

# PALETTES = (
#     ((254, 155, 47), (255, 246, 214)),
#     ((75, 176, 242), (251, 225, 82)),
#     ((235, 230, 195), (53, 61, 70)),
#     ((242, 110, 98), (235, 200, 54)),
#     ((77, 209, 192), (86, 73, 160)),
#     ((244, 211, 72), (43, 87, 178)),
# )


# def tropical_atlas(resources, variant):
#     kind = "b" if variant & 1 else "a"
#     name = "entity.fish.tropical_" + kind
#     base, accent = PALETTES[(variant // 12) % len(PALETTES)]
#     atlas = resources.get_texture_img(name).copy()
#     atlas.fill(base, special_flags=pygame.BLEND_RGB_MULT)
#     markings = resources.get_texture_img(f"{name}_pattern_{1 + variant // 2 % 6}").copy()
#     markings.fill(accent, special_flags=pygame.BLEND_RGB_MULT)
#     atlas.blit(markings, (0, 0))
#     return atlas


# def fish_model(atlas, kind, variant, t, puff):
#     # ModelBox side UV starts at (u, v + depth). Project yaw onto a
#     # slightly oblique view to keep the tail's lateral stroke visible.
#     scale = 4
#     stroke = math.sin(12 * t)
#     flutter = math.cos(4 * t)
#     large = bool(variant & 1)
#     dims = {
#         "cod": (15, 6),
#         "salmon": (25, 8),
#         "tropical_fish": (12, 14 if large else 9),
#         "pufferfish": (10, 10),
#     }
#     w, h = dims[kind]
#     model = pygame.Surface((w * scale, h * scale), pygame.SRCALPHA)

#     def part(rect, x, y, width=None, height=None, angle=0, *, flip=True):
#         # The near side uses reversed depth. Several zero-width fins
#         # are painted on the opposite face only.
#         src = atlas.subsurface(rect)
#         if flip:
#             src = pygame.transform.flip(src, True, False)
#         size = (max(1, round((width or rect[2]) * scale)), max(1, round((height or rect[3]) * scale)))
#         src = pygame.transform.scale(src, size)
#         left, top = round(x * scale), round(y * scale)
#         if angle:
#             src = pygame.transform.rotate(src, angle)
#             top += (size[1] - src.get_height()) // 2
#         model.blit(src, (left, top))

#     if kind == "cod":
#         part((0, 7, 7, 4), 4, 1)
#         part((11, 3, 3, 4), 1, 1)
#         part((0, 1, 1, 3), 0, 2)
#         part((26, 0, 6, 1), 3, 0, flip=False)
#         part((26, 7, 4, 4), 11, 1, 4 * math.cos(0.45 * stroke + 0.24), angle=stroke * 6, flip=False)
#         part((26, 1, 2, 2), 4, 3, angle=flutter * 22 - 30)
#     elif kind == "salmon":
#         yaw = 0.25 * stroke
#         rear = 8 * math.cos(0.3 + yaw)
#         part((22, 3, 3, 4), 0, 2.5)
#         part((0, 8, 8, 5), 3, 2)
#         part((0, 21, 8, 5), 11, 2, rear)
#         part((5, 4, 3, 2), 8, 0, flip=False)
#         part((4, 6, 4, 2), 11, 0, rear / 2, flip=False)
#         part((26, 16, 6, 5), 11 + rear, 2, rear * 0.75, angle=stroke * 5, flip=False)
#         part((2, 0, 2, 2), 4, 5, angle=flutter * 25 - 25)
#     elif kind == "tropical_fish":
#         side = (0, 26, 6, 6) if large else (0, 6, 6, 3)
#         top = 4 if large else 3
#         part(side, 0, top)
#         part((20, 17, 6, 4) if large else (16, 1, 6, 3), 0, 0, flip=large)
#         if large:
#             part((20, 27, 6, 4), 0, 10)
#         tail = (21, 21, 5, 6) if large else (28, 0, 4, 3)
#         part(tail, 6, top, tail[2] * math.cos(0.45 * stroke + 0.3), angle=stroke * 5, flip=large)
#         part((2, 12, 2, 2), 2, top + side[3] / 2, angle=flutter * 20)
#     elif puff == 0:
#         part((0, 30, 3, 2), 2, 4)
#         part((3, 30, 1, 2), 2, 4)
#         part((24, 7, 1, 1), 2, 3)
#         part((0, 0, 3, 3), 5, 4.5, 3, 0.65, stroke * 15)
#         part((26, 0, 1, 2), 3, 5, angle=flutter * 28)
#     else:
#         big = puff >= 30
#         d = 8 if big else 5
#         edge = (10 - d) / 2
#         part((0, 8, 8, 8) if big else (12, 27, 5, 5), edge, edge)
#         part((8, 8, 2, 8) if big else (17, 27, 1, 5), edge, edge)
#         part((15, 17, d, 1), edge, edge - 1)
#         part((15, 20, d, 1), edge, edge + d)
#         for x in (edge - 1, edge + d):
#             part((5, 17, 1, d), x, edge)
#         part((26, 0, 2, 2), edge + 1, 4, angle=flutter * 32)
#     return model, w / 16, h / 16
