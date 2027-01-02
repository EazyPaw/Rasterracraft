# Commented and arranged by ChatGPT
from __future__ import annotations

import ipaddress
import logging
import os
import platform
import socket
import struct
import subprocess
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor

import msgpack
import pygame

from src.client import render, client_world
from src.client.client_packets import decode_packet, encode_packet
from src.client.camera import CameraMode
from src.client.client_settings import CLIENT_SETTINGS_PATH, ClientSettings
from src.client.game_manager import GameManager
from src.client.client_player import ClientPlayer
from src.client.GUI.main_menu import MainMenu
from src.client.GUI.title import TitleOverlay
from src.client.GUI.pause_menu import PauseMenu
from src.client.GUI.saves_menu import SavesMenu
from src.client.GUI.loading_screen import LoadingScreen
from src.client.GUI.disconnect_screen import DisconnectScreen
from src.client.GUI.remote_mods import RemoteModsScreen
from src.client.GUI.death_screen import DeathScreen
from src.client.GUI.debug_exec import DebugExecGUI
from src.client.particles import ParticleManager
from src.client.resources_manager import ResourcesManager
from src.server import save_manager
from src.server.player_identity import player_uuid_from_name, random_player_name
from src.protocol import SERVERBOUND, encode_payload, make_packet
from src.server.server_main import Server
from src.server.text import Text
from src.server.utils import recv_exact, set_client
from src.version import VERSION_LABEL
from src.mods.client_service import ClientModService
from src.mods.remote_session import RemoteModSession
from src.mods.transfer import TRANSFER_TIMEOUT, TRANSFER_VERSION, read_frame


