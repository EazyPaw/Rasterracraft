"""Server circuit scheduler. Sparse position index, simultaneous delayed edges,
and a bounded multi-source solve for dust (no recursive neighbour updates).
"""
from collections import defaultdict, deque
from queue import SimpleQueue
import math

from src.server.blocks.redstone import OFFSETS, OPPOSITE, DoorBlock, Gate, sound, update
from src.server.mob_rules import skylight_subtracted

WIRE = "redstone_wire"
DIODES = ("repeater", "comparator")
PISTONS = ("piston", "sticky_piston")
MACHINES = ("dispenser", "dropper")
RAILS = ("powered_rail", "activator_rail")
SENSORS = ("tripwire", "detector_rail")
SOURCES = ("lever", "redstone_block", "redstone_torch", "tripwire_hook",
           "trapped_chest", "daylight_detector", "detector_rail", *DIODES, WIRE)


def step(p, d):
    dx, dy, dz = OFFSETS[d]
    return p[0] + dx, p[1] + dy, p[2] + dz


def around(p):
    x, y, z = p
    return ((x+1, y, z), (x, y+1, z), (x-1, y, z), (x, y-1, z), (x, y, 1-z))


def position(b):
    l = b.location
    return int(l.x), int(l.y), int(l.z)


def conducts(b):
    return b.solid and b.redstone_conducting and b.has_solid_top_surface()


def source(b):
    return b.block_id in SOURCES or b.block_id.endswith(("_button", "_pressure_plate"))


def emitted(b, direction, strong=False, dust=True):
    value = getattr(b, "power", 0)
    if not value:
        return 0
    key = b.block_id
    if key in DIODES:
        return value if b.facing == direction else 0
    if key == WIRE:
        if not dust:
            return 0
        # Dust powers the mounting block, its connected ends and straight extensions.
        arms = b.mask & 15
        if direction >= 4 or direction == b.mount or not arms or arms & (1 << direction):
            return value
        return value if arms == 1 << OPPOSITE[direction] else 0
    if key == "redstone_torch":
        return value if direction != b.mount and (not strong or direction == 1) else 0
    if key in ("redstone_block", "daylight_detector"):
        return 0 if strong else value
    if key in ("trapped_chest", "detector_rail"):
        return value if not strong or direction == 3 else 0
    if key in ("lever", "tripwire_hook") or key.endswith(("_button", "_pressure_plate")):
        return value if not strong or direction == b.mount else 0
    return 0


def fullness(b):
    if b.block_id == "end_portal_frame":
        return 15 if b.eye else 0
    if hasattr(b, "analog"):
        return b.analog
    inv = getattr(b, "inventory", None)
    if inv is None:
        return None
    if hasattr(b, "_menu_inventory"):
        inv = b._menu_inventory()
    total = sum(s.amount / s.max_stack_size for s in inv if not s.is_empty())
    return min(15, 1 + int(14 * total / len(inv))) if total else 0


