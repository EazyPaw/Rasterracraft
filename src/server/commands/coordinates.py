"""Translate Java-style coordinates into PyCraft's side view."""

import math
import re

_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)")


def number(token):
    if not _NUMBER.fullmatch(token):
        raise ValueError(f"Invalid number: {token}")
    value = float(token)
    if not math.isfinite(value):
        raise ValueError(f"Invalid number: {token}")
    return value


def parse_axis(token, reference=0):
    if token.startswith(("~", "^")):
        return reference + (number(token[1:]) if len(token) > 1 else 0)
    return number(token)


def is_coordinate(token):
    try:
        parse_axis(token)
        return True
    except ValueError:
        return False


def resolve_position(tokens, source, *, layered=False, block=False):
    """Resolve X/Y with optional depth, flooring block positions at the end."""
    if len(tokens) not in (2, 3):
        raise ValueError("Expected x y [z]")
    if any(token.startswith("^") for token in tokens):
        if not all(token.startswith("^") for token in tokens):
            raise ValueError("Local coordinates (^) cannot mix with world coordinates")
        # Java's left component lies along the axis perpendicular to the
        # gameplay plane. In the two-component shorthand use up and forward.
        left, up, forward = (
            tuple(parse_axis(token) for token in tokens)
            if len(tokens) == 3 else (0, *(parse_axis(token) for token in tokens))
        )
        pitch = math.radians(source.look_angle)
        facing = 1 if source.facing == 1 else -1
        x = source.x + facing * (forward * math.cos(pitch) - up * math.sin(pitch))
        y = source.y + forward * math.sin(pitch) + up * math.cos(pitch)
        z = source.z + facing * left if layered else source.z
    else:
        x, y = (parse_axis(token, ref) for token, ref in zip(tokens, (source.x, source.y)))
        z = parse_axis(tokens[2], source.z) if layered and len(tokens) == 3 else source.z
    if not all(math.isfinite(value) for value in (x, y, z)) or abs(x) > 30_000_000:
        raise ValueError("Position is outside the world")
    if layered and (not float(z).is_integer() or z not in (0, 1)):
        raise ValueError("z must be foreground 0 or background 1")
    if block:
        return math.floor(x), math.floor(y), int(z)
    return x, y, int(z)
