"""Resolve the entire push before mutating either world layer."""
from src.server.blocks.basic_blocks import AIR
from src.server.blocks.paired_blocks import PairedBlock
from src.server.blocks.redstone import Mounted, PISTON_HEAD, Piston, sound
from src.server.redstone import OFFSETS, OPPOSITE, around, step


def plan(world, base, head, direction, extending):
    moving, broken = {}, set()
    start = head if extending else step(head, OPPOSITE[direction])
    queue = [(start, True)]
    while queue:
        p, required = queue.pop()
        if p in moving or p in broken or (not extending and p == head):
            continue
        if not world.is_position_loaded(*p):
            if required:
                return None
            continue
        b = world.get_block(*p)
        if b.block_id == "air" or getattr(b, "is_fluid", False):
            continue
        if (p == base or not b.breakable or b.hardness < 0 or hasattr(b, "inventory")
                or b.block_id in ("obsidian", "piston_head", "spawner", "mob_spawner",
                                  "end_portal_frame", "end_portal", "nether_portal",
                                  "note_block", "daylight_detector", "enchanting_table", "jukebox")
                or isinstance(b, Piston) and b.extended):
            if required:
                return None
            continue
        if isinstance(b, (Mounted, PairedBlock)) or not b.has_collision_box():
            if extending and required:
                broken.add(p)
            continue
        moving[p] = b
        if len(moving) > 12:
            return None
        queue.append((step(p, direction), True))
        if b.block_id == "slime_block":
            queue.extend((q, False) for q in around(p) if q != base)
    return moving, broken


def move(world, p, piston, extending):
    head = step(p, piston.facing)
    if not world.is_position_loaded(*head):
        return
    direction = piston.facing if extending else OPPOSITE[piston.facing]
    moving, broken = {}, set()
    # A sticky piston retracting during its two-tick extension leaves the
    # pushed block behind, enabling the classic short-pulse toggle.
    age = world.redstone.time - getattr(piston, "_extended_at", -2)
    if extending or (piston.block_id == "sticky_piston" and age >= 2):
        result = plan(world, p, head, direction, extending)
        if result is None and extending:
            return
        if result:
            moving, broken = result

    for q in sorted(broken):
        world.break_block(*q, block_update=False)
    changes = {q: AIR() for q in moving}
    if not extending and world.get_block(*head).block_id == "piston_head":
        changes[head] = AIR()
    destinations = {step(q, direction): b for q, b in moving.items()}
    if extending:
        cap = PISTON_HEAD()
        cap.facing = direction
        cap.inverted = piston.block_id == "sticky_piston"
        destinations[head] = cap
    changes.update(destinations)
    for q, block in changes.items():
        world.set_block(block, *q, block_update=False, send_packet=False)
    piston.extended = extending
    world.invalidate_chunk_packet(p[0] // 16)
    world.mark_chunk_dirty(p[0] // 16)
    # One transaction lets clients interpolate without ever seeing a half-push.
    published = {p: piston, **changes}
    for player in tuple(world.server.players):
        if player.world is not world:
            continue
        visible = {q: b for q, b in published.items() if player.is_loading_position(*q)}
        if not visible:
            continue
        updates = [[*q, b.to_dict()] for q, b in visible.items()]
        x, y, z, data = updates[0]
        packet = dict(__class__="BlockUpdate", x=x, y=y, z=z, block_data=data,
                      blocks=[], updates=updates)
        if p in visible:
            packet["piston"] = dict(base=list(p), facing=piston.facing, extending=extending,
                                    sticky=piston.block_id == "sticky_piston",
                                    moved=[list(q) for q, b in destinations.items()
                                           if q in visible and not isinstance(b, PISTON_HEAD)])
        world.server.send_client_socket(player, packet, "Forward")
    if extending:
        piston._extended_at = world.redstone.time
    sound(piston, "tile.piston.out" if extending else "tile.piston.in")
    # Defer physics until the entire assembly is in its final position.
    for q in sorted({n for cell in changes for n in around(cell)}):
        block = world.get_block(*q)
        if block.block_id != "air":
            before = block.parse_nbt()
            block.on_update()
            if world.get_block(*q) is block and before != block.parse_nbt():
                block.notify_state_changed()

    dx, dy, _ = OFFSETS[direction]
    for e in (*tuple(world.entities.values()), *tuple(world.server.players)):
        if e.world is not world or getattr(e, "no_physics", False):
            continue
        for (x, y, z), block in destinations.items():
            if (z == getattr(e, "z", 0) and x < e.x + e.width and e.x < x+1
                    and y < e.y + e.height and e.y < y+1):
                e.teleport_to(e.x+dx, e.y+dy)
                if block.block_id == "slime_block":
                    e.motion.x, e.motion.y = dx, dy
                break
