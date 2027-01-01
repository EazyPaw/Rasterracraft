"""Game options shared by the title and pause menus."""

import logging
from dataclasses import replace

import pygame

from src.client.camera import CameraMode
from src.client.client_settings import ClientSettings, FRAME_RATE_LIMITS, LANGUAGES
from src.client.GUI.button import Button
from src.client.GUI.gui import GUI
from src.client.GUI.menu_style import draw_dirt, gui_scale
from src.client.GUI.slider import Slider


class OptionsMenu(GUI):
    def __init__(self, render, parent):
        super().__init__(render)
        self.priority = parent.priority
        self.parent = parent
        self.draft = render.client.settings
        self.save_failed = False
        self._in_world = render.client.in_game
        self._shade = None
        self._translate = render.client.resources_manager.get_translation_key
        self.volume = Slider(
            self._translate("soundCategory.master"),
            max_value=100, value=self.draft.master_volume, step=1,
            formatter=lambda value: f"{int(value)}%", on_change=self._set_volume,
        )
        self.fps = Button("", lambda: self._cycle("max_fps", FRAME_RATE_LIMITS))
        self.camera = Button("", lambda: self._cycle("camera_mode", tuple(CameraMode)))
        self.language = Button("", lambda: self._cycle("language", LANGUAGES))
        self.capes = Button("", lambda: self._cycle("pixelate_capes", (True, False)))
        self.reset = Button(self._translate("settings.reset"), self._reset)
        self.cancel = Button(self._translate("gui.cancel"), self._back)
        self.save = Button(self._translate("settings.save"), self._save)
        self._controls = (self.volume, self.fps, self.camera, self.language, self.capes)
        self._actions = (self.reset, self.cancel, self.save)

    def on_open(self):
        if self._in_world:
            self.render.client.game_manager.acquire_game_input()
        self.render.request_text_input(False)

    def on_close(self):
        if self._in_world:
            self.render.client.game_manager.release_game_input()

    def _set_volume(self, value):
        self.draft = replace(self.draft, master_volume=int(value))
        self.save_failed = False

    def _cycle(self, field, choices):
        index = choices.index(getattr(self.draft, field))
        self.draft = replace(self.draft, **{field: choices[(index + 1) % len(choices)]})
        self.save_failed = False

    def _reset(self):
        self.draft = ClientSettings()
        self.volume.set_value(self.draft.master_volume, notify=False)
        self.save_failed = False

    def _save(self):
        try:
            self.render.client.save_settings(self.draft)
        except OSError:
            logging.exception("Could not save client settings")
            self.save_failed = True
            return
        self._back()

    def _back(self):
        if self in self.render.drawing_GUIs:
            self.render.show_gui(self.parent)
            self.render.close_gui(self)

    def handle_events(self, events):
        self._layout()
        for event in events[:]:
            if event.type not in (
                pygame.KEYDOWN, pygame.KEYUP, pygame.MOUSEMOTION,
                pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP, pygame.MOUSEWHEEL,
            ):
                continue
            events.remove(event)
            if self not in self.render.drawing_GUIs:
                continue
            if event.type == pygame.KEYDOWN and event.key == pygame.K_ESCAPE:
                self._back()
            elif event.type == pygame.KEYDOWN and event.key in (pygame.K_RETURN, pygame.K_KP_ENTER):
                self.save.click()
            else:
                for widget in (*self._controls, *self._actions):
                    widget.handle_event(event)

    def draw(self):
        scale, title_y, status_y = self._layout()
        if self._in_world:
            size = (self.render.SCREEN_WIDTH, self.render.SCREEN_HEIGHT)
            if self._shade is None or self._shade.get_size() != size:
                self._shade = pygame.Surface(size, pygame.SRCALPHA)
                self._shade.fill((0, 0, 0, 180))
            self.render.blit(self._shade, (0, 0))
        else:
            draw_dirt(self)

        translate = self._translate
        fps = (f"{self.draft.max_fps} FPS" if self.draft.max_fps
               else translate("options.framerateLimit.max"))
        self.fps.text = translate("settings.value", translate("options.framerateLimit"), fps)
        camera = translate(f"settings.camera.{self.draft.camera_mode.value}")
        self.camera.text = translate("settings.value", translate("settings.camera"), camera)
        language = {"zh_CN": "简体中文", "en_US": "English (US)"}[self.draft.language]
        self.language.text = translate("settings.value", translate("settings.language"), language)
        state = translate("options.on" if self.draft.pixelate_capes else "options.off")
        self.capes.text = translate("settings.value", translate("settings.pixelateCapes"), state)

        self._draw_centered(translate("options.title"), title_y, 12 * scale, (255, 255, 255))
        for widget in (*self._controls, *self._actions):
            widget.draw(self.render)
        if self.save_failed:
            self._draw_centered(translate("settings.saveFailed"), status_y, 8 * scale, (255, 128, 128))
        elif self.draft.language != self.render.client.language:
            self._draw_centered(translate("settings.languageRestart"), status_y, 8 * scale, (208, 208, 208))

    def _draw_centered(self, text, y, font_size, color):
        width, height = self.render.get_font(font_size).size(text)
        self.render.render_text(text, ((self.render.SCREEN_WIDTH - width) // 2, y - height // 2),
                                color, font_size, shadow=True)

    def _layout(self):
        scale = gui_scale(self.render)
        screen_width, screen_height = self.render.SCREEN_WIDTH, self.render.SCREEN_HEIGHT
        width = max(1, min(244 * scale, screen_width - 16))
        gap = 4 * scale
        rows = len(self._controls) + 1
        spacing = 34 * scale + len(self._controls) * gap
        height = max(8, min(20 * scale, (screen_height - spacing - 6 * scale) // rows))
        total_height = spacing + rows * height
        top = max(0, (screen_height - total_height) // 2)
        x = (screen_width - width) // 2
        y = top + 22 * scale
        for widget in self._controls:
            widget.set_rect(x, y, width, height)
            y += height + gap
        self.volume.font_size = 8 * scale
        status_y = y + 6 * scale
        action_width = max(1, (width - 2 * gap) // 3)
        for index, button in enumerate(self._actions):
            button.set_rect(x + index * (action_width + gap), y + 12 * scale, action_width, height)
        return scale, top + 7 * scale, status_y
