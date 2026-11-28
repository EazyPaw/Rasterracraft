"""Standard Mod configuration GUI, available both in menus and in a world."""

import pygame

from src.client.GUI.button import Button
from src.client.GUI.gui import GUI
from src.client.GUI.slider import Slider
from src.client.GUI.input_box import InputBox

from src.client.resources_manager import transkey
from .settings import PRESETS, NUMERIC_RANGES


class LumenConfigGUI(GUI):
    def __init__(self, render, parent, visual):
        super().__init__(render)
        self.priority = 110
        self.parent, self.visual = parent, visual
        self.scroll = 0
        self.quality_buttons = [Button(self.tr("quality." + q), lambda q=q: visual.request("quality", q)) for q in PRESETS]
        self.sliders = []
        for key in ("bloom", "bloom_temperature", "bloom_temperature_strength", "shadows",
                    "parallax", "vignette", "rim_width", "saturation", "contrast", "exposure",
                    "temperature", "tint", "tone_mapping", "scenery_brightness", "scenery_twilight_brightness"):
            self.sliders.append((key, Slider(self.tr(key), value=visual.settings[key],
                                            min_value=NUMERIC_RANGES[key][0], max_value=NUMERIC_RANGES[key][1],
                                            step=100 if key == "bloom_temperature" else .25 if key == "rim_width" else .05,
                                            font_size=20, formatter=(lambda v: self.tr("rimValue", f"{v:g}")) if key == "rim_width" else
                                            (lambda v: f"{v:.0f} K") if key == "bloom_temperature" else
                                            (lambda v: f"{v:+.2f} EV") if key == "exposure" else (lambda v: f"{v:.0%}"),
                                            on_change=lambda v, k=key: visual.request("value", (k, v)))))
        self.volumetric = Button("", lambda: visual.request("toggle", "volumetric_light"))
        self.water = Button("", lambda: visual.request("toggle", "water_reflections"))
        self.cloud_style = Button("", lambda: visual.request("cloud_style"))
        self.scenery = Button("", lambda: visual.request("toggle", "scenery_enabled"))
        self.extra_toggles = [
            (key, Button("", lambda k=key: visual.request("toggle", k)))
            for key in ("bloom_texture_color", "rain_water_reflections", "player_occlusion", "storm_effects", "rainbow")
        ]
        self.shaft_style = Button("",lambda: visual.request("shaft_style"))
        self.reload_button = Button(self.tr("reload"), lambda: visual.request("reload"))
        self.reset_button = Button(self.tr("reset"), lambda: visual.request("reset"))
        self.done = Button(self.tr("done"), self.back)
        seed = visual.settings.get("world_seed")
        self.seed_input = InputBox("" if seed is None else str(seed),
                                   placeholder=self.tr("seedInput"), font_size=19,
                                   on_submit=lambda text: visual.request("seed", text))
        self.seed_apply = Button(self.tr("seedApply"), lambda: visual.request("seed", self.seed_input.text))
        self.controls = [*self.quality_buttons, *(s for _, s in self.sliders), self.volumetric,
                         self.water, self.cloud_style, self.scenery, *(button for _, button in self.extra_toggles),
                         self.shaft_style, self.reload_button, self.reset_button, self.seed_input, self.seed_apply]

    def on_open(self):
        if self.render.client.in_game:
            self.render.client.game_manager.acquire_game_input()
        self.render.request_text_input(False)

    def on_close(self):
        self.seed_input.blur()
        if self.render.client.in_game:
            self.render.client.game_manager.release_game_input()

    def back(self):
        self.render.close_gui(self)
        self.render.show_gui(self.parent)

    def layout(self):
        w, h = self.render.SCREEN_WIDTH, self.render.SCREEN_HEIGHT
        width = max(240, min(720, w - 40))
        self.content = pygame.Rect((w - width) // 2, 112, width, max(40, h - 190))
        columns = 2 if width >= 460 else 1
        cell = (width - (columns - 1) * 12) // columns
        buttons = (self.volumetric, self.water, self.cloud_style, *(button for _, button in self.extra_toggles),
                   self.shaft_style, self.reload_button, self.reset_button, self.scenery)
        button_height = ((len(buttons) + columns - 1) // columns) * 52
        self.total_height = 52 + ((len(self.sliders) + columns - 1) // columns) * 56 + button_height + 78
        self.scroll = max(0, min(self.scroll, max(0, self.total_height - self.content.height)))
        y = self.content.y - self.scroll
        for i, button in enumerate(self.quality_buttons):
            button.set_rect(self.content.x + i * (width // 4), y, width // 4 - 5, 38)
        for i, (key, slider) in enumerate(self.sliders):
            slider.set_rect(self.content.x + (i % columns) * (cell + 12), y + 52 + (i // columns) * 56, cell, 40)
            if not slider.dragging and not slider.focused:
                slider.value = self.visual.settings[key]
        y += 52 + ((len(self.sliders) + columns - 1) // columns) * 56
        for i, button in enumerate(buttons):
            button.set_rect(self.content.x + (i % columns) * (cell + 12), y + (i // columns) * 52, cell, 38)
        self.seed_input.set_rect(self.content.x, y + button_height + 4, width - 125, 38)
        self.seed_apply.set_rect(self.content.right - 115, y + button_height + 4, 115, 38)
        self.done.set_rect((w - 220) // 2, h - 55, 220, 36)
        self.volumetric.text = self.tr("volumetric", self.setting_state("volumetric_light"))
        self.water.text = self.tr("water", self.setting_state("water_reflections"))
        self.scenery.text = self.tr("scenery", self.setting_state("scenery_enabled"))
        self.cloud_style.text = self.tr("cloud", self.tr(
            "referenceClouds" if self.visual.settings["cloud_style"] == "reference" else "voxelClouds"))
        self.shaft_style.text = self.tr("volumetric", self.tr(
            "smoothShafts" if self.visual.settings["shaft_style"] == "smooth" else "voxelShafts"))
        for key, button in self.extra_toggles:
            button.text = self.tr("toggle", self.tr(key), self.setting_state(key))

    def tr(self, key, *args):
        return transkey("lumen." + key, *args, client=self.render.client)

    def setting_state(self, key):
        return self.tr("on" if self.visual.settings[key] else "off")

    def draw(self):
        self.layout()
        self.parent.draw_background()
        x = self.content.x
        self.render.render_text(self.tr("title"), (x, 30), (246, 224, 177), 30, True)
        self.render.render_text(self.tr("qualitySummary", self.tr("quality." + self.visual.settings["quality"])),
                                (x, 76), (194, 209, 211), 20, True)
        old_clip = self.render.screen.get_clip()
        self.render.screen.set_clip(self.content)
        try:
            for control in self.controls:
                if control.rect.colliderect(self.content):
                    control.draw(self.render)
            if self.visual.landscape.seed is not None:
                label = self.tr(self.visual.landscape.seed_source) + " · " + str(self.visual.landscape.seed)
                self.render.render_text(label, (self.content.x + 2, self.seed_input.rect.bottom + 8), (171, 191, 194), 17)
        finally:
            self.render.screen.set_clip(old_clip)
        if self.total_height > self.content.height:
            self.render.render_text(self.tr("scroll"), (x, self.content.bottom + 4), (170, 185, 190), 18)
        self.done.draw(self.render)

    def handle_events(self, events):
        self.layout()
        for event in events[:]:
            if event.type == pygame.KEYDOWN and event.key == pygame.K_ESCAPE:
                self.back()
            elif event.type == pygame.MOUSEWHEEL:
                self.scroll += -event.y * 40
            else:
                self.done.handle_event(event)
                position = getattr(event, "pos", None)
                for control in self.controls:
                    if control is self.seed_input:
                        if event.type == pygame.MOUSEBUTTONDOWN and not self.content.collidepoint(event.pos):
                            control.blur()
                        else:
                            control.handle_event(event)
                        continue
                    dragging = getattr(control, "dragging", False)
                    release = event.type in (pygame.MOUSEBUTTONUP, pygame.WINDOWFOCUSLOST)
                    if dragging or release or position is not None and self.content.collidepoint(position):
                        control.handle_event(event)
                    elif event.type == pygame.KEYDOWN and getattr(control, "focused", False):
                        control.handle_event(event)
            if event in events:
                events.remove(event)
