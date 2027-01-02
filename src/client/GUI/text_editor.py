"""Reusable single-line editing and rendering for client text fields."""

import re
from collections import deque
from collections.abc import Callable

import numpy as np
import pygame

from src.client.GUI.clipboard import get_clipboard_text, sanitize_single_line, set_clipboard_text


_WORDS = re.compile(r"\w+|[^\w\s]+")
_TEXT_INPUT_REPEAT = (400, 30)


def _invert_hue(surface: pygame.Surface, rect: pygame.Rect) -> None:
    """Rotate HSL hue by 180 degrees, preserving lightness, saturation and alpha."""
    pixels = pygame.surfarray.pixels3d(surface.subsurface(rect))
    rgb = pixels.astype(np.uint16)
    # The opposite hue reflects each channel around the midpoint of min and max.
    pixels[:] = (rgb.min(axis=2) + rgb.max(axis=2))[..., None] - rgb


class TextEditor:
    """An editable line that can be drawn over any field background."""

    def __init__(
        self,
        text: str = "",
        *,
        max_length: int | None = 128,
        on_change: Callable[[str], None] | None = None,
        on_submit: Callable[[str], None] | None = None,
        render=None,
    ):
        self.max_length = max_length
        self.on_change = on_change
        self.on_submit = on_submit
        self._render = render
        self.rect = pygame.Rect(0, 0, 0, 0)
        self._content_rect = self.rect.copy()
        self.font_size = 16
        self.enabled = True
        self.visible = True
        self.focused = False
        self.text = ""
        self.cursor_pos = self._anchor = 0
        self._drag_x: int | None = None
        self._text_scroll = 0
        self._blink_started = 0
        self._composition = ""
        self._composition_cursor = 0
        self._undo: deque[tuple[str, int, int]] = deque(maxlen=100)
        self._redo: deque[tuple[str, int, int]] = deque(maxlen=100)
        self._last_edit = ""
        self._last_edit_time = 0
        self.set_text(text, notify=False)

    def set_layout(self, rect: pygame.Rect, content_rect: pygame.Rect, font_size: int):
        self.rect = rect
        self._content_rect = content_rect
        self.font_size = font_size

    def _text_bounds(self) -> pygame.Rect:
        return self._content_rect

    def _line_font_size(self) -> int:
        return self.font_size

    def contains(self, pos: tuple[int, int]) -> bool:
        return self.visible and self.rect.collidepoint(pos)

    @property
    def selection(self) -> tuple[int, int]:
        return min(self._anchor, self.cursor_pos), max(self._anchor, self.cursor_pos)

    @property
    def composing(self) -> bool:
        return bool(self._composition)

    def set_text(self, text: str, *, notify: bool = True, limit_length: bool = True):
        self.text = sanitize_single_line(text)
        if limit_length:
            self.text = self.text[:self.max_length]
        self._move(len(self.text))
        self._drag_x = None
        self._text_scroll = 0
        self._undo.clear()
        self._redo.clear()
        if notify:
            self._notify_change()

    def replace_range(self, start: int, end: int, text: str) -> bool:
        """Apply a completion as a single undoable edit."""
        if not 0 <= start <= end <= len(self.text):
            return False
        text = sanitize_single_line(text)
        if self.max_length is not None and len(self.text) - (end - start) + len(text) > self.max_length:
            return False
        self._replace(start, end, text)
        return True

    def text_x(self, index: int) -> int:
        font = self._render.get_font(self._line_font_size())
        bounds = self._text_bounds()
        return max(bounds.x, min(bounds.right, bounds.x - self._text_scroll + font.size(self.text[:index])[0]))

    def focus(self):
        if self.enabled and self.visible and not self.focused:
            self.focused = True
            self._restart_blink()
            self._request_text_input(True)

    def blur(self):
        if self.focused:
            self.focused = False
            self._drag_x = None
            self._move(self.cursor_pos)
            self._request_text_input(False)

    def _request_text_input(self, enabled: bool, rect: pygame.Rect | None = None):
        request = getattr(self._render, "request_text_input", None)
        if request is not None:
            request(enabled, rect, repeat=_TEXT_INPUT_REPEAT)

    def handle_event(self, event: pygame.event.Event, *, blur_on_outside: bool = True) -> bool:
        """Handle an event and report whether the parent should consume it."""
        if not self.visible:
            return False
        if event.type == pygame.WINDOWFOCUSLOST:
            self._drag_x = None
            self._composition = ""
            self._last_edit = ""
            return False
        if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            if not self.contains(event.pos):
                if blur_on_outside:
                    self.blur()
                return False
            if self.enabled:
                self.focus()
                self._click(event)
            return True
        if not self.enabled or not self.focused:
            return False
        if self._drag_x is not None:
            if event.type == pygame.MOUSEMOTION:
                if hasattr(event, "buttons") and not event.buttons[0]:
                    self._drag_x = None
                    return False
                self._drag_to(event.pos[0])
                return True
            if event.type == pygame.MOUSEBUTTONUP and event.button == 1:
                self._drag_to(event.pos[0])
                self._drag_x = None
                return True
        if event.type == pygame.TEXTINPUT:
            group = "" if self.composing else "insert"
            self._composition = ""
            self._insert(event.text, group)
            return True
        if event.type == pygame.TEXTEDITING:
            self._composition = sanitize_single_line(event.text)
            self._composition_cursor = max(0, min(len(self._composition), event.start + event.length))
            self._last_edit = ""
            self._restart_blink()
            return True
        if event.type == pygame.KEYDOWN:
            self._handle_keydown(event)
            return True
        return False

    @staticmethod
    def _mods(event: pygame.event.Event) -> int:
        return event.mod if hasattr(event, "mod") else pygame.key.get_mods()

    def _handle_keydown(self, event: pygame.event.Event):
        key = event.key
        mods = self._mods(event)
        shift = bool(mods & pygame.KMOD_SHIFT)
        shortcut = bool(mods & (pygame.KMOD_CTRL | pygame.KMOD_GUI)) and not (
            mods & (pygame.KMOD_ALT | pygame.KMOD_MODE)
        )
        start, end = self.selection

        if self.composing and not shortcut and key in (
            pygame.K_RETURN, pygame.K_KP_ENTER, pygame.K_ESCAPE, pygame.K_BACKSPACE,
            pygame.K_DELETE, pygame.K_LEFT, pygame.K_RIGHT, pygame.K_HOME, pygame.K_END,
        ):
            return
        if key in (pygame.K_RETURN, pygame.K_KP_ENTER):
            if self.on_submit is not None:
                self.on_submit(self.text)
        elif key == pygame.K_ESCAPE:
            self.blur()
        elif shortcut and key == pygame.K_a:
            self._anchor = 0
            self._move(len(self.text), extend=True)
        elif (shortcut and key in (pygame.K_c, pygame.K_x, pygame.K_INSERT)) or (shift and key == pygame.K_DELETE):
            self._last_edit = ""
            cut = key in (pygame.K_x, pygame.K_DELETE)
            if start != end and set_clipboard_text(self.text[start:end]) and cut:
                self._replace(start, end, "")
        elif (shortcut and key == pygame.K_v) or (shift and key == pygame.K_INSERT):
            self._insert(get_clipboard_text())
        elif shortcut and key in (pygame.K_z, pygame.K_y):
            if shift or key == pygame.K_y:
                self._restore(self._redo, self._undo)
            else:
                self._restore(self._undo, self._redo)
        elif key in (pygame.K_LEFT, pygame.K_RIGHT, pygame.K_HOME, pygame.K_END):
            if key == pygame.K_HOME:
                target = 0
            elif key == pygame.K_END:
                target = len(self.text)
            else:
                right = key == pygame.K_RIGHT
                if shift or start == end or shortcut:
                    target = self._step(right, shortcut)
                else:
                    target = end if right else start
            self._move(target, extend=shift)
        elif key in (pygame.K_BACKSPACE, pygame.K_DELETE):
            group = ""
            if start == end:
                right = key == pygame.K_DELETE
                target = self._step(right, shortcut)
                start, end = sorted((self.cursor_pos, target))
                if not shortcut:
                    group = "delete" if right else "backspace"
            self._replace(start, end, "", group)

    def _step(self, right: bool, by_word: bool) -> int:
        if not by_word:
            return max(0, min(len(self.text), self.cursor_pos + (1 if right else -1)))
        if right:
            return next((word.start() for word in _WORDS.finditer(self.text)
                         if word.start() > self.cursor_pos), len(self.text))
        return max((word.start() for word in _WORDS.finditer(self.text)
                    if word.start() < self.cursor_pos), default=0)

    def _move(self, pos: int, *, extend: bool = False):
        self.cursor_pos = max(0, min(len(self.text), pos))
        if not extend:
            self._anchor = self.cursor_pos
        self._composition = ""
        self._last_edit = ""
        self._restart_blink()

    def _insert(self, text: str, group: str = ""):
        text = sanitize_single_line(text)
        if not text:
            return
        start, end = self.selection
        if self.max_length is not None:
            room = self.max_length - (len(self.text) - (end - start))
            text = text[:max(0, room)]
        if text:
            self._replace(start, end, text, group if start == end else "")

    def _replace(self, start: int, end: int, text: str, group: str = ""):
        changed = self.text[:start] + text + self.text[end:]
        if changed == self.text:
            if start != end or text:
                self._move(start + len(text))
            return
        now = pygame.time.get_ticks()
        if not group or group != self._last_edit or now - self._last_edit_time > 600:
            self._undo.append((self.text, self.cursor_pos, self._anchor))
        self._redo.clear()
        self.text = changed
        self._move(start + len(text))
        self._last_edit = group
        self._last_edit_time = now
        self._notify_change()

    def _restore(self, source: deque, target: deque):
        if source:
            target.append((self.text, self.cursor_pos, self._anchor))
            self.text, cursor, anchor = source.pop()
            self._move(cursor)
            self._anchor = anchor
            self._notify_change()

    def _notify_change(self):
        if self.on_change is not None:
            self.on_change(self.text)

    def _restart_blink(self):
        self._blink_started = pygame.time.get_ticks()

    def _position_at(self, x: int) -> int:
        if self._render is None:
            return len(self.text)
        font = self._render.get_font(self._line_font_size())
        bounds = self._text_bounds()
        self._update_scroll(font, bounds, self.text, self.cursor_pos)
        x = x - bounds.x + self._text_scroll
        # Find the first glyph boundary to the right, then snap to the nearer one.
        lo, hi = 0, len(self.text)
        while lo < hi:
            mid = (lo + hi) // 2
            if font.size(self.text[:mid])[0] < x:
                lo = mid + 1
            else:
                hi = mid
        if lo and x - font.size(self.text[:lo - 1])[0] < font.size(self.text[:lo])[0] - x:
            return lo - 1
        return lo

    def _click(self, event: pygame.event.Event):
        x = event.pos[0]
        pos = self._position_at(x)
        clicks = getattr(event, "clicks", 1)
        if self._mods(event) & pygame.KMOD_SHIFT:
            self._move(pos, extend=True)
        elif clicks >= 3:
            self._anchor = 0
            self._move(len(self.text), extend=True)
        else:
            self._move(pos)
            if clicks == 2:
                for word in _WORDS.finditer(self.text):
                    if word.start() <= pos <= word.end():
                        self._anchor = word.start()
                        self._move(word.end(), extend=True)
                        break
        self._drag_x = x

    def _drag_to(self, x: int):
        if x != self._drag_x:
            self._move(self._position_at(x), extend=True)
            self._drag_x = x

    def _update_scroll(self, font, bounds: pygame.Rect, text: str, cursor: int) -> int:
        cursor_px = font.size(text[:cursor])[0]
        width = font.size(text)[0]
        visible = max(1, bounds.width - 1)
        self._text_scroll = max(0, cursor_px - visible, min(self._text_scroll, cursor_px, width - visible))
        return bounds.x + cursor_px - self._text_scroll

    def draw_line(self, render, color, *, placeholder="", placeholder_color=None, placeholder_size=None, styled_text=None):
        """Draw clipped text, its selection, and the caret over the existing background."""
        if not self.visible:
            return
        self._render = render
        bounds = self._text_bounds()
        font_size = self._line_font_size()
        font = render.get_font(font_size)
        start, end = self.selection
        focused = self.focused and self.enabled
        composition = self._composition if focused else ""
        display = self.text
        caret = self.cursor_pos
        if composition:
            display = display[:start] + composition + display[end:]
            caret = start + self._composition_cursor

        caret_x = self._update_scroll(font, bounds, display, caret)
        x = bounds.x - self._text_scroll
        height = font.get_height()
        y = bounds.centery - height // 2
        if display:
            render.render_text(styled_text if styled_text is not None and not composition else display,
                               (x, y), color, font_size, clip_rect=bounds)
        elif placeholder:
            size = placeholder_size or font_size
            placeholder_y = bounds.centery - render.get_font(size).get_height() // 2
            render.render_text(placeholder, (bounds.x, placeholder_y), placeholder_color or color,
                               size, clip_rect=bounds)

        if not focused:
            return
        caret_x = max(bounds.x, min(bounds.right - 1, caret_x))
        self._request_text_input(True, pygame.Rect(caret_x, bounds.y, 1, bounds.height))
        if composition:
            left = max(bounds.x, x + font.size(display[:start])[0])
            right = min(bounds.right, x + font.size(display[:start + len(composition)])[0])
            if left < right:
                underline = min(bounds.bottom - 1, y + height)
                render.draw_rect(color, pygame.Rect(left, underline, right - left, 1))
        elif start != end:
            left = x + font.size(display[:start])[0]
            right = x + font.size(display[:end])[0]
            old_clip = render.screen.get_clip()
            clip = bounds.clip(old_clip)
            selection = pygame.Rect(left, y - 1, right - left, height + 2).clip(clip)
            if selection:
                _invert_hue(render.screen, selection)
                # Neutral pixels have no hue. A fine outline keeps the selection visible.
                top = max(bounds.top, y - 2)
                bottom = min(bounds.bottom, y + height + 2)
                outline = pygame.Rect(left - 1, top, right - left + 2, bottom - top)
                render.screen.set_clip(clip)
                try:
                    render.draw_rect((110, 174, 238), outline, 1)
                finally:
                    render.screen.set_clip(old_clip)
        elif (pygame.time.get_ticks() - self._blink_started) % 1060 < 530:
            cursor = pygame.Rect(caret_x, y, min(2, bounds.right - caret_x), height)
            render.draw_rect(color, cursor.clip(bounds))
