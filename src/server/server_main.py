# Commented and arranged by ChatGPT
from __future__ import annotations

import heapq
import ipaddress
import itertools
import logging
import math
from pathlib import Path
import random
import socket
import struct
import threading
import time
import traceback
from concurrent.futures import Future, ThreadPoolExecutor
from typing import TYPE_CHECKING, Any, Callable
from uuid import UUID

import msgpack
import numpy as np

import src.server.generator as generator
from src.server import save_manager
from src.server.commands import CommandExecutor
from src.server.game_rules import GameRules, game_rule_enabled
from src.server.inventory import (
    close_open_inventory_containers,
    Inventory,
    normalize_inventory_payload,
    payload_to_stack,
    restore_inventory,
    serialize_inventory,
    stack_to_payload,
)
from src.server.crafting import load_recipes
from src.server.experience import total_experience_for_level
from src.server.player import Player
from src.server.performance import TickPerformanceMonitor
from src.server.packet_sender import PacketSender, msgpack_default as _msgpack_default
from src.server.player_identity import player_uuid_from_name
from src.server.server_packets import encode_packet, decode_packet
from src.server.text import Text, TextColor, is_gradient_text_color, parse_solid_text_color
from src.server.utils import recv_exact, set_client, set_server
from src.server.world_class import Weather, World, WorldAttribute
from src.server.debug_stick import tick_inspection
from src.protocol import SERVERBOUND, decode_payload
from src.mods.manifest import ModInfo
from src.mods.network import ModMismatch, validate_client_mods
from src.mods.transfer import TRANSFER_VERSION, negotiate_server_mods, read_frame

if TYPE_CHECKING:
    from src.client.client_main import Client
    from src.mods.manager import ModManager
    from src.mods.host import Host


