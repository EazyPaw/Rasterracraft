import time

import src

from src.server.player import Player
from src.server.text import Text, TextColor

from .registry import register_command


class AdminCommands:
    @staticmethod
    def _performance_color(
        value: float, good: float, warning: float, higher_is_better=True
    ):
        if higher_is_better:
            if value >= good:
                return TextColor.GREEN
            if value >= warning:
                return TextColor.YELLOW
        else:
            if value <= good:
                return TextColor.GREEN
            if value <= warning:
                return TextColor.YELLOW
        return TextColor.RED

    @register_command("tps", "", query=True)
    def tps_command(self, args, executor: Player | str):
        if args:
            raise ValueError("Usage: /tps")
        values = self.server.get_performance_snapshot().tps_averages
        message = Text("TPS from last 1m, 5m, 15m: ", TextColor.GOLD)
        for index, value in enumerate(values):
            if index:
                message += Text(", ", TextColor.GOLD)
            message += Text(
                f"{value:.1f}",
                self._performance_color(value, good=18.0, warning=15.0),
            )
        return message

    @register_command("mspt", "", query=True)
    def mspt_command(self, args, executor: Player | str):
        if args:
            raise ValueError("Usage: /mspt")
        stats_by_window = self.server.get_performance_snapshot().mspt_stats
        message = Text("Server tick times ", TextColor.GOLD)
        message += Text("(avg/min/max) ", TextColor.GRAY)
        message += Text("from last 5s, 10s, 1m:\n", TextColor.GOLD)
        for window_index, stats in enumerate(stats_by_window):
            if window_index:
                message += Text(", ", TextColor.GOLD)
            for stat_index, value in enumerate(stats):
                if stat_index:
                    message += Text("/", TextColor.GRAY)
                message += Text(
                    f"{value:.1f}",
                    self._performance_color(
                        value, good=40.0, warning=50.0, higher_is_better=False
                    ),
                )
        return message

    @register_command("ping", "<players>?", query=True)
    def ping_command(self, args, executor: Player | str):
        if len(args) > 1:
            raise ValueError("Usage: /ping [player or selector]")
        online = tuple(self.server.players)
        if args:
            selected = self.target_selector(args[0], executor) or ()
            players = [player for player in selected if player in online]
            if not players:
                raise ValueError("No matching online players")
        else:
            players = online
            if not players:
                return Text("No players online", TextColor.GRAY)

        message = Text("Player ping\n", TextColor.GOLD)
        for index, player in enumerate(players):
            if index:
                message += Text("\n")
            message += Text(f"{player.name}  ", TextColor.GOLD)
            latency = player.ping_ms
            if latency is None:
                message += Text("Unavailable", TextColor.GRAY)
            else:
                color = self._performance_color(latency, 100.0, 200.0, higher_is_better=False)
                message += Text(f"{latency:.0f} ms", color)
        return message

    @register_command("exec", "<text>", operator=True)
    def python_execute(self, args, executor: Player | str):
        """
        执行 Python 命令
        """
        if not self.allow_python_execute:
            raise ValueError("Python execution is disabled")
        code, = self.command_arguments("exec", args)
        start_time = time.time()
        namespace = {"server": self.server, "blocks": src.server.blocks, 'Location': src.server.location.Location}
        try:
            result = eval(code, namespace, namespace)  # 尝试作为表达式求值
        except SyntaxError:
            exec(code, namespace, namespace)  # 作为语句执行
            result = None
        end_time = time.time()
        execution_time = end_time - start_time
        if result is None:
            result = f"Done in {round(execution_time * 1000, 3)} ms."
        return result

    @register_command("stop", "", operator=True)
    def stop_server(self, args, executor: Player | str):
        self.server.close_server()
        return "Stopping server.."

    @register_command("kick", "<players> <text>?", operator=True)
    def kick_command(self, args, executor: Player | str):
        if not args:
            raise ValueError("Usage: /kick <target> [reason]")
        targets = self.target_selector(args[0], executor)
        if targets is None or not targets:
            raise ValueError(f"No targets matched: {args[0]}")
        reason = " ".join(args[1:]).strip() or None
        kicked = 0
        for target in targets:
            if isinstance(target, Player) and self.server.kick_player(target, reason):
                kicked += 1
        return f"Kicked {kicked} player(s)"

    @register_command("regions", "<dimension>?", query=True)
    def list_region(self, args, executor: Player | str):
        world_name = args[0].removeprefix("minecraft:") if args else self.source(executor).world.id_name
        regions = str(self.server.worlds[world_name].regions)
        return f"{world_name} regions: {regions}"

    @register_command("players", "uuids?", aliases=("list",), query=True)
    def list_players(self, args, executor: Player | str):
        players = tuple(self.server.players)
        names = (f"{player.name} ({player.uuid})" if args else player.name for player in players)
        return Text(f"There are {len(players)} player(s) online: " + ", ".join(names))

    @register_command("say", "<text>", operator=True)
    def say_command(self, args, executor: Player | str):
        """广播消息给所有玩家（/say <message>）"""
        message = self.command_arguments("say", args)[0]
        if not message:
            raise ValueError("Usage: /say <message>")
        sender = self.source(executor).entity
        name = getattr(sender, "name", "Server")
        self.server.broadcast_chat(Text(f"[{name}] {message}", TextColor.YELLOW))
        return None

    @register_command("help", "<registered>?", aliases=("?",), query=True)
    def help_command(self, args, executor):
        visible = self.available_commands(self.source(executor).sender)
        if not args:
            return Text("Commands: ") + Text(", ".join("/" + name for name in visible), TextColor.AQUA)
        name = args[0].removeprefix("/").casefold()
        if name not in visible:
            raise ValueError(f"Unknown command: {name}")
        definition = self.definitions()[name]
        return Text("\n".join(f"/{name} {pattern}".rstrip() for pattern in definition.patterns or ("",)))

    @register_command("msg", "<players> <text>", aliases=("tell", "w"), query=True)
    def message_command(self, args, executor):
        target, message = self.command_arguments("msg", args)
        sender = self.source(executor).entity
        name = getattr(sender, "name", "Server")
        players = self.require_targets(target, executor, players_only=True)
        for player in players:
            self.server.send_chat_to_player(player, Text(f"{name} whispers to you: {message}", TextColor.GRAY))
        return Text(f"You whisper to {', '.join(player.name for player in players)}: {message}", TextColor.GRAY)

    @register_command("me", "<text>", query=True)
    def me_command(self, args, executor):
        message, = self.command_arguments("me", args)
        name = getattr(self.source(executor).entity, "name", "Server")
        self.server.broadcast_chat(Text(f"* {name} {message}"))

    @register_command("save-all", "flush?", operator=True)
    def save_all_command(self, args, executor):
        if not self.server.save_id:
            raise ValueError("This server has no save")
        self.server.save_all(force=True)
        return Text("Saved the game")
