import math

from src.server.biome import BIOME_PROFILES
from src.server.player import Player
from src.server.structure import capture_structure, list_structures, place_structure, write_structure_data

from .coordinates import number, parse_axis, resolve_position
from .registry import register_command


_TIME_UNITS = {'t': 1, 's': 20, 'd': 24000}


def time_ticks(value, *, default=1):
    unit = value[-1:]
    amount = number(value[:-1] if unit in _TIME_UNITS else value)
    duration = amount * _TIME_UNITS.get(unit, default)
    if not 0 <= duration <= 2_147_483_647:
        raise ValueError('Duration must be between 0 and 2147483647 ticks')
    return math.floor(duration + 0.5)


class WorldCommands:
    @register_command("locate", "biome <biome>", "structure <structure>", query=True)
    def locate_command(self, args, executor: Player | str):
        if len(args) != 2 or args[0].lower() not in ("biome", "structure"):
            raise ValueError("Usage: /locate biome <biome> | /locate structure <structure>")
        source = self.source(executor)
        world = source.world
        origin_x = round(source.x)
        generator = world.generator

        max_radius = 524288

        if args[0].lower() == "structure":
            structure_id = args[1].lower().removeprefix("minecraft:")
            if structure_id in {"monument", "ocean_monument"}:
                location = world.monuments.locate(origin_x, max_radius, world=world)
                if location is None:
                    raise ValueError("Could not locate an ocean monument in this world")
                x, y = location
                return f"The nearest monument is at ({x}, {y}), {abs(x - origin_x)} blocks away"
            if structure_id in {"desert_pyramid", "desert_temple"}:
                location = world.desert_pyramids.locate(origin_x, max_radius)
                if location is None:
                    raise ValueError("Could not locate a desert pyramid in this world")
                x, y = location
                return f"The nearest desert pyramid is at ({x}, {y}), {abs(x - origin_x)} blocks away"
            if structure_id in {"stronghold", "end_stronghold"}:
                location = world.stronghold_generator.locate(origin_x, max_radius)
                if location is None:
                    raise ValueError("Could not locate a stronghold in this world")
                x, y = location
                return f"The nearest stronghold is at ({x}, {y}), {abs(x - origin_x)} blocks away"
            if structure_id in {"fortress", "nether_fortress"}:
                if world.id_name != "nether" or not world.generate_structures:
                    raise ValueError("Nether fortresses are not enabled in this world")
                location = world.structure_generator.locate(origin_x, max_radius)
                if location is None:
                    raise ValueError("Could not locate a Nether fortress")
                x, y = location
                return f"The nearest fortress is at ({x}, {y}), {abs(x - origin_x)} blocks away"
            if structure_id != "village":
                raise ValueError(f"Unknown structure: {args[1]}")
            if not world.generate_structures:
                raise ValueError("Structure generation is disabled in this world")
            planner = world.structure_generator
            if world.id_name != "overworld" or not planner.enabled:
                raise ValueError("Villages are not enabled for this dimension or generator")
            location = planner.locate(origin_x, max_radius)
            if location is None:
                raise ValueError(f"Could not locate structure village within {max_radius} blocks")
            x, y = location
            return f"The nearest village is at ({x}, {y}), {abs(x - origin_x)} blocks away"

        biome_id = args[1].lower().removeprefix("minecraft:")
        if biome_id not in BIOME_PROFILES:
            raise ValueError(f"Unknown biome: {args[1]}")

        for radius in range(max_radius + 1):
            candidates = (
                (origin_x,) if radius == 0 else (origin_x - radius, origin_x + radius)
            )
            for x in candidates:
                if generator.get_original_biome(x, 0) != biome_id:
                    continue
                if hasattr(generator, "get_surface_height"):
                    y = generator.get_surface_height(x)
                else:
                    y = 70
                return f"The nearest {biome_id} is at ({x}, {y})"
        raise ValueError(
            f"Could not locate biome {biome_id} within {max_radius} blocks"
        )

    @register_command("time", "set day|noon|night|midnight", "set|add <time>",
                      "query daytime|gametime|day?", "", operator=True)
    def time(self, args, executor: Player | str):
        world = self.source(executor).world
        if not args or args[0] == "query":
            key = args[1] if len(args) == 2 else "daytime"
            values = {"daytime": world.world_time % 24000,
                      "gametime": getattr(self.server, "server_ticks", 0), "day": world.world_time // 24000}
            return f"{key} = {values[key]}"
        action, token = args
        presets = {"day": 1000, "noon": 6000, "night": 13000, "midnight": 18000}
        ticks = presets[token] if action == "set" and token in presets else time_ticks(token)
        world.world_time = ticks if action == "set" else world.world_time + ticks
        for player in tuple(self.server.players):
            if player.world is world:
                self.server.send_client_socket(player, world.get_time_packet(), "Forward")
        return f"Time set to {world.world_time}"

    @register_command("gamerule", "<rule> true|false", "<rule> <text>?", "", operator=True)
    def gamerule_command(self, args, executor: Player | str):
        world = self.source(executor).world
        if world is None:
            raise ValueError("World is not initialized")
        if not args:
            return ", ".join(world.game_rules.keys())
        name = str(args[0])
        if len(args) == 1:
            if not world.game_rules.has(name):
                raise ValueError(f"Unknown game rule: {name}")
            return f"{name} = {world.game_rules.get_string(name)}"
        world.game_rules.set_or_create(name, " ".join(args[1:]))
        return f"Game rule {name} has been updated to {world.game_rules.get_string(name)}"

    @register_command("weather", "clear|rain|thunder <time>?", "query", "", operator=True)
    def weather(self, args, executor: Player | str):
        from src.server.world_class import Weather

        world = self.source(executor).world
        if not args or args[0] == "query":
            return f"Weather is {world.weather.value} ({world.weather_tick} ticks remaining)"
        state = Weather(args[0])
        # Unsuffixed durations preserve the existing seconds shorthand.
        ticks = max(1, time_ticks(args[1], default=self.server.rate)) if len(args) > 1 else None
        world.set_weather(state, ticks)
        return f"Weather set to {world.weather.value}"

    @register_command("structure", "list", "save <structure_file>? json|serialized|both|bin|binary|msgpack|structure?",
                      "saveas <word> json|serialized|both|bin|binary|msgpack|structure?",
                      "load <structure_file> <block_pos>?", "load <structure_file> <block_pos2>?", query=True)
    def structure_command(self, args, executor: Player | str):
        """Save build-world selections or place a saved structure template."""
        if not args:
            raise ValueError(
                "Usage: /structure <save [name] [json|serialized|both]|saveas <name> [format]|"
                "load <name> [x y z]|list>"
            )
        action = args[0].lower()
        if action == "list":
            names = list_structures()
            return "Structures: " + (", ".join(names) if names else "(none)")

        if action in {"save", "saveas"}:
            if len(args) not in (1, 2, 3) or (action == "saveas" and len(args) < 2):
                raise ValueError(
                    "Usage: /structure save [name] [json|serialized|both] or /structure saveas <name> [format]"
                )
            if not isinstance(executor, Player):
                raise ValueError("Only a player in a Structure Build world can save")
            if not executor.world.structure_build_mode:
                raise ValueError("Structures can only be saved from a Structure Build world")
            edit = executor.world.structure_edit
            name = args[1] if len(args) >= 2 else edit.get("name")
            if not name:
                raise ValueError("No structure target; use /structure saveas <name> first")
            file_format = args[2].lower() if len(args) == 3 else (edit.get("format", "json") if len(args) == 1 else "json")
            aliases = {
                "bin": "serialized",
                "binary": "serialized",
                "msgpack": "serialized",
                "structure": "serialized",
            }
            file_format = aliases.get(file_format, file_format)
            if file_format not in {"json", "serialized", "both"}:
                raise ValueError("Format must be json, serialized, or both")
            if file_format == "both":
                json_path, data = capture_structure(
                    executor.world, name, "json"
                )
                serialized_path = write_structure_data(
                    data["id"], data, "serialized"
                )
                paths = f"{json_path}, {serialized_path}"
            else:
                path, data = capture_structure(
                    executor.world, name, file_format
                )
                paths = str(path)
            executor.world.structure_edit.update(name=data["id"], format=file_format)
            return (
                f"Saved {data['id']} ({data['size'][0]}x{data['size'][1]}x"
                f"{data['size'][2]}, {len(data['entities'])} entities) to {paths}"
            )

        if action == "load":
            if len(args) not in (2, 4, 5):
                raise ValueError("Usage: /structure load <name> [x y z]")
            source = self.source(executor).anchored()
            world = source.world
            if isinstance(source.sender, Player) and not source.sender.is_operator and not world.structure_build_mode:
                raise ValueError("You do not have permission to load structures")
            origin = resolve_position(args[2:] or ("~", "~"), source, layered=True, block=True)
            result = place_structure(world, args[1], origin)
            return (
                f"Loaded {args[1]} at {origin}: {result['placed']} cells, "
                f"{result['skipped']} void, {result['entities']} entities"
            )

        raise ValueError(
            "Usage: /structure <save [name] [json|serialized|both]|saveas <name> [format]|"
            "load <name> [x y z]|list>"
        )

    @register_command("seed", "", operator=True, query=True)
    def seed_command(self, args, executor):
        return f"Seed: {self.source(executor).world.seed}"

    @register_command("setworldspawn", "<block_pos> <rotation>?", "<block_pos2>", "", operator=True)
    def setworldspawn_command(self, args, executor):
        source = self.source(executor).anchored()
        grouped = self.command_arguments("setworldspawn", args)
        x, y, _ = resolve_position(grouped[0] if grouped else ("~", "~"), source, block=True)
        if not 0 <= y < source.world.attribute.MAX_BUILD_HEIGHT:
            raise ValueError("Spawn point is outside the world height")
        yaw = parse_axis(grouped[1], -90 if source.facing == 1 else 90) if len(grouped) > 1 else None
        source.world.spawn_point = x
        source.world.spawn_height = y
        source.world.spawn_angle = yaw
        return f"World spawn set to ({x}, {y})"

    @register_command("spawnpoint", "<players> <block_pos> <rotation>?", "<players> <block_pos2>",
                      "<players>?", operator=True)
    def spawnpoint_command(self, args, executor):
        source = self.source(executor).anchored()
        target, *rest = self.command_arguments("spawnpoint", args) or ("@s",)
        players = self.require_targets(target, executor, players_only=True)
        x, y, z = resolve_position(rest[0] if rest else ("~", "~"), source, layered=True, block=True)
        if not 0 <= y < source.world.attribute.MAX_BUILD_HEIGHT:
            raise ValueError("Spawn point is outside the world height")
        saved_spawn = {"world": source.world.id_name, "x": x, "y": y, "z": z, "forced": True}
        if len(rest) > 1:
            saved_spawn["angle"] = parse_axis(rest[1], -90 if source.facing == 1 else 90)
        for player in players:
            player.spawn_point = saved_spawn.copy()
        return f"Spawn point set for {len(players)} player(s) at ({x}, {y}, {z})"

    @register_command("difficulty", "peaceful|easy|normal|hard?", operator=True)
    def difficulty_command(self, args, executor):
        world = self.source(executor).world
        if not args:
            return f"Difficulty: {world.difficulty}"
        for dimension in self.server.worlds.values():
            dimension.difficulty = args[0]
        return f"Difficulty set to {world.difficulty}"

    @register_command("forceload", "add|remove <block_pos2> <block_pos2>?", "remove all",
                      "query <block_pos2>?", operator=True)
    def forceload_command(self, args, executor):
        source = self.source(executor).anchored()
        action, *rest = self.command_arguments("forceload", args)
        world = source.world
        tickets = world.forced_chunks
        if rest == ["all"]:
            affected = len(tickets)
            tickets.clear()
            return f"Cleared {affected} forced chunk(s)"
        if not rest:
            return "Forced chunks: " + (", ".join(map(str, sorted(tickets))) if tickets else "(none)")
        chunks = sorted(resolve_position(pos, source, block=True)[0] // 16 for pos in rest)
        begin, end = chunks[0], chunks[-1]
        if action == "query":
            return f"Chunk {begin} is {'force-loaded' if begin in tickets else 'not force-loaded'}"
        if end - begin >= 256:
            raise ValueError("At most 256 chunks can be selected")
        region = set(range(begin, end + 1))
        if action == "remove":
            affected = len(tickets & region)
            tickets.difference_update(region)
            return f"Removed {affected} forced chunk(s)"
        added = region - tickets
        if len(tickets | region) > 256:
            raise ValueError("At most 256 chunks can be force-loaded in a dimension")
        for rx in sorted(added):
            if not world.is_chunk_loaded(rx):
                world.generate_chunk(rx)
        tickets.update(region)
        return f"Force-loaded {len(added)} chunk(s)"
