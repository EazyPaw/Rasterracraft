"""Entity selectors evaluated against authoritative player and world state."""

from collections import Counter
import math
import random
import re
from contextlib import nullcontext

from src.server.entity_registry import get_entity_type, get_entity_types

from .components import parse_compound
from .coordinates import number
from .lexer import split_top_level, unquote
from .source import look_elevation

SELECTORS = ("@s", "@a", "@e", "@p", "@r", "@n")
SORTS = ("nearest", "furthest", "random", "arbitrary")
OPTIONS = (
    "x", "y", "z", "dx", "dy", "dz", "distance", "limit", "sort",
    "type", "name", "gamemode", "level", "x_rotation", "y_rotation", "tag", "nbt",
)
_REPEATABLE = {"type", "name", "gamemode", "tag", "nbt"}
_UUID = re.compile(r"[a-fA-F0-9]{8}(?:-?[a-fA-F0-9]{4}-?[a-fA-F0-9]{4}-?[a-fA-F0-9]{4}-?[a-fA-F0-9]{12})?")


def entity_snapshot(world):
    with getattr(world, "_entities_lock", nullcontext()):
        return tuple(world.entities.values())


def parse_range(value, *, nonnegative=False, integer=False):
    convert = int if integer else number
    if ".." in value:
        minimum, maximum = value.split("..", 1)
        low = convert(minimum) if minimum else None
        high = convert(maximum) if maximum else None
    else:
        low = high = convert(value)
    if ((low is None and high is None) or (low is not None and high is not None and low > high)
            or (nonnegative and any(bound is not None and bound < 0 for bound in (low, high)))):
        raise ValueError(f"Invalid selector range: {value}")
    return lambda n: (low is None or n >= low) and (high is None or n <= high)


def selector_options(token):
    if token[:2] not in SELECTORS:
        raise ValueError(f"Unknown selector: {token}")
    if len(token) == 2:
        return []
    if token[2] != "[" or not token.endswith("]"):
        raise ValueError(f"Unclosed or invalid selector: {token}")
    body = token[3:-1].strip()
    if not body:
        return []
    options = []
    counts = Counter()
    positives = set()
    for part in split_top_level(body, ","):
        key, equal, value = part.text.partition("=")
        key, value = key.strip(), value.strip()
        if not equal or key not in OPTIONS or not part.closed:
            raise ValueError(f"Invalid selector option: {part.text}")
        inverse = key in _REPEATABLE and value.startswith("!")
        value = unquote(value[1:].strip() if inverse else value)
        if counts[key] and (key not in _REPEATABLE or (not inverse and key in positives and key not in {"tag", "nbt"})):
            raise ValueError(f"Duplicate selector option: {key}")
        counts[key] += 1
        if not inverse:
            positives.add(key)
        options.append((key, value, inverse))
    return options



def _contains(actual, expected):
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(key in actual and _contains(actual[key], value)
                                                for key, value in expected.items())
    if isinstance(expected, list):
        return isinstance(actual, (tuple, list)) and (
            all(any(_contains(value, wanted) for value in actual) for wanted in expected)
            if expected else not actual
        )
    return actual == expected


def _entity_data(entity):
    data = entity.to_save_data()
    data.update({
        "Health": entity.health,
        "Tags": sorted(entity.command_tags),
        "Pos": (entity.x, entity.y, getattr(entity, "z", 0)),
        "NoAI": entity.no_ai,
        "Silent": entity.silent,
        "PersistenceRequired": entity.persistence_required,
    })
    if hasattr(entity, "name"):
        data["CustomName"] = entity.name
    return data


def _named(entity, value):
    name = str(getattr(entity, "name", entity.entity_id))
    return name.casefold() == value.casefold() if entity.entity_id == "player" else name == value


