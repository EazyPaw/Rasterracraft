"""Command dispatch, shared source state, and subsystem extension hooks."""

from contextvars import ContextVar
from functools import partial
import logging

from src.protocol import MAX_COMMAND_LENGTH
from src.server.entity import Entity
from src.server.game_rules import game_rule_enabled
from src.server.player import Player
from src.server.text import Text, TextColor

from .admin import AdminCommands
from .blocks import BlockCommands
from .control import ControlCommands
from .entities import EntityCommands
from .lexer import split_top_level
from .players import PlayerCommands
from .presentation import PresentationCommands
from .registry import COMMANDS, Command, register_command
from .selectors import select_targets
from .source import CommandSource
from .syntax import arguments
from .world import WorldCommands

# Subsystems can install these slots when they have a backing implementation.
# Installations join ordinary dispatch, permission checks, help and completion.
SUBSYSTEM_COMMANDS = frozenset({
    "advancement", "ban", "ban-ip", "banlist", "pardon", "pardon-ip", "whitelist",
    "bossbar", "data", "function", "schedule", "loot", "recipe",
    "scoreboard", "team", "teammsg", "trigger", "worldborder",
    "op", "deop", "reload", "ride", "save-off", "save-on", "setidletimeout", "spectate",
})

_MAX_DEPTH = 24


