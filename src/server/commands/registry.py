"""Command registration shared by dispatch, help and the suggestion engine."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Command:
    handler: object
    patterns: tuple[str, ...] | None
    operator: bool
    query: bool


COMMANDS: dict[str, Command] = {}


def register_command(name, *patterns, aliases=(), operator=False, query=False):
    """Register a handler and its argument patterns, including any aliases.

    A pattern contains literal words, alternatives separated by |, and typed
    arguments in angle brackets. A final ? allows the remaining suffix to end
    before that element. Use separate patterns for alternatives with different
    argument counts. Omitting patterns leaves an extension's arguments opaque.
    """
    def register(handler):
        definition = Command(handler, patterns or None, operator, query)
        for token in (name, *aliases):
            token = token.strip().lower()
            if not token or token in COMMANDS:
                raise ValueError(f"Invalid or duplicate command name: {token}")
            COMMANDS[token] = definition
        return handler

    return register
