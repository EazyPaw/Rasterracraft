"""Asynchronous profile search with head and cape previews."""

import pygame
from src.client.GUI.button import Button
from src.client.GUI.gui import GUI
from src.client.GUI.input_box import InputBox
from src.client.resources_manager import transkey
from .cape import OUTSIDE, decode_cape
from .profiles import ProfileError
from .skins import avatar, decode_skin


class ProfileConfigGUI(GUI):
    def __init__(self, render, parent, store):
        super().__init__(render)
        self.priority = 110
        self.parent, self.store = parent, store
        self.profile = store.selection
        self.future = None
        self.message = self.tr("intro")
        self.error = False
        self.scroll = 0
        self.portrait = None
        self.cape_preview = None
        self.input = InputBox(self.profile.name if self.profile else "", max_length=16,
                              placeholder=self.tr("player"), font_size=20,
                              on_change=self.changed, on_submit=lambda text: self.search())
        self.query = Button(self.tr("query"), self.search)
        self.save_button = Button(self.tr("save"), self.save)
        self.cancel = Button(self.tr("cancel"), self.back)
        if self.profile:
            try:
                self.preview(self.profile)
            except ValueError as error:
                self.profile = None
                self.message, self.error = self.error_text(error), True

    def preview(self, profile):
        self.portrait = avatar(decode_skin(profile.skin))
        atlas = decode_cape(profile.cape) if profile.cape else None
        self.cape_preview = (pygame.transform.scale(atlas.subsurface(OUTSIDE), (60, 96))
                             if atlas is not None else None)

    def tr(self, key, *args):
        return transkey("profilePatch." + key, *args, client=self.render.client)

    def error_text(self, error):
        if isinstance(error, ProfileError):
            return self.tr("error." + error.code, *error.details)
        return str(error)

    def changed(self, text):
        self.profile = None
        self.portrait = None
        self.future = None
        self.message, self.error = self.tr("searchHint"), False

    def search(self):
        self.profile, self.portrait = None, None
        try:
            self.future = self.store.lookup(self.input.text, force=True)
            self.message, self.error = self.tr("searching"), False
        except ValueError as error:
            self.message, self.error = self.error_text(error), True

    def poll(self):
        if self.future is not None and self.future.done():
            future, self.future = self.future, None
            try:
                profile = future.result()
                self.preview(profile)
                self.profile = profile
                self.message, self.error = self.tr("found"), False
            except Exception as error:
                self.profile, self.portrait = None, None
                self.message, self.error = self.error_text(error), True

    def save(self):
        if self.profile is None or self.profile.name.casefold() != self.input.text.strip().casefold():
            return
        try:
            self.store.save(self.profile)
        except OSError as error:
            self.message, self.error = self.tr("saveFailed", error), True
            return
        self.back()

    def on_open(self):
        if self.render.client.in_game:
            self.render.client.game_manager.acquire_game_input()
        self.render.request_text_input(False)

    def on_close(self):
        self.input.blur()
        if self.render.client.in_game:
            self.render.client.game_manager.release_game_input()

    def back(self):
        self.render.close_gui(self)
        self.render.show_gui(self.parent)

    def layout(self):
        w, h = self.render.SCREEN_WIDTH, self.render.SCREEN_HEIGHT
        width = max(1, min(660, w - 32))
        x = (w - width) // 2
        self.input.set_rect(x, 90, max(1, width - 146), 38)
        self.query.set_rect(x + width - 136, 90, 136, 38)
        self.query.enabled = self.future is None
        self.save_button.set_rect(x, h - 54, max(1, (width - 12) // 2), 36)
        self.cancel.set_rect(x + (width + 12) // 2, h - 54, max(1, (width - 12) // 2), 36)
        self.save_button.enabled = self.profile is not None and self.future is None
        return x, width

    def draw(self):
        self.poll()
        x, width = self.layout()
        self.parent.draw_background()
        r = self.render
        r.render_text("Profile Patch", (x, 28), (245, 225, 180), 30, True)
        content = pygame.Rect(x, 140, width, max(1, r.SCREEN_HEIGHT - 206))
        old = r.screen.get_clip()
        r.screen.set_clip(content)
        try:
            stacked = (self.profile and self.cape_preview and
                       width < 200 + r.get_font(24).size(self.profile.name)[0])
            height = (408 if stacked else 300) if self.profile else 140
            self.scroll = max(0, min(self.scroll, max(0, height - content.height)))
            y = 148 - self.scroll
            if self.profile and self.portrait:
                r.blit(self.portrait, (x, y))
                r.render_text(self.profile.name, (x + 124, y + 10), (255, 255, 255), 24)
                r.render_text(self.tr("slim") if self.profile.model == "slim" else self.tr("classic"),
                              (x + 124, y + 48), (190, 210, 200), 18)
                if self.cape_preview:
                    if stacked:
                        r.blit(self.cape_preview, (x + 24, y + 116))
                        y += 108
                    else:
                        r.blit(self.cape_preview, (x + width - 60, y + 6))
                y += 122
                # Fit the entire UUID even at narrow window widths.
                label = "UUID: " + self.profile.uuid
                size = 20
                while size > 10 and r.get_font(size).size(label)[0] > width:
                    size -= 1
                r.render_text(label, (x, y), (220, 225, 230), size)
                y += 38
            for text, color in ((self.message, (255, 150, 140) if self.error else (190, 220, 190)),
                                (self.tr("hint"), (180, 190, 200))):
                line = ""
                for char in text:
                    if line and r.get_font(18).size(line + char)[0] > width:
                        r.render_text(line, (x, y), color, 18)
                        y += 26
                        line = ""
                    line += char
                r.render_text(line, (x, y), color, 18)
                y += 32
        finally:
            r.screen.set_clip(old)
        for control in (self.input, self.query, self.save_button, self.cancel):
            control.draw(r)

    def handle_events(self, events):
        self.poll()
        self.layout()
        for event in events[:]:
            if event.type == pygame.KEYDOWN and event.key == pygame.K_ESCAPE:
                self.back()
            elif event.type == pygame.MOUSEWHEEL:
                self.scroll -= event.y * 32
            else:
                for control in (self.input, self.query, self.save_button, self.cancel):
                    control.handle_event(event)
            if event in events:
                events.remove(event)
