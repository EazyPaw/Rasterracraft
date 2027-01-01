# Commented and arranged by ChatGPT
import math
import time
from typing import TYPE_CHECKING

import pygame

if TYPE_CHECKING:
    from src.client.client_main import Client


class GameManager:
    """游戏管理器，负责处理游戏主循环、输入处理和玩家状态同步"""

    def __init__(self, client: "Client"):
        self.client = client
        self.running = True
        self.last_pressed_time = {}
        self.last_space_time = 0.0
        self.event_queue = []
        self.ing_mouse_lock = 0  # 鼠标锁，大于0时鼠标的操作不会影响游戏内动作（大于零时的数值即占用鼠标的GUI个数）
        # GUI 关闭时，物理上仍按住的键不能立即“穿透”回游戏。
        # 等所有键鼠释放后才恢复游戏输入，适用于聊天、背包等所有 GUI。
        self._wait_for_input_release = False
        self._pressed_keys: set[int] = set()
        self._pressed_mouse_buttons: set[int] = set()
        self.structure_drag_start: tuple[int, int, int] | None = None
        self.structure_drag_end: tuple[int, int, int] | None = None
        self.structure_drag_kind: str | None = None

    def acquire_game_input(self):
        """让 GUI 独占键鼠输入。"""
        player = getattr(self.client, "client_player", None)
        stop_item_use = getattr(
            getattr(player, "game_mode", None), "stop_item_use", None
        )
        if callable(stop_item_use):
            stop_item_use(notify_server=True)
        self.ing_mouse_lock += 1
        self.client.hold_mouse_buttons = [False, False, False]

    def release_game_input(self):
        """释放一次 GUI 输入独占，并阻止仍按住的键泄漏到游戏。"""
        if self.ing_mouse_lock <= 0:
            self.ing_mouse_lock = 0
            return
        self.ing_mouse_lock -= 1
        if self.ing_mouse_lock == 0:
            self._wait_for_input_release = True
            self.client.hold_mouse_buttons = [False, False, False]

    def reset_game_input(self):
        """切换世界/界面时清空输入独占状态。"""
        self.ing_mouse_lock = 0
        self._wait_for_input_release = False
        self._pressed_keys.clear()
        self._pressed_mouse_buttons.clear()
        self._cancel_structure_drag()
        self.client.hold_mouse_buttons = [False, False, False]

    def gameplay_input_blocked(self) -> bool:
        """返回游戏动作当前是否必须忽略键鼠状态。"""
        if self.ing_mouse_lock > 0:
            return True
        if not self._wait_for_input_release:
            return False
        if self._pressed_keys or self._pressed_mouse_buttons:
            return True
        self._wait_for_input_release = False
        return False

    def _track_physical_input(self, events):
        """记录 GUI 消费前的原始按键状态，供释放门闩使用。"""
        for event in events:
            if event.type == pygame.KEYDOWN:
                self._pressed_keys.add(event.key)
            elif event.type == pygame.KEYUP:
                self._pressed_keys.discard(event.key)
            elif event.type == pygame.MOUSEBUTTONDOWN:
                self._pressed_mouse_buttons.add(event.button)
            elif event.type == pygame.MOUSEBUTTONUP:
                self._pressed_mouse_buttons.discard(event.button)
            elif event.type == pygame.WINDOWFOCUSLOST:
                # 失焦后可能收不到对应 KEYUP；SDL 也会清空硬件状态。
                self._pressed_keys.clear()
                self._pressed_mouse_buttons.clear()

    def _get_key_action(self, event_key: int):
        """解析单键或有顺序的组合键操作。

        组合键元组的最后一个键是触发键，前面的键必须保持按下。
        例如 ``(F3, B)`` 只会在按住 F3 后按下 B 时触发。
        """
        action = self.client.key_map.get(event_key)
        if action is not None:
            return action

        for shortcut, shortcut_action in self.client.key_map.items():
            if not isinstance(shortcut, tuple) or not shortcut:
                continue
            if shortcut[-1] != event_key:
                continue
            if all(key in self._pressed_keys for key in shortcut):
                return shortcut_action
        return None

    def tick_ig(self):
        """执行一次游戏内逻辑更新"""
        player = self.client.client_player
        if player is None:
            return
        # Event actions and sprint toggles in this tick must already see the
        # cursor's current logical direction, not the preceding render frame.
        player.update_mouse_look()
        self.handle_events()
        self.handle_key_pressed()
        player = self.client.client_player

        if player is None:
            return
        player.move_update()
        self.sync_player_camera()
        player.game_mode.get_choosing_block()
        self.client.particle_manager.update()
        self.client.client_world.tick_fluid_sounds()

    def client_tick(self): ...

    def handle_key_pressed(self):
        """处理键盘输入"""
        if self.gameplay_input_blocked():
            return
        keys = pygame.key.get_pressed()
        mouse_button = pygame.mouse.get_pressed()
        for key, action in self.client.hold_key_map.items():
            if type(key) == str:
                continue
            if keys[key]:
                action()
                self.last_pressed_time[key] = time.perf_counter()

        if self.client.fore_place_switch_mode == "hold":
            if self.client.client_player is not None:
                if keys[pygame.K_q]:
                    self.client.client_player.fore_place = True
                else:
                    self.client.client_player.fore_place = False

        if self.client.client_player is None:
            return

        if self.structure_drag_start is not None:
            point = self._structure_target(require_empty_hand=True, require_air=False)
            if point is not None and point[2] == self.structure_drag_start[2]:
                self.structure_drag_end = point

        if self.ing_mouse_lock == 0:
            player = self.client.client_player
            player.game_mode.get_choosing_block()
            player.choosing_entity = self.client.render.get_hovered_entity()
            if mouse_button[0]:
                first_left_press = not self.client.hold_mouse_buttons[0]
                attack_target = self.client.render.get_attack_target()
                if attack_target is not None:
                    reset_breaking = getattr(player.game_mode, "reset_breaking", None)
                    if callable(reset_breaking):
                        reset_breaking(notify_server=True)
                    player.game_mode.left_click_on_entity(attack_target)
                elif (
                    player.choosing_block is not None
                    and player.choosing_block.location is not None
                ):
                    self.client.hold_key_map["mouse_left"](player.choosing_block)
                if first_left_press and not getattr(
                    player.game_mode, "_breaking_request_active", False
                ) and not getattr(player.choosing_block, "is_fluid", False):
                    player.skeleton.trigger_swing()
                self.client.hold_mouse_buttons[0] = True
            else:
                self.client.hold_mouse_buttons[0] = False
            if mouse_button[2]:
                if getattr(self.client, "under_dev", False) and player.game_mode.holding_debug_stick():
                    if not self.client.hold_mouse_buttons[2]:
                        player.game_mode.inspect_target()
                elif player.choosing_entity is not None:
                    player.game_mode.right_click_on_entity(player.choosing_entity)
                else:
                    self.client.hold_key_map["mouse_right"](player.choosing_block)
                self.client.hold_mouse_buttons[2] = True
            else:
                stop_item_use = getattr(player.game_mode, "stop_item_use", None)
                if callable(stop_item_use):
                    stop_item_use(notify_server=True)
                self.client.hold_mouse_buttons[2] = False

    def sync_player_camera(self):
        """同步玩家位置到相机。
        trans_world_location 内置了方块网格的 -0.5/+0.5 偏移，
        这里反向补偿，并跟踪视觉模型中点（而非碰撞体中点）。
        鼠标引导模式只偏移该镜头目标，不修改玩家或鼠标世界坐标。"""
        player = self.client.client_player
        if player is None:
            return
        player_x, player_y = player.get_movement_position()
        # 视觉模型中心 Y = 玩家脚底 + 视觉高度的一半
        visual_mid_y = (
            player_y + player.skeleton.size * player.skeleton.AUTHORED_HEIGHT_BLOCKS / 2
        )
        render = self.client.render
        get_bow_progress = getattr(player.game_mode, "get_bow_draw_progress", None)
        bow_progress = (
            max(0.0, min(1.0, float(get_bow_progress())))
            if callable(get_bow_progress)
            else 0.0
        )
        anchor_x = player_x + player.width / 2 - 0.5
        anchor_y = visual_mid_y + 0.5
        target_x, target_y = render.camera.get_follow_target(
            anchor_x,
            anchor_y,
            pygame.mouse.get_pos(),
            (render.SCREEN_WIDTH, render.SCREEN_HEIGHT),
            render.block_size,
            strength_multiplier=1.0 + 3.0 * bow_progress,
        )
        render.camera.move_to(
            target_x,
            target_y,
            1 / self.client.rate,
            lead_offset=(target_x - anchor_x, target_y - anchor_y),
        )

    def handle_events(self):
        # 先把自己队列里的副本取出来（避免在遍历时 render 又往里加）
        events = self.event_queue
        self.event_queue = []
        self._track_physical_input(events)

        for gui in self.client.render.drawing_GUIs[:]:
            gui.handle_events(events)  # GUI 处理事件, 被GUI处理的事件会从事件队列中删除

        # GUI 可能刚在本批事件中关闭。此时丢弃剩余游戏事件，并等当前
        # 物理按键全部释放，防止回车、Shift、Space 等穿透到游戏。
        if self.gameplay_input_blocked():
            return

        for event in events:
            if not self.client.in_game or self.client.client_player is None:
                continue
            if self._handle_structure_mouse_event(event):
                continue
            if event.type == pygame.MOUSEBUTTONDOWN and event.button in (1, 3):
                self.client.client_player._mouse_turn_requested = True
                self.client.client_player.update_mouse_look()
            if event.type == pygame.KEYDOWN:
                if event.key in (pygame.K_a, pygame.K_d) and not getattr(event, "repeat", False):
                    self.client.client_player.begin_keyboard_turn(1 if event.key == pygame.K_d else -1)
                if event.key == pygame.K_ESCAPE:
                    self.client.open_pause_menu()
                    continue
                if event.key == pygame.K_SPACE:
                    now = time.perf_counter()
                    last = self.last_pressed_time.get(pygame.K_SPACE, 0)
                    if now - last < 0.2 and self.client.client_player.flyable:
                        self.client.client_player.flying = (
                            not self.client.client_player.flying
                        )
                    self.last_pressed_time[pygame.K_SPACE] = now
                action = self._get_key_action(event.key)
                if action is not None:
                    action()
            if event.type == pygame.MOUSEWHEEL:
                self.client.client_player.game_mode.mouse_wheel(event.y)

    def _structure_target(
        self, *, require_empty_hand: bool, require_air: bool
    ) -> tuple[int, int, int] | None:
        if not getattr(self.client, "structure_build_mode", False):
            return None
        player = self.client.client_player
        if player is None:
            return None
        if require_empty_hand and not player.inventory[player.selected_slot].is_empty():
            return None
        # Structure-mask editing is a screen-space editor action.  Unlike
        # ordinary block interaction it deliberately ignores player reach.
        world_x, world_y = self.client.render.get_mouse_world_position()
        x, y = math.floor(world_x), math.floor(world_y)
        z = 0 if player.fore_place else 1
        block = self.client.client_world.get_block(x, y, z)
        if require_air and getattr(block, "block_id", "air") != "air":
            return None
        return int(x), int(y), z

    def _cancel_structure_drag(self) -> None:
        self.structure_drag_start = None
        self.structure_drag_end = None
        self.structure_drag_kind = None

    def _finish_structure_drag(self) -> None:
        if (
            self.structure_drag_start is not None
            and self.structure_drag_end is not None
            and self.structure_drag_kind is not None
        ):
            self.client.sent_packet(
                {
                    "__class__": "StructureEdit",
                    "action": "fill",
                    "kind": self.structure_drag_kind,
                    "start": list(self.structure_drag_start),
                    "end": list(self.structure_drag_end),
                }
            )
        self._cancel_structure_drag()

    def _handle_structure_mouse_event(self, event) -> bool:
        if not getattr(self.client, "structure_build_mode", False):
            return False
        middle = 2
        upper_side = getattr(pygame, "BUTTON_X1", 4)
        lower_side = getattr(pygame, "BUTTON_X2", 5)
        if event.type == pygame.MOUSEBUTTONDOWN and event.button == middle:
            if upper_side in self._pressed_mouse_buttons:
                point = self._structure_target(
                    require_empty_hand=True, require_air=False
                )
                if point is None:
                    return False
                self.structure_drag_start = point
                self.structure_drag_end = point
                self.structure_drag_kind = "structure_void"
            elif lower_side in self._pressed_mouse_buttons:
                point = self._structure_target(
                    require_empty_hand=True, require_air=False
                )
                if point is None:
                    return False
                self.structure_drag_start = point
                self.structure_drag_end = point
                self.structure_drag_kind = "air"
            else:
                point = self._structure_target(
                    require_empty_hand=True, require_air=True
                )
                if point is None:
                    return False
                self.client.sent_packet(
                    {
                        "__class__": "StructureEdit",
                        "action": "toggle",
                        "start": list(point),
                        "end": list(point),
                    }
                )
            return True
        if event.type == pygame.MOUSEBUTTONUP and self.structure_drag_start is not None:
            if event.button in (middle, upper_side, lower_side):
                self._finish_structure_drag()
                return True
        if event.type in (pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP) and event.button in (
            upper_side,
            lower_side,
        ):
            return True
        return False

    def start_game_loop(self):
        """启动游戏主循环"""
        next_time = time.perf_counter()

        while self.running:
            service = getattr(self.client, "mod_service", None)
            if service:
                service.poll()
            self.client.poll_remote_mods()
            interval = 1.0 / self.client.rate

            if self.client.in_game:
                self.tick_ig()
            else:
                self.handle_events()
            self.client_tick()

            self.client.client_ticks += 1

            next_time += interval
            sleep_time = next_time - time.perf_counter()
            if sleep_time > 0:
                time.sleep(sleep_time)

    def stop(self):
        """停止游戏循环"""
        self.running = False
