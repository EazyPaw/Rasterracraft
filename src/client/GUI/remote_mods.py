"""Explicit approval before downloading and executing server-required Mods."""

import pygame

from src.client.GUI.button import Button
from src.client.GUI.gui import GUI
from src.client.GUI.menu_style import draw_dirt, draw_scrollbar, gui_scale


class RemoteModsScreen(GUI):
    def __init__(self, render, address, offers, decide):
        super().__init__(render)
        self.priority = 1500
        self.offers = offers
        self.decide = decide
        self.scroll = 0
        self.max_scroll = 0
        self.list_rect = None
        translate = render.client.resources_manager.get_translation_key
        host, port = address
        server = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
        self.title = translate("mods.remote.title")
        self.server = translate("mods.remote.server", server)
        self.warning = translate("mods.remote.warning")
        self.confirm_button = Button(translate("mods.remote.allow"), lambda: decide(True))
        self.cancel_button = Button(translate("mods.remote.cancel"), lambda: decide(False))

    @staticmethod
    def _wrap(text, font, width):
        line = ""
        for char in text:
            if line and font.size(line + char)[0] > width:
                yield line.rstrip()
                line = ""
            if line or char != " ":
                line += char
        if line:
            yield line

    def draw(self):
        render = self.render
        width, height = render.screen.get_size()
        scale = gui_scale(render)
        font_size = 8 * scale
        font = render.get_font(font_size)
        line_height = max(font.get_linesize(), 10 * scale)
        margin = 12 * scale
        panel = min(420 * scale, width - 2 * margin)
        x, y = (width - panel) // 2, margin

        def text(line, left, top, color=(255, 255, 255)):
            render.render_text(line, (left, top), color, font_size, shadow=True)

        warning = list(self._wrap(self.warning, font, panel))
        server_lines = list(self._wrap(self.server, font, panel))
        y += len(server_lines) * line_height
        warning_y = y + line_height + 4 * scale
        list_y = warning_y + len(warning) * line_height + 6 * scale
        button_height = 20 * scale
        button_y = height - margin - button_height
        list_height = max(0, button_y - list_y - 6 * scale)
        self.list_rect = pygame.Rect(x, list_y, panel, list_height)
        draw_dirt(self, list_rect=self.list_rect)
        text(self.title, x, margin)
        y = margin + line_height
        for line in server_lines:
            text(line, x, y, (205, 205, 205))
            y += line_height
        for index, line in enumerate(warning):
            text(line, x, warning_y + index * line_height, (255, 210, 125))

        inset = 5 * scale
        rows = []
        for offer in self.offers:
            label = f"{offer.namespace}  {offer.version}  ({max(1, (offer.size + 1023) // 1024)} KiB)"
            rows.extend(self._wrap(label, font, panel - 3 * inset))
        total = len(rows) * line_height + 2 * inset
        self.max_scroll = max(0, total - list_height)
        self.scroll = min(self.scroll, self.max_scroll)
        for index, line in enumerate(rows):
            row_y = list_y + inset + index * line_height - self.scroll
            if list_y <= row_y and row_y + line_height <= self.list_rect.bottom:
                text(line, x + inset, row_y)
        if list_height:
            draw_scrollbar(render, self.list_rect, self.scroll, total)

        button_width = (panel - 6 * scale) // 2
        self.cancel_button.set_rect(x, button_y, button_width, button_height)
        self.confirm_button.set_rect(x + panel - button_width, button_y, button_width, button_height)
        self.cancel_button.draw(render)
        self.confirm_button.draw(render)

    def handle_events(self, events):
        for event in events[:]:
            if event.type == pygame.KEYDOWN and event.key == pygame.K_ESCAPE:
                events.remove(event)
                self.decide(False)
                return
            if self.list_rect is None:
                continue
            if event.type == pygame.MOUSEWHEEL:
                self.scroll = max(0, min(self.max_scroll, self.scroll - event.y * 24 * gui_scale(self.render)))
                events.remove(event)
            elif event.type in (pygame.MOUSEMOTION, pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP):
                cancelled = self.cancel_button.handle_event(event)
                confirmed = self.confirm_button.handle_event(event)
                if cancelled or confirmed:
                    events.remove(event)
