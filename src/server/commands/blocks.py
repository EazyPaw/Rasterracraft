"""Server-authoritative block edits and region operations."""

from copy import deepcopy
from itertools import product

from src.server.blocks import get_block_by_id, has_block_id

from .components import parse_compound, parse_value
from .coordinates import resolve_position
from .lexer import split_top_level
from .registry import register_command

BLOCK_LIMIT = 32768
_FILL_MODES = "replace|destroy|keep|hollow|outline|strict"
_CLONE_MODES = "normal|force|move"


def block_spec(raw):
    key = raw.split("[", 1)[0].split("{", 1)[0]
    block_id = key.removeprefix("minecraft:")
    if not has_block_id(block_id):
        raise ValueError(f"Unknown block: {block_id}")
    suffix = raw[len(key):]
    state = {}
    if suffix.startswith("["):
        split = suffix.rfind("]", 0, suffix.find("{")) if "{" in suffix else suffix.rfind("]")
        if split == -1:
            raise ValueError("Unclosed block properties")
        values, suffix = suffix[1:split], suffix[split + 1:]
        for pair in split_top_level(values, ",") if values else ():
            key, equal, value = pair.text.partition("=")
            if not equal or not key.strip() or not pair.closed:
                raise ValueError(f"Invalid block property: {pair.text}")
            state[key.strip()] = parse_value(value)
    if suffix:
        state.update(parse_compound(suffix))
    return block_id, state


def _block_from(spec):
    block_id, state = spec
    block = get_block_by_id(block_id)
    if state:
        block.write_nbt(deepcopy(state))
    return block


def _matches(block, spec):
    if spec is None:
        return True
    block_id, state = spec
    if block.block_id != block_id:
        return False
    actual = block.parse_nbt()
    return all(key in actual and actual[key] == value for key, value in state.items())


def _bounds(world, first, last):
    low = tuple(map(min, zip(first, last)))
    high = tuple(map(max, zip(first, last)))
    size = tuple(b - a + 1 for a, b in zip(low, high))
    if low[1] < 0 or high[1] >= world.attribute.MAX_BUILD_HEIGHT:
        raise ValueError("Block position is outside the world height")
    if size[0] * size[1] * size[2] > BLOCK_LIMIT:
        raise ValueError(f"Too many blocks (maximum {BLOCK_LIMIT})")
    return low, high


def _cells(low, high):
    return product(*(range(a, b + 1) for a, b in zip(low, high)))


