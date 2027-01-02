"""Client presentation of title, subtitle, and actionbar packets."""

from collections import deque
from time import monotonic

from src.server.text import Text

DEFAULT_TIMES = (10, 70, 20)
TICKS_PER_SECOND = 20
ACTIONBAR_SECONDS = 3


class TitleOverlay:
    def __init__(self):
        self.pending = deque()
        self.times = DEFAULT_TIMES
        self.title = None
        self.subtitle = None
        self.actionbar = None
        self.started = None
        self.actionbar_started = 0.0

    def receive(self, packet):
        self.pending.append(packet)

    def apply(self, packet, now):
        action = packet.get("action")
        if action in ("clear", "reset"):
            self.title = self.subtitle = None
            self.started = None
            if action == "reset":
                self.times = DEFAULT_TIMES
        elif action == "times":
            times = packet.get("times")
            if isinstance(times, (list, tuple)) and len(times) == 3 and all(type(ticks) is int and ticks >= 0 for ticks in times):
                self.times = tuple(times)
                if self.started is not None:
                    self.started = now
        elif action in ("title", "subtitle", "actionbar"):
            try:
                text = Text.from_dict(packet["text"])
            except (KeyError, TypeError, ValueError, AttributeError):
                return
            if action == "title":
                if self.started is not None and self.title_alpha(now) == 0:
                    if (now - self.started) * TICKS_PER_SECOND >= sum(self.times):
                        self.subtitle = None
                self.title = text
                self.started = now
            elif action == "subtitle":
                if self.started is not None and (now - self.started) * TICKS_PER_SECOND >= sum(self.times):
                    self.title = self.started = None
                self.subtitle = text
            else:
                self.actionbar = text
                self.actionbar_started = now

    def title_alpha(self, now):
        if self.started is None:
            return 0
        fade_in, stay, fade_out = self.times
        elapsed = (now - self.started) * TICKS_PER_SECOND
        remaining = fade_in + stay + fade_out - elapsed
        if remaining <= 0:
            return 0
        if fade_in and elapsed < fade_in:
            return round(255 * max(0, elapsed) / fade_in)
        if fade_out and remaining < fade_out:
            return round(255 * remaining / fade_out)
        return 255

    def draw(self, render):
        now = monotonic()
        for _ in range(len(self.pending)):
            self.apply(self.pending.popleft(), now)
        alpha = self.title_alpha(now)
        if alpha:
            self._draw_centered(render, self.title, render.SCREEN_HEIGHT * 0.44, 0.08, alpha)
            self._draw_centered(render, self.subtitle, render.SCREEN_HEIGHT * 0.55, 0.04, alpha)
        if self.started is not None and (now - self.started) * TICKS_PER_SECOND >= sum(self.times):
            self.title = self.subtitle = self.started = None
        remaining = ACTIONBAR_SECONDS - (now - self.actionbar_started)
        if self.actionbar is not None and remaining > 0:
            alpha = round(255 * min(1, remaining / 0.9))
            self._draw_centered(render, self.actionbar, render.SCREEN_HEIGHT * 0.87, 0.03, alpha)
        elif self.actionbar is not None:
            self.actionbar = None

    @staticmethod
    def _draw_centered(render, text, center_y, size_ratio, alpha):
        if text is None:
            return
        size = max(10, round(render.SCREEN_HEIGHT * size_ratio))
        width = sum(render.get_font(size, bool(segment.get("bold"))).size(segment["text"])[0]
                    for segment in text.text)
        limit = round(render.SCREEN_WIDTH * 0.92)
        if width > limit:
            size = max(1, int(size * limit / width))
            width = sum(render.get_font(size, bool(segment.get("bold"))).size(segment["text"])[0]
                        for segment in text.text)
        height = render.get_font(size).get_height()
        render.render_text(text, ((render.SCREEN_WIDTH - width) / 2, center_y - height / 2),
                           font_size=size, shadow=True, alpha=alpha)