class CommandExecutor(
    AdminCommands, BlockCommands, ControlCommands, EntityCommands, PlayerCommands,
    PresentationCommands, WorldCommands,
):
    def __init__(self, server):
        self.server = server
        self.allow_python_execute = True
        self.commands_map = {
            name: definition.handler.__get__(self, type(self)) for name, definition in COMMANDS.items()
        }
        self._extensions = {}
        self._source = ContextVar("command_source", default=None)
        self._command = ContextVar("command_arguments", default=None)
        self._depth = ContextVar("command_depth", default=0)
        self._execute_budget = ContextVar("execute_budget", default=None)

    def install_subsystem_command(self, name, handler, *patterns, aliases=(), operator=True, query=False):
        """Bind an optional subsystem's handler, called with (executor, args, actor)."""
        names = tuple(token.strip().casefold() for token in (name, *aliases))
        if (names[0] not in SUBSYSTEM_COMMANDS or not callable(handler) or len(set(names)) != len(names)
                or any(not token or token in COMMANDS or token in self._extensions for token in names)):
            raise ValueError(f"Unavailable subsystem command slot: {name}")
        definition = Command(handler, patterns or None, operator, query)
        self._extensions.update(dict.fromkeys(names, definition))
        for token in names:
            self.commands_map[token] = partial(handler, self)

    def source(self, actor=None):
        active = self._source.get()
        if active is not None:
            return active
        if isinstance(actor, Entity):
            return CommandSource(actor, actor, actor.world).at(actor)
        worlds = getattr(self.server, "worlds", {})
        return CommandSource(actor, None, worlds.get(getattr(self.server, "main_world_id", "overworld")))

    def definitions(self):
        return COMMANDS | self._extensions

    def available_commands(self, actor):
        operator = not isinstance(actor, Player) or actor.is_operator
        return tuple(sorted(name for name, entry in self.definitions().items()
                            if (operator or not entry.operator) and (name != "exec" or self.allow_python_execute)))

    def command_arguments(self, name, args):
        active = self._command.get()
        if active is not None and active[0] == name and active[1] is args:
            return active[2]
        raw = args if isinstance(args, str) else " ".join(args)
        tokens = tuple(split_top_level(raw))
        matched = arguments(self.definitions()[name].patterns, tokens, raw)
        if matched is None:
            raise ValueError(f"Invalid arguments for /{name}")
        return matched

    def command_world(self, dimension):
        dimension_id = dimension.removeprefix("minecraft:")
        dimension_id = {"the_nether": "nether", "the_end": "end"}.get(dimension_id, dimension_id)
        world = self.server.worlds.get(dimension_id)
        if world is None:
            raise ValueError(f"Unknown dimension: {dimension}")
        return world

    def target_selector(self, token, executor=None):
        return self.select_targets(token, self.source(executor))

    def select_targets(self, token, source):
        return select_targets(self.server, token, source)

    def require_targets(self, token, executor, *, players_only=False, single=False):
        matches = self.target_selector(token, executor) or ()
        if not matches:
            raise ValueError(f"No targets matched: {token}")
        if players_only and any(not isinstance(entity, Player) for entity in matches):
            raise ValueError("This command requires player targets")
        if single and len(matches) != 1:
            raise ValueError("This command requires exactly one target")
        return matches

    def dispatch(self, source, raw):
        text = raw.strip().removeprefix("/").lstrip()
        if len(text) > MAX_COMMAND_LENGTH:
            raise ValueError("Command is too long.")
        tokens = tuple(split_top_level(text))
        if not tokens:
            raise ValueError("Enter a command. Use /help to list available commands.")
        name = tokens[0].text.casefold()
        definition = self.definitions().get(name)
        if definition is None:
            raise ValueError(f"Unknown command: /{name}")
        if name not in self.available_commands(source.sender):
            raise ValueError(f"You do not have permission to use /{name}")
        depth = self._depth.get()
        if depth >= _MAX_DEPTH:
            raise ValueError("Command nesting limit exceeded")
        tail = tokens[1:]
        matched = arguments(definition.patterns, tail, text)
        if matched is None:
            usage = " or ".join(f"/{name} {pattern}".rstrip() for pattern in definition.patterns)
            raise ValueError(f"Invalid arguments. Usage: {usage}")
        raw_args = [token.text for token in tail]
        # Existing extensions still receive a bound executor and a list of raw
        # args. The grammar's greedy strings retain original spacing separately.
        handler = self.commands_map.get(name)
        if handler is None:
            handler = definition.handler.__get__(self, type(self))
        current_source = self._source.set(source)
        current_command = self._command.set((name, raw_args, matched))
        current_depth = self._depth.set(depth + 1)
        try:
            return handler(raw_args, source.entity if source.entity is not None else source.sender)
        finally:
            self._depth.reset(current_depth)
            self._command.reset(current_command)
            self._source.reset(current_source)

    def suggest(self, player, text, cursor, view=None, fore_place=False):
        from .completion import command_suggestions
        return command_suggestions(self, player, text, cursor, view, fore_place)

    def execute_command(self, executor, args):
        raw = args if isinstance(args, str) else " ".join(args)
        source = self.source(executor)
        try:
            result = self.dispatch(source, raw)
        except ValueError as error:
            return Text(str(error), TextColor.RED)
        except Exception:
            if getattr(self.server, "commands_error_traceback", False):
                logging.exception("Error executing command %r", raw)
            else:
                logging.error("Error executing command %r", raw.partition(" ")[0])
            return Text("An error occurred while executing the command.", TextColor.RED)
        if result is None:
            return None
        if isinstance(result, str) and result.startswith("§c"):
            return Text(result.removeprefix("§c"), TextColor.RED)
        message = result if isinstance(result, Text) else Text(str(result))
        name, *parts = raw.strip().removeprefix("/").split(None, 1)
        name = name.casefold()
        tail = parts[0] if parts else ""
        entry = self.definitions()[name]
        query = (entry.query
                 or name in {"time", "weather"} and (not tail or tail.startswith("query"))
                 or name == "gamerule" and len(tail.split()) < 2)
        if not isinstance(executor, Player) or query:
            return message
        summary = message.to_plain_string()
        if game_rule_enabled(source.world, "logAdminCommands"):
            logging.info("[%s: %s]", executor.name, summary)
        if not game_rule_enabled(source.world, "sendCommandFeedback"):
            return None
        for player in tuple(self.server.players):
            if player is not executor and player.is_operator:
                self.server.send_chat_to_player(player, Text(f"[{executor.name}: {summary}]", TextColor.GRAY))
        return message
