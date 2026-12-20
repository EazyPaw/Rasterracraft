import pygame
from pygame import Surface

from src.server.block_class import Block
from src.server.block_collision import BlockCollisionBox, CollisionBox, coerce_collision_shape
from src.server.utils import client_method


class ConnectableBarrier(Block):
    """Two-dimensional fence/wall base with persistent left/right arms."""

    _texture_cache = {}
    solid = False
    suffocating = False
    redstone_conducting = False
    light_attenuation = 1
    has_transparent_pixels = True
    post_bounds = (6 / 16, 0.0, 10 / 16, 1.0)
    # Model-space heights from fence_n.json. Rendering converts world-up Y to
    # Pygame's screen-down Y, so keep these in their original 12..15 and 6..9
    # ranges rather than pre-flipping them here.
    rail_ranges = ((12 / 16, 15 / 16), (6 / 16, 9 / 16))

    def __init__(self, nbt=None):
        self.left = False
        self.right = False
        self._item_preview = False
        super().__init__(nbt)

    def write_nbt(self, nbt):
        super().write_nbt(nbt)
        self.left = bool(self.left)
        self.right = bool(self.right)

    @staticmethod
    def _is_full_connection_block(block) -> bool:
        getter = getattr(block, "get_collision_box", None)
        if not callable(getter):
            return False
        shape = coerce_collision_shape(getter())
        if len(shape) != 1:
            return False
        bounds = next(iter(shape))
        return (
            bounds.min_x <= 0
            and bounds.min_y <= 0
            and bounds.max_x >= 1
            and bounds.max_y >= 1
        )

    def connects_to(self, block) -> bool:
        # In the 2.5-D projection fences and walls share the same horizontal
        # connection plane, so both families deliberately connect to each
        # other in addition to full sturdy blocks.
        return isinstance(block, ConnectableBarrier) or str(block.block_id).endswith("_fence_gate") or self._is_full_connection_block(
            block
        )

    def _connections_at(self, location) -> tuple[bool, bool]:
        world = location.world
        return (
            self.connects_to(world.get_block(location.add(-1, 0, 0))),
            self.connects_to(world.get_block(location.add(1, 0, 0))),
        )

    def _refresh_connections(self, location=None) -> bool:
        location = location or self.location
        if location is None:
            return False
        left, right = self._connections_at(location)
        changed = (left, right) != (self.left, self.right)
        self.left, self.right = left, right
        return changed

    def get_state_for_placement(
        self,
        location,
        *,
        placement_face=None,
        player=None,
        context=None,
    ):
        self._refresh_connections(location)
        return self

    def on_update(self):
        self._refresh_connections()

    def on_load(self):
        if self.location is None:
            return
        world = self.location.world
        # Generated/saved structures bypass placement. Refresh both sides of
        # chunk borders when the adjacent chunk becomes available as well.
        for dx in (0, -1, 1):
            location = self.location.add(dx, 0, 0)
            block = world.get_block(location)
            if not isinstance(block, ConnectableBarrier) or not block._refresh_connections():
                continue
            world.mark_chunk_dirty(int(location.x) // 16)
            world.invalidate_chunk_packet(int(location.x) // 16)
            for player in tuple(world.server.players):
                if player.world is world and player.is_loading_position(location):
                    world.server.send_client_socket(player, block, "BlockUpdate")

    def get_collision_box(self) -> BlockCollisionBox:
        min_x, _min_y, max_x, _max_y = self.post_bounds
        boxes = [CollisionBox(min_x, 0, max_x, 1.5)]
        if self.left:
            boxes.append(CollisionBox(0, 0, 0.5, 1.5))
        if self.right:
            boxes.append(CollisionBox(0.5, 0, 1, 1.5))
        return BlockCollisionBox(tuple(boxes))

    def get_selection_box(self) -> BlockCollisionBox:
        boxes = [CollisionBox(*self.post_bounds)] if self.should_render_post() else []
        for bottom, top in self.rail_ranges:
            if self.left:
                boxes.append(CollisionBox(0, bottom, 0.5, top))
            if self.right:
                boxes.append(CollisionBox(0.5, bottom, 1, top))
        return BlockCollisionBox(tuple(boxes))

    def prepare_item_preview(self):
        self.left = True
        self.right = True
        self._item_preview = True

    def should_render_post(self) -> bool:
        return True

    @staticmethod
    def _pixel_bounds(size, start, end) -> tuple[int, int]:
        low = max(0, min(size, int(round(size * start))))
        high = max(low, min(size, int(round(size * end))))
        return low, high

    @classmethod
    def _blit_region(cls, target, source, size, x0, y0, x1, y1):
        left, right = cls._pixel_bounds(size, x0, x1)
        top, bottom = cls._pixel_bounds(size, y0, y1)
        if right > left and bottom > top:
            area = pygame.Rect(left, top, right - left, bottom - top)
            target.blit(source, area.topleft, area)

    @client_method
    def get_texture(self, size, client=None):
        size = max(1, int(round(size)))
        full: Surface = client.resources_manager.get_texture_img(self._texture_path)
        if full is None:
            return None
        cache_key = (
            type(self),
            full,
            self.left,
            self.right,
            self._item_preview,
            size,
        )
        cached = self._texture_cache.get(cache_key)
        if cached is not None:
            return cached

        scaled = pygame.transform.scale(full, (size, size)).convert_alpha()
        texture = pygame.Surface((size, size), pygame.SRCALPHA)
        min_x, min_y, max_x, max_y = self.post_bounds
        if self.should_render_post():
            self._blit_region(
                texture, scaled, size, min_x, 1 - max_y, max_x, 1 - min_y
            )
        for rail_min_y, rail_max_y in self.rail_ranges:
            screen_top = 1 - rail_max_y
            screen_bottom = 1 - rail_min_y
            if self.left:
                self._blit_region(
                    texture,
                    scaled,
                    size,
                    0,
                    screen_top,
                    0.5,
                    screen_bottom,
                )
            if self.right:
                self._blit_region(
                    texture,
                    scaled,
                    size,
                    0.5,
                    screen_top,
                    1,
                    screen_bottom,
                )

        self._texture_cache[cache_key] = texture
        if len(self._texture_cache) > 512:
            self._texture_cache.pop(next(iter(self._texture_cache)))
        return texture


class FENCES(ConnectableBarrier):
    """Wooden fence silhouette: a central post and two horizontal rails."""


class WALLS(ConnectableBarrier):
    """Stone wall silhouette with a low straight section and optional post."""

    post_bounds = (4 / 16, 0.0, 12 / 16, 1.0)
    rail_ranges = ((0.0, 13 / 16),)

    def should_render_post(self) -> bool:
        return self._item_preview or not (self.left and self.right)
