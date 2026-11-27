"""Brewing stand screen using the shared inventory interactions."""

import pygame

from src.client.GUI.inventory.backpack import Backpack
from src.client.GUI.inventory.furnace import Furnace
from src.server.brewing import BREW_TICKS, can_place_brewing_item
from src.server.inventory import restore_inventory


class BrewingStand(Furnace):
    _texture_path = "gui.container.brewing_stand"
    _sprite_path = "gui.sprites.container.brewing_stand"
    _bubble_heights = (29, 24, 20, 16, 11, 6, 0)
    inventory_offset = (7, 83)
    furnace_offsets = ((55, 50), (78, 57), (101, 50), (78, 16))
    container_slots = 4
    close_packet_class = "CloseBrewingStand"
    _panels = {}

    def __init__(self, render, packet):
        self.brew_time = 0
        super().__init__(render, packet)

    def get_texture(self, size, client, path=None):
        if path is not None:
            return super().get_texture(size, client, path)
        source = client.resources_manager.get_texture_img(self._texture_path)
        dimensions = round(176 * size), round(166 * size)
        key = source, dimensions
        if key not in self._panels:
            unit_x = source.get_width() / 256
            unit_y = source.get_height() / 256
            panel = source.subsurface((0, 0, round(176 * unit_x), round(166 * unit_y))).copy()
            # Mask the fuel slot, pipe, and gauge for the fuel-free 1.8 menu.
            background = panel.get_at((int(140 * unit_x), int(30 * unit_y)))
            for x, y, width, height in ((15, 15, 39, 36), (54, 43, 25, 7)):
                panel.fill(background, (round(x * unit_x), round(y * unit_y),
                                        round(width * unit_x), round(height * unit_y)))
            self._panels[key] = pygame.transform.scale(panel, dimensions)
            if len(self._panels) > 8:
                self._panels.pop(next(iter(self._panels)))
        return self._panels[key]

    def _slot_capacity(self, slot, source=None):
        source = self.dragging_item if source is None else source
        capacity = Backpack._slot_capacity(self, slot, source)
        if capacity and self._is_crafting_slot(slot):
            index = slot[1]
            if not can_place_brewing_item(index, source):
                return 0
            if index < 3:
                return int(self._is_empty(self.furnace_slots[index]))
        return capacity

    def apply_update(self, packet):
        if str(packet.get("container", "")) == self.container_id:
            restore_inventory(self.furnace_slots, packet.get("slots", []))
            self.brew_time = max(0, min(BREW_TICKS, int(packet.get("brew_time", 0))))

    def _draw_brewing_sprite(self, name, origin, sprite_size, height, *, from_bottom=False):
        if height <= 0:
            return
        render = self.render
        scale = render.gui_scale
        asset = render.client.resources_manager.get_texture_img(f"{self._sprite_path}.{name}")
        width, full_height = (round(length * scale) for length in sprite_size)
        visible = round(height * scale)
        offset = full_height - visible if from_bottom else 0
        sprite = pygame.transform.scale(asset, (width, full_height))
        x, y = origin
        render.blit(sprite.subsurface((0, offset, width, visible)), (x, y + offset))

    def _draw_crafting(self):
        render = self.render
        scale = render.gui_scale
        positions = self._furnace_positions()
        origin_x = (render.SCREEN_WIDTH - round(176 * scale)) // 2
        origin_y = (render.SCREEN_HEIGHT - round(166 * scale)) // 2
        resources = render.client.resources_manager
        font_size = max(8, round(8 * scale))

        title = resources.get_translation_key("container.brewing")
        title_width = render.get_font(font_size).size(title)[0]
        render.render_text(title, (origin_x + 88 * scale - title_width / 2, origin_y + 6 * scale),
                           (64, 64, 64), font_size)
        render.render_text(resources.get_translation_key("container.inventory"),
                           (origin_x + 8 * scale, origin_y + 72 * scale), (64, 64, 64), font_size)
        if self.brew_time:
            progress = 28 * (BREW_TICKS - self.brew_time) // BREW_TICKS
            self._draw_brewing_sprite("brew_progress", (origin_x + 97 * scale, origin_y + 16 * scale),
                                      (9, 28), progress)
            bubbles = self._bubble_heights[self.brew_time // 2 % len(self._bubble_heights)]
            self._draw_brewing_sprite("bubbles", (origin_x + 63 * scale, origin_y + 14 * scale),
                                      (12, 29), bubbles, from_bottom=True)

        hovered = self._craft_slot_at_pos((render.mouse_x, render.mouse_y))
        for index, pos in enumerate(positions):
            slot = ("furnace", index)
            if slot == hovered or slot in self.drag_slots:
                render.blit(self.selection_texture, (pos[0] + scale, pos[1] + scale))
            self._draw_crafting_stack(self.furnace_slots[index], pos)
        if hovered is not None:
            self.selecting_solt = hovered
            self.selecting_item = self.furnace_slots[hovered[1]]
