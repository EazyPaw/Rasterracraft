import pygame

from src.server.block_collision import BlockCollisionBox, EMPTY
from src.server.utils import client_method

from . import register_block
from .support import BottomSupport


@register_block
class SNOW(BottomSupport):
    block_id = "snow"
    name = "tile.snow.name"
    _texture_path = "blocks.snow"
    break_sound = "dig.snow"
    solid = False
    collision_box = EMPTY
    light_attenuation = 1
    has_transparent_pixels = True
    hardness = 0.1
    preferred_tool = "shovel"

    requires_correct_tool = True
    drops = ()

    def get_harvest_drops(self, tool, tool_stack):
        from src.server.item_class import ItemStack
        from src.server.materials import SNOWBALL

        if not self.can_harvest(tool):
            return [], 0
        return [ItemStack(SNOWBALL(), self.layer + 1)], 0

    _texture_cache = {}

    def __init__(self, layer=1):
        super().__init__()
        if layer > 8:
            raise Exception("layer > 8")
        self.layer = max(1, int(layer))

    def get_collision_box(self):

        collision_height = (self.layer - 1) / 8
        if collision_height <= 0:
            return EMPTY
        return BlockCollisionBox.from_box(0, 0, 1, collision_height)

    def get_selection_box(self) -> BlockCollisionBox:
        return BlockCollisionBox.from_box(0, 0, 1, self.layer / 8)

    @client_method
    def get_texture(self, size, client):
        if (size, self.layer) in self._texture_cache:
            return self._texture_cache[(size, self.layer)]
        base_texture = client.resources_manager.get_texture_img(self._texture_path)

        width, height = base_texture.size
        layer_height = int(height * self.layer / 8)
        rect = pygame.Rect((0, height - layer_height, width, layer_height))

        tex = base_texture.subsurface(rect).copy()

        # 缩放为实际雪层尺寸（宽=bs，高=根据层数）
        tex_h = int(size * 0.125 * self.layer)
        final_texture = pygame.transform.scale(tex, (size, tex_h))

        self._texture_cache[(size, self.layer)] = final_texture.convert_alpha()

        return final_texture
