"""Scrollable editor for server-authoritative debug stick sessions."""

from textwrap import wrap

import pygame

from src.client.GUI.gui import GUI
from src.client.GUI.input_box import InputBox


class DebugStickGUI(GUI):
    def __init__(self, render, packet):
        super().__init__(render)
        self.priority = 100_000
        self.session = packet["session"]
        self.target = packet["target"]
        self.fields = packet["fields"]
        self.expanded = set()
        self.show_readonly = False
        self.scroll = 0
        self.selected = None
        self.pending = False
        self.status = ""
        self.status_color = (186, 204, 189)
        self.notify_close = True
        self.input = InputBox(max_length=4096, on_submit=self._submit_text)

    def _translate(self, key):
        return self.render.client.resources_manager.get_translation_key("debugStick." + key)

    def on_open(self):
        self.render.client.game_manager.acquire_game_input()

    def close(self, *, notify=True):
        self.notify_close = notify
        self.render.close_gui(self)

    def on_close(self):
        self.input.blur()
        self.render.client.game_manager.release_game_input()
        if self.notify_close:
            self._send("close")

    def _send(self, action, **fields):
        return self.render.client.sent_packet({
            "__class__": "DebugStickAction", "action": action,
            "session": self.session, **fields,
        })

    def _submit(self, name, value):
        if self.pending:
            return
        self.pending = self._send("set", name=name, value=value)
        self.status = ""

    def _submit_text(self, value):
        if self.selected is not None:
            self._submit(self.selected, value)

    def update_fields(self, packet):
        self.fields = packet["fields"]
        if packet["action"] != "result":
            return
        self.pending = False
        error = packet.get("error")
        self.status = (
            self.render.client.resources_manager.get_translation_key(error)
            if error else self._translate("applied")
        )
        self.status_color = (247, 156, 148) if error else (164, 216, 175)
        if self.selected is not None and not error:
            row = next((row for row in self.fields if row["name"] == self.selected), None)
            if row is not None:
                self.input.set_text(row["value"], notify=False)

    def _layout(self):
        width, height = self.render.screen.get_size()
        self.font_size = max(13, min(23, height // 32))
        self.line_height = self.font_size + 9
        margin = max(12, self.font_size)
        panel_width = min(width - 2 * margin, 900)
        self.panel = pygame.Rect((width - panel_width) // 2, margin, panel_width, height - 2 * margin)
        self.list_rect = self.panel.inflate(-2 * margin, 0)
        self.list_rect.top += 3 * self.line_height
        self.list_rect.height -= 5 * self.line_height + margin
        self.close_rect = pygame.Rect(
            self.panel.right - margin - self.line_height, self.panel.top + margin,
            self.line_height, self.line_height,
        )
        self.apply_rect = pygame.Rect(
            self.list_rect.right - 7 * self.font_size, self.list_rect.bottom + 8,
            7 * self.font_size, self.line_height + 4,
        )
        self.input.font_size = self.font_size
        self.input.set_rect(
            self.list_rect.x, self.apply_rect.y,
            self.apply_rect.x - self.list_rect.x - 6, self.apply_rect.height,
        )

    def _rows(self):
        fields = self.fields
        rows = [("editable", row) for row in fields if row["kind"] != "readonly"]
        readonly = [row for row in fields if row["kind"] == "readonly"]
        if not rows:
            rows.append(("note", self._translate("empty")))
        if readonly:
            rows.append(("section", self._translate("readonly")))
        if self.show_readonly:
            font = self.render.get_font(self.font_size)
            width = max(1, (self.list_rect.width - 32) // max(1, font.size("W")[0]))
            for row in readonly:
                rows.append(("readonly", row))
                if row["name"] in self.expanded:
                    for line in row["value"].splitlines():
                        rows.extend(("preview", part) for part in wrap(
                            line, width=width, replace_whitespace=False, drop_whitespace=False,
                        ) or [""])
        return rows

    def _visible_rows(self):
        rows = self._rows()
        count = max(1, self.list_rect.height // self.line_height)
        maximum = max(0, len(rows) - count)
        self.scroll = min(maximum, max(0, self.scroll))
        return rows[self.scroll:self.scroll + count], maximum

    def _text(self, text, pos, color=(223, 229, 221), *, clip=None, bold=False):
        self.render.render_text(
            text, pos, color, self.font_size, clip_rect=clip, bold=bold,
        )

    def draw(self):
        self._layout()
        width, height = self.render.screen.get_size()
        overlay = pygame.Surface((width, height), pygame.SRCALPHA)
        overlay.fill((0, 0, 0, 155))
        self.render.blit(overlay, (0, 0))
        self.render.draw_rect((31, 36, 34), self.panel)
        self.render.draw_rect((93, 107, 99), self.panel, 1)
        self.render.draw_rect((60, 70, 65), self.close_rect)
        self._text("×", (self.close_rect.x + 7, self.close_rect.y + 2))
        x = self.list_rect.x
        self._text(self._translate("title"), (x, self.panel.y + self.font_size), bold=True)
        position = self.target.get("position")
        detail = ", ".join(map(str, position)) if position is not None else self.target["uuid"]
        target_label = f'{self.target["id"]}  ·  {detail}'
        self._text(target_label, (x, self.list_rect.top - self.line_height - 4), (162, 185, 171))
        self.render.draw_rect((20, 25, 23), self.list_rect)
        rows, maximum = self._visible_rows()
        for index, (kind, row) in enumerate(rows):
            self._draw_row(index, kind, row)
        if maximum:
            track = self.list_rect.inflate(-4, -4)
            thumb = max(8, track.height * len(rows) // (maximum + len(rows)))
            offset = (track.height - thumb) * self.scroll // maximum
            self.render.draw_rect((127, 154, 135), (track.right - 3, track.y + offset, 3, thumb))
        if self.selected is not None:
            self.input.draw(self.render)
            self.render.draw_rect((47, 89, 65), self.apply_rect)
            self._text(self._translate("apply"), (self.apply_rect.x + 9, self.apply_rect.y + 4))
        if self.status:
            self._text(self.status, (x, self.apply_rect.bottom + 3), self.status_color)

    def _draw_row(self, index, kind, row):
        rect = pygame.Rect(
            self.list_rect.x, self.list_rect.y + index * self.line_height,
            self.list_rect.width - 8, self.line_height,
        )
        x, y = rect.x + 8, rect.y + 3
        if kind == "editable":
            active = row["name"] == self.selected
            color = (46, 81, 63) if active else ((38, 50, 45) if index % 2 else (31, 42, 37))
            self.render.draw_rect(color, rect)
            left = rect.copy()
            left.width //= 2
            right = rect.copy()
            right.left += left.width
            right.width -= left.width
            self._text(row["name"], (x, y), clip=left)
            value = row["value"] or '""'
            self._text(value, (right.x + 6, y), (181, 226, 189), clip=right)
        elif kind == "section":
            self.render.draw_rect((60, 70, 65), rect)
            marker = "−" if self.show_readonly else "+"
            self._text(f"{marker}  {row}", (x, y), clip=rect, bold=True)
        elif kind == "readonly":
            marker = "−" if row["name"] in self.expanded else "+"
            self._text(f'{marker}  {row["name"]}', (x, y), (180, 195, 188), clip=rect)
        else:
            self._text(row, (x + 14, y), (157, 174, 166), clip=rect)

    def _click(self, pos):
        if self.close_rect.collidepoint(pos):
            self.close()
            return
        if self.selected is not None and self.apply_rect.collidepoint(pos):
            self._submit_text(self.input.text)
            return
        if not self.list_rect.collidepoint(pos):
            return
        rows, _ = self._visible_rows()
        index = (pos[1] - self.list_rect.y) // self.line_height
        if index >= len(rows):
            return
        kind, row = rows[index]
        if kind == "section":
            self.show_readonly = not self.show_readonly
        elif kind == "readonly":
            self.expanded.symmetric_difference_update({row["name"]})
        elif kind == "editable" and not self.pending:
            self._edit_row(row)

    def _edit_row(self, row):
        name, kind, value = row["name"], row["kind"], row["value"]
        self.status = ""
        if kind in ("bool", "enum"):
            self.selected = None
            choices = ["False", "True"] if kind == "bool" else row["choices"]
            next_index = (choices.index(value) + 1) % len(choices)
            self._submit(name, choices[next_index])
        elif self.selected != name:
            self.selected = name
            self.input.set_text(value, notify=False)
            self.input.focus()
            self.render.request_text_input(True, repeat=(400, 30))

    def handle_events(self, events):
        self._layout()
        input_events = {
            pygame.KEYDOWN, pygame.KEYUP, pygame.TEXTINPUT, pygame.TEXTEDITING,
            pygame.MOUSEMOTION, pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP,
            pygame.MOUSEWHEEL,
        }
        for event in events[:]:
            if event.type == pygame.WINDOWFOCUSLOST:
                self.input.handle_event(event)
            if event.type not in input_events:
                continue
            events.remove(event)
            if event.type == pygame.KEYDOWN and event.key == pygame.K_ESCAPE:
                self.close()
                break
            if self.selected is not None and self.input.handle_event(event):
                continue
            if event.type == pygame.MOUSEWHEEL:
                self.scroll -= event.y * 3
                self._visible_rows()
            elif event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
                self._click(event.pos)
                if self not in self.render.drawing_GUIs:
                    break
