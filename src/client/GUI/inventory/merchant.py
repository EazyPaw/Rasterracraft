"""The 1.8.9 villager trading panel using the legacy atlas."""

import pygame

from src.client.GUI.inventory.backpack import Backpack
from src.client.GUI.inventory.furnace import Furnace
from src.server.inventory import payload_to_stack, restore_inventory


class Merchant(Furnace):
    _texture_path = "gui-legacy.container.villager"
    inventory_offset = (7, 83)
    furnace_offsets = ((35, 52), (61, 52), (119, 52))
    buttons = ((17, -1), (147, 1))

    def get_texture(self, size, client, path=None):
        if path is not None:
            return super().get_texture(size, client, path)
        key = self._texture_path, size
        if key not in self._texture_cache:
            atlas = client.resources_manager.get_texture_img(self._texture_path)
            panel = atlas.subsurface((0, 0, 176, 166))
            self._texture_cache[key] = pygame.transform.scale(
                panel, (round(176 * size), round(166 * size)))
        return self._texture_cache[key]

    def _rect(self, x, y, width, height):
        scale = self.render.gui_scale
        width_scaled, height_scaled = self.get_texture(scale, self.render.client).get_size()
        left = (self.render.SCREEN_WIDTH - width_scaled) // 2
        top = (self.render.SCREEN_HEIGHT - height_scaled) // 2
        return pygame.Rect(round(left + x * scale), round(top + y * scale),
                           round(width * scale), round(height * scale))

    def _sprite(self, uv, x, y):
        atlas = self.render.client.resources_manager.get_texture_img(self._texture_path)
        rect = self._rect(x, y, uv[2], uv[3])
        self.render.blit(pygame.transform.scale(atlas.subsurface(uv), rect.size), rect.topleft)

    def _merchant_action(self, action, index=None):
        packet = {"__class__": "MerchantAction", "container": self.container_id, "action": action}
        if index is not None:
            packet["index"] = index
        if action in ("cursor", "inventory", "hotbar", "drop"):
            packet["offer"] = self.selected
        self.render.client.sent_packet(packet)

    def apply_update(self, packet):
        restore_inventory(self.furnace_slots, packet.get("slots", []))
        self.title = packet.get("title") or {"translate": "entity.Villager.name"}
        self.offers = [
            (tuple(payload_to_stack(stack) for stack in offer["stacks"]),
             offer["uses"] >= offer["max_uses"])
            for offer in packet.get("offers", [])
        ]
        self.selected = int(packet.get("selected", 0))

    def _slot_capacity(self, slot, source=None):
        if slot == ("furnace", 2):
            return 0
        return Backpack._slot_capacity(self, slot, source)

    def _send_slot_swap(self, slot, target_container, target_slot):
        if slot == ("furnace", 2):
            if target_container == "inventory":
                self._merchant_action("hotbar", target_slot)
            return
        super()._send_slot_swap(slot, target_container, target_slot)

    def _drop_slot_item(self, slot, single=False):
        if slot == ("furnace", 2):
            self._merchant_action("drop")
            return
        super()._drop_slot_item(slot, single)

    def _draw_crafting(self):
        translate = self.render.client.resources_manager.get_translation_key
        title = translate(self.title["translate"]) if isinstance(self.title, dict) else self.title
        scale = self.render.gui_scale
        size = max(8, round(8 * scale))
        title_width = self.render.get_font(size).size(title)[0]
        title_left, title_top = self._rect(88, 6, 0, 0).topleft
        self.render.render_text(title, (title_left - title_width // 2, title_top), (64, 64, 64), size)
        self.render.render_text(translate("container.inventory"), self._rect(8, 72, 0, 0).topleft,
                                (64, 64, 64), size)
        mouse = self.render.mouse_x, self.render.mouse_y
        for x, direction in self.buttons:
            enabled = 0 <= self.selected + direction < len(self.offers)
            u = 200 if not enabled else 188 if self._rect(x, 23, 12, 19).collidepoint(mouse) else 176
            self._sprite((u, 0 if direction == 1 else 19, 12, 19), x, 23)

        if 0 <= self.selected < len(self.offers):
            stacks, disabled = self.offers[self.selected]
            for x, stack in zip((36, 62, 120), stacks):
                area = self._rect(x, 24, 16, 16)
                self._draw_crafting_stack(stack, (area.x - scale, area.y - scale))
                if area.collidepoint(mouse):
                    self.selecting_item = stack
            if disabled:
                for y in (21, 51):
                    self._sprite((212, 0, 28, 21), 83, y)
                    if self._rect(83, y, 28, 21).collidepoint(mouse):
                        self.render.render_text(translate("merchant.deprecated"),
                                                (mouse[0] + 12, mouse[1] - size - 2),
                                                (255, 255, 255), size, shadow=True)

        hovered = self._craft_slot_at_pos(mouse)
        for index, pos in enumerate(self._furnace_positions()):
            slot = "furnace", index
            if slot == hovered or slot in self.drag_slots:
                self.render.blit(self.selection_texture, (pos[0] + scale, pos[1] + scale))
            self._draw_crafting_stack(self.furnace_slots[index], pos)
            if slot == hovered:
                self.selecting_solt = slot
                self.selecting_item = self.furnace_slots[index]

    def handle_events(self, events):
        for event in events[:]:
            if event.type != pygame.MOUSEBUTTONDOWN or event.button not in (1, 3):
                continue
            if self._craft_slot_at_pos(event.pos) == ("furnace", 2):
                mods = getattr(event, "mod", pygame.key.get_mods())
                self._merchant_action("inventory" if mods & pygame.KMOD_SHIFT else "cursor")
                self._reset_drag()
                events.remove(event)
                continue
            for x, direction in self.buttons:
                if event.button == 1 and self._rect(x, 23, 12, 19).collidepoint(event.pos):
                    index = self.selected + direction
                    if 0 <= index < len(self.offers):
                        self._merchant_action("select", index)
                    events.remove(event)
                    break
        super().handle_events(events)

    def on_close(self):
        self._reset_drag()
        self._pressed_keys.clear()
        if not self._server_closed:
            self._merchant_action("close")
        self.render.client.game_manager.release_game_input()
