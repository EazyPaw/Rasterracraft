"""Scrollable project wizard using the game's native controls and renderer."""

import logging
import math

import pygame

from src.client.GUI.button import Button
from src.client.GUI.gui import GUI
from src.client.GUI.input_box import InputBox
from src.version import GAME_VERSION
from src.mods.manifest import SIDE_REQUIREMENTS

from .environment import detect_ides, detect_python, open_folder, open_project
from .i18n import tr
from .project import ProjectExistsError, ProjectSpec, ProjectValidationError, create_project


class _ContentRender:
    """Keep InputBox's inner text clip inside the scroll viewport as well."""

    def __init__(self, render, clip):
        self._render, self._clip = render, clip

    def __getattr__(self, name):
        return getattr(self._render, name)

    def render_text(self, *args, **kwargs):
        clip = kwargs.get("clip_rect")
        kwargs["clip_rect"] = self._clip.clip(clip) if clip is not None else self._clip
        return self._render.render_text(*args, **kwargs)


class CreateModMenu(GUI):
    def __init__(self, render, parent):
        super().__init__(render)
        self.priority = 110
        self.parent = parent
        self.manager = parent.service.manager
        self.scroll = 0
        self.project = None
        self.error = ""
        self.message = ""
        self.client = self.server = "required"
        self.hot_load = self.hot_unload = True
        self.ides = []
        self.ide_index = 0
        self.python = None
        defaults = {"namespace": "my_mod", "name": "My Mod", "authors": "",
                    "version": "1.0.0", "description": "My first PyCraft2D Mod",
                    "game_versions": GAME_VERSION, "priority": "100"}
        self.fields = {key: InputBox(value, label=tr(render, key), font_size=18,
                                     max_length=512 if key == "description" else 128)
                       for key, value in defaults.items()}
        self.client_button = Button("", lambda: self.cycle_requirement("client"))
        self.server_button = Button("", lambda: self.cycle_requirement("server"))
        self.load_button = Button("", lambda: self.toggle("hot_load"))
        self.unload_button = Button("", lambda: self.toggle("hot_unload"))
        self.ide_button = Button("", self.cycle_ide)
        self.rescan_button = Button(tr(render, "rescan"), self.rescan)
        self.options = [self.client_button, self.server_button, self.load_button, self.unload_button,
                        self.ide_button, self.rescan_button]
        self.create_button = Button(tr(render, "create"), self.create)
        self.open_button = Button(tr(render, "open"), self.open_in_ide)
        self.folder_button = Button(tr(render, "folder"), self.show_folder)
        self.back_button = Button(tr(render, "done"), self.back)
        self.footer = [self.create_button, self.open_button, self.folder_button, self.back_button]
        self.rescan()

    @property
    def ide(self):
        return self.ides[self.ide_index] if self.ide_index < len(self.ides) else None

    def rescan(self):
        previous = self.ide
        try:
            self.ides = detect_ides()
            self.python = detect_python(self.manager.root)
            self.ide_index = self.ides.index(previous) if previous in self.ides else 0
            self.error = ""
        except Exception as error:
            logging.exception("[Mod Creator] Environment detection failed")
            self.error = tr(self.render, "rescan_failed", error)

    def on_open(self):
        self.focus_field(0)

    def on_close(self):
        for field in self.fields.values():
            field.blur()
        self.render.request_text_input(False)

    def focus_field(self, index):
        fields = list(self.fields.values())
        for field in fields:
            field.blur()
        field = fields[index % len(fields)]
        field.focus()
        self.layout()
        if field.rect.top - 25 < self.content.top:
            self.scroll -= self.content.top - field.rect.top + 25
        elif field.rect.bottom > self.content.bottom:
            self.scroll += field.rect.bottom - self.content.bottom + 8

    def back(self):
        self.render.close_gui(self)
        if self.project:
            self.parent.selected = self.project
        self.render.show_gui(self.parent)

    def cycle_requirement(self, side):
        values = SIDE_REQUIREMENTS
        setattr(self, side, values[(values.index(getattr(self, side)) + 1) % len(values)])

    def toggle(self, key):
        setattr(self, key, not getattr(self, key))

    def cycle_ide(self):
        self.ide_index = (self.ide_index + 1) % (len(self.ides) + 1)

    def create(self):
        if self.project or self.parent.in_world or self.parent.service.busy:
            return
        try:
            spec = ProjectSpec(**{key: field.text for key, field in self.fields.items()},
                               client=self.client, server=self.server,
                               hot_load=self.hot_load, hot_unload=self.hot_unload)
            self.project = create_project(self.manager.directory, spec, self.manager.root, self.python)
        except Exception as error:
            logging.exception("[Mod Creator] Project creation failed")
            if isinstance(error, ProjectValidationError):
                detail = tr(self.render, "error." + str(error))
            elif isinstance(error, ProjectExistsError):
                detail = tr(self.render, "error.exists", error)
            else:
                detail = str(error)
            self.error = tr(self.render, "failed", detail)
        else:
            for field in self.fields.values():
                field.blur()
                field.enabled = False
            self.message = tr(self.render, "success")
            self.error = ""
            if self.ide:
                self.open_in_ide()
            elif not self.ides:
                self.show_folder()
        self.scroll = math.inf

    def open_in_ide(self):
        if not self.project or not self.ide:
            return
        try:
            open_project(self.ide, self.project)
            self.error = ""
            self.message = tr(self.render, "success") + " " + tr(self.render, "opened", self.ide.name)
        except Exception as error:
            self.error = tr(self.render, "failed_open", error)
        self.scroll = math.inf

    def show_folder(self):
        if self.project:
            try:
                open_folder(self.project)
            except OSError as error:
                self.error = tr(self.render, "failed_open", error)
            self.scroll = math.inf

    def wrapped(self, text, width):
        font = self.render.get_font(17)
        lines = []
        for paragraph in str(text).splitlines() or [""]:
            line = ""
            for char in paragraph:
                if line and font.size(line + char)[0] > width:
                    lines.append(line)
                    line = ""
                line += char
            lines.append(line)
        return lines

    def layout(self):
        width, height = self.render.SCREEN_WIDTH, self.render.SCREEN_HEIGHT
        margin = max(12, min(40, width // 30))
        content_width = max(100, min(850, width - 2 * margin))
        self.content = pygame.Rect((width - content_width) // 2, 88, content_width, max(40, height - 205))
        columns = 2 if content_width >= 550 else 1
        cell = (content_width - (columns - 1) * 16) // columns
        form_height = math.ceil(len(self.fields) / columns) * 80
        option_height = math.ceil(len(self.options) / columns) * 48
        normal = (195, 205, 211)
        path = self.project or self.manager.directory / self.fields["namespace"].text.strip()
        lines = [(tr(self.render, "python", self.python or tr(self.render, "missing_python")), normal),
                 (str(self.ide.executable) if self.ide else tr(self.render, "no_ide")
                  if not self.ides else tr(self.render, "none"), normal),
                 (tr(self.render, "path", path), normal)]
        if not (self.manager.root / "main.py").is_file():
            lines.append((tr(self.render, "source_missing"), (255, 205, 110)))
        if self.message:
            lines.append((self.message, (155, 235, 165)))
        if self.error:
            lines.append((self.error, (255, 150, 130)))
        self.lines = [(line, color) for text, color in lines for line in self.wrapped(text, content_width - 14)]
        self.total_height = form_height + option_height + 12 + len(self.lines) * 24
        self.scroll = max(0, min(self.scroll, max(0, self.total_height - self.content.height)))
        y = self.content.y - self.scroll
        for index, field in enumerate(self.fields.values()):
            field.set_rect(self.content.x + index % columns * (cell + 16), y + index // columns * 80 + 25, cell, 36)
            field.enabled = self.project is None
        for index, button in enumerate(self.options):
            button.set_rect(self.content.x + index % columns * (cell + 16),
                            y + form_height + index // columns * 48, cell, 36)
            button.enabled = self.project is None or button in (self.ide_button, self.rescan_button)
        self.text_y = y + form_height + option_height + 8
        self.client_button.text = tr(self.render, "client", tr(self.render, self.client))
        self.server_button.text = tr(self.render, "server", tr(self.render, self.server))
        self.load_button.text = tr(self.render, "hot_load", tr(self.render, "yes" if self.hot_load else "no"))
        self.unload_button.text = tr(self.render, "hot_unload", tr(self.render, "yes" if self.hot_unload else "no"))
        self.ide_button.text = tr(self.render, "ide", self.ide.name if self.ide else tr(self.render, "none"))
        cols = 4 if width >= 760 else 2
        button_width = (content_width - (cols - 1) * 8) // cols
        for index, button in enumerate(self.footer):
            button.set_rect(self.content.x + index % cols * (button_width + 8),
                            height - 104 + index // cols * 44, button_width, 36)
        self.create_button.enabled = self.project is None and not self.parent.service.busy and not self.parent.in_world
        self.open_button.enabled = self.project is not None and self.ide is not None
        self.folder_button.enabled = self.project is not None

    def draw(self):
        self.layout()
        self.parent.draw_background()
        self.render.render_text(tr(self.render, "title"), (self.content.x, 18), (255, 255, 255), 28, True)
        self.render.render_text(tr(self.render, "hint"), (self.content.x, 56), (195, 205, 211), 17,
                                clip_rect=pygame.Rect(self.content.x, 52, self.content.width, 30))
        old_clip = self.render.screen.get_clip()
        self.render.screen.set_clip(self.content)
        content_render = _ContentRender(self.render, self.content)
        try:
            for control in [*self.fields.values(), *self.options]:
                if control.rect.bottom >= self.content.top and control.rect.top - 25 < self.content.bottom:
                    control.draw(content_render)
            for index, (line, color) in enumerate(self.lines):
                y = self.text_y + index * 24
                if self.content.top - 24 < y < self.content.bottom:
                    self.render.render_text(line, (self.content.x, y), color, 17)
        finally:
            self.render.screen.set_clip(old_clip)
        self.parent.scrollbar(self.content, self.scroll, self.total_height)
        for button in self.footer:
            button.draw(self.render)

    def handle_events(self, events):
        self.layout()
        for event in events[:]:
            if event.type == pygame.KEYDOWN and event.key == pygame.K_ESCAPE:
                self.back()
                events.clear()
                return
            if event.type == pygame.KEYDOWN and event.key == pygame.K_TAB and not self.project:
                fields = list(self.fields.values())
                index = next((i for i, field in enumerate(fields) if field.focused), -1)
                self.focus_field(index + (-1 if event.mod & pygame.KMOD_SHIFT else 1))
            elif event.type == pygame.MOUSEWHEEL:
                self.scroll -= event.y * 40
                self.layout()
            else:
                for button in self.footer:
                    button.handle_event(event)
                position = getattr(event, "pos", None)
                inside = position is None or self.content.collidepoint(position)
                if event.type == pygame.MOUSEBUTTONDOWN:
                    # Blur all fields before a new one focuses, so IME stays active.
                    for field in self.fields.values():
                        field.blur()
                for control in [*self.fields.values(), *self.options]:
                    if inside:
                        # A click may focus only one field; do not then blur it via
                        # every later InputBox's outside-click handler.
                        if event.type == pygame.MOUSEBUTTONDOWN and not control.rect.collidepoint(event.pos):
                            continue
                        control.handle_event(event)
                    elif event.type in (pygame.MOUSEBUTTONUP, pygame.WINDOWFOCUSLOST):
                        if isinstance(control, Button):
                            control.pressed = False
                            control.hovered = False
                if event.type == pygame.WINDOWFOCUSLOST:
                    for field in self.fields.values():
                        field.blur()
            if event in events:
                events.remove(event)
