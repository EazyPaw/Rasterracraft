"""Commands backed by the game's existing text, audio, and particle packets."""

from functools import lru_cache
import json
import math
from pathlib import Path

from src.server.particles import get_particle_by_id
from src.server.text import Text

from .components import parse_component
from .coordinates import number, resolve_position
from .registry import register_command
from .world import time_ticks

_SOUND_SOURCES = "master|music|record|weather|block|hostile|neutral|player|ambient|voice"


@lru_cache(maxsize=1)
def sound_ids():
    path = Path("assets/minecraft/sounds.json")
    if not path.is_file():
        return ()
    with path.open(encoding="utf-8") as stream:
        return tuple(json.load(stream))


class PresentationCommands:
    @register_command("tellraw", "<players> <text>", operator=True)
    def tellraw_command(self, args, executor):
        targets, raw = self.command_arguments("tellraw", args)
        message = parse_component(raw, self)
        players = self.require_targets(targets, executor, players_only=True)
        for player in players:
            self.server.send_chat_to_player(player, message)

    @register_command("title", "<players> clear|reset", "<players> title|subtitle|actionbar <text>",
                      "<players> times <time> <time> <time>", operator=True)
    def title_command(self, args, executor):
        target, action, *values = self.command_arguments("title", args)
        players = self.require_targets(target, executor, players_only=True)
        packet = {"__class__": "Title", "action": action}
        if action == "times":
            packet["times"] = [time_ticks(token) for token in values]
        elif values:
            packet["text"] = parse_component(values[0], self, allow_plain=True).to_dict()
        for player in players:
            self.server.send_client_socket(player, packet, "Forward")
        return Text(f"Title {action} sent to {len(players)} player(s)")

    @register_command("particle", "<particle> <pos>?", "<particle> <pos2>",
                      "<particle> <pos> <number> <number> <number> <number> <integer> force|normal? <players>?",
                      "<particle> <pos2> <number> <number> <number> <integer> force|normal? <players>?", operator=True)
    def particle_command(self, args, executor):
        effect, *rest = self.command_arguments("particle", args)
        effect = get_particle_by_id(effect.removeprefix("minecraft:"))
        source = self.source(executor).anchored()
        pos = rest.pop(0) if rest else ("~", "~")
        x, y, z = resolve_position(pos, source)
        count = 1
        data = {}
        force = False
        targets = tuple(self.server.players)
        if rest:
            spread_x, spread_y, *remaining = rest
            if len(pos) == 3:
                remaining.pop(0)
            speed, count, *flags = remaining
            amount = [number(token) for token in (spread_x, spread_y, speed)]
            count = int(count)
            if not 0 <= count <= 1000 or any(not 0 <= value <= 256 for value in amount):
                raise ValueError("Particle count or spread is outside the supported range")
            data = {"position_spread": tuple(amount[:2]), "motion_spread": (amount[2], amount[2])}
            force = bool(flags and flags[0] == "force")
            if len(flags) == 2:
                targets = self.require_targets(flags[1], executor, players_only=True)
        particle = effect.from_values(x, y, z, count=max(1, count), data=data)
        if force:
            for player in targets:
                if player.world is source.world and math.hypot(player.x - x, player.y - y) <= 512:
                    self.server.send_client_socket(player, particle, "Particle")
        else:
            source.world.spawn_particle(particle, players=targets)
        return f"Sent {effect.particle_id} particles at ({x:g}, {y:g})"

    @register_command("playsound", f"<sound> {_SOUND_SOURCES} <players>",
                      *(f"<sound> {_SOUND_SOURCES} <players> {pos} <number>? <number>? <number>?"
                        for pos in ("<pos>", "<pos2>")), operator=True)
    def play_sound_command(self, args, executor):
        sound, category, target, *rest = self.command_arguments("playsound", args)
        sound = sound.removeprefix("minecraft:")
        if sound not in sound_ids():
            raise ValueError(f"Unknown sound: {sound}")
        players = self.require_targets(target, executor, players_only=True)
        source = self.source(executor).anchored()
        x, y, z = resolve_position(rest[0] if rest else ("~", "~"), source)
        options = tuple(number(value) for value in rest[1:])
        volume, pitch, minimum = options + (1.0, 1.0, 0.0)[len(options):]
        if not (0 <= volume <= 64 and 0 <= pitch <= 2 and 0 <= minimum <= 1):
            raise ValueError("Sound volume, pitch or minimum volume is outside the supported range")
        sent = 0
        for player in players:
            radius = max(1, volume) * 16
            distant = player.world is not source.world or math.dist((x, y, z), (player.x, player.y, getattr(player, "z", 0))) >= radius
            if distant and not minimum:
                continue
            packet = {"__class__": "SoundEffect", "sound_id": sound, "category": category,
                      "x": x, "y": y, "z": z, "volume": minimum if distant else volume,
                      "pitch": max(0.5, pitch), "global": distant, "radius": radius}
            self.server.send_client_socket(player, packet, "Forward")
            sent += 1
        if not sent:
            raise ValueError("No target is within hearing range")
        return f"Played {sound} to {sent} player(s)"

    @register_command("stopsound", f"<players> {_SOUND_SOURCES}|*? <sound>?", operator=True)
    def stop_sound_command(self, args, executor):
        target, *rest = args
        players = self.require_targets(target, executor, players_only=True)
        packet = {"__class__": "StopSound"}
        if rest and rest[0] != "*":
            packet["category"] = rest[0]
        if len(rest) == 2:
            packet["sound_id"] = rest[1].removeprefix("minecraft:")
        for player in players:
            self.server.send_client_socket(player, packet, "Forward")
        return f"Stopped sounds for {len(players)} player(s)"
