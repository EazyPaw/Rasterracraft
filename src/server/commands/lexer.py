"""Tokenize command input without splitting selectors, block states or SNBT."""

from dataclasses import dataclass

_PAIRS = {"[": "]", "{": "}", "(": ")"}


@dataclass(frozen=True)
class Token:
    text: str
    start: int
    end: int
    closed: bool = True


def split_top_level(text, separator=None):
    """Split on whitespace or a delimiter outside balanced groups and quotes."""
    start = 0
    quote = None
    stack = []
    escaped = False
    for index, char in enumerate(text):
        if quote:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
        elif char in ('"', "'") and (stack or index == start):
            quote = char
        elif char in _PAIRS:
            stack.append(_PAIRS[char])
        elif stack and char == stack[-1]:
            stack.pop()
        elif not stack and (char.isspace() if separator is None else char == separator):
            if index > start or separator is not None:
                yield Token(text[start:index], start, index)
            start = index + 1
    if len(text) > start or separator is not None:
        yield Token(text[start:], start, len(text), not (quote or stack))


def unquote(value):
    if len(value) >= 2 and value[0] in ('"', "'") and value[-1] == value[0]:
        quote = value[0]
        return value[1:-1].replace("\\" + quote, quote).replace("\\\\", "\\")
    return value