class Client:
    render: render.Render
    client_world: client_world.ClientWorld
    resources_manager: ResourcesManager
    game_manager: GameManager
    mod_service: ClientModService
    particle_manager: ParticleManager

    def __init__(self) -> None:
        # 初始化剪贴板（Ctrl+V 粘贴用）
        try:
            pygame.scrap.init()
        except Exception:
            pass
        self.is_shutting_down = False
        self._shutdown_lock = threading.Lock()
        self._shutdown_started = False
        self.version = VERSION_LABEL
        self.trace_movement = "--trace-movement" in sys.argv

        self.settings = ClientSettings.load(CLIENT_SETTINGS_PATH)
        self.language = self.settings.language
        self.fore_place_switch_mode = "hold"
        self.under_dev = True
        if '--notdev' in sys.argv:
            self.under_dev = False
        if self.under_dev:
            logging.debug('client is under development mode.')
        self.player_name = "Dev" if self.under_dev else random_player_name()
        self.player_uuid = player_uuid_from_name(self.player_name)

        self.client_world = client_world.ClientWorld(self)
        self.render = render.Render(self)
        self.set_camera_mode(self.settings.camera_mode)
        self._prepare_socket_transport()
        # 服务端启动模式: "threading" 或 "subprocess"
        #   threading  - 在同一进程内以线程方式运行（受 GIL 影响，高负载时客户端可能卡顿）
        #   subprocess - 以独立子进程运行（绕过 GIL，性能更好，推荐）
        self.server_mode = "subprocess"
        # 注册客户端实例到 utils 模块，供 @client_method 装饰的方法使用。
        # 在 subprocess 模式下服务端运行在独立进程中，不会调用 set_client()，
        # 因此需要在这里主动注册。
        set_client(self)
        self._prepare_server_thread()
        self.server: Server | None = None
        self.server_process: subprocess.Popen | None = None

        self.chunk_load_pool = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="ChunkLoader"
        )
        self.save_complete_event = threading.Event()
        self.in_game = False
        self.world_loading = False
        self.loading_screen: LoadingScreen | None = None
        self.disconnect_screen: DisconnectScreen | None = None
        self.remote_mod_screen: RemoteModsScreen | None = None
        self.remote_mod_session: RemoteModSession | None = None
        self.death_screen: DeathScreen | None = None
        self.loaded_chunk_regions: set[int] = set()
        self.required_spawn_regions: set[int] = set()
        self.pending_teleport_id: int | None = None
        self.initial_sync_received = False
        self.initial_load_started = False
        self.game_started = False
        self.resources_manager = ResourcesManager(self)
        self.resources_manager.set_master_volume(self.settings.master_volume)
        self.resources_manager.load_sounds_json("assets/minecraft/sounds.json")
        self.rate = 20
        self.client_ticks = 0
        # 聊天消息历史
        self.chat_messages: list[dict] = []
        self.max_chat_messages = 100
        self.chat_gui = None  # ChatGUI 在步骤 6 初始化
        self.command_suggestions = None
        self.title_overlay = TitleOverlay()
        self.client_player: ClientPlayer | None = None
        self.server_player_uuid: str | None = None
        self.game_manager = GameManager(self)
        self.particle_manager = ParticleManager(self)
        self.game_thread = threading.Thread(
            target=self.game_manager.start_game_loop, name="InGameThread"
        )
        self.game_thread.daemon = True
        self.hold_mouse_buttons = [False, False, False]
        self.hold_key_map = {}
        self.key_map = {}
        self.current_save_id: str | None = None
        self.current_game_mode: str = "survival"
        self.structure_build_mode = False
        self.structure_bounds: tuple[int, int, int, int] | None = None
        self.structure_void_cells: set[tuple[int, int, int]] = set()
        self.connection_target = ("127.0.0.1", 14525)
        self.integrated_session = False
        self.saves_menu: SavesMenu | None = None
        self.multiplayer_menu = None
        self.mod_service = ClientModService(self, os.getcwd())
        self.main_menu = MainMenu(self.render)
        self.render.show_gui(self.main_menu)
        self.game_thread.start()
        self.render.request_text_input(False)

    def save_settings(self, settings: ClientSettings) -> None:
        settings.save(CLIENT_SETTINGS_PATH)
        self.set_camera_mode(settings.camera_mode)
        self.resources_manager.set_master_volume(settings.master_volume)
        self.settings = settings

    def set_camera_mode(self, mode: CameraMode | str) -> None:
        """设置玩家镜头模式：``centered`` 或 ``mouse_lead``。"""
        self.render.camera.set_mode(mode)

    def toggle_camera_mode(self) -> CameraMode:
        """切换玩家镜头模式，并返回切换后的模式。"""
        return self.render.camera.toggle_mode()

    def _prepare_socket_transport(self):
        self.client_sock: socket.socket | None = None
        self._socket_lock = threading.Lock()
        self._socket_stop = threading.Event()
        self._send_lock = threading.Lock()
        self.socket_connected = threading.Event()
        self.socket_thread = threading.Thread(
            target=self.start_socket, name="SocketThread"
        )
        self.socket_thread.daemon = True

    def _prepare_server_thread(self):
        self.server_thread = threading.Thread(
            target=self.start_server, name="ServerThread"
        )
        self.server_thread.daemon = True

    def _connect_socket(self, target, timeout, stop, lock):
        addresses = socket.getaddrinfo(*target, type=socket.SOCK_STREAM)
        last_error = OSError("No addresses found for server")
        for family, kind, proto, _, address in addresses:
            with lock:
                if stop.is_set() or self.is_shutting_down:
                    return None
                try:
                    connection = socket.socket(family, kind, proto)
                except OSError as error:
                    last_error = error
                    continue
                self.client_sock = connection
            try:
                connection.settimeout(timeout)
                connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                connection.connect(address)
                connection.settimeout(None)
            except OSError as error:
                connection.close()
                last_error = error
            else:
                return connection
        raise last_error

    def start_socket(self):
        # 本地子进程需要时间绑定端口。
        max_retries = 10 if self.integrated_session else 1
        timeout = None if self.integrated_session else 5.0
        target = self.connection_target
        stop, lock = self._socket_stop, self._socket_lock
        connected = self.socket_connected
        remote = self.remote_mod_session
        for attempt in range(max_retries):
            try:
                connection = self._connect_socket(target, timeout, stop, lock)
                break
            except OSError as e:
                if stop.is_set() or self.is_shutting_down:
                    return
                if attempt < max_retries - 1:
                    if stop.wait(0.3):
                        return
                else:
                    logging.error("Could not connect to server %r: %s", target, e)
                    self.show_disconnect(
                        "connect.failed", self._format_connection_error(e)
                    )
                    if remote is not None:
                        remote.finished.set()
                    return

        if connection is None or stop.is_set() or self.is_shutting_down:
            return

        try:
            self._send_client_hello()
            first_packet = None
            if remote is not None:
                try:
                    first_packet = read_frame(connection, time.monotonic() + TRANSFER_TIMEOUT, 1024**2)
                    if first_packet.get("__class__") == "ModTransferOffer":
                        if not remote.exchange(connection, first_packet, stop, self.mod_service.fetch_remote_mod_url):
                            return
                        first_packet = None
                    elif first_packet.get("__class__") != "Disconnect":
                        with self.render.session_lock:
                            if stop.is_set() or self.is_shutting_down:
                                return
                            self._create_session_player()
                finally:
                    connection.settimeout(None)
            with lock:
                if stop.is_set():
                    return
                connected.set()
            logging.info("Connected to server %r", target)
            while not stop.is_set():
                if first_packet is not None:
                    obj_dict, first_packet = first_packet, None
                else:
                    raw_len = recv_exact(connection, 4)
                    msg_len = struct.unpack(">I", raw_len)[0]
                    obj_dict = msgpack.unpackb(recv_exact(connection, msg_len), raw=False)
                if not stop.is_set():
                    decode_packet(obj_dict, self)
                if remote is not None and self.disconnect_screen is not None:
                    break
        except Exception as error:
            if not stop.is_set() and not self.is_shutting_down and self.disconnect_screen is None:
                if isinstance(error, OSError):
                    logging.info("Socket connection closed: %s", error)
                else:
                    logging.exception("Socket error")
                self.show_disconnect("disconnect.lost" if connected.is_set() else "connect.failed",
                                     self._format_connection_error(error))
        finally:
            connection.close()
            if remote is not None:
                remote.finished.set()

    def _send_client_hello(self) -> None:
        service = getattr(self, "mod_service", None)
        # Local singleplayer uses the installed Mods shared with its server process.
        transfer = {"mod_transfer": TRANSFER_VERSION} if getattr(self, "remote_mod_session", None) else {}
        packet = encode_payload(make_packet(
            "ClientHello", name=self.player_name,
            mods=service.network_mods() if service else [],
            client_info={
                "python_version": f"{platform.python_implementation()} {platform.python_version()}",
                "gil_enabled": getattr(sys, "_is_gil_enabled", lambda: True)(),
                "system_version": platform.platform(),
                "under_dev": bool(self.under_dev),
            },
            **transfer,
        ), SERVERBOUND)
        payload = msgpack.packb(
            packet,
            use_bin_type=True,
        )
        with self._send_lock:
            self.client_sock.sendall(struct.pack(">I", len(payload)) + payload)

    @staticmethod
    def _format_connection_error(error: BaseException | None) -> str:
        if error is None:
            return "ConnectionError"
        message = str(error).strip()
        return f"{type(error).__name__}: {message}" if message else type(error).__name__

    def show_disconnect(self, title_key: str, reason: str | Text) -> None:
        if self.is_shutting_down or self.disconnect_screen is not None:
            return
        self.socket_connected.clear()
        self.in_game = False
        self.world_loading = False
        self.loading_screen = None
        self.hold_mouse_buttons = [False, False, False]
        for gui in self.render.drawing_GUIs[:]:
            self.render.close_gui(gui)
        self.death_screen = None
        self.disconnect_screen = DisconnectScreen(self.render, title_key, reason)
        self.render.show_gui(self.disconnect_screen)

    def sent_packet(self, obj, obj_type=None, *args) -> bool:
        """
        发送数据包到服务器

        - obj: 要编码的对象
        - obj_type: 包类型
        - *args: 额外参数（如 location）

        """
        try:
            # 在子进程模式下，服务端需要时间启动并监听端口，
            # 此时套接字可能尚未连接，直接跳过发送，避免 WinError 10057
            if not self.socket_connected.is_set():
                return False

            packet_dict = encode_packet(obj, obj_type, list(args))

            # 检查是否编码成功
            if not packet_dict:
                logging.warning(
                    f"Failed to encode packet: obj={type(obj)}, type={obj_type}"
                )
                return False

            packet_data = msgpack.packb(packet_dict, use_bin_type=True)
            length = len(packet_data)
            packet = struct.pack(">I", length) + packet_data

            with self._send_lock:
                self.client_sock.sendall(packet)

            return True
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError) as e:
            logging.warning(f"Connection lost while sending {obj_type}: {e}")
            return False
        except Exception as e:
            if not self.is_shutting_down:
                logging.error(f"Error sending {obj_type} packet: {e}")
                logging.error(traceback.format_exc())
            return False

    def start(self):
        if "--profile-frames" in sys.argv:
            self.render.start(profile_frames=True)
        else:
            self.render.start()

    def start_game(self, save_id: str | None = None):
        if self.game_started:
            return
        if getattr(self.mod_service.manager, "broken", False):
            self.show_disconnect("connect.failed", self.resources_manager.get_translation_key("mods.remote.cleanupFailed"))
            return
        try:
            self.mod_service.rpc("status")
        except Exception as error:
            self.show_disconnect("connect.failed", str(error))
            return
        if self.mod_service.manager.loaded or self.mod_service.server_status.get("loaded"):
            self.server_mode = "subprocess"

        if save_id is None:
            save_id = save_manager.create_save(
                self.resources_manager.get_translation_key("selectWorld.newWorld"),
                version=self.version,
            )["id"]
        self.current_save_id = save_id
        self.connection_target = ("127.0.0.1", 14525)
        self.integrated_session = True
        level = save_manager.load_level(save_id) or {}
        requested_mode = str(level.get("game_mode", "survival")).lower()
        self.current_game_mode = (
            requested_mode
            if requested_mode in ("creative", "survival", "spectator")
            else "survival"
        )
        self._prepare_game_session()

        if self.server_mode == "subprocess":
            self._start_server_subprocess()
        else:
            self._start_server_thread()
        self.socket_thread.start()

    def start_multiplayer(self, server_address: str):
        """连接玩家输入的远程服务器，不启动本地集成服务端。"""
        if self.game_started:
            return
        if self.mod_service.manager.broken:
            self.show_disconnect("connect.failed", self.resources_manager.get_translation_key("mods.remote.cleanupFailed"))
            return
        self.connection_target = self.parse_server_address(server_address)
        self.integrated_session = False
        self.current_save_id = None
        self.current_game_mode = "survival"
        self.structure_build_mode = False
        self.structure_bounds = None
        self.structure_void_cells.clear()
        self._prepare_game_session(loading_title_key="connect.connecting")
        self.remote_mod_session = RemoteModSession(self.mod_service.root, self.connection_target)
        self.socket_thread.start()

    def poll_remote_mods(self) -> None:
        """Show consent and change the Mod runtime between simulation ticks."""
        session = self.remote_mod_session
        if session is None:
            return
        if session.finished.is_set():
            if session.baseline is not None:
                self.chunk_load_pool.shutdown(wait=True, cancel_futures=True)
            with self.render.session_lock:
                self._cleanup_remote_mods()
            return
        if self.disconnect_screen is not None or self.is_shutting_down:
            return
        if session.prompt and not session.decision.done() and self.remote_mod_screen is None:
            with self.render.session_lock:
                if self.disconnect_screen is None:
                    self.remote_mod_screen = RemoteModsScreen(
                        self.render, self.connection_target, session.prompt,
                        lambda allowed: self._decide_remote_mods(session, allowed),
                    )
                    self.render.show_gui(self.remote_mod_screen)
        if session.packages and not session.ready.done():
            with self.render.session_lock:
                if session.finished.is_set() or self.is_shutting_down or self.disconnect_screen is not None:
                    return
                try:
                    session.activate(self.mod_service.manager)
                    self._create_session_player()
                    session.ready.set_result(self.mod_service.network_mods())
                except Exception as error:
                    session.ready.set_exception(error)

    def _decide_remote_mods(self, session: RemoteModSession, allowed: bool) -> None:
        if self.remote_mod_session is not session or session.finished.is_set() or session.decision.done():
            return
        with self.render.session_lock:
            self.render.close_gui(self.remote_mod_screen)
            self.remote_mod_screen = None
            if allowed and self.loading_screen is not None:
                self.loading_screen.title_key = "mods.remote.loading"
            session.decision.set_result(allowed)
        if not allowed:
            self.return_to_main_menu()

    def _cleanup_remote_mods(self) -> None:
        if self.remote_mod_screen is not None:
            self.render.close_gui(self.remote_mod_screen)
            self.remote_mod_screen = None
        session, self.remote_mod_session = self.remote_mod_session, None
        if session is not None:
            try:
                session.cleanup(self.mod_service.manager)
            except Exception:
                self.mod_service.manager.broken = True
                logging.exception("Remote Mod cleanup failed")
                if self.disconnect_screen is not None:
                    self.disconnect_screen.reason = self.resources_manager.get_translation_key("mods.remote.cleanupFailed")

    @staticmethod
    def parse_server_address(
        server_address: str, default_port: int = 14525
    ) -> tuple[str, int]:
        """解析主机、主机:端口、IPv6 或 [IPv6]:端口。"""
        address = str(server_address).strip()
        if not address or any(char.isspace() for char in address):
            raise ValueError("Invalid server address")

        port_text = None
        if address.startswith("["):
            host, bracket, suffix = address[1:].partition("]")
            if not bracket or (suffix and not suffix.startswith(":")):
                raise ValueError("Invalid server address")
            if suffix:
                port_text = suffix[1:]
            ipv6 = True
        elif address.count(":") == 1:
            host, port_text = address.split(":", 1)
            ipv6 = False
        else:
            host = address
            ipv6 = ":" in host

        if not host or "[" in host or "]" in host:
            raise ValueError("Invalid server address")
        if ipv6:
            ipaddress.IPv6Address(host)

        port = default_port
        if port_text is not None:
            try:
                port = int(port_text)
            except ValueError as exc:
                raise ValueError("Invalid server port") from exc

        if not 1 <= port <= 65535:
            raise ValueError("Server port out of range")
        return host, port

    def _prepare_game_session(self, loading_title_key: str = "menu.loadingLevel"):
        """初始化本地或远程游戏共用的客户端会话状态。"""
        self.disconnect_screen = None
        self.death_screen = None
        self.save_complete_event.clear()
        self.game_started = True
        self.mod_service.manager.in_game = True
        self.in_game = False
        self.world_loading = True
        self.loaded_chunk_regions.clear()
        self.required_spawn_regions.clear()
        self.pending_teleport_id = None
        self.initial_sync_received = False
        self.initial_load_started = False
        if hasattr(self, "main_menu") and self.main_menu in self.render.drawing_GUIs:
            self.render.close_gui(self.main_menu)
        if self.saves_menu is not None and self.saves_menu in self.render.drawing_GUIs:
            self.render.close_gui(self.saves_menu)
        if (
            self.multiplayer_menu is not None
            and self.multiplayer_menu in self.render.drawing_GUIs
        ):
            self.render.close_gui(self.multiplayer_menu)
        if self.integrated_session:
            self._create_session_player()

        self.loading_screen = LoadingScreen(self.render, loading_title_key)
        self.render.show_gui(self.loading_screen)

    def _create_session_player(self) -> None:
        self.client_player = ClientPlayer(self, self.current_game_mode)
        self.client_player.uuid = self.player_uuid
        self.client_player.name = self.player_name
        self._install_game_controls()

    def on_chunk_loaded(self, rx: int, *, world=None) -> None:
        world = world or self.client_world
        loaded_regions = self.loaded_chunk_regions
        if world is not self.client_world:
            return
        loaded_regions.add(int(rx))
        if self.client_player is not None:
            self.sent_packet(make_packet("ChunkReady", rx=int(rx), world_id=world.id_name))
        self._try_finish_world_loading()

    def handle_initial_world_complete(self, regions) -> None:
        try:
            loaded_targets = {int(rx) for rx in regions}
        except (TypeError, ValueError):
            loaded_targets = set()
        if not loaded_targets:
            return
        self.required_spawn_regions = loaded_targets
        self.initial_sync_received = True
        self._try_finish_world_loading()

    def handle_initial_world_start(self, regions) -> None:
        try:
            targets = {int(rx) for rx in regions}
        except (TypeError, ValueError):
            targets = set()
        if targets:
            self.required_spawn_regions = targets
            self.initial_load_started = True

    def handle_server_teleport(self, teleport_id: int | None) -> None:
        self.pending_teleport_id = int(teleport_id) if teleport_id is not None else None
        if self.client_player is None:
            return
        center = int(self.client_player.x // 16)
        if not self.initial_load_started or self.initial_sync_received:
            self.required_spawn_regions = {center - 1, center, center + 1}
        self.world_loading = True
        self._try_finish_world_loading()

    def _try_finish_world_loading(self) -> None:
        if not self.world_loading or self.client_player is None:
            return
        if not self.initial_sync_received:
            return
        if not self.required_spawn_regions.issubset(self.loaded_chunk_regions):
            return
        if self.pending_teleport_id is not None:
            self.sent_packet(
                make_packet("TeleportConfirm", teleport_id=self.pending_teleport_id)
            )
            self.pending_teleport_id = None

        player = self.client_player
        visual_mid_y = (
            player.y + player.skeleton.size * player.skeleton.AUTHORED_HEIGHT_BLOCKS / 2
        )
        self.render.camera.snap_to(
            player.x + player.width / 2 - 0.5,
            visual_mid_y + 0.5,
        )
        self.render.day_time = float(self.client_world.world_time)
        self.render.total_day_ticks = float(self.client_world.world_time)
        self.render._last_daytime_update = pygame.time.get_ticks()
        self.world_loading = False
        self.initial_load_started = False
        self.in_game = True
        if self.loading_screen is not None:
            self.render.close_gui(self.loading_screen)
            self.loading_screen = None

    def can_simulate_player(self, player: ClientPlayer) -> bool:
        if self.world_loading:
            return False
        x_values = (
            player.x,
            player.x + player.width - 1e-6,
            player.x + player.motion.x,
            player.x + player.motion.x + player.width - 1e-6,
        )
        return all(int(x // 16) in self.loaded_chunk_regions for x in x_values)

    def open_pause_menu(self):
        if not self.in_game or self.death_screen is not None:
            return
        for gui in self.render.drawing_GUIs:
            if isinstance(gui, PauseMenu):
                return
        self.capture_save_icon()
        self.render.show_gui(PauseMenu(self.render))

    def open_debug_exec(self):
        """Open the developer Python executor, if development mode is enabled."""
        if not self.under_dev:
            return
        for gui in self.render.drawing_GUIs:
            if isinstance(gui, DebugExecGUI):
                return
        self.render.show_gui(DebugExecGUI(self.render))

    def show_death_screen(
        self, death_message: dict | None = None, *, score: int | None = None
    ) -> None:
        if self.client_player is None:
            return
        self.client_player.dead = True
        if self.death_screen is not None:
            self.death_screen.update_death_message(death_message)
            if score is not None:
                self.death_screen.score = max(0, int(score))
            return
        for gui in self.render.drawing_GUIs[:]:
            self.render.close_gui(gui)
        if score is None:
            score = int(getattr(self.client_player, "score", 0))
        self.death_screen = DeathScreen(self.render, death_message, score=score)
        self.render.show_gui(self.death_screen)

    def close_death_screen(self) -> None:
        if self.death_screen is None:
            return
        self.render.close_gui(self.death_screen)
        self.death_screen = None
        if self.client_player is not None:
            self.client_player.game_mode.update_gui()

    def capture_save_icon(self, *, wait=False):
        if not self.current_save_id or self.render.screen is None or not self.in_game:
            return
        save_id = self.current_save_id
        self.render.queue_world_capture(
            lambda surface: self._write_save_icon(save_id, surface), wait=wait
        )

    def _write_save_icon(self, save_id, screen):
        try:
            width, height = screen.get_size()
            side = min(width, height)
            crop = pygame.Rect((width - side) // 2, (height - side) // 2, side, side)
            icon = screen.subsurface(crop).copy()
            icon = pygame.transform.smoothscale(icon, (64, 64))
            path = save_manager.icon_path(save_id)
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_name("icon.tmp.png")
            pygame.image.save(icon, str(temporary))
            temporary.replace(path)
        except Exception as e:
            logging.warning(f"Failed to save world icon: {e}")

    def return_to_main_menu(self):
        if not self.game_started:
            return
        # Wait on the simulation thread, not the render thread, before
        # clearing the player/world or disabling client-only compositors.
        self.capture_save_icon(wait=True)
        self.in_game = False
        self._request_server_save(timeout=8.0)
        self._close_current_game_transport()
        self.chunk_load_pool.shutdown(wait=True)
        # Saving, socket joins and chunk loading finish before taking the lock.
        # Clear the player, world and GUIs together between rendered frames.
        with self.render.session_lock:
            self._cleanup_remote_mods()
            self.chunk_load_pool = ThreadPoolExecutor(
                max_workers=1, thread_name_prefix="ChunkLoader"
            )
            self.client_world = client_world.ClientWorld(self)
            self.render.client_world = self.client_world
            self.client_player = None
            self.world_loading = False
            self.loading_screen = None
            self.disconnect_screen = None
            self.death_screen = None
            self.loaded_chunk_regions.clear()
            self.required_spawn_regions.clear()
            self.pending_teleport_id = None
            self.initial_sync_received = False
            self.initial_load_started = False
            self.server_player_uuid = None
            self.chat_gui = None
            self.command_suggestions = None
            self.title_overlay = TitleOverlay()
            self.chat_messages.clear()
            self.particle_manager = ParticleManager(self)
            self.hold_mouse_buttons = [False, False, False]
            self.hold_key_map = {}
            self.key_map = {}
            self.game_manager.reset_game_input()
            self.game_manager.last_pressed_time.clear()
            self.current_save_id = None
            self.current_game_mode = "survival"
            self.structure_build_mode = False
            self.structure_bounds = None
            self.structure_void_cells.clear()
            self.connection_target = ("127.0.0.1", 14525)
            self.integrated_session = False
            self.server = None
            self.server_process = None
            self.game_started = False
            self.render.drawing_GUIs.clear()
            self.mod_service.manager.in_game = False
            self.main_menu = MainMenu(self.render)
            self.render.show_gui(self.main_menu)
            self.render.request_text_input(False)
            self._prepare_socket_transport()
            self._prepare_server_thread()

    def _install_game_controls(self):
        if self.client_player is not None:
            self.hold_mouse_buttons = [False, False, False]
            self.hold_key_map = {
                "mouse_left": self.client_player.game_mode.left_click_on_block,
                "mouse_right": self.client_player.game_mode.right_click_on_block,
                pygame.K_d: self.client_player.move_right,
                pygame.K_a: self.client_player.move_left,
                pygame.K_w: self.client_player.jump,
                pygame.K_SPACE: self.client_player.jump,
                pygame.K_LSHIFT: self.client_player.handle_shift,
                pygame.K_s: self.client_player.handle_shift,
            }
            self.key_map = {
                (pygame.K_F3, pygame.K_g): self.render.debug_mode,
                (pygame.K_F3, pygame.K_b): self.render.hitbox_mode,
                pygame.K_e: self.client_player.game_mode.open_inventory,
                pygame.K_LCTRL: self.client_player.switch_sprint,
            }
            for slot, key in enumerate((pygame.K_1, pygame.K_2, pygame.K_3,
                                        pygame.K_4, pygame.K_5, pygame.K_6,
                                        pygame.K_7, pygame.K_8, pygame.K_9)):
                self.key_map[key] = lambda slot=slot: self.client_player.game_mode.select_hotbar_slot(slot)
            if self.under_dev:
                self.key_map[pygame.K_F8] = self.open_debug_exec
            if self.fore_place_switch_mode == "switch":
                self.key_map[pygame.K_q] = lambda: setattr(
                    self.client_player, "fore_place", not self.client_player.fore_place
                )

    @staticmethod
    def _get_resource_path(relative_path):
        """
        获取资源文件的绝对路径，兼容开发环境和 Nuitka 打包环境。
        """
        # Nuitka 打包后会将资源解压到 sys._MEIPASS（如果有）
        if getattr(sys, "_MEIPASS", False):
            base_path = sys._MEIPASS
        else:
            # 开发环境下，根据当前文件位置推算（这里根据你的目录结构）
            base_path = os.path.dirname(
                os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            )
        return os.path.join(base_path, relative_path)

    def _start_server_subprocess(self):
        """以子进程方式启动服务端，绕过 GIL，客户端不受服务端运算影响。"""
        self.mod_service.start_server(self.current_save_id)
        self.server_process = self.mod_service.process

    def _start_server_thread(self):
        """以线程方式启动服务端（同一进程，受 GIL 影响）。"""
        logging.warning(
            "Server is running on threading mode, if you are not debugging your client/server, please use subprocess mode instead to have a better performance."
        )
        try:
            self.server = Server(True, self, self.current_save_id)
            self.server_thread.start()
        except OSError:  # 端口已被占用，尝试加入已有服务端
            logging.info("Port already in use, trying to join existing server")

    def start_server(self):
        self.server.init()

    def add_chat_message(self, text, color=(255, 255, 255)):
        """添加聊天消息到历史记录"""
        self.chat_messages.append({"text": text, "color": color, "time": time.time()})
        if len(self.chat_messages) > self.max_chat_messages:
            self.chat_messages = self.chat_messages[-self.max_chat_messages :]

    def _close_current_game_transport(self):
        with self._socket_lock:
            self._socket_stop.set()
            connection = self.client_sock
        if connection is not None:
            try:
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                connection.close()
            except OSError:
                pass
        if self.socket_thread.is_alive():
            self.socket_thread.join(timeout=2.0)
            if self.socket_thread.is_alive():
                logging.warning("Socket thread did not exit cleanly")
        self.socket_connected.clear()

        if self.integrated_session:
            if self.server_mode == "subprocess":
                self._shutdown_server_subprocess()
            else:
                self._shutdown_server_thread()

    def shutdown(self):
        """优雅地关闭客户端。

        保存、关闭 socket 和线程池都可能阻塞一段时间，
        因此统一交给独立清理线程执行。pygame 的关闭由渲染
        主线程在离开渲染循环时完成。
        """
        with self._shutdown_lock:
            if self._shutdown_started:
                return
            self._shutdown_started = True
            # 先设置标志，让渲染和游戏循环尽快停止接收新事件。
            self.is_shutting_down = True
            self.game_manager.running = False

        # 无论调用来自 GUI 游戏线程还是渲染主线程，都不在原线程阻塞。
        threading.Thread(
            target=self._finish_shutdown,
            name="ShutdownThread",
            daemon=False,
        ).start()

    def _finish_shutdown(self):
        """执行可能阻塞的关闭清理；由 shutdown() 选择合适的线程调用。"""
        self._request_server_save()
        self._close_current_game_transport()

        # 清理始终在独立线程中，可以安全等待游戏线程。
        if self.game_thread.is_alive():
            self.game_thread.join(timeout=2.0)

        # 关闭区块加载线程池
        self.chunk_load_pool.shutdown(wait=True)

        self._cleanup_remote_mods()
        self.mod_service.close()

        # 清理音频设备
        if hasattr(self, "audio_device"):
            try:
                self.audio_device.stop()
            except Exception:
                pass

        logging.info("Client Closed.")

    def _shutdown_server_subprocess(self):
        """关闭当前世界，保留主菜单使用的 Mod 运行进程。"""
        self.mod_service.stop_server()
        self.server_process = None

    def _shutdown_server_thread(self):
        """关闭线程模式下的服务端。"""
        if self.server:
            try:
                self.server.close_server()
            except Exception:
                pass
        if self.server_thread.is_alive():
            self.server_thread.join(timeout=2.0)
            if self.server_thread.is_alive():
                logging.warning("Server thread did not exit cleanly")
        self.server = None

    def play_sound(self, sound_id: str):
        self.resources_manager.get_resource(sound_id).play()

    def _request_server_save(self, timeout: float = 5.0):
        if not self.socket_connected.is_set():
            return
        try:
            self.save_complete_event.clear()
            self.sent_packet(make_packet("ClientShutdown"))
            self.save_complete_event.wait(timeout=timeout)
        except Exception:
            pass
