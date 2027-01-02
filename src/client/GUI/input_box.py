"""Minecraft-style field styling on top of the shared text editor."""

from collections.abc import Callable

import pygame

from src.client.GUI.menu_style import gui_scale
from src.client.GUI.text_editor import TextEditor


class InputBox(TextEditor):
    """A bordered single-line field with optional label and placeholder."""

    DEFAULT_SIZE = (300, 40)

    def __init__(
        self,
        text: str = "",
        *,
        placeholder: str = "",
        label: str = "",
        size: tuple[int, int] = DEFAULT_SIZE,
        enabled: bool = True,
        visible: bool = True,
        max_length: int | None = 128,
        font_size: int = 0,
        placeholder_font_size: int | None = None,
        label_font_size: int | None = None,
        text_color: tuple[int, int, int] = (255, 255, 255),
        placeholder_color: tuple[int, int, int] = (110, 110, 110),
        label_color: tuple[int, int, int] = (255, 255, 255),
        disabled_text_color: tuple[int, int, int] = (160, 160, 160),
        padding: int = 0,
        on_change: Callable[[str], None] | None = None,
        on_submit: Callable[[str], None] | None = None,
    ):
        super().__init__(text, max_length=max_length, on_change=on_change, on_submit=on_submit)
        self.placeholder = placeholder
        self.label = label
        self.default_size = size
        self.enabled = enabled
        self.visible = visible
        self.font_size = font_size
        self.placeholder_font_size = placeholder_font_size
        self.label_font_size = label_font_size
        self.text_color = text_color
        self.placeholder_color = placeholder_color
        self.label_color = label_color
        self.disabled_text_color = disabled_text_color
        self.padding = padding

        self.rect = pygame.Rect(0, 0, *size)

    def _line_font_size(self) -> int:
        """有效的正文字体大小（用户指定值 > 0 时优先，否则根据高度自动计算）。"""
        return self.font_size or (8 * gui_scale(self._render) if self._render is not None
                                  else max(8, int(self.rect.height * 0.4)))

    def _eff_placeholder_font_size(self) -> int:
        """有效的占位符字体大小（未指定时与正文相同）。"""
        return self.placeholder_font_size or self._line_font_size()

    def _eff_label_font_size(self) -> int:
        """有效的标签字体大小（未指定时与正文相同）。"""
        return self.label_font_size or self._line_font_size()

    def _eff_padding(self) -> int:
        """有效的水平内边距（用户指定值 > 0 时优先，否则根据宽度自动计算）。"""
        return self.padding or (4 * gui_scale(self._render) if self._render is not None else 4)

    # ===================== 布局 =====================

    def set_rect(self, x: int, y: int, width: int, height: int):
        """设置组件的位置和大小（会触发后续的自适应计算）。"""
        self.rect = pygame.Rect(x, y, width, height)

    def draw(self, render):
        """绘制输入框：标签 → 背景框 → 文本 → 光标。"""
        if not self.visible:
            return
        self._render = render

        if self.label:
            label_size = self._eff_label_font_size()
            label_y = self.rect.y - label_size - max(4, self.rect.height // 8)
            render.render_text(
                self.label,
                (self.rect.x, label_y),
                self.label_color if self.enabled else self.disabled_text_color,
                label_size,
                shadow=True,
                shadow_strength=0.1,
            )

        self._draw_box(render)
        self.draw_line(
            render,
            self.text_color if self.enabled else self.disabled_text_color,
            placeholder=self.placeholder,
            placeholder_color=self.placeholder_color if self.enabled else self.disabled_text_color,
            placeholder_size=self._eff_placeholder_font_size(),
        )

    def _draw_box(self, render):
        """Vanilla text fields have a solid black fill and a one GUI-pixel border."""
        bg = (0, 0, 0)
        border = (255, 255, 255) if self.focused else (160, 160, 160)
        if not self.enabled:
            border = (90, 90, 90)
        render.draw_rect(bg, self.rect)
        render.draw_rect(border, self.rect, gui_scale(render))

    def _text_bounds(self) -> pygame.Rect:
        padding = min(self._eff_padding(), max(2, self.rect.width // 5))
        return pygame.Rect(
            self.rect.x + padding,
            self.rect.y + 2,
            max(1, self.rect.width - padding * 2),
            max(1, self.rect.height - 4),
        )