class Server:
    mod_manager: ModManager
    mod_host: Host

    def __init__(self, integrated: bool = False, client: Client | None = None,
                 save_id: str | None = None, mod_manager: ModManager | None = None,
                 *, debug_stick_enabled: bool = False, send_world_seed: bool = False) -> None:
        self.running = True
        self.main_world_id = "overworld"
        self.worlds: dict[str, World] = {}
        self.ready = threading.Event()  # 用于等待初始化完成
        self.rate = 20
        self.performance_monitor = TickPerformanceMonitor(self.rate)
        self.TPS = float(self.rate)
        self.mspt = 0.0
        # Keep these public fields for status displays and integrations.
        self.tps_agv = [float(self.rate)] * 3
        self.mspt_agv = [0.0] * 3
        self.tps_avg = self.tps_agv
        self.mspt_avg = self.mspt_agv
        self.mspt_min = [0.0] * 3
        self.mspt_max = [0.0] * 3
        self.ticks = 0
        self.server_ticks = 0
        self.view_distance = 4
        self.chunk_unload_margin = 2
        self.players: list[Player] = []
        self.max_players = 20
        self.integrated = integrated
        self.send_world_seed = send_world_seed
        self.debug_stick_enabled = debug_stick_enabled or bool(
            integrated and getattr(client, "under_dev", False)
        )
        self.save_id = save_id
        self.level_data: dict[str, Any] | None = None
        self._save_lock = threading.RLock()

        self.autosave_interval_ticks = self.rate * 300
        self.socket_server = self.SocketServer(self)
        self.initialized = False
        self.input_thread = threading.Thread(
            target=self.check_input, name="Command thread"
        )
        self.input_thread.daemon = True
        self.commands_error_traceback = False
        self.input_thread.start()
        self.command_executor = CommandExecutor(self)
        self.client = client

        self.chunk_gen_pool = ThreadPoolExecutor(
            max_workers=2, thread_name_prefix="ChunkGen"
        )
        self._chunk_gen_futures: dict[tuple[World, int], Future] = {}
        self.chunk_send_budget_per_tick = 1
        self._chunk_send_cursor = 0
        self.chunk_unload_interval_ticks = self.rate
        self._event_lock = threading.Lock()
        self._event_sequence = itertools.count()
        self.registered_events: list[tuple[int, int, Callable, tuple]] = []
        self.last_tick_sections_ms: dict[str, float] = {}
        if client is not None:
            set_client(client)
        set_server(self)
        from src.mods.manager import ModManager

        self.mod_manager = mod_manager or ModManager(Path.cwd(), "server", self)
        self.mod_manager.app = self
        if mod_manager is None:
            self.mod_manager.startup()

    def check_input(self):
        if self.integrated:
            logging.info("Integrated server, input is disabled.")
            return
        while self.running:
            try:
                inp = input()
            except EOFError:
                return
            if inp == "":
                continue
            self.register_event(self._run_console_command, inp)

    def _run_console_command(self, text):
        result = self.command_executor.execute_command("server_cmd", text)
        if result is not None:
            logging.info(result.to_plain_string() if isinstance(result, Text) else str(result))

    def register_event(self, func, *args, ticks=1):
        tick = self.ticks + ticks
        event = (tick, next(self._event_sequence), func, args)
        with self._event_lock:
            heapq.heappush(self.registered_events, event)

    class SocketServer:
        def __init__(self, server):
            self.server = server
            self.running = True
            if socket.has_dualstack_ipv6():
                self.server_sock = socket.create_server(
                    ("::", 14525), family=socket.AF_INET6, backlog=5, dualstack_ipv6=True
                )
            else:
                self.server_sock = socket.create_server(("0.0.0.0", 14525), backlog=5)
            self.connections: dict[Player, tuple[socket.socket, Any]] = {}
            self.send_locks: dict[Player, threading.Lock] = {}
            self.packet_senders: dict[Player, PacketSender] = {}
            self.client_threads: dict[Player, threading.Thread] = {}
            self.login_lock = threading.Lock()
            self.pending_logins: dict[socket.socket, threading.Thread] = {}
            self.thread = threading.Thread(target=self.run, name="SocketServerThread")
            self.thread.daemon = True
            self.thread.start()

        def run(self):
            logging.info("Socket server started, waiting for server initialization...")
            # 等待服务器初始化完成（worlds 已创建）
            self.server.ready.wait()
            logging.info("Server ready, accepting connections.")
            while self.running:
                try:
                    client_sock, client_addr = self.server_sock.accept()
                except OSError:
                    if self.running:
                        logging.error("Socket server accept failed")
                    break

                if client_sock.family == socket.AF_INET6:
                    ipv4 = ipaddress.IPv6Address(client_addr[0]).ipv4_mapped
                    if ipv4 is not None:
                        client_addr = (str(ipv4), client_addr[1])

                with self.login_lock:
                    if not self.running:
                        client_sock.close()
                        break
                    if len(self.pending_logins) < 8:
                        worker = threading.Thread(
                            target=self._login, args=(client_sock, client_addr),
                            name="SocketLogin", daemon=True,
                        )
                        self.pending_logins[client_sock] = worker
                        worker.start()
                        continue
                client_sock.settimeout(1)
                self.server.reject_connection(client_sock, "disconnect.serverFull")

        def _login(self, client_sock, client_addr):
            admitted = False
            try:
                client_sock.settimeout(5)
                with self.login_lock:
                    if not self.running:
                        return
                    rejection_reason = self.server.check_player_connection(client_sock, client_addr)
                if rejection_reason is not None:
                    self.server.reject_connection(client_sock, rejection_reason)
                    return
                client_info = {}
                player_uuid, player_name = self.receive_client_hello(
                    client_sock, self.server.mod_manager, client_info=client_info,
                    allow_mod_transfer=True,
                    get_mod_url=self.server.get_remote_mod_url,
                )
                with self.login_lock:
                    if not self.running:
                        return
                    if len(self.server.players) >= self.server.max_players:
                        self.server.reject_connection(client_sock, "disconnect.serverFull")
                        return
                    if any(player.uuid == player_uuid for player in self.server.players):
                        self.server.reject_connection(client_sock, "A player with this UUID is already connected")
                        return
                    client_sock.settimeout(None)
                    self._join_player(client_sock, client_addr, player_uuid, player_name, client_info)
                    admitted = True
            except ModMismatch as exc:
                self.server.reject_connection(client_sock, "mods.networkMismatch: " + str(exc))
            except (ConnectionError, OSError, TypeError, ValueError) as exc:
                logging.info("Login failed for %s: %s", client_addr, exc)
                self.server.reject_connection(client_sock, "disconnect.loginFailed")
            except Exception:
                logging.exception("Login failed for %s", client_addr)
                self.server.reject_connection(client_sock, "disconnect.loginFailed")
            finally:
                if not admitted:
                    client_sock.close()
                with self.login_lock:
                    self.pending_logins.pop(client_sock, None)

        def stop_logins(self):
            with self.login_lock:
                self.running = False
                pending = tuple(self.pending_logins.items())
            for client_sock, _ in pending:
                try:
                    client_sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
            return [worker for _, worker in pending]

        def _join_player(self, client_sock, client_addr, player_uuid, player_name, client_info):
            is_main_player = bool(
                self.server.integrated and not self.server.players
            )
            player_data = self.server.load_player_state(
                player_uuid, is_main_player=is_main_player
            )
            spawn_x, spawn_y = self.server.get_player_spawn(player_data or {})
            player = Player(
                spawn_x,
                spawn_y,
                self.server.worlds["overworld"],
                gamemode=self.server.get_player_gamemode(player_data),
            )
            player.uuid = player_uuid
            player.name = player_name
            player.client_info = client_info
            player.is_operator = is_main_player
            self.server.restore_player_state(player, player_data or {})
            if player.world.structure_build_mode:
                player.flying = True
            # The current client's identity wins over an old display name in the profile.
            player.name = player_name
            self.connections[player] = (client_sock, client_addr)
            self.send_locks[player] = threading.Lock()
            client_sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self.packet_senders[player] = PacketSender(
                client_sock, name=f"SocketWriter:{player.uuid}"
            )
            self.server.players.append(player)
            logging.info("Client %s connected (client_info=%r)", client_addr, client_info)
            for other in self.server.players:
                if other is not player and other.world is player.world and other.is_loading_position(
                    int(player.x), int(player.y), 0
                ):
                    self.server.send_client_socket(other, player, "EntitySpawn")
            self.server.broadcast_chat(
                f"{player.name} joined the game", (255, 255, 85)
            )
            initial_center = int(player.x // 16)
            self.server.send_client_socket(
                player,
                {
                    "__class__": "WorldLoadStart",
                    "world_id": player.world.id_name,
                    "environment": player.world.attribute.ENVIRONMENT,
                    "height": player.world.attribute.MAX_BUILD_HEIGHT,
                    "regions": list(
                        range(
                            initial_center - self.server.view_distance,
                            initial_center + self.server.view_distance + 1,
                        )
                    ),
                },
                "Forward",
            )

            player.teleport_to(player.x, player.y)
            self.server.send_client_socket(
                player, player.world.get_weather_packet(), "Forward"
            )
            self.server.send_client_socket(
                player,
                player.world.get_time_packet(),
                "Forward",
            )
            self.server.send_client_socket(player, player, "GamemodeUpdate")
            player.world.send_structure_build_state((player,))
            client_thread = threading.Thread(
                target=self.handle_client,
                args=(client_sock, client_addr, player),
                name="SocketClientThread",
            )
            client_thread.daemon = True
            self.client_threads[player] = client_thread
            client_thread.start()

        @staticmethod
        def receive_client_hello(client_sock, mod_manager=None, *, client_info=None,
                                 allow_mod_transfer=False, get_mod_url=None) -> tuple[UUID, str]:
            previous_timeout = client_sock.gettimeout()
            try:
                packet = decode_payload(read_frame(client_sock, time.monotonic() + 5.0, 65536), SERVERBOUND)
                if packet.name != "ClientHello":
                    raise ValueError("Expected ClientHello")
                raw_name = str(packet.get("name", ""))
                player_name = "".join(
                    character for character in raw_name if character.isprintable()
                ).strip()[:32]
                if not player_name:
                    raise ValueError("Player name cannot be empty")
                mods = packet.get("mods", [])
                transfer = packet.get("mod_transfer")
                if (mod_manager is not None and allow_mod_transfer
                        and type(transfer) is int and transfer == TRANSFER_VERSION):
                    negotiate_server_mods(client_sock, mod_manager, mods, get_mod_url)
                else:
                    validate_client_mods(mod_manager, mods)
            finally:
                client_sock.settimeout(previous_timeout)

            reported_info = packet.get("client_info")
            if client_info is not None and isinstance(reported_info, dict):
                for key in ("python_version", "system_version"):
                    value = reported_info.get(key)
                    if isinstance(value, str):
                        client_info[key] = "".join(c for c in value[:256] if c.isprintable())
                for key in ("gil_enabled", "under_dev"):
                    value = reported_info.get(key)
                    if isinstance(value, bool):
                        client_info[key] = value
            player_uuid = player_uuid_from_name(player_name)
            return player_uuid, player_name

        def handle_client(self, client_sock, client_addr, player: Player):
            while True:
                try:
                    # 严格按照协议读取：先读4字节长度头
                    raw_len = recv_exact(client_sock, 4)
                    if not raw_len or len(raw_len) < 4:
                        # 客户端关闭或连接中断
                        logging.info(f"Client {client_addr} disconnected")
                        self.server.on_player_disconnect(player)
                        break

                    msg_len = struct.unpack(">I", raw_len)[0]

                    # 验证长度合理性（防止恶意数据或损坏）
                    if msg_len <= 0 or msg_len > 1048576:  # 最大1MB
                        logging.error(
                            f"Invalid message length: {msg_len} from {client_addr}"
                        )
                        self.server.on_player_disconnect(player)
                        break

                    # 读取消息体
                    msg_body = recv_exact(client_sock, msg_len)
                    if not msg_body or len(msg_body) < msg_len:
                        logging.error(f"Incomplete message from {client_addr}")
                        self.server.on_player_disconnect(player)
                        break

                    # 解包并处理
                    obj_dict = msgpack.unpackb(msg_body, raw=False)
                    decode_packet(obj_dict, player)

                except ConnectionResetError:
                    logging.info(f"Client {client_addr} disconnected (reset)")
                    self.server.on_player_disconnect(player)
                    break
                except ConnectionAbortedError:
                    logging.info(f"Client {client_addr} connection aborted")
                    self.server.on_player_disconnect(player)
                    break
                except ConnectionError:
                    logging.info(f"Client {client_addr} disconnected (aborted)")
                    self.server.on_player_disconnect(player)
                    break
                except Exception as e:
                    logging.error(f"Client {client_addr} error: {e}")
                    logging.error(traceback.format_exc())
                    self.server.on_player_disconnect(player)
                    break

    def process_events(self):
        while True:
            with self._event_lock:
                if (
                    not self.registered_events
                    or self.registered_events[0][0] > self.ticks
                ):
                    return
                _, _, func, args = heapq.heappop(self.registered_events)

            func(*args)

    def integrated_check(self):
        """
        检测 subprocess 模式下否因为客户端意外结束导致服务端持续运行，成为僵尸线程
        :return:
        """
        if not self.players:  # 无玩家
            logging.warning("Null client, closing integrated server.")
            self.close_server()
        self.register_event(self.integrated_check, ticks=20)

    def run(self):

        logging.info(f"Server initialized")

        if self.integrated and self.client is None:
            self.register_event(self.integrated_check, ticks=200)

        next_time = time.perf_counter()
        self.performance_monitor.reset(next_time)
        next_performance_refresh = next_time
        last_overload_warning = -float("inf")

        while self.running:
            host = getattr(self, "mod_host", None)
            if host:
                host.pump()
                if not self.running:
                    break
            interval = 1.0 / self.rate

            tick_started = time.perf_counter()
            self.tick()
            if not self.running:
                break
            events_started = time.perf_counter()
            self.process_events()
            self.last_tick_sections_ms["events"] = (
                time.perf_counter() - events_started
            ) * 1000.0
            tick_elapsed = time.perf_counter() - tick_started

            next_time += interval
            now = time.perf_counter()
            sleep_time = next_time - now
            if sleep_time > 0:
                time.sleep(sleep_time)
            else:
                behind_seconds = -sleep_time

                overload_threshold = 1.0 + 20.0 * interval
                warning_interval = 10.0 + 100.0 * interval
                if (
                    behind_seconds >= overload_threshold
                    and now - last_overload_warning >= warning_interval
                ):
                    sections = sorted(
                        self.last_tick_sections_ms.items(),
                        key=lambda item: item[1],
                        reverse=True,
                    )[:3]
                    detail = ", ".join(
                        f"{name}={value:.1f}ms" for name, value in sections
                    )
                    logging.warning(
                        "Overloaded! Server is %.1fms (%.1f ticks) behind; "
                        "last tick %.1fms%s",
                        behind_seconds * 1000.0,
                        behind_seconds / interval,
                        tick_elapsed * 1000.0,
                        f"; slowest: {detail}" if detail else "",
                    )

                    next_time += int(behind_seconds / interval) * interval
                    last_overload_warning = now

            tick_completed = time.perf_counter()
            self.TPS, self.mspt = self.performance_monitor.record_tick(
                tick_elapsed * 1000.0, tick_completed
            )
            if tick_completed >= next_performance_refresh:
                self.get_performance_snapshot(tick_completed)
                next_performance_refresh = tick_completed + 1.0
            self.ticks += 1

    def get_performance_snapshot(self, now: float | None = None):
        snapshot = self.performance_monitor.snapshot(now)
        self.TPS = snapshot.current_tps
        self.mspt = snapshot.current_mspt
        self.tps_agv[:] = snapshot.tps_averages
        self.mspt_agv[:] = (stats[0] for stats in snapshot.mspt_stats)
        self.mspt_min[:] = (stats[1] for stats in snapshot.mspt_stats)
        self.mspt_max[:] = (stats[2] for stats in snapshot.mspt_stats)
        return snapshot

    def init(self):
        t_start = time.perf_counter()
        logging.info("Initializing server")
        load_recipes()
        seed = random.randint(-23767, 23767)
        world_time = 0
        world_meta: dict[str, Any] = {}
        generator_type = generator.MinecraftLike2D
        generator_options: dict[str, Any] = {}
        max_build_height = 256
        if self.save_id:
            self.level_data = save_manager.ensure_level(self.save_id)
            world_meta = self.level_data.setdefault("worlds", {}).setdefault(
                self.main_world_id, {}
            )
            seed = int(world_meta.get("seed", seed))
            world_time = int(world_meta.get("world_time", 0))
            generator_type = generator.get_generator_type(
                str(world_meta.get("generator", "MinecraftLike2D"))
            )
            raw_options = world_meta.get("generator_options", {})
            if isinstance(raw_options, dict):
                generator_options = raw_options
            max_build_height = max(
                1, min(256, int(world_meta.get("max_build_height", 256)))
            )
            world_meta["seed"] = seed
            world_meta["generator"] = generator_type.__name__
            world_meta["max_build_height"] = max_build_height
            save_manager.save_level(self.save_id, self.level_data)

        if generator_type is generator.ClassicFlat:
            def generator_factory(world_seed):
                return generator.ClassicFlat(world_seed, generator_options)
        else:
            generator_factory = generator_type

        game_rules = GameRules(world_meta.get("game_rules"))
        self.worlds["overworld"] = World(
            self,
            "overworld",
            generator_factory,
            WorldAttribute(max_build_height=max_build_height),
            seed,
            generate_structures=bool(world_meta.get(
                "generate_structures", (self.level_data or {}).get("generate_structures", True)
            )),
            game_rules=game_rules,
        )
        self.worlds["overworld"].world_time = world_time
        self.worlds["overworld"].spawn_point = int(world_meta.get("spawn_x", 0))
        self.worlds["overworld"].spawn_height = world_meta.get("spawn_y")
        self.worlds["overworld"].spawn_angle = world_meta.get("spawn_angle")
        self.worlds["overworld"].difficulty = world_meta.get("difficulty", "normal")
        if self.save_id:
            settings_writer = getattr(
                self.worlds["overworld"].generator, "to_settings_dict", None
            )
            if callable(settings_writer):
                world_meta["generator_options"] = settings_writer()
                save_manager.save_level(self.save_id, self.level_data)
            self.worlds["overworld"].disable_mob_generation = bool(
                world_meta.get("disable_mob_generation", False)
            )
            if self.worlds["overworld"].structure_build_mode:
                self.level_data["game_mode"] = "creative"
                self.worlds["overworld"].disable_mob_generation = True
                self.worlds["overworld"].load_structure_build_state(
                    world_meta.get("structure_build_state", {})
                )
            self.worlds["overworld"].queue_saved_entities(
                world_meta.get("entities", ())
            )
            if self.worlds["overworld"].structure_build_mode:
                edit_world = self.worlds["overworld"]
                if world_meta.get("edit_structure"):
                    from src.server.structure import initialize_structure_editor
                    if initialize_structure_editor(edit_world, world_meta["edit_structure"]):
                        # Persist imported cells before recording the initialized target.
                        save_manager.save_chunks(self.save_id, "overworld", list(edit_world.regions.values()))
                        self._save_world_entities(edit_world, list(edit_world.regions))
                world_meta["disable_mob_generation"] = True
                world_meta["structure_build_state"] = self.worlds[
                    "overworld"
                ].structure_build_state_data()
                save_manager.save_level(self.save_id, self.level_data)
        weather_name = (
            str(world_meta.get("weather", Weather.CLEAR.value))
            if self.save_id
            else Weather.CLEAR.value
        )
        try:
            self.worlds["overworld"].weather = Weather(weather_name)
        except ValueError:
            self.worlds["overworld"].weather = Weather.CLEAR
        overworld = self.worlds["overworld"]
        overworld.thundering = bool(world_meta.get(
            "thundering", overworld.weather is Weather.THUNDER))
        overworld.thunder_tick = max(1, int(world_meta.get(
            "thunder_tick", overworld.thunder_tick)))
        if self.save_id:
            self.worlds["overworld"].weather_tick = max(
                1,
                int(
                    world_meta.get(
                        "weather_tick", self.worlds["overworld"].weather_tick
                    )
                ),
            )
        nether_meta = (self.level_data or {}).get("worlds", {}).get("nether", {})
        self.worlds["nether"] = World(
            self, "nether", generator.Nether, WorldAttribute(environment=-1),
            seed, generate_structures=bool(world_meta.get("generate_structures", True)),
            game_rules=game_rules,
        )
        self.worlds["nether"].world_time = int(nether_meta.get("world_time", world_time))
        self.worlds["nether"].spawn_point = int(nether_meta.get("spawn_x", 0))
        self.worlds["nether"].spawn_height = nether_meta.get("spawn_y")
        self.worlds["nether"].spawn_angle = nether_meta.get("spawn_angle")
        self.worlds["nether"].difficulty = self.worlds["overworld"].difficulty
        self.worlds["nether"].queue_saved_entities(nether_meta.get("entities", ()))
        self.worlds["nether"].disable_mob_generation = bool(nether_meta.get("disable_mob_generation", False))
        end_meta = (self.level_data or {}).get("worlds", {}).get("end", {})
        self.worlds["end"] = World(
            self, "end", generator.End, WorldAttribute(environment=1), seed,
            game_rules=game_rules,
        )
        self.worlds["end"].world_time = int(end_meta.get("world_time", 0))
        self.worlds["end"].spawn_point = int(end_meta.get("spawn_x", 0))
        self.worlds["end"].spawn_height = end_meta.get("spawn_y")
        self.worlds["end"].spawn_angle = end_meta.get("spawn_angle")
        self.worlds["end"].difficulty = self.worlds["overworld"].difficulty
        self.worlds["end"].queue_saved_entities(end_meta.get("entities", ()))
        self.worlds["end"].end_fight.restore(end_meta.get("dragon_fight", {}))
        self.worlds["end"].disable_mob_generation = bool(end_meta.get("disable_mob_generation", False))
        for name, metadata in (("overworld", world_meta), ("nether", nether_meta), ("end", end_meta)):
            world = self.worlds[name]
            stored_chunks = metadata.get("forced_chunks", ())
            if not isinstance(stored_chunks, (list, tuple)):
                continue
            for rx in stored_chunks[:256]:
                if type(rx) is int and -1_875_000 <= rx <= 1_875_000:
                    world.forced_chunks.add(rx)
                    if not world.is_chunk_loaded(rx):
                        world.generate_chunk(rx)
        self.initialized = True
        self.mod_manager.in_game = True
        host = getattr(self, "mod_host", None)
        if host:
            host.started()
        self.ready.set()  # 通知 socket 线程服务器已就绪
        elapsed = time.perf_counter() - t_start
        logging.info(f"Server startup completed in {elapsed:.2f}s")
        self.run()

    def tick(self):
        timings: dict[str, float] = {}
        section_start = time.perf_counter()

        def finish_section(name: str) -> None:
            nonlocal section_start
            now = time.perf_counter()
            timings[name] = (now - section_start) * 1000.0
            section_start = now

        self.server_ticks += 1
        probe_players = self.server_ticks % (2 * self.rate) == 0
        for player in tuple(self.players):
            if probe_players:
                player.send_ping_probe()
            player.tick_server()
        from src.server.server_packets import process_player_commands
        for player in tuple(self.players):
            if getattr(player, "_command_inputs", None):
                process_player_commands(player)
            if getattr(self, "_closing", False):
                return
        finish_section("players")
        for world in self.worlds.values():
            if game_rule_enabled(world, "doDaylightCycle"):
                world.world_time += 1
            world.tick_weather()
            from src.server.entity_spawning import tick_nether_spawning, tick_monster_spawning
            tick_monster_spawning(world)
            if self.server_ticks % 20 == 0:
                tick_nether_spawning(world)
            world.tick_block_entities()
            world.tick_random_blocks()
        self._finish_sleeping_nights()
        finish_section("block_ticks")
        if self.server_ticks % 5 == 0:
            for player in self.players:
                self.send_client_socket(
                    player,
                    player.world.get_time_packet(),
                    "Forward",
                )
        finish_section("time_sync")
        for world in self.worlds.values():
            world.tick_fluids()
        finish_section("fluids")
        for world in self.worlds.values():
            world.update_entities()
            if world.end_fight is not None:
                world.end_fight.tick()
        finish_section("entities")
        for world in self.worlds.values():
            for (
                entity_name,
                update_ms,
                tracking_ms,
                send_ms,
            ) in world.last_entity_timings_ms:
                timings[f"entity[{entity_name}].update"] = update_ms
                timings[f"entity[{entity_name}].tracking"] = tracking_ms
                timings[f"entity[{entity_name}].send"] = send_ms
        for world in self.worlds.values():
            world.flush_light_updates()
        finish_section("lighting")
        # Chunk snapshots must include light from edits made earlier this tick.
        self.load_chunks()
        finish_section("chunks")
        if self.server_ticks % self.chunk_unload_interval_ticks == 0:
            self.unload_far_chunks()
        finish_section("unload")
        for player in tuple(self.players):
            tick_inspection(player, refresh=self.server_ticks % 10 == 0)
        if self.save_id and self.server_ticks % self.autosave_interval_ticks == 0:
            self.save_all()
        finish_section("autosave")
        self.last_tick_sections_ms = timings

    def _finish_sleeping_nights(self) -> None:
        """Skip dawn only after every living player in a world slept 100 ticks."""
        for world in self.worlds.values():
            eligible = [
                player
                for player in tuple(self.players)
                if player.world is world and player.health > 0
            ]
            if not eligible or not all(
                player.sleeping
                and player.sleep_ticks >= player.SLEEP_DURATION_TICKS
                for player in eligible
            ):
                continue
            if game_rule_enabled(world, "doDaylightCycle"):
                world.world_time += (-world.world_time) % 24000
            set_weather = getattr(world, "set_weather", None)
            if callable(set_weather):
                set_weather("clear")
            for player in eligible:
                player.stop_sleeping(reposition=True)

    def get_player_spawn(self, player_data: dict | None = None) -> tuple[float, float]:
        if player_data is None and self.level_data:
            legacy_data = self.level_data.get("player")
            player_data = legacy_data if isinstance(legacy_data, dict) else None
        player_data = player_data or {}
        if "y" in player_data:
            return float(player_data.get("x", 0.0)), float(player_data["y"])
        return self.worlds[self.main_world_id].find_player_spawn()

    def get_player_gamemode(self, player_data: dict | None = None):
        """Resolve saved player mode, then fall back to the world's default mode."""
        overworld = self.worlds.get(self.main_world_id)
        mode_name = (
            "creative"
            if overworld is not None and overworld.structure_build_mode
            else None
        )
        if isinstance(player_data, dict):
            mode_name = mode_name or player_data.get("gamemode")
        if not mode_name and self.level_data:
            mode_name = self.level_data.get("game_mode")
        mode_name = mode_name or getattr(self, "default_command_gamemode", None)
        mode_name = str(mode_name or "survival").lower()

        from src.client.game_mode import get_gamemode_by_id

        try:
            return get_gamemode_by_id(mode_name)
        except ValueError:
            logging.warning("Unknown saved gamemode %r; using survival", mode_name)
            return get_gamemode_by_id("survival")

    def load_player_state(
        self, player_uuid: UUID, *, is_main_player: bool = False
    ) -> dict[str, Any] | None:
        with self._save_lock:
            return self._load_player_state_unlocked(
                player_uuid, is_main_player=is_main_player
            )

    def _load_player_state_unlocked(
        self, player_uuid: UUID, *, is_main_player: bool = False
    ) -> dict[str, Any] | None:
        if not self.save_id:
            return None
        canonical_uuid = save_manager.normalize_player_uuid(player_uuid)
        data = save_manager.load_player_data(self.save_id, canonical_uuid)
        if not is_main_player or self.level_data is None:
            return data

        old_uuid = self.level_data.get("main_player_uuid")
        try:
            old_uuid = (
                save_manager.normalize_player_uuid(old_uuid) if old_uuid else None
            )
        except (TypeError, ValueError):
            old_uuid = None

        if data is None and old_uuid and old_uuid != canonical_uuid:
            if save_manager.migrate_player_data(
                self.save_id, old_uuid, canonical_uuid
            ):
                data = save_manager.load_player_data(self.save_id, canonical_uuid)

        legacy_data = self.level_data.get("player")
        if data is None and isinstance(legacy_data, dict):
            data = dict(legacy_data)
            save_manager.save_player_data(self.save_id, canonical_uuid, data)

        self.level_data["main_player_uuid"] = canonical_uuid
        self.level_data.pop("player", None)
        save_manager.save_level(self.save_id, self.level_data)
        return data

    def restore_player_state(
        self, player: Player, data: dict[str, Any] | None = None
    ) -> None:
        if data is None and self.level_data:
            legacy_data = self.level_data.get("player")
            data = legacy_data if isinstance(legacy_data, dict) else None
        if not data:
            return
        world_id = str(data.get("world", self.main_world_id))
        if world_id in self.worlds:
            player.world = self.worlds[world_id]
        if "y" in data:
            player.x = float(data.get("x", player.x))
            player.y = float(data["y"])
        if "z" in data:
            player.z = int(data.get("z", 0))
        motion = data.get("motion", {})
        if isinstance(motion, dict):
            player.motion.x = float(motion.get("x", 0.0))
            player.motion.y = float(motion.get("y", 0.0))
        player.attributes.load_persistent_data(data.get("attributes", []))
        player.restore_status_effects(data.get("active_effects", []))
        player.health = max(
            0.0, min(player.max_health, float(data.get("health", player.max_health)))
        )
        player.food_level = max(0, min(20, int(data.get("food_level", 20))))
        player.saturation = max(
            0.0, min(float(player.food_level), float(data.get("saturation", 5.0)))
        )
        player.absorption_amount = max(
            0.0,
            min(
                player.get_attribute_value("max_absorption"),
                float(data.get("absorption_amount", 0.0)),
            ),
        )
        player.exhaustion = max(0.0, min(40.0, float(data.get("exhaustion", 0.0))))
        player.food_tick_timer = max(0, min(80, int(data.get("food_tick_timer", 0))))
        player.experience = max(0, int(data.get("experience", 0)))
        player.experience_level = max(0, int(data.get("experience_level", 0)))
        legacy_total = (
            total_experience_for_level(player.experience_level) + player.experience
        )
        player.experience_total = max(
            0, int(data.get("experience_total", legacy_total))
        )
        player.score = max(0, int(data.get("score", player.experience_total)))
        player.normalize_experience_state()
        player.facing = 1 if int(data.get("facing", player.facing)) == 1 else 0
        player.look_angle = float(data.get("look_angle", player.look_angle))
        player.on_ground = bool(data.get("on_ground", player.on_ground))
        player.flying = bool(data.get("flying", player.flying))
        player.sneaking = bool(data.get("sneaking", player.sneaking))
        player.sprinting = bool(data.get("sprinting", player.sprinting))
        player.fire_ticks = max(0, int(data.get("fire_ticks", player.fire_ticks)))
        player.has_visual_fire = bool(data.get("has_visual_fire", False))
        player.hurt_time = max(0, int(data.get("hurt_time", player.hurt_time)))
        player.last_hurt_damage = max(
            0.0, float(data.get("last_hurt_damage", player.last_hurt_damage))
        )
        player.fall_distance = max(
            0.0, float(data.get("fall_distance", player.fall_distance))
        )
        player.take_xp_delay = max(
            0, int(data.get("take_xp_delay", player.take_xp_delay))
        )
        if "spawn_point" in data:
            player.spawn_point = data["spawn_point"]
        player.command_tags = {str(tag) for tag in data.get("command_tags", ())}
        # 恢复玩家的游戏模式（优先读取玩家存档，回退到世界默认模式）
        player.set_gamemode(self.get_player_gamemode(data), sync=False)
        saved_inventory = data.get("inventory")
        if isinstance(saved_inventory, list):
            restore_inventory(player.inventory, saved_inventory)
        else:
            player.inventory = Inventory(36)
            player._initialize_inventory()
        restore_inventory(player.crafting_grid, data.get("crafting", []))
        saved_hotbars = data.get("saved_hotbars", [])
        if isinstance(saved_hotbars, list):
            for preset, payload in enumerate(saved_hotbars[:9]):
                restore_inventory(player.saved_hotbars[preset], payload)
        saved_equipment = data.get("equipment", {})
        if isinstance(saved_equipment, dict):
            for slot in player.equipment:
                player.equipment[slot] = payload_to_stack(saved_equipment.get(slot, {}))
        player.cursor_stack = payload_to_stack(data.get("cursor", {}))
        player.enchantment_seed = int(data.get("enchantment_seed", player.enchantment_seed))
        for payload in data.get("workstation_items", []):
            stack = payload_to_stack(payload)
            player.inventory.insert_stack(stack)
            if not stack.is_empty():
                player.drop_item_stack(stack, pickup_delay=0)
        try:
            player.selected_slot = max(0, min(8, int(data.get("selected_slot", 0))))
        except (TypeError, ValueError):
            player.selected_slot = 0
        player._equipment_attribute_signature = None

    def save_all(self, last_player: Player | None = None, *, force: bool = False):
        if not self.save_id:
            return
        with self._save_lock:
            for world in self.worlds.values():
                self._save_world_chunks(world, world.take_dirty_chunks())
                self._save_world_entities(
                    world,
                    set(world.regions.keys()) | world.get_active_entity_chunks(),
                )
            players_to_save = list(self.players)
            if last_player is not None and last_player not in players_to_save:
                players_to_save.append(last_player)
            for player in players_to_save:
                self._save_player_state(player)
            self._save_level_metadata()
            if force:
                logging.info(f"Saved world '{self.save_id}'")

    def _save_world_chunks(self, world: World, chunk_rxs) -> bool:
        if not self.save_id:
            return False
        with self._save_lock:
            rxs = [int(rx) for rx in chunk_rxs]
            chunks = [world.regions[rx] for rx in rxs if rx in world.regions]
            if not chunks:
                return True
            try:
                save_manager.save_chunks(self.save_id, world.id_name, chunks)
                for chunk in chunks:
                    world.clear_chunk_dirty(chunk.x)
                return True
            except Exception as e:
                for rx in rxs:
                    world.mark_chunk_dirty(rx)
                logging.error(f"Failed to save {world.id_name} chunks {rxs}: {e}")
                logging.error(traceback.format_exc())
                return False

    def _save_world_entities(self, world: World, chunk_rxs) -> bool:
        if not self.save_id:
            return False
        with self._save_lock:
            rxs = sorted({int(rx) for rx in chunk_rxs})
            if not rxs:
                return True
            try:
                records_by_chunk = world.serialize_entities_in_chunks(rxs)
                save_manager.save_entity_chunks(
                    self.save_id, world.id_name, records_by_chunk
                )
                return True
            except Exception as e:
                logging.error(
                    f"Failed to save {world.id_name} entities in chunks {rxs}: {e}"
                )
                logging.error(traceback.format_exc())
                return False

    def _save_level_metadata(self):
        if not self.save_id:
            return
        if self.level_data is None:
            self.level_data = save_manager.ensure_level(self.save_id)
        worlds_meta = self.level_data.setdefault("worlds", {})
        for world in self.worlds.values():
            old_meta = worlds_meta.get(world.id_name, {})
            world_meta = dict(old_meta) if isinstance(old_meta, dict) else {}
            world_meta.update({
                "seed": int(world.seed),
                "world_time": int(world.world_time),
                "spawn_x": int(world.spawn_point),
                "spawn_y": world.spawn_height,
                "spawn_angle": world.spawn_angle,
                "difficulty": world.difficulty,
                "forced_chunks": sorted(world.forced_chunks),
                "generator": type(world.generator).__name__,
                "max_build_height": int(world.attribute.MAX_BUILD_HEIGHT),
                "weather": world.weather.value,
                "weather_tick": int(world.weather_tick),
                "thundering": bool(world.thundering),
                "thunder_tick": int(world.thunder_tick),
                "disable_mob_generation": bool(world.disable_mob_generation),
                "generate_structures": bool(world.generate_structures),
            })
            if world.id_name == getattr(self, "main_world_id", "overworld"):
                world_meta["game_rules"] = world.game_rules.to_dict()
            if world.structure_build_mode:
                world_meta["structure_build_state"] = world.structure_build_state_data()
            else:
                world_meta.pop("structure_build_state", None)
            if world.end_fight is not None:
                world_meta["dragon_fight"] = world.end_fight.to_dict()
            settings_writer = getattr(world.generator, "to_settings_dict", None)
            if callable(settings_writer):
                world_meta["generator_options"] = settings_writer()
            else:
                world_meta.pop("generator_options", None)
            legacy_entities = world.serialize_pending_legacy_entities()
            if legacy_entities:
                world_meta["entities"] = legacy_entities
            else:
                world_meta.pop("entities", None)
            worlds_meta[world.id_name] = world_meta
        save_manager.save_level(self.save_id, self.level_data)

    def _save_player_state(self, player: Player) -> None:
        if not self.save_id:
            return
        player.refresh_attribute_modifiers()
        player_data = {
            "name": str(player.name),
            "world": str(getattr(player.world, "id_name", self.main_world_id)),
            "x": float(player.x),
            "y": float(player.y),
            "z": int(getattr(player, "z", 0)),
            "motion": {
                "x": float(player.motion.x),
                "y": float(player.motion.y),
            },
            "facing": int(player.facing),
            "look_angle": float(player.look_angle),
            "on_ground": bool(player.on_ground),
            "flying": bool(player.flying),
            "sneaking": bool(player.sneaking),
            "sprinting": bool(player.sprinting),
            "fire_ticks": max(0, int(player.fire_ticks)),
            "has_visual_fire": bool(player.has_visual_fire),
            "hurt_time": max(0, int(player.hurt_time)),
            "last_hurt_damage": max(0.0, float(player.last_hurt_damage)),
            "fall_distance": max(0.0, float(player.fall_distance)),
            "take_xp_delay": max(0, int(player.take_xp_delay)),
            "spawn_point": player.spawn_point,
            "command_tags": sorted(player.command_tags),
            "health": float(player.health),
            "absorption_amount": float(player.absorption_amount),
            "attributes": player.attributes.to_persistent_data(),
            "active_effects": [
                instance.to_dict(include_hidden=True)
                for instance in player.active_effects.values()
            ],
            "food_level": int(getattr(player, "food_level", 20)),
            "saturation": float(getattr(player, "saturation", 5.0)),
            "exhaustion": float(getattr(player, "exhaustion", 0.0)),
            "food_tick_timer": int(getattr(player, "food_tick_timer", 0)),
            "experience": int(getattr(player, "experience", 0)),
            "experience_level": int(getattr(player, "experience_level", 0)),
            "experience_total": int(getattr(player, "experience_total", 0)),
            "enchantment_seed": int(player.enchantment_seed),
            # Preserve the existing save field for private menu inputs.
            "workstation_items": [
                stack_to_payload(container[index])
                for container in player.open_inventory_containers.values()
                if (getattr(container, "persist_player_inputs", False)
                    or (hasattr(container, "kind") and hasattr(container, "owner_block")))
                for index in range(2)
            ],
            "score": int(getattr(player, "score", 0)),
            "gamemode": player.gamemode.name_id
            if hasattr(player.gamemode, "name_id")
            else "survival",
            "selected_slot": max(
                0, min(8, int(getattr(player, "selected_slot", 0)))
            ),
            "equipment": {
                slot: stack_to_payload(stack) for slot, stack in player.equipment.items()
            },
            "cursor": stack_to_payload(player.cursor_stack),
            "inventory": normalize_inventory_payload(
                serialize_inventory(player.inventory)
            ),
            "crafting": normalize_inventory_payload(
                serialize_inventory(player.crafting_grid), 9
            ),
            "saved_hotbars": [
                normalize_inventory_payload(serialize_inventory(hotbar), 9)
                for hotbar in player.saved_hotbars
            ],
        }
        save_manager.save_player_data(self.save_id, player.uuid, player_data)

    def _resolve_chat_msg(self, msg, color=None):
        """解析聊天消息参数，统一处理 str 和 Text 对象。

        Returns (text: str | dict, color: tuple). Text 会保留逐段样式。
        """
        if isinstance(msg, Text):
            text = msg.to_dict()
            if color is None and msg.text:
                first = msg.text[0].get("color", TextColor.WHITE)
                color = parse_solid_text_color(first[0] if is_gradient_text_color(first) else first)
        else:
            text = str(msg)
        if color is None:
            color = (255, 255, 255)
        if isinstance(color, list):
            color = tuple(color)
        return text, color

    def send_chat_to_player(self, player: Player, msg, color=None):
        """向单个玩家发送聊天消息。

        :param player: Player
            目标玩家。
        :param msg: str | Text
            消息文本或 Text 对象。Text 对象会提取第一段的颜色。
        :param color: tuple | None
            RGB 颜色元组。若为 None 且 msg 为 Text，使用 Text 的颜色。

        """
        text, color = self._resolve_chat_msg(msg, color)
        packet = {"__class__": "ChatMessage", "text": text, "color": list(color)}
        self.send_client_socket(player, packet, "Forward")

    def enter_end(self, entity, portal_location=None) -> bool:
        from src.server.end_fight import travel_end
        return travel_end(self, entity, portal_location)

    def broadcast_sound(
        self,
        sound_id: str,
        x: float,
        y: float,
        z: float = 0.0,
        *,
        volume: float = 1.0,
        pitch: float = 1.0,
        positional: bool = True,
        world=None,
    ) -> None:
        """向所有客户端发送音效；默认按给定世界坐标进行空间混音。"""
        packet = {
            "__class__": "SoundEffect",
            "sound_id": str(sound_id),
            "x": float(x),
            "y": float(y),
            "z": float(z),
            "volume": float(volume),
            "global": not positional,
        }
        if pitch != 1.0:
            packet["pitch"] = float(pitch)
        for player in tuple(self.players):
            if world is None or player.world is world:
                self.send_client_socket(player, packet, "Forward")

    def broadcast_chat(self, msg, color=None, exclude=None):
        """向所有玩家广播聊天消息。

        :param msg: str | Text
            消息文本或 Text 对象。
        :param color: tuple | None
            RGB 颜色元组。若为 None 且 msg 为 Text，使用 Text 的颜色。
        :param exclude: Player | None
            要排除的玩家。

        """
        text, color = self._resolve_chat_msg(msg, color)
        packet = {"__class__": "ChatMessage", "text": text, "color": list(color)}
        for p in self.players:
            if p != exclude:
                self.send_client_socket(p, packet, "Forward")

    def send_client_socket(self, player: Player, obj, obj_type=None, args=None) -> bool:
        """
        发送数据包至客户端
        :param player: 发送的玩家
        :param obj: 发送的对象
        :param obj_type: 发送数据包的类型（可不填写）
        :param args: 参数（可不填写）
        :return:
        """

        try:
            if (obj_type == "Forward" and isinstance(obj, dict)
                    and obj.get("__class__") == "WorldLoadStart"
                    and getattr(self, "send_world_seed", False)):
                obj = {**obj, "seed": int(player.world.seed)}
            encoded_obj, frame = self._encode_packet_frame(obj, obj_type, args)
            return self._send_packet_frame(player, encoded_obj, frame)
        except Exception as e:
            self._log_send_error(player, e)
            return False

    def send_client_sockets(self, players, obj, obj_type=None, args=None) -> int:
        players = tuple(players)
        if not players:
            return 0
        try:
            encoded_obj, frame = self._encode_packet_frame(obj, obj_type, args)
        except Exception as e:
            self._log_send_error(players[0], e)
            return 0
        return sum(
            self._send_packet_frame(player, encoded_obj, frame) for player in players
        )

    @staticmethod
    def _encode_packet_frame(obj, obj_type=None, args=None) -> tuple[dict, bytes]:
        encoded_obj = encode_packet(obj, obj_type, args)
        packet_data = msgpack.packb(
            encoded_obj, use_bin_type=True, default=_msgpack_default
        )
        return encoded_obj, struct.pack(">I", len(packet_data)) + packet_data

    def _send_packet_frame(
        self, player: Player, encoded_obj: dict, frame: bytes
    ) -> bool:
        if (
            getattr(player, "_disconnecting", False)
            and encoded_obj.get("__class__") != "Disconnect"
        ):
            return False
        try:
            senders = getattr(self.socket_server, "packet_senders", None)
            if senders is not None:
                sender = senders.get(player)
                return sender is not None and sender.enqueue(frame, encoded_obj)
            # Compatibility for socket adapters without a managed writer.
            # Real SocketServer connections always use the queue above.
            connection = self.socket_server.connections[player][0]
            with self.socket_server.send_locks.setdefault(player, threading.Lock()):
                connection.sendall(frame)
            return True
        except KeyError:
            return False
        except Exception as e:
            self._log_send_error(player, e)
            return False

    def _log_send_error(self, player: Player, error: Exception) -> None:
        try:
            client_addr = self.socket_server.connections[player][1]
        except KeyError:
            client_addr = "unknown (disconnected)"
        logging.error(f"Error sending data to client {client_addr}: {error}")
        logging.error(traceback.format_exc())

    def load_chunks(self):
        players = list(self.players)
        if players:
            start = self._chunk_send_cursor % len(players)
            players = players[start:] + players[:start]
            self._chunk_send_cursor = (start + 1) % len(players)

        wanted_keys: set[tuple[World, int]] = set()
        wanted_by_player: list[tuple[Player, list[int]]] = []
        for player in players:
            rx = int(player.x // 16)
            region_order = sorted(
                range(rx - self.view_distance, rx + self.view_distance + 1),
                key=lambda value: (abs(value - rx), value),
            )
            missing_for_player: list[int] = []
            for x in region_order:
                if x in player.loading_regions:
                    continue
                missing_for_player.append(x)
                if x not in player.world.regions:
                    key = (player.world, x)
                    wanted_keys.add(key)
                    if key not in self._chunk_gen_futures:
                        self._chunk_gen_futures[key] = self.chunk_gen_pool.submit(
                            player.world.generate_chunk, x
                        )
            wanted_by_player.append((player, missing_for_player))

        for key, future in list(self._chunk_gen_futures.items()):
            if not future.done():
                if key not in wanted_keys:
                    future.cancel()
                continue
            self._chunk_gen_futures.pop(key, None)
            if future.cancelled():
                continue
            try:
                future.result()
            except Exception as e:
                world, x = key
                logging.error(
                    f"Chunk generation failed for region {world.id_name}:{x}: {e}"
                )

        sends_remaining = max(0, int(self.chunk_send_budget_per_tick))
        for player, missing_regions in wanted_by_player:
            if sends_remaining <= 0:
                break
            sender = getattr(self.socket_server, "packet_senders", {}).get(player)
            if sender is not None and sender.pending_bytes >= sender.CHUNK_BACKPRESSURE_BYTES:
                continue
            for x in missing_regions:
                if x not in player.world.regions:
                    continue
                try:
                    player.loading_regions.append(x)
                    self.send_client_socket(player, player.world.regions[x])
                    player.world.send_entities_in_chunk_to_player(player, x)
                    self._send_players_in_chunk_to_player(player, x)
                    for neighbor_rx in (x - 1, x + 1):
                        if neighbor_rx in player.loading_regions:
                            neighbor = player.world.regions.get(neighbor_rx)
                            if neighbor is not None:
                                self.send_client_socket(
                                    player,
                                    neighbor.get_light_update_packet(),
                                    "LightUpdate",
                                )
                except Exception as e:
                    if x in player.loading_regions:
                        player.loading_regions.remove(x)
                    logging.error(f"Failed to send region {x}: {e}")
                sends_remaining -= 1
                break

        for player in players:
            if player.initial_load_complete_sent:
                continue
            center_rx = int(player.x // 16)
            initial_regions = set(
                range(
                    center_rx - self.view_distance,
                    center_rx + self.view_distance + 1,
                )
            )
            if initial_regions.issubset(set(player.loading_regions)):
                self.send_client_socket(
                    player,
                    {
                        "__class__": "WorldLoadComplete",
                        "regions": sorted(initial_regions),
                    },
                    "Forward",
                )
                player.initial_load_complete_sent = True

    def unload_far_chunks(self):
        if not self.save_id:
            return
        keep_margin = self.view_distance + self.chunk_unload_margin
        for player in self.players:
            center_rx = int(player.x // 16)
            keep_min = center_rx - keep_margin
            keep_max = center_rx + keep_margin
            for rx in list(player.loading_regions):
                if rx < keep_min or rx > keep_max:
                    self.send_client_socket(player, {"rx": rx}, "UnloadChunk")
                    player.loading_regions.remove(rx)
                    player.client_loaded_regions.discard(rx)

        for world in self.worlds.values():
            protected = set(getattr(world, "forced_chunks", ()))
            if world.end_fight is not None and (world.end_fight._preparing or any(
                    p.world is world for p in self.players)):
                protected.update(world.end_fight.required_chunks())
            for player in self.players:
                if player.world is world:
                    center_rx = int(player.x // 16)
                    protected.update(
                        range(
                            center_rx - self.view_distance - self.chunk_unload_margin,
                            center_rx
                            + self.view_distance
                            + self.chunk_unload_margin
                            + 1,
                        )
                    )
            protected.update(
                rx
                for pending_world, rx in self._chunk_gen_futures
                if pending_world is world
            )
            for (portal_world, _, _), job in getattr(self, "_portal_destination_jobs", {}).items():
                if portal_world is world and (not job["future"].done()
                        or self.server_ticks - job["last_used"] <= 20):
                    protected.update(range(math.floor(job["x"] - 128) // 16,
                                           math.floor(job["x"] + 128) // 16 + 1))
            unload_rxs = [
                rx for rx in list(world.regions.keys()) if rx not in protected
            ]
            if not unload_rxs:
                continue
            chunks_saved = self._save_world_chunks(world, unload_rxs)
            entities_saved = (
                self._save_world_entities(world, unload_rxs) if chunks_saved else False
            )
            if chunks_saved and entities_saved:
                world.unload_entities_in_chunks(unload_rxs)
                for rx in unload_rxs:
                    world.regions.pop(rx, None)
                    world.redstone.unload(rx)

    def _send_players_in_chunk_to_player(self, player: Player, rx: int):
        for other in self.players:
            if other is player or other.world is not player.world:
                continue
            if int(other.x // 16) == rx:
                self.send_client_socket(player, other, "EntitySpawn")

    def close_server(self):
        if getattr(self, "_closing", False):
            return
        self._closing = True
        self.running = False
        login_threads = self.socket_server.stop_logins()
        self.ready.set()
        for sender in tuple(getattr(self.socket_server, "packet_senders", {}).values()):
            sender.close()
        getattr(self.socket_server, "packet_senders", {}).clear()
        try:
            self.socket_server.server_sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.socket_server.server_sock.close()
        except Exception:
            pass
        for player in tuple(self.socket_server.connections):
            self._close_player_connection(player)
        current = threading.current_thread()
        threads = [self.socket_server.thread, *login_threads,
                   *getattr(self.socket_server, "client_threads", {}).values()]
        for thread in threads:
            if thread is not current and thread.is_alive():
                thread.join(timeout=2)
        self.chunk_gen_pool.shutdown(wait=True)
        self.save_all(force=True)
        if any(thread is not current and thread.is_alive() for thread in threads):
            self.mod_manager.broken = True
            raise RuntimeError("Server threads did not stop; restart required before changing Mods")
        if not getattr(self, "mod_host", None):
            manager = getattr(self, "mod_manager", None)
            if manager:
                manager.close()
        logging.info("Server closed")

    def get_remote_mod_url(self, info: ModInfo, package: Path, sha256: str) -> str | None:
        """Optional HTTPS mirror for the exact package offered during login."""
        return None

    def check_player_connection(self, client_sock, client_addr) -> Text | str | None:
        """连接准入接口。

        返回 ``None`` 接受连接；返回 ``Text`` 或字符串则拒绝连接并把
        返回值显示在客户端断开界面。这里保留了一个可直接改写的示例：
        将 ``some_condition`` 换成白名单、人数上限或认证检查即可。
        """
        # 一个可用的准入示例：服务器满员时拒绝新连接。
        if len(self.players) >= self.max_players:
            return "disconnect.serverFull"
        # 其它规则示例（默认关闭）：

        return None

    def reject_connection(self, client_sock, reason: Text | str | None) -> bool:
        """向尚未成为 Player 的客户端发送拒绝原因并关闭连接。"""
        packet = self._disconnect_packet(reason, default_key="disconnect.loginFailed")
        try:
            payload = msgpack.packb(packet, use_bin_type=True)
            client_sock.sendall(struct.pack(">I", len(payload)) + payload)
            try:
                client_sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            client_sock.close()
            return True
        except (ConnectionError, OSError):
            logging.info("Rejected client disconnected before receiving the response")
            try:
                client_sock.close()
            except OSError:
                pass
            return False

    @staticmethod
    def _disconnect_packet(reason: Text | str | None, *, default_key: str) -> dict:
        if reason is None:
            reason = default_key
            reason_is_translation_key = True
        elif isinstance(reason, Text):
            reason = reason.to_dict()
            reason_is_translation_key = False
        else:
            reason = str(reason)
            reason_is_translation_key = reason.startswith(
                ("disconnect.", "connect.", "gui.")
            )
        return {
            "__class__": "Disconnect",
            "reason": reason,
            "reason_is_translation_key": reason_is_translation_key,
        }

    def kick_player(self, player: Player, reason: Text | str | None = None) -> bool:
        """主动断开一个已加入玩家的连接（游戏内踢出接口）。"""
        if player not in self.players or getattr(player, "_disconnecting", False):
            return False
        setattr(player, "_disconnecting", True)
        sent = self.send_client_socket(
            player,
            self._disconnect_packet(reason, default_key="disconnect.kicked"),
            "Forward",
        )
        if sent:
            self.register_event(
                self._force_kicked_disconnect,
                player,
                ticks=max(1, self.rate * 2),
            )
        else:
            self._force_kicked_disconnect(player)
        return sent

    def acknowledge_disconnect(self, player: Player) -> None:
        if not getattr(player, "_disconnecting", False):
            return
        self._close_player_connection(player)
        self.on_player_disconnect(player)

    def _force_kicked_disconnect(self, player: Player) -> None:
        if player not in self.players and player not in self.socket_server.connections:
            return
        self._close_player_connection(player)
        self.on_player_disconnect(player)

    def _close_player_connection(self, player: Player) -> None:
        sender = getattr(self.socket_server, "packet_senders", {}).pop(player, None)
        if sender is not None:
            sender.close()
        connection_info = self.socket_server.connections.get(player)
        if connection_info is None:
            return
        connection = connection_info[0]
        try:
            connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            connection.close()
        except OSError:
            pass

    def on_player_disconnect(self, player: Player):
        if player not in self.players and player not in self.socket_server.connections:
            return
        player.clear_breaking()
        player.clear_eating()
        player.stop_sleeping(reposition=True, sync=False)
        close_open_inventory_containers(player)
        self.save_all(player, force=True)
        # 广播离开消息（黄色，排除已离开的玩家）
        self.broadcast_chat(
            f"{player.name} left the game", (255, 255, 85), exclude=player
        )
        for other in self.players:
            if other is not player:
                self.send_client_socket(other, player, "EntityRemove")
        if player in self.players:
            self.players.remove(player)
        self.socket_server.connections.pop(player, None)
        self.socket_server.send_locks.pop(player, None)
        sender = getattr(self.socket_server, "packet_senders", {}).pop(player, None)
        if sender is not None:
            sender.close()
