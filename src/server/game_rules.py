"""Minecraft 1.8.9 compatible world game rules."""

from __future__ import annotations

from collections.abc import Mapping


DEFAULT_GAME_RULES: dict[str, str] = {
    "doFireTick": "true",
    "mobGriefing": "true",
    "keepInventory": "false",
    "doMobSpawning": "true",
    "doMobLoot": "true",
    "doTileDrops": "true",
    "doEntityDrops": "true",
    "commandBlockOutput": "true",
    "naturalRegeneration": "true",
    "doDaylightCycle": "true",
    "logAdminCommands": "true",
    "showDeathMessages": "true",
    "randomTickSpeed": "3",
    "sendCommandFeedback": "true",
    "reducedDebugInfo": "false",
    "wallJumpMax": "1",
}

_BOOLEAN_RULES = {
    key for key, value in DEFAULT_GAME_RULES.items() if value in {"true", "false"}
}


class GameRules:
    """Mutable, serializable game-rule table matching the 1.8.9 API."""

    def __init__(self, values: Mapping[str, object] | None = None) -> None:
        self._values = dict(DEFAULT_GAME_RULES)
        if isinstance(values, Mapping):
            for key, value in values.items():
                if isinstance(key, str) and isinstance(value, str):
                    self._values[key] = value

    def keys(self) -> tuple[str, ...]:
        return tuple(sorted(self._values))

    def has(self, name: str) -> bool:
        return str(name) in self._values

    def get_string(self, name: str) -> str:
        return self._values.get(str(name), "")

    def get_boolean(self, name: str) -> bool:
        return self.get_string(name).lower() == "true"

    def get_int(self, name: str) -> int:
        value = self.get_string(name)
        digits = value[1:] if value.startswith(("+", "-")) else value
        significant = digits.lstrip("0")
        if digits.isdecimal() and len(significant) <= 10:
            number = int(significant or "0")
            if value.startswith("-"):
                number = -number
            if -(1 << 31) <= number < (1 << 31):
                return number
        return int(self.get_boolean(name))

    def set_or_create(self, name: str, value: str) -> None:
        name = str(name)
        value = str(value)
        if name in _BOOLEAN_RULES and value not in {"true", "false"}:
            raise ValueError(f"Invalid boolean value: {value}")
        if name == "wallJumpMax":
            try:
                limit = int(value)
                if 0 <= limit < 2**31:
                    self._values[name] = str(limit)
                    return
            except ValueError:
                pass
            raise ValueError("wallJumpMax must be an integer between 0 and 2147483647")
        self._values[name] = value

    def to_dict(self) -> dict[str, str]:
        return dict(self._values)


def game_rule_enabled(world, name: str, *, legacy_attribute: str | None = None) -> bool:
    if legacy_attribute is not None and getattr(world, legacy_attribute, True) is False:
        return False
    rules = getattr(world, "game_rules", None)
    return rules.get_boolean(name) if rules is not None else DEFAULT_GAME_RULES[name] == "true"
