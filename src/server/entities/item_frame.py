"""A hanging display, with a comparator output indexed by its occupied cell."""
import math

from src.server.blocks.redstone import OFFSETS
from src.server.blocks.support import SupportedBlock
from src.server.entity import Entity
from src.server.entity_registry import register_entity
from src.server.inventory import Inventory, payload_to_stack, stack_to_payload
from src.server.item_class import EmptyItemStack, ItemStack
from src.server.materials import ITEM_FRAME


class FrameRenderer:
    def __init__(self, entity):
        self.entity = entity
        self.key = None

    def update(self):
        pass

    def draw(self):
        import pygame
        e = self.entity
        render = e.client.render
        size = max(1, round(render.block_size * e.width))
        key = size, e.item, e.frame_rotation
        if key != self.key:
            atlas = e.client.resources_manager
            border = atlas.get_texture_img("blocks.planks_oak")
            panel = atlas.get_texture_img("blocks.itemframe_background")
            tile = border.subsurface((2, 2, 12, 12)).copy()
            tile.blit(panel, (1, 1), (3, 3, 10, 10))
            self.sprite = pygame.transform.scale(tile, (size, size))
            if not e.item.is_empty():
                icon = e.item.get_base_texture(size / 24, client=e.client)
                icon = pygame.transform.rotate(icon, -45 * e.frame_rotation)
                self.sprite.blit(icon, icon.get_rect(center=(size // 2, size // 2)))
            self.key = key
        image = render.get_tinted_surface(self.sprite, render.get_world_light_tint(e.x, e.y))
        x, y = render.trans_world_location((e.x, e.y + e.height))
        render.blit(image, (round(x), round(y)))


@register_entity(summonable=False, renderer=FrameRenderer)
class ItemFrame(Entity):
    entity_id = "item_frame"
    translation_key = "item.frame.name"
    sounds = {}
    revision = 0

    def __init__(self, x, y, world, z=0, *, mount=4):
        super().__init__(x, y, world)
        self.z = z
        self.width = self.height = .75
        self.mount = mount
        self.rotation = 0
        self.no_physics = True
        self.item = EmptyItemStack()

    @property
    def cell(self):
        return math.floor(self.x), math.floor(self.y), self.z

    @property
    def analog(self):
        return 0 if self.item.is_empty() else 1 + self.rotation

    def get_synced_data(self):
        return {"frame_rotation": self.rotation}

    def get_persistent_data(self):
        return dict(mount=self.mount, rotation=self.rotation, contents=stack_to_payload(self.item))

    def read_persistent_data(self, data):
        self.mount = int(data.get("mount", 4)) % 6
        self.rotation = int(data.get("rotation", 0)) % 8
        self.item = payload_to_stack(data.get("contents", {}))

    def tick_entity_portal(self):
        return False

    def effect(self, key, pitch):
        self.world.server.broadcast_sound(key, self.x+.375, self.y+.375, self.z,
                                          world=self.world, pitch=pitch)
        self.world.redstone.dirty.add(self.cell)
        self.revision += 1

    def interact(self, player, held_stack):
        if self.removed:
            return False
        if not self.item.is_empty():
            self.rotation = (self.rotation + 1) % 8
            self.effect("random.click", 1.45)
        elif not held_stack.is_empty():
            self.item = Inventory.copy_stack(held_stack, 1)
            if player.gamemode.name_id != "creative":
                held_stack.reduce_amount(1)
            self.effect("random.pop", .85)
        return True

    def _drop(self, stack):
        from src.server.entities.item import Item
        self.world.spawn_entity(Item(self.x+.25, self.y+.25, self.world, stack, self.z))

    def detach(self, drops=True):
        if drops:
            if not self.item.is_empty():
                self._drop(self.item)
            self._drop(ItemStack(ITEM_FRAME(), 1))
        self.effect("dig.wood", 1.25)
        self.world.remove_entity(self)

    def apply_damage(self, amount, damage_type=None, source=None, knockback=None, **kwargs):
        if self.removed or amount <= 0:
            return 0.
        drops = getattr(getattr(source, "gamemode", None), "name_id", None) != "creative"
        if self.item.is_empty() or getattr(damage_type, "message_id", None) == "explosion":
            self.detach(drops)
        else:
            if drops:
                self._drop(self.item)
            self.item = EmptyItemStack()
            self.rotation = 0
            self.effect("dig.cloth", 1.3)
        return 1.

    def update(self):
        support = tuple(a+b for a, b in zip(self.cell, OFFSETS[self.mount]))
        if self.world.is_position_loaded(*support) and (
                not SupportedBlock.is_full_block(self.world.get_block(*support))
                or not self.world.get_block(*self.cell).replaceable):
            self.detach()
