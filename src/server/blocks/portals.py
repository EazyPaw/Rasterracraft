import pygame

from src.server.block_class import Block
from src.server.block_collision import BlockCollisionBox, CollisionBox, EMPTY
from src.server.utils import client_method

from . import register_block
from .basic_blocks import AIR


@register_block
class OBSIDIAN(Block):
    block_id = "obsidian"
    name = "tile.obsidian.name"
    _texture_path = "blocks.obsidian"
    hardness = 50.0
    blast_resistance = 1200.0
    preferred_tool = "pickaxe"
    requires_correct_tool = True
    required_tool_tier = "diamond"

    def get_collision_box(self):
        # Foreground portal frames are visual boundaries only: the player must
        # be able to walk through the opening in the 2.5D front layer.
        location = self.location
        if location is not None and int(getattr(location, "z", 0)) == 0:
            world = location.world
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                if getattr(world.get_block(location.x + dx, location.y + dy, 0), "block_id", None) == "nether_portal":
                    return EMPTY
        return super().get_collision_box()

    def accepts_item_use(self, material) -> bool:
        return bool(getattr(material, "ignites_blocks", False))

    def on_use(self, player, material) -> bool:
        if not self.location or not self.accepts_item_use(material):
            return False
        return activate_nether_portal(self.location.world, self.location.x, self.location.y, self.location.z)


@register_block
class END_PORTAL_FRAME(Block):
    block_id = "end_portal_frame"
    name = "tile.endPortalFrame.name"
    _texture_path = "blocks.endframe_side"
    hardness = -1.0
    blast_resistance = 3600000.0
    suffocating = redstone_conducting = False
    has_transparent_pixels = True
    light_attenuation = 1
    light_source = 1
    drops = ()

    def __init__(self, nbt=None):
        self.eye = False
        self.facing = 0
        super().__init__(nbt)

    def get_state_for_placement(self, location, *, player=None, **kwargs):
        self.facing = 0 if location.z == 1 else (-1 if getattr(player, "facing", 1) else 1)
        return self

    def get_collision_box(self):
        boxes = [CollisionBox(0, 0, 1, 13 / 16)]
        if self.eye:
            boxes.append(CollisionBox(5 / 16, 13 / 16, 11 / 16, 1))
        return BlockCollisionBox(tuple(boxes))

    @client_method
    def get_texture(self, size, client=None):
        from src.client.end_portal import frame_texture
        return frame_texture(client.resources_manager, int(size), self.eye, self.facing)

    def on_update(self):
        if self.location is not None and self.eye:
            from src.server.end_portal import activate_end_portal
            activate_end_portal(self.location.world, int(self.location.x), int(self.location.y))


@register_block
class END_PORTAL(Block):
    block_id = "end_portal"
    name = "tile.endPortal.name"
    _texture_path = "entity.end_portal"
    solid = suffocating = redstone_conducting = False
    collision_box = EMPTY
    hardness = -1.0
    blast_resistance = 3600000.0
    light_source = 15
    light_attenuation = 1
    has_transparent_pixels = True
    render_animation_interval_ms = 150
    drops = ()

    def __init__(self, nbt=None):
        self.exit_portal = False
        super().__init__(nbt)

    @client_method
    def get_texture(self, size, client=None):
        from src.client.end_portal import portal_texture
        x = int(self.location.x) if self.location is not None else 0
        return portal_texture(int(size), x % 3, (pygame.time.get_ticks() // 150) % 96)

    def on_entity_inside(self, entity):
        # Vanilla's portal surface is 3/4 block high.
        if self.location is not None and entity.y < self.location.y + 0.75:
            from src.server.end_portal import request_end_entry
            request_end_entry(entity, self.location)

    def on_load(self):
        self.on_update()

    def on_update(self):
        if self.location is None:
            return
        from src.server.end_portal import portal_status
        world = self.location.world
        if getattr(world, "server", None) is None:
            return
        if self.exit_portal and world.attribute.ENVIRONMENT == 1:
            return
        x, y = int(self.location.x), int(self.location.y)
        states = [portal_status(world, x - dx, y) for dx in (1, 2, 3)]
        if True not in states and None not in states:
            for px in range(x - 2, x + 3):
                if world.get_block(px, y, 0).block_id == "end_portal":
                    world.set_block(AIR(), px, y, 0, block_update=False)


@register_block
class NETHER_PORTAL(Block):
    block_id = "nether_portal"
    name = "block.minecraft.nether_portal"
    _texture_path = "blocks.portal"
    solid = False
    collision_box = EMPTY
    suffocating = False
    light_attenuation = 1
    has_transparent_pixels = True
    redstone_conducting = False
    light_source = 11
    hardness = -1.0
    drops = ()

    def on_entity_inside(self, entity) -> None:
        begin = getattr(entity, "begin_nether_portal", None)
        if callable(begin):
            begin(self.location)

    def on_update(self):
        if self.location is None:
            return
        world = self.location.world
        if getattr(world, "server", None) is None:
            return
        start = (int(self.location.x), int(self.location.y), int(self.location.z))
        pending = [start]
        visited = {start}
        cells = []
        valid = True
        while pending:
            x, y, z = pending.pop()
            cells.append((x, y, z))
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                # The other half of a frame can be in an unloaded chunk.
                # Missing chunk data is not evidence of a broken portal.
                if not world.is_chunk_loaded((x + dx) // 16):
                    return
                neighbor = world.get_block(x + dx, y + dy, z)
                block_id = getattr(neighbor, "block_id", None)
                if block_id == self.block_id:
                    position = (x + dx, y + dy, z)
                    if position not in visited:
                        visited.add(position)
                        pending.append(position)
                elif block_id != "obsidian":
                    valid = False
        # All four in-plane neighbors must be portal or obsidian. A broken
        # side/top/bottom exposes at least one cell, invalidating this component.
        if valid:
            return

        for x, y, z in cells:
            if getattr(world.get_block(x, y, z), "block_id", None) == self.block_id:
                world.set_block(AIR(), x, y, z, send_packet=True, block_update=False)


def _portal_frame(world, x, y, z, width, height):
    for px in range(x - 1, x + width + 1):
        for py in range(y - 1, y + height + 1):
            edge = px in (x - 1, x + width) or py in (y - 1, y + height)
            block = world.get_block(px, py, z)
            if px in (x - 1, x + width) and py in (y - 1, y + height):
                continue  # Vanilla does not require the four corner blocks.
            if edge and getattr(block, "block_id", None) != "obsidian":
                return None
            if not edge and getattr(block, "block_id", None) not in {"air", "fire", "nether_portal"}:
                return None
    return [(px, py) for px in range(x, x + width) for py in range(y, y + height)]


def activate_nether_portal(world, x, y, z) -> bool:
    """Light a valid 1.8.9-style upright portal."""
    for width in range(2, 22):
        for height in range(3, 22):
            for ox in range(int(x) - width, int(x) + 2):
                for oy in range(int(y) - height, int(y) + 2):
                    cells = _portal_frame(world, ox, oy, z, width, height)
                    if cells is None:
                        continue
                    changed = False
                    for px, py in cells:
                        if getattr(world.get_block(px, py, z), "block_id", None) != "nether_portal":
                            world.set_block(NETHER_PORTAL(), px, py, z, send_packet=True, block_update=False)
                            changed = True
                    return changed
    return False
