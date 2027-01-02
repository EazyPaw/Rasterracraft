"""Decode textual command values and Minecraft-style text components."""

import json
import re

from src.server.text import Text, TextColor, parse_solid_text_color

from .lexer import split_top_level, unquote

_NUMERIC = re.compile(r"([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)([bBsSlLfFdD]?)")


def parse_value(raw, depth=0):
    if depth > 24:
        raise ValueError("Data is nested too deeply")
    raw = raw.strip()
    if not raw:
        raise ValueError("Missing data value")
    if raw[0] in '"\'':
        if raw[-1] != raw[0] or len(raw) == 1:
            raise ValueError("Unclosed quoted value")
        return unquote(raw)
    if raw.startswith(("{", "[")):
        is_mapping = raw[0] == "{"
        if not raw.endswith("}" if is_mapping else "]"):
            raise ValueError("Unclosed data value")
        inner = raw[1:-1].strip()
        result = {} if is_mapping else []
        if not inner:
            return result
        if not is_mapping and inner[:2] in ("B;", "I;", "L;"):
            inner = inner[2:]
        for part in split_top_level(inner, ","):
            if not part.closed:
                raise ValueError("Unclosed data value")
            if is_mapping:
                key = next(split_top_level(part.text, ":"))
                name = unquote(key.text.strip())
                if not name or key.end == len(part.text):
                    raise ValueError("Data compound requires key:value entries")
                result[name] = parse_value(part.text[key.end + 1:], depth + 1)
            else:
                result.append(parse_value(part.text, depth + 1))
        return result
    if raw.casefold() in {"true", "false"}:
        return raw.casefold() == "true"
    numeric = _NUMERIC.fullmatch(raw)
    if numeric:
        digits, suffix = numeric.groups()
        return float(digits) if suffix.lower() in ("f", "d") or any(c in digits for c in ".eE") else int(digits)
    return raw


def parse_compound(raw):
    try:
        value = json.loads(raw)
    except (ValueError, RecursionError):
        value = parse_value(raw)
    if not isinstance(value, dict):
        raise ValueError("Expected a data compound")
    return value


def parse_component(raw, executor, *, allow_plain=False):
    """Convert plain or structured chat components to the game's Text format."""
    if allow_plain and not raw.startswith(("{", "[", '"', "'")):
        return Text(raw)
    try:
        value = json.loads(raw)
    except (ValueError, RecursionError):
        value = parse_value(raw)
    result = Text([])

    def append(value, color=TextColor.WHITE, bold=False, depth=0):
        if depth > 24 or len(result.text) >= 128:
            raise ValueError("Text component is too complex")
        if isinstance(value, list):
            for item in value:
                append(item, color, bold, depth + 1)
        elif isinstance(value, dict):
            color = value.get("color", color)
            if isinstance(color, str):
                color = TextColor.WHITE if color == "reset" else TextColor.__members__.get(color.upper(), color)
            color = parse_solid_text_color(color)
            bold = bool(value.get("bold", bold))
            if "selector" in value:
                selected = executor.target_selector(str(value["selector"])) or ()
                append(", ".join(str(getattr(entity, "name", entity.entity_id)) for entity in selected),
                       color, bold, depth + 1)
            elif "text" in value:
                append(value["text"], color, bold, depth + 1)
            elif "translate" in value:
                append(value.get("fallback", value["translate"]), color, bold, depth + 1)
                for item in value.get("with", []):
                    append(" ", color, bold, depth + 1)
                    append(item, color, bold, depth + 1)
            extras = value.get("extra", ())
            if not isinstance(extras, (list, tuple)):
                raise ValueError("Text component extra must be a list")
            for extra in extras:
                append(extra, color, bold, depth + 1)
        elif isinstance(value, (str, int, float, bool)):
            result.append(Text(str(value), color, bold))
        else:
            raise ValueError("Invalid text component")

    append(value)
    return result