class Redstone:
    def __init__(self, world):
        self.world = world
        self.nodes = {}
        self.loaded = SimpleQueue()
        self.wires = {}
        self.chunks = defaultdict(set)
        self.dirty = set()
        self.timers = {}
        self.detectors = set()
        self.sensors = set()
        self.hoppers = set()
        self.active_hoppers = set()
        self.frames = {}
        self.time = 0
        self.entities = {}

    def changed(self, b):
        p = position(b)
        self.dirty.add(p)
        self.wake_hoppers(p)

    def wake_hoppers(self, p):
        if self.hoppers:
            if p in self.hoppers:
                self.active_hoppers.add(p)
            self.active_hoppers.update(self.hoppers.intersection(around(p)))

    def replace(self, p, b):
        old = self.nodes.pop(p, None)
        rx = p[0] // 16
        if old is not None:
            self.wires.pop(p, None)
            self.chunks[rx].discard(p)
            self.timers.pop(p, None)
            self.detectors.discard(p)
            self.sensors.discard(p)
            self.hoppers.discard(p)
            self.active_hoppers.discard(p)
        if getattr(b, "circuit", False):
            self.nodes[p] = b
            self.chunks[rx].add(p)
            key = b.block_id
            if getattr(b, "ticks", 0) > 0:
                self.timers[p] = b
            if key == "daylight_detector":
                self.detectors.add(p)
            if key == "hopper":
                self.hoppers.add(p)
            if key in SENSORS or key.endswith(("_pressure_plate", "_button")) and key != "stone_button":
                self.sensors.add(p)
        self.wake_hoppers(p)
        if old is not None or self.chunks.get(rx) or (p[0]%16 < 2 and self.chunks.get(rx-1)) or (
                p[0]%16 > 13 and self.chunks.get(rx+1)):
            self.dirty.add(p)

    def unload(self, rx):
        for p in tuple(self.chunks.get(rx, ())):
            self.replace(p, None)
        self.chunks.pop(rx, None)

    def signal(self, p, d, dust=True):
        q = step(p, d)
        if q[2] not in (0, 1):
            return 0
        b = self.world.get_block(*q)
        value = emitted(b, OPPOSITE[d], dust=dust)
        if conducts(b):
            for side, n in enumerate(around(q)):
                other = self.nodes.get(n)
                if other is not None and n != p:
                    face = side if side < 4 else 4 + q[2]
                    value = max(value, emitted(other, OPPOSITE[face], True, dust))
        return value

    def input(self, p, exclude=None, dust=True):
        best = 0
        for d in (0, 1, 2, 3, 4+p[2]):
            if d != exclude:
                best = max(best, self.signal(p, d, dust))
                if best == 15:
                    break
        return best

    def wire_state(self, p):
        """Compute edges and external drive together, skipping dust-only faces."""
        mask = drive = 0
        links = []
        for i, q in enumerate(around(p)):
            d = i if i < 4 else 4 + p[2]
            other = self.nodes.get(q)
            if other is not None and other.block_id == WIRE:
                mask |= 1 << d
                links.append(q)
            else:
                if (other is not None and source(other)
                        and (other.block_id not in DIODES or other.facing in (d, OPPOSITE[d]))):
                    mask |= 1 << d
                if drive < 15:
                    drive = max(drive, self.signal(p, d, dust=False))
            if d < 4:
                # Wrap around a front/back ledge just like a stair. An existing
                # intermediate wire must still cost its own attenuation step.
                across = (q[0], q[1], 1-p[2])
                wire = self.nodes.get(across)
                if wire is not None and wire.block_id == WIRE:
                    a = self.world.get_block(*q)
                    b = self.world.get_block(p[0], p[1], 1-p[2])
                    if ((conducts(a) and b.replaceable) or (conducts(b) and a.replaceable)):
                        links.append(across)
                        mask |= (1 << d) | (1 << (4+p[2]))
            if d in (0, 2):
                # A rising edge needs a solid step and room above the low end.
                for v in (1, 3):
                    if v == 1 and other is not None and other.block_id == WIRE:
                        continue
                    if v == 3 and (below := self.nodes.get(step(p, 3))) and below.block_id == WIRE:
                        continue
                    r = step(q, v)
                    wire = self.nodes.get(r)
                    if wire is not None and wire.block_id == WIRE:
                        high, low = (q, step(p, 1)) if v == 1 else (step(p, 3), q)
                        if conducts(self.world.get_block(*high)) and not conducts(self.world.get_block(*low)):
                            mask |= 1 << d
                            links.append(r)
        return links, mask, drive

    def solve(self, seeds):
        # A change cannot travel further than 15 dust edges. Preserve the
        # unaffected boundary as fixed input even on very large connected grids.
        graph = {}
        todo = deque((p, 0) for p in seeds)
        levels = {}
        # Only a structural/source change within two cells can alter a
        # wire's neighbours or its direct (non-dust) drive.
        for p in seeds:
            self.wires.pop(p, None)
        while todo:
            p, distance = todo.popleft()
            if p in graph:
                continue
            if p not in self.wires:
                self.wires[p] = self.wire_state(p)
            graph[p], _, levels[p] = self.wires[p]
            if distance < 15:
                for q in graph[p]:
                    if q not in graph:
                        todo.append((q, distance+1))
        for p, adjacent in graph.items():
            for q in adjacent:
                if q not in graph:
                    levels[p] = max(levels[p], self.nodes[q].power - 1)
            if levels[p] > 1:
                todo.append(p)
        while todo:
            p = todo.popleft()
            power = levels[p] - 1
            for q in graph[p]:
                if q in levels and levels[q] < power:
                    levels[q] = power
                    if power > 1:
                        todo.append(q)
        changes = defaultdict(list)
        for p, value in levels.items():
            b = self.nodes[p]
            mask = self.wires[p][1]
            if b.power != value or b.mask != mask:
                b.power, b.mask = value, mask
                changes[p[0] // 16].append(p)
        # Invalidate each chunk once. Receiving one batch also lets the client
        # rebuild each dirty render section just once per signal change.
        for rx, positions in changes.items():
            self.world.mark_chunk_dirty(rx)
            self.world.invalidate_chunk_packet(rx)
            server = self.world.server
            players = [player for player in tuple(server.players)
                       if player.world is self.world and player.is_loading_position(*positions[0])]
            if players:
                for offset in range(0, len(positions), 512):
                    cells = positions[offset:offset+512]
                    updates = [[*p, self.nodes[p].to_dict()] for p in cells]
                    x, y, z, data = updates[0]
                    packet = {"__class__": "BlockUpdate", "blocks": [], "updates": updates,
                              "x": x, "y": y, "z": z, "block_data": data}
                    for player in players:
                        server.send_client_socket(player, packet, "Forward")
            yield from positions

    def schedule(self, p, b, ticks, pending=0):
        b.ticks, b.pending = ticks, pending
        if ticks:
            self.timers[p] = b
        else:
            self.timers.pop(p, None)
        self.world.mark_chunk_dirty(p[0] // 16)
        self.world.invalidate_chunk_packet(p[0] // 16)

    def diode(self, p, b):
        d = OPPOSITE[b.facing]
        rear = step(p, d)
        main = self.signal(p, d)
        side = 0
        for s in ((d+1) % 4, (d+3) % 4, 4+p[2]):
            other = self.nodes.get(step(p, s))
            if other and (other.block_id in DIODES or b.block_id == "comparator"):
                side = max(side, emitted(other, OPPOSITE[s]))
        if b.block_id == "repeater":
            update(b, locked=bool(side))
            return b.power if side else (15 if main else 0)
        target = self.world.get_block(*rear)
        value = fullness(target)
        if rear in self.frames:
            value = self.frames[rear].analog
        if target.block_id == "detector_rail":
            value = next((fullness(cart) for cart in self.touching(rear)
                          if "minecart" in cart.entity_id and hasattr(cart, "inventory")), None)
        if value is None and main < 15 and conducts(target):
            far = step(rear, d)
            value = self.frames[far].analog if far in self.frames else fullness(self.world.get_block(*far))
        if value is not None:
            main = value
        return max(0, main-side) if b.inverted else main if main >= side else 0

    def expire(self, p, b):
        key = b.block_id
        if key in DIODES:
            target = self.diode(p, b)
            if key == "repeater" and not b.locked and b.pending:
                target = 15  # retain a pulse shorter than the selected delay
            update(b, power=target)
        elif key == "redstone_torch":
            powered = self.input(step(p, b.mount)) > 0
            if powered and b.power:
                b._off = [t for t in getattr(b, "_off", ()) if self.time-t <= 60] + [self.time]
                update(b, power=0, light_source=0)
                if len(b._off) >= 8:
                    sound(b, "random.fizz")
                    self.schedule(p, b, 160, -2)
            elif not powered:
                update(b, power=15, light_source=7)
        elif key == "redstone_lamp":
            if not self.input(p):
                update(b, light_source=0)
        elif key in MACHINES:
            b.dispense()
        elif key.endswith("_button"):
            if key != "stone_button" and self.touching(p, "arrow"):
                self.schedule(p, b, 30)
            else:
                update(b, power=0)
                sound(b, pitch=.5)
        elif key.endswith("_pressure_plate") or key in SENSORS:
            self.sense(p, b)
        elif key == "tripwire_hook":
            update(b, power=0)
        elif key == "redstone_ore":
            update(b, light_source=0)
            self.replace(p, b)
        self.dirty.add(p)

    def index_entities(self):
        self.entities.clear()
        if not self.sensors and not self.hoppers and not getattr(self.world, "hopper_carts", None):
            return
        for e in (*tuple(self.world.entities.values()), *tuple(self.world.server.players)):
            if getattr(e, "entity_id", None) == "item_frame":
                continue
            if e.world is not self.world or getattr(e, "removed", False) or getattr(getattr(e, "gamemode", None), "name_id", "") == "spectator":
                continue
            for x in range(math.floor(e.x), math.ceil(e.x+e.width)):
                for y in range(math.floor(e.y), math.ceil(e.y+e.height)):
                    p = (x, y, int(getattr(e, "z", 0)))
                    below = (x, y-1, p[2])
                    if (p in self.sensors or below in self.hoppers or p in self.hoppers
                            or e.entity_id == "item" and getattr(self.world, "hopper_carts", None)):
                        self.entities.setdefault(p, []).append(e)
                        if e.entity_id == "item" or "minecart" in e.entity_id:
                            if below in self.hoppers:
                                self.active_hoppers.add(below)
                            if p in self.hoppers:
                                self.active_hoppers.add(p)

    def touching(self, p, kind=None):
        return [e for e in self.entities.get(p, ()) if not getattr(e, "removed", False)
                and (not kind or e.entity_id == kind)]

    def sense(self, p, b):
        key = b.block_id
        if key.endswith("_button"):
            if not b.power and self.touching(p, "arrow"):
                b.on_right_click(None)
            return
        if key == "detector_rail":
            count = sum("minecart" in e.entity_id for e in self.touching(p))
        else:
            count = sum(e.y < p[1] + (.5 if key == "tripwire" else .25)
                        and (key != "stone_pressure_plate" or getattr(e, "receives_damage", False)
                             and "minecart" not in e.entity_id)
                        for e in self.touching(p))
        value = 15 if count else 0
        if "weighted" in key:
            value = min(15, math.ceil(count / (10 if key.startswith("heavy") else 1)))
        if update(b, power=value):
            sound(b, pitch=.6 if value else .5)
            self.dirty.add(p)
        if value:
            self.schedule(p, b, 10 if "weighted" in key or key == "tripwire" else 20)

    def daylight(self, p, b):
        if not self.world.attribute.HAS_SKY:
            return
        light = self.world.get_sky_light(*p[:2]) - skylight_subtracted(self.world)
        angle = (self.world.world_time / 24000 - .25) % 1
        angle += ((1 - math.cos(angle * math.pi)) / 2 - angle) / 3
        angle = angle * .8 + (.2 if angle > .5 else 0)
        value = 15-light if b.inverted else round(max(0, light) * math.cos(angle * math.tau))
        if update(b, power=max(0, min(15, value))):
            self.dirty.add(p)

    def hooks(self, p):
        for direction in (0, 2):
            q = p
            for _ in range(41):
                q = step(q, direction)
                other = self.nodes.get(q)
                if not other or other.block_id != "tripwire":
                    if other and other.block_id == "tripwire_hook" and other.mount == direction:
                        yield other
                    break

    def disarm(self, p):
        for hook in self.hooks(p):
            update(hook, attached=False, power=0)
            self.changed(hook)

    def tripwire(self, p, b):
        for hook in (b,) if b.block_id == "tripwire_hook" else self.hooks(p):
            q = position(hook)
            attached = powered = False
            for distance in range(1, 42):
                q = step(q, OPPOSITE[hook.mount])
                part = self.nodes.get(q)
                if not part or part.block_id != "tripwire":
                    attached = bool(distance > 1 and part and part.block_id == "tripwire_hook"
                                    and part.mount != hook.mount)
                    break
                powered |= bool(part.power)
            if hook.attached and not attached and not hook.ticks and self.world.is_position_loaded(*q):
                self.schedule(position(hook), hook, 10)
            if update(hook, attached=attached, power=15 if hook.ticks or attached and powered else 0):
                self.changed(hook)

    def evaluate(self, p, b):
        key = b.block_id
        if key.endswith("rail"):
            uphill = [d for d in (-1, 1) if self.world.get_block(
                p[0]+d, p[1]+1, p[2]).block_id.endswith("rail")
                and self.world.get_block(p[0]+d, p[1], p[2]).solid]
            update(b, mask=uphill[0] if len(uphill) == 1 else 0)
        if key in ("redstone_ore", "rail", "piston_head"):
            return
        if key in DIODES or key == "redstone_torch":
            if key == "redstone_torch":
                target = 0 if self.input(step(p, b.mount)) else 15
            else:
                target = self.diode(p, b)
            if not b.ticks and target != b.power:
                self.schedule(p, b, 2*b.delay, target)
            return
        if key == WIRE or key in SOURCES or key in SENSORS or key.endswith(("_button", "_pressure_plate")):
            return
        if isinstance(b, DoorBlock):
            other = b.get_counterpart()
            if other:
                powered = bool(self.input(p) or self.input(position(other)))
                if b.powered != powered:
                    for half in (b, other):
                        update(half, powered=powered, open=powered)
                    sound(b, "random.door_open" if powered else "random.door_close")
            return
        powered = bool(self.input(p, b.facing if key in PISTONS else None))
        if key in PISTONS or key in MACHINES:
            powered |= bool(self.input(step(p, 1), 3))
        if key == "redstone_lamp":
            if powered:
                if b.ticks:
                    self.schedule(p, b, 0)
                update(b, light_source=15)
            elif b.light_source and not b.ticks:
                self.schedule(p, b, 4)
        elif key == "tnt" and powered:
            b.prime()
        elif key in PISTONS and powered != b.extended:
            from src.server.redstone_piston import move
            move(self.world, p, b, powered)
        elif key in RAILS:
            self.rail(p, b)
        elif isinstance(b, Gate) and b.powered != powered:
            update(b, powered=powered, open=powered)
            sound(b, "random.door_open" if powered else "random.door_close")
        elif key == "hopper":
            if update(b, powered=powered) and not powered:
                self.active_hoppers.add(p)
        elif key in (*MACHINES, "note_block") and update(b, powered=powered) and powered:
            if key == "note_block":
                b.play()
            elif key in MACHINES and not b.ticks:
                self.schedule(p, b, 4)

    def rail(self, p, b):
        rails = {0: b}
        for sign in (-1, 1):
            y = p[1]
            for i in range(1, 17):
                x = p[0] + i*sign
                rail = None
                for height in (y, y+1, y-1):
                    candidate = self.nodes.get((x, height, p[2]))
                    if candidate and candidate.block_id.endswith("rail"):
                        rail, y = candidate, height
                        break
                if not rail or rail.block_id != b.block_id:
                    break
                rails[i*sign] = rail
        sources = [i for i, rail in rails.items() if self.input(position(rail))]
        for i, rail in rails.items():
            if abs(i) <= 8:
                update(rail, powered=any(abs(i-j) <= 8 for j in sources))

    def nearby(self, changed):
        area = set(changed)
        for _ in range(2):
            area.update(q for p in tuple(area) for q in around(p))
        return self.nodes.keys() & area

    def tick(self):
        self.time += 1
        # Generation workers publish whole chunks. Only the server tick mutates
        # the connectivity cache, including when the neighbour loads last.
        while not self.loaded.empty():
            chunk, circuits = self.loaded.get()
            if self.world.regions.get(chunk.x) is not chunk:
                continue
            for b in circuits:
                p = position(b)
                if self.world.get_block(*p) is b:
                    self.replace(p, b)
            for rx, edge in ((chunk.x-1, 15), (chunk.x+1, 0)):
                self.dirty.update(p for p in self.chunks.get(rx, ()) if p[0] % 16 == edge)
        self.index_entities()
        for p, b in tuple(self.timers.items()):
            b.ticks -= 1
            if b.ticks <= 0 and self.nodes.get(p) is b:
                self.timers.pop(p, None)
                self.expire(p, b)
        for p in self.entities.keys() & self.sensors:
            if p not in self.timers:
                self.sense(p, self.nodes[p])
        for p in self.detectors if self.time % 20 == 0 else self.detectors & self.dirty:
            self.daylight(p, self.nodes[p])
        if self.dirty:
            changed, self.dirty = self.dirty, set()
            affected = self.nearby(changed)
            for p in affected:
                b = self.nodes[p]
                if b.block_id in ("tripwire", "tripwire_hook"):
                    self.tripwire(p, b)
            if self.dirty:
                affected.update(self.nearby(self.dirty))
                self.dirty.clear()
            seeds = {p for p in affected if self.nodes[p].block_id == WIRE}
            if seeds:
                affected.update(self.nearby(self.solve(seeds)))
            for p in sorted(q for q in affected if self.nodes[q].block_id != WIRE):
                b = self.nodes.get(p)
                if b:
                    self.evaluate(p, b)
        # Empty and blocked hoppers sleep until a neighbouring container
        # changes, power is removed or a collectible enters the pickup area.
        for p in sorted(self.active_hoppers):
            self.active_hoppers.discard(p)
            hopper = self.nodes[p]
            hopper.transfer(self, p)
            if hopper.cooldown or (not hopper.powered and hopper.has_open_container()):
                self.active_hoppers.add(p)
