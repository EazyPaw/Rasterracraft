"""Standard Mod configuration GUI, available both in menus and in a world."""

import pygame

from src.client.GUI.button import Button
from src.client.GUI.gui import GUI
from src.client.GUI.slider import Slider
from src.client.GUI.input_box import InputBox

from src.client.resources_manager import transkey
from .settings import BUDGETS, PRESETS, NUMERIC_RANGES


class LumenConfigGUI(GUI):
    def __init__(self, render, parent, visual):
        super().__init__(render)
        self.priority = 110
        self.parent, self.visual = parent, visual
        self.scroll = 0
        self.quality_buttons = [Button(self.tr("quality." + q), lambda q=q: visual.request("quality", q)) for q in PRESETS]
        self.sliders = []
        for key in ("bloom_threshold", "shaft_strength", "bloom_radius", "bloom", "bloom_temperature", "bloom_temperature_strength", "shadows",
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
            for key in ("screen_bloom", "silver_rim", "caustics", "bloom_texture_color", "rain_water_reflections", "player_occlusion", "storm_effects", "rainbow")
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
        self.saved_seed = seed
        self.pages = {
            "lighting": ("volumetric", "player_occlusion", "shaft_style", "shaft_strength",
                         "silver_rim", "rim_width", "shadows", "screen_bloom",
                         "bloom", "bloom_radius", "bloom_threshold", "bloom_texture_color",
                         "bloom_temperature", "bloom_temperature_strength"),
            "environment": ("water", "rain_water_reflections", "caustics", "cloud_style",
                            "storm_effects", "rainbow"),
            "color": ("exposure", "contrast", "saturation", "vignette", "temperature", "tint", "tone_mapping"),
            "scenery": ("scenery", "parallax", "scenery_brightness", "scenery_twilight_brightness"),
        }
        self.page = "lighting"
        self.tabs = [Button(self.tr("tab." + name), lambda name=name: self.select(name))
                     for name in self.pages]
        self.widgets = dict(self.sliders + self.extra_toggles)
        self.widgets.update(volumetric=self.volumetric, shaft_style=self.shaft_style, water=self.water,
                            cloud_style=self.cloud_style, scenery=self.scenery)
        self.fixed = self.quality_buttons + self.tabs + [self.reload_button, self.reset_button, self.done]

    def select(self, name):
        self.seed_input.blur()
        for _, slider in self.sliders:
            slider.focused = slider.dragging = False
        self.page = name
        self.scroll = 0
        self.layout()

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
        width = max(240, min(760, w - 36))
        left = (w - width)//2
        self.content = pygame.Rect(left, 180, width, max(40, h - 258))
        columns = 2 if width >= 560 else 1
        cell = (width - (columns-1)*12)//columns
        settings = self.visual.settings
        for row, buttons in enumerate((self.quality_buttons, self.tabs)):
            for i, button in enumerate(buttons):
                button.set_rect(left+i*(width+8)//4, 62+row*58, (width+8)//4-8, 37)
        for i, button in enumerate((self.reload_button, self.reset_button, self.done)):
            button.set_rect(left+i*(width+8)//3, h-52, (width+8)//3-8, 37)

        keys = self.pages[self.page]
        self.controls = [self.widgets[key] for key in keys]
        rows = (len(keys)+columns-1)//columns
        self.total_height = rows*50 + (78 if self.page=="scenery" else 0)
        self.scroll = max(0, min(self.scroll, max(0, self.total_height-self.content.height)))
        y = self.content.y-self.scroll
        for i, control in enumerate(self.controls):
            control.set_rect(left+(i%columns)*(cell+12), y+(i//columns)*50, cell, 39)
        for key, slider in self.sliders:
            if not slider.dragging:
                slider.value = settings[key]
            label = slider.get_display_text()
            slider.font_size = max(13, min(19, int(19*(cell-18)/max(1,self.render.get_font(19).size(label)[0]))))
        for key in ("player_occlusion", "shaft_strength", "shaft_style"):
            self.widgets[key].enabled = settings["volumetric_light"]
        self.widgets["bloom_radius"].enabled = settings["bloom"] > 0
        self.widgets["bloom_threshold"].enabled = settings["bloom"] > 0 and settings["screen_bloom"]
        for key in ("bloom_temperature", "bloom_temperature_strength", "bloom_texture_color"):
            self.widgets[key].enabled = settings["bloom"] > 0 and not settings["screen_bloom"]
        self.widgets["rain_water_reflections"].enabled = settings["water_reflections"]
        for key in ("caustics", "storm_effects"):
            self.widgets[key].enabled = settings["quality"] != "performance"
        for key in ("parallax", "scenery_brightness", "scenery_twilight_brightness"):
            self.widgets[key].enabled = settings["scenery_enabled"]
        if self.page == "scenery":
            self.seed_input.set_rect(left, y+rows*50, width-125, 38)
            self.seed_apply.set_rect(self.content.right-115, y+rows*50, 115, 38)
            self.controls.extend((self.seed_input, self.seed_apply))
            if settings["world_seed"] != self.saved_seed:
                self.saved_seed = settings["world_seed"]
                self.seed_input.set_text("" if self.saved_seed is None else str(self.saved_seed), notify=False)
        self.volumetric.text = self.tr("volumetric", self.setting_state("volumetric_light"))
        self.water.text = self.tr("water", self.setting_state("water_reflections"))
        self.scenery.text = self.tr("scenery", self.setting_state("scenery_enabled"))
        self.cloud_style.text = self.tr("cloud", self.tr(
            "referenceClouds" if self.visual.settings["cloud_style"] == "reference" else "voxelClouds"))
        self.shaft_style.text = self.tr("volumetric", self.tr(
            "smoothShafts" if self.visual.settings["shaft_style"] == "smooth" else "voxelShafts"))
        for key, button in self.extra_toggles:
            if key in ("screen_bloom", "silver_rim"):
                button.text = self.tr(key + (".on" if settings[key] else ".off"))
            else:
                button.text = self.tr("toggle", self.tr(key), self.setting_state(key))

    def tr(self, key, *args):
        return transkey("lumen." + key, *args, client=self.render.client)

    def setting_state(self, key):
        return self.tr("on" if self.visual.settings[key] else "off")

    def draw(self):
        self.layout()
        self.parent.draw_background()
        x = self.content.x
        quality = self.visual.settings["quality"]
        self.render.render_text(self.tr("title"), (x, 15), (246, 224, 177), 28, True)
        budget = BUDGETS.get(quality)
        if budget:
            label = self.tr("budget", budget.shaft_samples, budget.bloom_levels, PRESETS[quality][0])
            size = min(18, int(18*(self.content.width-210)/max(1, self.render.get_font(18).size(label)[0])))
            if size >= 12:
                self.render.render_text(label, (self.content.right-self.render.get_font(size).size(label)[0], 24),
                                        (194,209,211), size, True)
        for button in self.fixed:
            button.draw(self.render)
        for button in (self.quality_buttons[list(PRESETS).index(quality)], self.tabs[list(self.pages).index(self.page)]):
            pygame.draw.rect(self.render.screen, (246,207,119), (button.rect.x, button.rect.bottom, button.rect.w, 3))
        old_clip = self.render.screen.get_clip()
        self.render.screen.set_clip(self.content)
        try:
            for control in self.controls:
                if control.rect.colliderect(self.content):
                    control.draw(self.render)
            if self.page == "scenery" and self.visual.landscape.seed is not None:
                label = self.tr(self.visual.landscape.seed_source) + " / " + str(self.visual.landscape.seed)
                self.render.render_text(label, (self.content.x + 2, self.seed_input.rect.bottom + 8), (171, 191, 194), 17)
        finally:
            self.render.screen.set_clip(old_clip)
        hint = "scroll" if self.total_height > self.content.height else "hint."+self.page
        if quality=="performance" and self.page=="environment":
            hint = "hint.fast"
        label = self.tr(hint)
        size = max(12, min(17, int(17*self.content.width/max(1,self.render.get_font(17).size(label)[0]))))
        self.render.render_text(label, (x, self.content.bottom+1), (183,199,204), size, True)

    def handle_events(self, events):
        self.layout()
        for event in events[:]:
            if event.type == pygame.KEYDOWN and event.key == pygame.K_ESCAPE:
                self.back()
            elif event.type == pygame.MOUSEWHEEL:
                self.scroll += -event.y * 40
            else:
                for button in self.fixed:
                    button.handle_event(event)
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
                    if release and position is not None and not self.content.collidepoint(position):
                        if hasattr(control, "pressed"):
                            control.pressed = False
                    if dragging or release or position is not None and self.content.collidepoint(position):
                        control.handle_event(event)
                    elif event.type == pygame.KEYDOWN and getattr(control, "focused", False):
                        control.handle_event(event)
            if event in events:
                events.remove(event)
