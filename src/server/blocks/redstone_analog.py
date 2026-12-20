"""Comparator-readable blocks without a conventional inventory."""
import pygame

from src.server import materials
from src.server.block_class import Block
from src.server.block_collision import BlockCollisionBox
from src.server.inventory import Inventory, payload_to_stack, stack_to_payload
from src.server.item_class import ItemStack
from src.server.utils import client_method
from . import register_block
from .redstone import update, sound


class Analog:
    analog = 0

    def set_signal(self, value, **extra):
        update(self, analog=value, **extra)
        self.location.world.redstone.changed(self)


@register_block
class CAKE(Analog, Block):
    has_transparent_pixels = True
    block_id = "cake"
    name = "tile.cake.name"
    _texture_path = "blocks.cake_side"
    analog = 14
    solid = redstone_conducting = suffocating = False
    light_attenuation = 1
    hardness = .5
    drops = ()

    def get_collision_box(self):
        return BlockCollisionBox.from_box((15-self.analog)/16, 0, 15/16, .5)

    def get_state_for_placement(self, location, **kwargs):
        return self if location.world.get_block(location.add(0, -1, 0)).solid else None

    def on_update(self):
        if not self.get_state_for_placement(self.location):
            self.location.world.break_block(self.location)

    def on_right_click(self, player):
        if player.food_level >= player.MAX_FOOD_LEVEL:
            return False
        player.food_level = min(player.MAX_FOOD_LEVEL, player.food_level+2)
        player.saturation = min(player.food_level, player.saturation+.4)
        if self.analog == 2:
            self.location.world.break_block(self.location)
        else:
            self.set_signal(self.analog-2)
        return True

    @client_method
    def get_texture(self, size, client=None):
        out = pygame.Surface((16, 16), pygame.SRCALPHA)
        side = client.resources_manager.get_texture_img(self._texture_path)
        out.blit(side, (15-self.analog, 8), (15-self.analog, 8, self.analog, 8))
        return pygame.transform.scale(out, (round(size),)*2)


@register_block
class CAULDRON(Analog, Block):
    has_transparent_pixels = True
    block_id = "cauldron"
    name = "tile.cauldron.name"
    _texture_path = "blocks.cauldron_side"
    redstone_conducting = suffocating = False
    preferred_tool = "pickaxe"
    requires_correct_tool = True
    light_attenuation = 1

    def on_right_click(self, player):
        from src.server.brewing import PotionContents
        stack = player.inventory[player.selected_slot]
        if stack.material.name_id == "water_bucket" and self.analog < 3:
            level, result = 3, ItemStack(materials.BUCKET())
        elif stack.material.name_id == "glass_bottle" and self.analog:
            level, result = self.analog-1, PotionContents().make_stack()
        else:
            return False
        self.set_signal(level)
        if player.gamemode.name_id != "creative":
            player.use_with_remainder(stack, result)
        return True

    def on_random_tick(self):
        import random
        l = self.location
        if self.analog < 3 and random.randrange(20) == 0 and l.world.is_raining_at(l.x, l.y+1, l.z):
            self.set_signal(self.analog+1)

    @client_method
    def get_texture(self, size, client=None):
        side = client.resources_manager.get_texture_img(self._texture_path).copy()
        if self.analog:
            water = client.resources_manager.get_texture_img("blocks.water_still")
            side.blit(water, (2, 12-3*self.analog), (0, 0, 12, 2))
        return pygame.transform.scale(side, (round(size),)*2)


@register_block
class JUKEBOX(Analog, Block):
    block_id = "jukebox"
    name = "tile.jukebox.name"
    _texture_path = "blocks.jukebox_side"
    preferred_tool = "axe"
    break_sound = "dig.wood"
    contents = None

    def __init__(self, nbt=None):
        self.contents = {}
        super().__init__(nbt)

    def eject(self):
        from src.server.entities.item import Item
        loc = self.location
        if self.contents and getattr(loc.world, "server", None):
            loc.world.spawn_entity(Item(loc.x+.45, loc.y+.5, loc.world, payload_to_stack(self.contents), loc.z))
            self.set_signal(0, contents={})

    def on_break(self):
        self.eject()

    def on_right_click(self, player):
        if self.contents:
            self.eject()
            return True
        stack = player.inventory[player.selected_slot]
        if stack.is_empty():
            return False
        value = getattr(stack.material, "disc_signal", 0)
        if not value:
            return False
        sound(self, "records." + materials.DISCS[value-1])
        self.set_signal(value, contents=stack_to_payload(Inventory.copy_stack(stack, 1)))
        if player.gamemode.name_id != "creative":
            stack.reduce_amount(1)
        return True
