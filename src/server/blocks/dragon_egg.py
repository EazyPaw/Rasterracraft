import pygame

from src.server.block_collision import BlockCollisionBox
from src.server.utils import client_method

from . import register_block
from .basic_blocks import AIR
from .gravity import GravityBlock


@register_block
class DRAGON_EGG(GravityBlock):
    block_id = "dragon_egg"
    name = "tile.dragonEgg.name"
    _texture_path = "blocks.dragon_egg"
    hardness = 3.0
    blast_resistance = 9.0
    light_source = 1
    has_transparent_pixels = True
    collision_box = BlockCollisionBox.from_box(1 / 16, 0, 15 / 16, 1)

    def on_load(self):
        if self.location is not None:
            self.on_update(server=self.location.world.server)

    def _teleport(self):
        if self.location is None:
            return True
        import random
        from src.server.particles import PORTAL
        world = self.location.world
        x, y, z = int(self.location.x), int(self.location.y), int(self.location.z)
        for _ in range(1000):
            tx = x + random.randrange(16) - random.randrange(16)
            ty = y + random.randrange(8) - random.randrange(8)
            if not 0 < ty < world.attribute.MAX_BUILD_HEIGHT or not world.is_chunk_loaded(tx // 16):
                continue
            if world.get_block(tx, ty, z).block_id == "air":
                world.set_block(DRAGON_EGG(), tx, ty, z)
                world.set_block(AIR(), x, y, z)
                world.spawn_particle(PORTAL((tx + x) / 2 + .5, (ty + y) / 2 + .5, z, count=32))
                break
        return True

    def on_right_click(self, player):
        return self._teleport()

    def on_left_click(self, player):
        if player.gamemode.name_id == 'creative':
            return False
        return self._teleport()

    @classmethod
    @client_method
    def get_texture(cls, size, client=None):
        source = client.resources_manager.get_texture_img(cls._texture_path)
        size = max(1, int(size))
        if id(source) != cls._last_tex_id or size != cls._last_scaled:
            native = pygame.transform.scale(source, (16, 16))
            mask = pygame.Surface((16, 16), pygame.SRCALPHA)
            pygame.draw.polygon(mask, (255, 255, 255, 255),
                                ((6, 0), (9, 0), (12, 3), (14, 7), (14, 12), (12, 14), (9, 15),
                                 (6, 15), (3, 14), (1, 12), (1, 7), (3, 3)))
            native.blit(mask, (0, 0), special_flags=pygame.BLEND_RGBA_MULT)
            cls._texture = pygame.transform.scale(native, (size, size))
            cls._last_tex_id, cls._last_scaled = id(source), size
        return cls._texture
