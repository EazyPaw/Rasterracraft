"""Finish the two layers of a stronghold room before mirroring and chunk slicing."""

BRICKS = ("stone_bricks", "cracked_stone_bricks", "mossy_stone_bricks")
CARVED = "chiseled_stone_bricks"
STAIRS = "stone_brick_stairs"


def finish_room(template, name, rng):
    width, height, depth = template["size"]
    palette = template["palette"].copy()
    blocks = template["blocks"].copy()
    last, roof = width - 1, height - 1
    mid = width // 2

    def tile(block, **state):
        entry = {"id": block}
        if state:
            entry["nbt"] = state
        if entry not in palette:
            palette.append(entry)
        return palette.index(entry)

    def put(x, y, block, z=0, **state):
        blocks[(x * height + y) * depth + z] = tile(block, **state)

    def pier(x, top):
        for y in range(1, top + 1):
            put(x, y, CARVED if y in (1, top) else "stone_bricks", 1)

    def sconce(x, y):
        put(x, y, "torch", facing="back")

    # Vanilla's 20% cracked and 30% mossy mix. Plain masonry also takes
    # the infested share until strongholds support silverfish.
    plain, cracked, mossy = map(tile, BRICKS)
    for i, index in enumerate(blocks):
        # Replace the template torches with supported foreground lights.
        if palette[index]["id"] == "torch":
            blocks[i] = plain if i % depth else tile("air")
        elif palette[index]["id"] in BRICKS:
            roll = rng.random()
            blocks[i] = cracked if roll < .2 else mossy if roll < .5 else plain

    # Spring the vault above the three-block openings. The inverted stairs
    # leave the passage clear even when adjacent pieces have different heights.
    for edge, inward in ((0, 1), (last, -1)):
        pier(edge, 3)
        for dx in range(1, min(roof - 3, 5)):
            x = edge + inward * dx
            base = min(roof - 1, 3 + dx)
            for y in range(base + 1, roof):
                put(x, y, "stone_bricks")
            put(x, base, STAIRS, facing=-inward, half="top")
            if base == roof - 1:
                break

    if name == "portal_room":
        left, level, _ = template["portal_origin"]
        for edge, inward in ((left, -1), (left + 4, 1)):
            for step in range(1, level):
                x = edge + inward * step
                y = level - step
                for below in range(1, y):
                    put(x, below, "stone_bricks")
                put(x, y, STAIRS, facing=-inward, half="bottom")
            put(edge, 1, CARVED)
            for offset in (2, 6):
                x = edge + inward * offset
                pier(x, 6)
                sconce(x, 4)
            for offset in (3, 4, 5):
                for y in (3, 4):
                    put(edge + inward * offset, y, "iron_bars", 1)
        # Central lancets above the five frames. Keep the original lava
        # trough sealed on both sides and the foreground aperture empty.
        for x in range(left, left + 5):
            distance = abs(x - mid)
            for y in range(5, 8 - distance):
                put(x, y, "iron_bars", 1)
            put(x, 8 - distance, CARVED if x == mid else "stone_bricks")
            for y in range(9 - distance, roof):
                put(x, y, "stone_bricks")

    elif name == "library":
        # Two stacked banks of shelves with walkable galleries and a
        # central opening for the suspended fence chandelier.
        for x in range(2, last - 1):
            for y in range(1, roof):
                if abs(x - mid) <= 2:
                    if 2 <= y <= 8:
                        put(x, y, "stone_bricks", 1)
                elif x % 4 == 1 or y in (5, 9):
                    put(x, y, "oak_planks", 1)
                else:
                    put(x, y, "bookshelf", 1)
            if abs(x - mid) >= 4:
                put(x, 5, "oak_planks")
        for x in (6, last - 6):
            for y in range(1, 7):
                put(x, y, "ladder")
        for x in (5, last - 5):
            sconce(x, 3)
            sconce(x, 7)
        for y in range(7, roof):
            put(mid, y, "oak_fence")
        for x in range(mid - 1, mid + 2):
            put(x, 6, "oak_fence")
        for x in (mid - 1, mid + 1):
            sconce(x, 7)

    elif name == "prison":
        for x in range(2, last - 1):
            if x % 4 == 0:
                pier(x, 4)
                sconce(x, 3)
            else:
                for y in range(1, 4):
                    put(x, y, "iron_bars", 1)
                put(x, 4, "stone_bricks")

    elif name == "crossing":
        timber = rng.choice((True, False))
        for x in (3, mid, last - 3):
            for y in range(2, 6):
                put(x, y, "oak_planks" if timber else "cobblestone_wall", 1)
            if x != mid:
                sconce(x - 1, 3)
        for x in range(3, last - 2):
            put(x, 5, "oak_planks" if timber else "stone_bricks")
        put(mid, 4, CARVED)

    else:
        # Short passages, the entrance hall and the sealed end chamber.
        for x in (2, last - 2):
            pier(x, 4)
            sconce(x, 3)
        if name == "start":
            for x in range(3, last - 2):
                y = 6 - abs(mid - x) // 2
                put(x, y, CARVED if x == mid else "stone_bricks")
                put(x, y - 1, "iron_bars", 1)
        elif name == "end":
            pier(mid, 4)
            put(mid, 3, CARVED, 1)
        elif rng.choice((True, False)):
            for x in range(mid - 1, mid + 2):
                put(x, 4, "iron_bars", 1)

    return dict(template, palette=palette, blocks=blocks)
