"""Composable command sources and conditions for /execute."""

from dataclasses import replace
import math

from src.server.text import Text

from .blocks import _matches, block_spec
from .coordinates import resolve_position
from .registry import register_command
from .source import look_elevation, look_towards, rotation

_CONTEXT_LIMIT = 128


class ControlCommands:
    @register_command(
        "execute", "run <command>", "as <target> <chain>", "at <target> <chain>",
        "positioned as <target> <chain>", "positioned <pos> <chain>", "positioned <pos2> <chain>",
        "rotated as <target> <chain>", "rotated <rotation> <rotation> <chain>",
        "facing entity <target> eyes|feet <chain>", "facing <pos> <chain>", "facing <pos2> <chain>",
        "in <dimension> <chain>", "anchored eyes|feet <chain>", "align <word> <chain>",
        "if|unless entity <target> <chain>?", "if|unless block <block_pos> <block> <chain>?",
        "if|unless block <block_pos2> <block> <chain>?", "if|unless loaded <block_pos> <chain>?",
        "if|unless loaded <block_pos2> <chain>?", operator=True,
    )
    def execute_context_command(self, args, executor):
        step = self.command_arguments("execute", args)
        source = self.source(executor)
        budget = self._execute_budget.get()
        if budget is None:
            budget = [_CONTEXT_LIMIT]
        marker = self._execute_budget.set(budget)
        try:
            results = self._run_execute(step, source, budget, 0)
        finally:
            self._execute_budget.reset(marker)
        if not results:
            raise ValueError("Execute matched no sources")
        messages = [message for message in results if message]
        if len(results) == 1:
            return messages[0] if messages else None
        if not messages:
            return Text(f"Executed for {len(results)} sources")
        output = Text([])
        output.join(*messages, delimiter="\n")
        return output

    def _run_execute(self, step, source, budget, depth):
        if depth >= 24 or budget[0] <= 0:
            raise ValueError("Execute has too many nested operations")
        budget[0] -= 1
        action, *values = step
        if action == "run":
            return [self.dispatch(source, values[0])]
        if action in ("if", "unless"):
            condition, match = values[:2]
            if condition == "entity":
                matched = bool(self.select_targets(match, source))
                tail = values[2:]
            else:
                pos = resolve_position(match, source.anchored(), layered=True, block=True)
                loaded = (0 <= pos[1] < source.world.attribute.MAX_BUILD_HEIGHT
                          and source.world.is_chunk_loaded(pos[0] // 16))
                if condition == "block":
                    predicate = block_spec(values[2])
                    matched = loaded and _matches(source.world.get_block(*pos), predicate)
                    tail = values[3:]
                else:
                    matched, tail = loaded, values[2:]
            if matched != (action == "if"):
                return []
            if not tail:
                return ["Execute condition passed"]
            return self._continue_execute(tail[0], (source,), budget, depth)

        *operands, tail = values
        if action in ("as", "at") or action in ("positioned", "rotated") and operands[0] == "as":
            targets = self.select_targets(operands[-1], source) or ()
            if action == "as":
                sources = (replace(source, entity=entity) for entity in targets)
            elif action == "at":
                sources = (source.at(entity) for entity in targets)
            elif action == "positioned":
                sources = (replace(source, x=entity.x, y=entity.y, z=getattr(entity, "z", 0), anchor="feet") for entity in targets)
            else:
                sources = (replace(source, facing=entity.facing, look_angle=look_elevation(entity)) for entity in targets)
        elif action == "positioned":
            x, y, z = resolve_position(operands[0], source.anchored(), layered=True)
            sources = (replace(source, x=x, y=y, z=z, anchor="feet"),)
        elif action == "rotated":
            facing, elevation = rotation(*operands, source.facing, source.look_angle)
            sources = (replace(source, facing=facing, look_angle=elevation),)
        elif action == "facing":
            anchored = source.anchored()
            if operands[0] == "entity":
                targets = self.select_targets(operands[1], source) or ()
                if len(targets) != 1:
                    raise ValueError("Facing requires a single entity")
                entity = targets[0]
                x = entity.x
                y = entity.y + (getattr(entity, "eye_height", 0) if operands[2] == "eyes" else 0)
            else:
                x, y, _ = resolve_position(operands[0], anchored)
            dx, dy = x - anchored.x, y - anchored.y
            facing, elevation = look_towards(dx, dy, source.facing, source.look_angle)
            sources = (replace(source, facing=facing, look_angle=elevation),)
        elif action == "in":
            world = self.command_world(operands[0])
            dimensions = {"overworld": 1, "nether": 8}
            scale = dimensions.get(getattr(source.world, "id_name", ""), 1) / dimensions.get(world.id_name, 1)
            sources = (replace(source, world=world, x=source.x * scale),)
        elif action == "anchored":
            sources = (replace(source, anchor=operands[0]),)
        else:
            axes = operands[0]
            if not axes or len(set(axes)) != len(axes) or set(axes) - set("xyz"):
                raise ValueError(f"Invalid alignment axes: {axes}")
            sources = (replace(source, **{axis: math.floor(getattr(source, axis)) for axis in axes}),)
        return self._continue_execute(tail, sources, budget, depth)

    def _continue_execute(self, tail, sources, budget, depth):
        step = self.command_arguments("execute", tail)
        results = []
        for source in sources:
            if budget[0] <= 0:
                raise ValueError("Execute has too many nested operations")
            results.extend(self._run_execute(step, source, budget, depth + 1))
        return results