def select_targets(server, token, source):
    players = tuple(player for player in server.players if not getattr(player, "removed", False))
    if not token.startswith("@"):
        query = unquote(token).casefold()
        uuid = _UUID.fullmatch(query)
        def matches(entity):
            if uuid and (query == str(entity.uuid).casefold()
                         or query == entity.uuid.hex or query == entity.uuid.hex[:8]):
                return True
            return query in {str(entity).casefold(), str(getattr(entity, "name", "")).casefold()} and bool(query)
        for player in players:
            if matches(player):
                return [player]
        for world in server.worlds.values():
            for entity in entity_snapshot(world):
                if not entity.removed and matches(entity):
                    return [entity]
        return None

    options = selector_options(token)
    selector = token[:2]
    order = {"@p": "nearest", "@n": "nearest", "@r": "random"}.get(selector, "arbitrary")
    limit = 1 if selector in ("@p", "@n", "@r", "@s") else None
    spatial = selector in {"@p", "@n"}
    origin = {axis: getattr(source, axis) for axis in "xyz"}
    delta = {}
    predicates = []
    distance = None

    for key, value, inverse in options:
        if key in origin:
            origin[key] = number(value)
            spatial = True
        elif key in {"dx", "dy", "dz"}:
            delta[key[1]] = number(value)
            spatial = True
        elif key == "distance":
            distance = parse_range(value, nonnegative=True)
            spatial = True
        elif key == "sort":
            if selector == "@s" or value not in SORTS:
                raise ValueError(f"Invalid selector sort: {value}")
            order = value
        elif key == "limit":
            limit = int(value)
            if selector == "@s" or limit < 1:
                raise ValueError("Selector limit must be positive and cannot be used with @s")
        elif key == "type":
            value = value.removeprefix("minecraft:")
            entity_type = get_entity_type(value) if value != "player" else None
            if entity_type is None and value != "player":
                raise ValueError(f"Unknown entity type: {value}")
            predicates.append((lambda e, t=entity_type, v=value: isinstance(e, t) if t else e.entity_id == v, inverse))
        elif key == "name":
            predicates.append((lambda e, v=value: _named(e, v), inverse))
        elif key == "gamemode":
            if value not in ("survival", "creative", "spectator"):
                raise ValueError(f"Unknown gamemode: {value}")
            predicates.append((lambda e, v=value: getattr(getattr(e, "gamemode", None), "name_id", None) == v, inverse))
            predicates.append((lambda e: e.entity_id == "player", False))
        elif key == "level":
            match = parse_range(value, nonnegative=True, integer=True)
            predicates.append((lambda e, match=match: hasattr(e, "experience_level") and match(e.experience_level), False))
        elif key in {"x_rotation", "y_rotation"}:
            match = parse_range(value)
            if key == "x_rotation":
                predicates.append((lambda e, match=match: match(-look_elevation(e)), False))
            else:
                predicates.append((lambda e, match=match: match(-90 if getattr(e, "facing", 1) == 1 else 90), False))
        elif key == "nbt":
            expected = parse_compound(value)
            predicates.append((lambda e, expected=expected: _contains(_entity_data(e), expected), inverse))
        elif key == "tag":
            predicates.append((lambda e, v=value: v in getattr(e, "command_tags", ()) if v else not getattr(e, "command_tags", ()), inverse))

    spatial = spatial or order in ("nearest", "furthest")

    def distance_from_origin(entity):
        return math.dist(tuple(origin.values()), (entity.x, entity.y, getattr(entity, "z", 0)))

    def in_box(entity):
        for axis, extent in (("x", entity.width), ("y", entity.height), ("z", 1)):
            start = origin[axis]
            end = start + delta.get(axis, 0)
            entity_start = getattr(entity, axis, 0)
            if entity_start >= max(start, end) + 1 or entity_start + extent <= min(start, end):
                return False
        return True

    if selector == "@s":
        candidates = (source.entity,) if source.entity is not None else ()
    elif selector in ("@e", "@n"):
        worlds = (source.world,) if spatial else tuple(server.worlds.values())
        candidates = (*players, *(e for world in worlds if world is not None for e in entity_snapshot(world)))
    else:
        candidates = players
    result = []
    seen = set()
    for entity in candidates:
        if (entity.uuid in seen or getattr(entity, "removed", False)
                or (spatial and entity.world is not source.world)
                or (selector in ("@e", "@n") and getattr(entity, "health", 1) <= 0)
                or (delta and not in_box(entity))
                or (distance is not None and not distance(distance_from_origin(entity)))
                or not all(bool(predicate(entity)) != inverse for predicate, inverse in predicates)):
            continue
        result.append(entity)
        seen.add(entity.uuid)
    if order == "random":
        random.shuffle(result)
    elif order in ("nearest", "furthest"):
        result.sort(key=distance_from_origin, reverse=order == "furthest")
    return result[:limit]


def selector_suggestions(prefix, players, hovered, *, players_only=False):
    selectors = ("@s", "@a", "@p", "@r") if players_only else SELECTORS
    if not prefix.startswith("@"):
        values = [player.name for player in players]
        if hovered is not None and (not players_only or hovered.entity_id == "player"):
            values.insert(0, str(hovered.uuid))
        return (*values, *selectors)
    if "[" not in prefix:
        return (*selectors, *(selector + "[" for selector in selectors))
    selector, _, body = prefix.partition("[")
    if selector not in selectors or body.endswith("]"):
        return ()
    parts = list(split_top_level(body, ","))
    last = parts[-1]
    before = selector + "[" + body[:last.start]
    leading = last.text[:len(last.text) - len(last.text.lstrip())]
    before += leading
    key, equals, value = last.text.strip().partition("=")
    if not equals:
        used = {part.text.partition("=")[0].strip() for part in parts[:-1]}
        return tuple(before + option + "=" for option in OPTIONS if option not in used or option in _REPEATABLE)
    inverse = value.startswith("!")
    bare_value = value.removeprefix("!")
    values = {
        "sort": SORTS, "type": ("player", *get_entity_types(summonable_only=False)),
        "gamemode": ("survival", "creative", "spectator"),
        "name": tuple(player.name for player in players),
        "tag": tuple(sorted({tag for entity in (*players, hovered) if entity is not None
                             for tag in getattr(entity, "command_tags", ())})),
    }.get(key, ())
    if key == "type" and ":" in bare_value:
        values = tuple(value if ":" in value else f"minecraft:{value}" for value in values)
    stem = before + key + "=" + ("!" if inverse else "")
    choices = [stem + str(option) + ending for option in values for ending in ("]", ",")]
    if not values and bare_value and last.closed:
        choices.extend((stem + bare_value + "]", stem + bare_value + ","))
    return tuple(choices)