def _load_chunks(world, low, high):
    for rx in range(low[0] // 16, high[0] // 16 + 1):
        if not world.is_chunk_loaded(rx):
            world.generate_chunk(rx)


def _sync_chunks(world, chunks):
    if not chunks:
        return
    # World.set_block queues light recalculation. Send the new blocks together
    # with the final light values for their chunks.
    world.flush_light_updates()
    for rx in sorted(chunks):
        chunk = world.regions.get(rx)
        for player in tuple(world.server.players):
            if chunk is not None and player.world is world and rx in player.loading_regions:
                world.server.send_client_socket(player, chunk, "Chunk")


class BlockCommands:
    @register_command("setblock", "<block_pos> <block> replace|destroy|keep|strict?",
                      "<block_pos2> <block> replace|destroy|keep|strict?", operator=True)
    def set_block_c(self, args, executor):
        source = self.source(executor).anchored()
        coords, block, *rest = self.command_arguments("setblock", args)
        pos = resolve_position(coords, source, layered=True, block=True)
        world = source.world
        _bounds(world, pos, pos)
        placed = _block_from(block_spec(block))
        mode = rest[0] if rest else "replace"
        _load_chunks(world, pos, pos)
        old = world.get_block(*pos)
        if mode == "keep" and old.block_id != "air":
            raise ValueError("The target block is not air")
        if mode == "destroy":
            world.break_block(*pos)
        world.set_block(placed, *pos, block_update=mode != "strict")
        return f"Set block at {pos}"

    @register_command("fill", f"<block_pos> <block_pos> <block> {_FILL_MODES}?",
                      "<block_pos> <block_pos> <block> replace <block>",
                      f"<block_pos2> <block_pos2> <block> {_FILL_MODES}?",
                      "<block_pos2> <block_pos2> <block> replace <block>", operator=True)
    def fill_command(self, args, executor):
        source = self.source(executor).anchored()
        first, last, raw_block, *rest = self.command_arguments("fill", args)
        low, high = _bounds(source.world, *(
            resolve_position(coords, source, layered=True, block=True) for coords in (first, last)
        ))
        spec = block_spec(raw_block)
        mode = rest[0] if rest else "replace"
        predicate = block_spec(rest[1]) if len(rest) == 2 else None
        world = source.world
        _load_chunks(world, low, high)
        changes = set()
        filled = 0
        for pos in _cells(low, high):
            old = world.get_block(*pos)
            if (mode == "keep" and old.block_id != "air") or not _matches(old, predicate):
                continue
            # In a single-depth selection the sides lie in the gameplay plane.
            surface = any(pos[i] in (low[i], high[i]) for i in range(3) if i < 2 or low[i] != high[i])
            if mode == "outline" and not surface:
                continue
            placed = _block_from(("air", {}) if mode == "hollow" and not surface else spec)
            if mode == "destroy":
                world.break_block(*pos, notify_clients=False, spawn_particles=False, block_update=False)
            elif placed.block_id == old.block_id and placed.parse_nbt() == old.parse_nbt():
                continue
            world.set_block(placed, *pos, send_packet=False, block_update=mode != "strict")
            changes.add(pos[0] // 16)
            filled += 1
        _sync_chunks(world, changes)
        if not filled:
            raise ValueError("No blocks were filled")
        return f"Filled {filled} block(s) with {spec[0]}"

    @register_command(
        "clone",
        *(f"{origin}{pos} {pos} {target}{pos} replace|masked? {_CLONE_MODES}?"
          for pos in ("<block_pos>", "<block_pos2>")
          for origin in ("", "from <dimension> ") for target in ("", "to <dimension> ")),
        *(f"{origin}{pos} {pos} {target}{pos} filtered <block> {_CLONE_MODES}?"
          for pos in ("<block_pos>", "<block_pos2>")
          for origin in ("", "from <dimension> ") for target in ("", "to <dimension> ")),
        operator=True,
    )
    def clone_command(self, args, executor):
        source = self.source(executor).anchored()
        values = self.command_arguments("clone", args)
        world_from = world_to = source.world
        if values[0] == "from":
            world_from = self.command_world(values[1])
            values = values[2:]
        start, end, *values = values
        if values[0] == "to":
            world_to = self.command_world(values[1])
            values = values[2:]
        destination, *rest = values
        start, end, destination = (
            resolve_position(coords, source, layered=True, block=True) for coords in (start, end, destination)
        )
        low, high = _bounds(world_from, start, end)
        offset = tuple(a - b for a, b in zip(destination, low))
        new_high = tuple(a + b for a, b in zip(high, offset))
        if new_high[2] > 1 or abs(new_high[0]) > 30_000_000:
            raise ValueError("The destination region is outside the world")
        _bounds(world_to, destination, new_high)
        filter_mode = rest[0] if rest else "replace"
        filter_spec = block_spec(rest[1]) if filter_mode == "filtered" else None
        flags = rest[2:] if filter_mode == "filtered" else rest[1:]
        clone_mode = flags[0] if flags else "normal"
        if clone_mode == "normal" and world_from is world_to and all(a <= d and c <= b for a, b, c, d in zip(low, high, destination, new_high)):
            raise ValueError("Source and destination overlap")
        _load_chunks(world_from, low, high)
        _load_chunks(world_to, destination, new_high)
        snapshot = {}
        for pos in _cells(low, high):
            old = world_from.get_block(*pos)
            if (filter_mode == "masked" and old.block_id == "air") or not _matches(old, filter_spec):
                continue
            snapshot[pos] = old.block_id, deepcopy(old.parse_nbt())
        if not snapshot:
            raise ValueError("No blocks matched")
        source_changes, target_changes = set(), set()
        if clone_mode == "move":
            for pos in snapshot:
                world_from.set_block(get_block_by_id("air"), *pos, send_packet=False, block_update=False)
                source_changes.add(pos[0] // 16)
        for pos, block in snapshot.items():
            target = tuple(a + b for a, b in zip(pos, offset))
            world_to.set_block(_block_from(block), *target, send_packet=False, block_update=False)
            target_changes.add(target[0] // 16)
        if world_from is world_to:
            _sync_chunks(world_to, source_changes | target_changes)
        else:
            _sync_chunks(world_from, source_changes)
            _sync_chunks(world_to, target_changes)
        return f"Cloned {len(snapshot)} block(s)"
