# Commented and arranged by ChatGPT
"""
聊天栏 GUI 组件

实现 Minecraft 风格的聊天消息显示和输入系统。
始终存在于 drawing_GUIs 列表中，优先级低于背包等浮层 GUI。
未激活时显示最近消息；激活时（按 T 或 / 键）显示输入栏、展开历史并支持滚轮滚动。
"""
import os
import time

import pygame

from src.client.GUI.gui import GUI
from src.client.GUI.text_editor import TextEditor
from src.protocol import MAX_CHAT_LENGTH, MAX_COMMAND_LENGTH
from src.server.text import Text

MAX_INPUT_LENGTH = MAX_CHAT_LENGTH
_VISIBLE_COMPLETIONS = 8
MESSAGE_DISPLAY_WIDTH_RATIO = 0.55


class ChatGUI(GUI):
    """聊天覆盖层 GUI。

    始终在 drawing_GUIs 中。
    优先级 = 5（高于 HotBar(0)，低于 Backpack(10)）。

    :param render: 渲染器实例。
    :type render: Render
    """

    def __init__(self, render):
        super().__init__(render)
        self.priority = 5
        self.is_open = False
        self._input = TextEditor(max_length=MAX_COMMAND_LENGTH, render=render)
        self._command_view = None
        self._command_foreground = False
        self._completion_request = None
        self._completion_id = 0
        self._completion_response = None
        self._completion_rows = []
        self._completion_spans = []
        self._completion_index = 0
        self._completion_offset = 0
        self._completion_applied_end = None
        self._completion_tab_cycles = False
        self._completion_hidden = False
        self._completion_on_reply = False
        self._completion_panel = pygame.Rect(0, 0, 0, 0)
        self._completion_content = self._completion_panel.copy()
        # 历史滚动
        self._scroll_offset = 0
        self._max_scroll = 0
        # 发送历史（↑↓ 快速补全）
        self.sent_history: list[str] = []
        self.command_history: list[str] = []
        self.load_command_history()
        self._history_index = -1
        self._saved_input = ""

        self.message_fade_time = 8.0  # 8 秒后完全消失
        self.message_opaque_time = 5.0  # 前 5 秒完全不透明

    # ------------------------------------------------------------------
    # 布局
    # ------------------------------------------------------------------

    def _layout(self):
        sw = self.render.SCREEN_WIDTH
        sh = self.render.SCREEN_HEIGHT
        return {
            "screen_w": sw,
            "screen_h": sh,
            "msg_area_w": int(sw * MESSAGE_DISPLAY_WIDTH_RATIO),
            "msg_font_size": max(14, int(sh * 0.025)),
            "input_font_size": max(16, int(sh * 0.028)),
            "input_bar_height": max(24, int(sh * 0.04)),
            "msg_x": 6,
            "hotbar_margin": int(sh * 0.06),
        }

    def _get_msg_bottom_y(self):
        """消息区域底部 Y 坐标。"""
        lay = self._layout()
        bar_h = lay["input_bar_height"]
        return (
            lay["screen_h"] - bar_h - 10
            if self.is_open
            else lay["screen_h"] - lay["hotbar_margin"]
        )

    # ------------------------------------------------------------------
    # 输入状态
    # ------------------------------------------------------------------

    @property
    def input_text(self):
        return self._input.text

    @input_text.setter
    def input_text(self, text):
        self._input.set_text(text, notify=False)

    def open_chat(self, prefix=""):
        if self.is_open:
            return
        self.is_open = True
        player = getattr(self.render.client, "client_player", None)
        get_view = getattr(self.render, "get_mouse_world_position", None)
        self._command_view = get_view() if player is not None and callable(get_view) else None
        self._command_foreground = bool(getattr(player, "fore_place", False))
        self._completion_request = self._completion_response = None
        self._reset_completion()
        self.input_text = prefix
        self._scroll_offset = 0
        self._history_index = -1
        self._saved_input = ""
        self.render.client.game_manager.acquire_game_input()
        self._input.focus()

    def close_chat(self):
        if getattr(getattr(self.render.client, "client_player", None), "sleeping", False):
            self.input_text = ""
            return
        if not self.is_open:
            return
        self.is_open = False
        self.input_text = ""
        self._scroll_offset = 0
        self._input.blur()
        self.render.client.game_manager.release_game_input()

    def load_command_history(self):
        """加载已保存的命令，且绝不在启动时改写历史文件。"""
        commands: list[str] = []
        if os.path.exists("command_history.txt"):
            with open("command_history.txt", "r", encoding='utf-8') as file:
                commands: list[str] = file.read().splitlines()

        # 旧版本会把普通聊天也写进该文件；忽略这些遗留项，并保持两种历史
        # 为独立列表，避免本次普通聊天再次污染待持久化的命令历史。
        self.command_history = [command for command in commands if command.startswith("/")]
        self.sent_history = self.command_history.copy()

    def _save_command_history(self, path: str, max_lines=50):
        lines = [line for line in self.command_history if line.startswith("/")][
            -max_lines:
        ]
        with open(path, "w", encoding="utf-8") as f:
            for line in lines:
                f.write(line + "\n")

    def send_message(self):
        text = self.input_text.strip()
        if not text:
            self.close_chat()
            return
        limit = MAX_COMMAND_LENGTH if text.startswith("/") else MAX_INPUT_LENGTH
        text = text[:limit]

        self.sent_history.append(text)

        if text[0] == '/':
            self.command_history.append(text)
            if len(self.command_history) > 150:
                self.command_history = self.command_history[-150:]
            self._save_command_history("command_history.txt", 150)

        if len(self.sent_history) > 50:
            self.sent_history = self.sent_history[-50:]

        self.render.client.sent_packet({"__class__": "ChatMessage", "text": text})
        self.close_chat()

    # ------------------------------------------------------------------
    # 事件处理
    # ------------------------------------------------------------------

    def _scroll_messages(self, delta):
        self._scroll_offset = max(0, min(self._max_scroll, self._scroll_offset + delta))

    def _browse_history(self, direction):
        if direction < 0 and self.sent_history:
            if self._history_index == -1:
                self._saved_input = self.input_text
                self._history_index = len(self.sent_history) - 1
            else:
                self._history_index = max(0, self._history_index - 1)
            self.input_text = self.sent_history[self._history_index]
        elif direction > 0 and self._history_index != -1:
            self._history_index += 1
            if self._history_index < len(self.sent_history):
                self.input_text = self.sent_history[self._history_index]
            else:
                self._history_index = -1
                self.input_text = self._saved_input

    def _handle_open_event(self, event):
        self._update_completion()
        rows = self._visible_completions()
        if rows and event.type in (pygame.MOUSEMOTION, pygame.MOUSEBUTTONDOWN):
            if self._completion_content.collidepoint(event.pos):
                row_height = self._completion_content.height // len(rows)
                index = self._completion_offset + (event.pos[1] - self._completion_content.y) // row_height
                if event.type == pygame.MOUSEMOTION:
                    if index != self._completion_index:
                        self._select_completion(index)
                        self._completion_tab_cycles = False
                elif event.button == 1:
                    self._select_completion(index)
                    self._apply_completion()
                    return True
        if event.type == pygame.MOUSEWHEEL:
            mouse = getattr(event, "pos", None)
            if mouse is None:
                mouse = pygame.mouse.get_pos()
            if rows and self._completion_panel.collidepoint(mouse):
                self._scroll_completions(-event.y)
            else:
                self._scroll_messages(event.y)
            return True
        if event.type == pygame.KEYDOWN and not self._input.composing:
            if event.key == pygame.K_ESCAPE:
                if rows or self._completion_on_reply:
                    self._completion_on_reply = False
                    self._completion_hidden = True
                    self._completion_tab_cycles = False
                else:
                    self.close_chat()
                return True
            if event.key in (pygame.K_RETURN, pygame.K_KP_ENTER):
                self.send_message()
                return True
            if event.key == pygame.K_TAB and self.input_text.startswith("/"):
                self._completion_hidden = False
                if self._completion_rows:
                    if self._completion_tab_cycles:
                        step = -1 if getattr(event, "mod", 0) & pygame.KMOD_SHIFT else 1
                        self._select_completion(self._completion_index + step)
                    self._apply_completion()
                else:
                    self._completion_on_reply = (
                        self._completion_response is None
                        or self._completion_response.get("id") != self._completion_id
                    )
                return True
            if event.key in (pygame.K_UP, pygame.K_DOWN):
                if rows and not getattr(event, "mod", 0) & pygame.KMOD_SHIFT:
                    delta = -1 if event.key == pygame.K_UP else 1
                    self._select_completion(self._completion_index + delta)
                    self._completion_tab_cycles = False
                    return True
                self._browse_history(-1 if event.key == pygame.K_UP else 1)
                return True
            if event.key in (pygame.K_PAGEUP, pygame.K_PAGEDOWN):
                self._scroll_messages(3 if event.key == pygame.K_PAGEUP else -3)
                return True
        if event.type == pygame.MOUSEBUTTONDOWN:
            self._layout_input()
        return self._input.handle_event(event, blur_on_outside=False)

    def handle_events(self, events):
        for event in events[:]:
            if event.type == pygame.KEYDOWN and event.key in (pygame.K_LSHIFT, pygame.K_RSHIFT):
                if getattr(getattr(self.render.client, "client_player", None), "sleeping", False):
                    self.render.client.sent_packet({"__class__": "PlayerAction", "action": "wake_up"})
                    events.remove(event)
                    continue
            if self.is_open:
                if self._handle_open_event(event):
                    events.remove(event)
            elif event.type == pygame.KEYDOWN and event.key in (
                pygame.K_t, pygame.K_SLASH, pygame.K_RETURN, pygame.K_KP_ENTER,
            ) and self.render.client.game_manager.ing_mouse_lock == 0:
                self.open_chat("/" if event.key == pygame.K_SLASH else "")
                events.remove(event)

    # ------------------------------------------------------------------
    # 渲染入口
    # ------------------------------------------------------------------

    def draw(self):
        self._draw_messages()
        if self.is_open:
            self._update_completion()
            self._draw_input_bar()

    # ------------------------------------------------------------------
    # 消息渲染
    # ------------------------------------------------------------------

    def _wrap_text(self, text, font_size, max_width):
        font = self.render.get_font(font_size)
        if isinstance(text, Text):
            lines = []
            current_segments = []
            current_width = 0
            last_was_newline = False
            skip_lf_after_cr = False
            for segment in text.text:
                segment_color = segment.get("color")
                segment_bold = bool(segment.get("bold", False))
                segment_font = self.render.get_font(font_size, segment_bold)
                for ch in str(segment.get("text", "")):
                    if ch == "\n" and skip_lf_after_cr:
                        skip_lf_after_cr = False
                        continue
                    if ch == "\r":
                        ch = "\n"
                        skip_lf_after_cr = True
                    else:
                        skip_lf_after_cr = False
                    if ch == "\n":
                        lines.append(Text(current_segments))
                        current_segments = []
                        current_width = 0
                        last_was_newline = True
                        continue
                    char_width = segment_font.size(ch)[0]
                    if current_segments and current_width + char_width > max_width:
                        lines.append(Text(current_segments))
                        current_segments = []
                        current_width = 0
                    if (
                        current_segments
                        and current_segments[-1]["color"] == segment_color
                        and current_segments[-1]["bold"] == segment_bold
                    ):
                        current_segments[-1]["text"] += ch
                    else:
                        current_segments.append(
                            {
                                "text": ch,
                                "color": segment_color,
                                "bold": segment_bold,
                            }
                        )
                    current_width += char_width
                    last_was_newline = False
            if current_segments or last_was_newline or not lines:
                lines.append(Text(current_segments))
            return lines

        lines = []
        current_line = ""
        normalized = str(text).replace("\r\n", "\n").replace("\r", "\n")
        for ch in normalized:
            if ch == "\n":
                lines.append(current_line)
                current_line = ""
                continue
            test_line = current_line + ch
            if font.size(test_line)[0] > max_width and current_line:
                lines.append(current_line)
                current_line = ch
            else:
                current_line = test_line
        if current_line or normalized.endswith("\n") or not lines:
            lines.append(current_line)
        return lines

    def _render_row(self, text, x, y, color, alpha, font_size):
        """渲染单行（带阴影）。"""
        self.render.render_text(
            text,
            (x, y),
            color,
            font_size,
            shadow=True,
            shadow_strength=0.25,
            alpha=alpha,
        )

    def _draw_messages(self):
        """渲染消息历史。

        聊天关闭时：显示最近消息（更多在上，更新在下）。
        聊天打开时：显示更多消息并支持滚轮滚动，消息从上往下排列。
        """
        now = time.time()
        messages = self.render.client.chat_messages
        if not messages:
            return

        lay = self._layout()
        font = self.render.get_font(lay["msg_font_size"])
        line_h = lay["msg_font_size"] + 4
        max_msg_w = lay["msg_area_w"]
        text_max_w = max_msg_w - 10

        # ---- 阶段 1: 构建所有可见行（从旧到新） ----
        all_rows = []
        for msg in messages:
            age = now - msg["time"]
            if self.is_open:
                # 聊天打开时：显示全部历史消息，不透明
                alpha = 255
            else:
                # 聊天关闭时：仅显示未超时的消息，应用渐隐
                if age > self.message_fade_time:
                    continue
                if age < self.message_opaque_time:
                    alpha = 255
                else:
                    fade = (age - self.message_opaque_time) / (
                        self.message_fade_time - self.message_opaque_time
                    )
                    alpha = int(255 * (1.0 - fade))
                    if alpha <= 0:
                        continue
            color = msg.get("color", (255, 255, 255))
            wrapped = self._wrap_text(msg["text"], lay["msg_font_size"], text_max_w)
            for line in wrapped:
                all_rows.append((line, color, alpha))

        if not all_rows:
            return

        # ---- 阶段 2: 确定可见行数并计算滚动 ----
        bottom_y = self._get_msg_bottom_y()
        if self.is_open:
            # 聊天打开时：最多显示到屏幕一半高度，超出则滚轮翻阅
            max_chat_h = lay["screen_h"] // 2
            max_visible = max(1, max_chat_h // line_h)
        else:
            max_visible = 12  # 未激活时固定 12 行

        total_rows = len(all_rows)
        self._max_scroll = max(0, total_rows - max_visible)
        # 将 scroll_offset 钳制在有效范围内
        if self._scroll_offset > self._max_scroll:
            self._scroll_offset = self._max_scroll
        if self._scroll_offset < 0:
            self._scroll_offset = 0

        # 默认显示最新的消息（scroll=0 显示底部），scroll 正值向上翻
        start_idx = total_rows - max_visible - self._scroll_offset
        if start_idx < 0:
            start_idx = 0
        # 确保不会取太少：至少显示 max_visible 条（如果可用）
        visible_rows = all_rows[start_idx : start_idx + max_visible]

        # ---- 阶段 3: 从下往上绘制（最新在最下方） ----
        x = lay["msg_x"]
        for i in range(len(visible_rows)):
            row_idx_from_bottom = len(visible_rows) - 1 - i
            draw_y = bottom_y - (row_idx_from_bottom + 1) * line_h

            line, color, alpha = visible_rows[i]
            # 统一宽度背景
            bg_rect = pygame.Rect(x - 2, draw_y, max_msg_w + 4, line_h)
            bg_surf = pygame.Surface((bg_rect.width, bg_rect.height), pygame.SRCALPHA)
            bg_surf.fill((0, 0, 0, int(alpha * 0.45)))
            self.render.blit(bg_surf, (bg_rect.x, bg_rect.y))
            self._render_row(
                line, x + 2, draw_y + 2, color, alpha, lay["msg_font_size"]
            )

    # ------------------------------------------------------------------
    # 输入栏
    # ------------------------------------------------------------------

    def _reset_completion(self):
        self._completion_rows = self._completion_spans = []
        self._completion_index = self._completion_offset = 0
        self._completion_applied_end = None
        self._completion_tab_cycles = False
        self._completion_hidden = self._completion_on_reply = False
        self._completion_panel.size = self._completion_content.size = (0, 0)

    def _update_completion(self, *, keep_rows=False):
        client = self.render.client
        current = self.input_text, self._input.cursor_pos
        if current != self._completion_request:
            self._completion_request = current
            if keep_rows:
                # Refresh argument colors for the inserted value while keeping
                # the choices for the original token until the user edits it.
                self._completion_spans = []
            else:
                self._reset_completion()
            self._completion_id = (self._completion_id + 1) % (2**31)
            if current[0].startswith("/") and current[1] > 0:
                client.sent_packet({
                    "__class__": "CommandSuggestionsRequest",
                    "id": self._completion_id, "text": current[0], "cursor": current[1],
                    "view": self._command_view, "fore_place": self._command_foreground,
                })
        packet = getattr(client, "command_suggestions", None)
        if not isinstance(packet, dict) or packet is self._completion_response or packet.get("id") != self._completion_id:
            return
        self._completion_response = packet
        rows, spans = packet.get("suggestions"), packet.get("spans")
        if not isinstance(rows, list) or not isinstance(spans, list):
            return
        self._completion_spans = spans[:MAX_COMMAND_LENGTH]
        if self._completion_applied_end is not None:
            return
        length = len(current[0])
        choices = [
            (start, end, value)
            for row in rows[:40] if isinstance(row, (tuple, list)) and len(row) == 3
            for start, end, value in (row,)
            if type(start) is int and type(end) is int and 1 <= start <= current[1] <= end <= length
            and isinstance(value, str) and length - (end - start) + len(value) <= MAX_COMMAND_LENGTH
        ]
        if choices:
            # The server supplies alternatives for the same token range.
            self._completion_rows = [row for row in choices if row[:2] == choices[0][:2]]
        if self._completion_on_reply:
            self._completion_on_reply = False
            if self._completion_rows and not self._input.composing:
                self._apply_completion()

    def _visible_completions(self):
        if self._completion_hidden or self._input.composing:
            return []
        start = self._completion_offset
        return self._completion_rows[start:start + _VISIBLE_COMPLETIONS]

    def _scroll_completions(self, delta):
        maximum = max(0, len(self._completion_rows) - _VISIBLE_COMPLETIONS)
        self._completion_offset = max(0, min(maximum, self._completion_offset + delta))

    def _select_completion(self, index):
        self._completion_index = index % len(self._completion_rows)
        offset = self._completion_offset
        index = self._completion_index
        if index < offset:
            self._scroll_completions(index - offset)
        elif index >= offset + _VISIBLE_COMPLETIONS:
            self._scroll_completions(index - offset - _VISIBLE_COMPLETIONS + 1)

    def _apply_completion(self):
        start, end, value = self._completion_rows[self._completion_index]
        if self._completion_applied_end is not None:
            end = self._completion_applied_end
        if self._input.replace_range(start, end, value):
            self._completion_applied_end = self._input.cursor_pos
            self._completion_tab_cycles = True
            self._update_completion(keep_rows=True)

    def _styled_input(self):
        if not self._completion_spans:
            return None
        text = self.input_text
        output = Text([])
        offset = 0
        for span in self._completion_spans:
            if not isinstance(span, (tuple, list)) or len(span) != 3:
                continue
            start, end, color = span
            if (type(start) is not int or type(end) is not int or not offset <= start < end <= len(text)
                    or not isinstance(color, (list, tuple)) or len(color) != 3
                    or any(type(value) is not int or not 0 <= value <= 255 for value in color)):
                continue
            if start > offset:
                output.append(Text(text[offset:start]))
            output.append(Text(text[start:end], tuple(color)))
            offset = end
        if offset < len(text):
            output.append(Text(text[offset:]))
        return output

    def _draw_completion(self, bar):
        rows = self._visible_completions()
        if not rows:
            self._completion_panel.size = self._completion_content.size = (0, 0)
            return
        size = self._layout()["input_font_size"]
        font = self.render.get_font(size)
        padding = max(5, size // 3)
        text_inset = max(8, size // 2)
        row_height = font.get_height() + 2 * padding
        total = len(self._completion_rows)
        gutter = padding * 2 if total > _VISIBLE_COMPLETIONS else 0
        longest = max(font.size(value)[0] for _, _, value in self._completion_rows)
        width = min(bar.width - 8, longest + 2 * (text_inset + padding) + gutter)
        anchor = self._input.text_x(self._completion_rows[0][0])
        x = max(bar.x + 4, min(bar.right - width - 4, anchor - padding - text_inset))
        height = len(rows) * row_height
        self._completion_panel = panel = pygame.Rect(x, bar.y - height - 2 * padding - 5, width, height + 2 * padding)
        self._completion_content = content = panel.inflate(-2 * padding, -2 * padding)
        content.width -= gutter
        background = pygame.Surface(panel.size, pygame.SRCALPHA)
        background.fill((20, 22, 28, 170))
        pygame.draw.rect(background, (86, 92, 108, 210), background.get_rect(), 1)
        selected_row = self._completion_index - self._completion_offset
        if 0 <= selected_row < len(rows):
            highlight = (padding, padding + selected_row * row_height, content.width, row_height)
            pygame.draw.rect(background, (52, 58, 74, 195), highlight)
        self.render.blit(background, panel.topleft)
        for index, (_, _, value) in enumerate(rows, self._completion_offset):
            rect = pygame.Rect(content.x, content.y + (index - self._completion_offset) * row_height,
                               content.width, row_height)
            selected = index == self._completion_index
            text = Text(value, (255, 223, 127) if selected else (225, 229, 238))
            clip = rect.inflate(-2 * text_inset, 0)
            self.render.render_text(text, (clip.x, rect.y + padding), font_size=size, clip_rect=clip)

        if gutter:
            track = pygame.Rect(content.right + padding, content.y, max(2, padding // 2), content.height)
            thumb_height = max(8, track.height * len(rows) // total)
            travel = track.height - thumb_height
            thumb_y = track.y + travel * self._completion_offset // (total - len(rows))
            self.render.draw_rect((49, 53, 63, 255), track)
            self.render.draw_rect((126, 136, 156, 255), (track.x, thumb_y, track.width, thumb_height))

    def _layout_input(self):
        lay = self._layout()
        bar_h = lay["input_bar_height"]
        bar = pygame.Rect(0, lay["screen_h"] - bar_h - 10, lay["screen_w"], bar_h)
        content = pygame.Rect(4, bar.y, max(1, bar.width - 8), bar.height)
        self._input.set_layout(bar, content, lay["input_font_size"])
        return bar

    def _draw_input_bar(self):
        bar = self._layout_input()
        bg = pygame.Surface(bar.size, pygame.SRCALPHA)
        bg.fill((0, 0, 0, 180))
        self.render.blit(bg, bar.topleft)
        self._input.draw_line(self.render, (255, 255, 255), styled_text=self._styled_input())
        self._draw_completion(bar)

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------

    def on_open(self):
        pass

    def on_close(self):
        if self.is_open:
            self.close_chat()
