import pygame

import src.server.materials as materials
from src.client.resources_manager import transkey
from src.server.block_class import Block
from src.server.block_collision import BlockCollisionBox, CollisionBox
from src.server.utils import client_method
from src.server.workstations import WorkstationBlockMixin

from . import register_block
from .gravity import GravityBlock


@register_block
class CRAFTING_TABLE(Block):
    block_id = "crafting_table"
    name = "tile.workbench.name"
    _texture_path = "blocks.crafting_table_front"
    break_sound = "dig.wood"
    hardness = 2.5
    preferred_tool = "axe"

    def on_right_click(self, player) -> bool:
        server = getattr(getattr(self.location, "world", None), "server", None)
        if server is None:
            return False
        player.crafting_table = self
        player.sync_inventory()
        server.send_client_socket(
            player,
            {"__class__": "CraftingTableOpen", "width": 3, "height": 3},
            "Forward",
        )
        return True


@register_block
class ENCHANTING_TABLE(WorkstationBlockMixin, Block):
    block_id = "enchanting_table"
    name = "tile.enchantmentTable.name"
    _texture_path = "blocks.enchanting_table_side"
    hardness = 5.0
    blast_resistance = 1200.0
    preferred_tool = "pickaxe"
    requires_correct_tool = True
    light_source = 7
    has_transparent_pixels = True
    light_attenuation = 0
    suffocating = False
    redstone_conducting = False
    render_padding_blocks = .5
    render_animation_interval_ms = 80
    collision_box = BlockCollisionBox((CollisionBox(0, 0, 1, .75),))

    @client_method
    def get_texture(self, size, client=None):
        from src.client.workstation_art import render_enchanting_table
        frame = pygame.time.get_ticks() // self.render_animation_interval_ms
        return render_enchanting_table(client.resources_manager, size, frame)


@register_block
class ANVIL(WorkstationBlockMixin, GravityBlock):
    step_sound_volume = 0.3
    block_id = "anvil"
    workstation_kind = "anvil"
    name = "tile.anvil.name"
    _texture_path = "blocks.anvil_base"
    hardness = 5.0
    blast_resistance = 1200.0
    preferred_tool = "pickaxe"
    requires_correct_tool = True
    place_sound = "random.anvil_land"
    has_transparent_pixels = True
    light_attenuation = 0
    suffocating = False
    redstone_conducting = False
    # Exact orthographic profile: the narrow stem leaves walkable empty
    # space at either side; only the 6px-high head spans the full block.
    collision_box = BlockCollisionBox((
        CollisionBox(2/16, 0, 14/16, 4/16),
        CollisionBox(3/16, 4/16, 13/16, 5/16),
        CollisionBox(4/16, 5/16, 12/16, 10/16),
        CollisionBox(0, 10/16, 1, 1),
    ))

    def get_texture_path(self):
        return "blocks.anvil_base"

    def get_name(self):
        return transkey(("tile.anvil.intact.name", "tile.anvil.slightlyDamaged.name",
                         "tile.anvil.veryDamaged.name")[min(2, self.damage)])

    @client_method
    def get_texture(self, size, client=None):
        from src.client.workstation_art import render_anvil
        return render_anvil(client.resources_manager, self.damage, size)

    def get_drop_stacks(self, fortune=0):
        from src.server.item_class import ItemStack
        item = (materials.ANVIL, materials.CHIPPED_ANVIL, materials.DAMAGED_ANVIL)[min(2, self.damage)]
        return [ItemStack(item())]


@register_block
class CHIPPED_ANVIL(ANVIL):
    block_id = "chipped_anvil"
    initial_damage = 1
    name = "tile.anvil.slightlyDamaged.name"


@register_block
class DAMAGED_ANVIL(ANVIL):
    block_id = "damaged_anvil"
    initial_damage = 2
    name = "tile.anvil.veryDamaged.name"
