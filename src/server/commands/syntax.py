"""Small declarative grammar for dispatch, highlighting, and cursor-aware completion."""

from dataclasses import dataclass
from functools import lru_cache
import re

from .coordinates import is_coordinate, number
from .lexer import Token, split_top_level

PALETTE = ((85, 255, 255), (255, 255, 85), (85, 255, 85), (255, 85, 255), (255, 170, 0))
ERROR = (255, 85, 85)
_LITERAL = (170, 170, 170)
_POSITIONS = {"pos": 3, "pos2": 2, "block_pos": 3, "block_pos2": 2}
_GREEDY = {"text", "command", "chain"}


@dataclass(frozen=True)
class Argument:
    name: str
    optional: bool = False

    @property
    def typed(self):
        return self.name.startswith("<")

    @property
    def kind(self):
        return self.name[1:-1] if self.typed else "literal"

    @property
    def count(self):
        return _POSITIONS.get(self.kind, 1)

    def accepts(self, text):
        kind = self.kind
        if not self.typed:
            return text in self.name.split("|")
        if kind in _POSITIONS:
            return is_coordinate(text)
        if kind == "integer":
            return bool(re.fullmatch(r"[+-]?[0-9]+", text))
        if kind in ("number", "rotation"):
            try:
                number(text)
            except ValueError:
                return kind == "rotation" and text.startswith("~") and is_coordinate(text)
        if kind == "time":
            try:
                number(text[:-1] if text[-1:] in ("t", "s", "d") else text)
            except ValueError:
                return False
        if kind in ("target", "players"):
            return not text.startswith(("~", "^"))
        if kind in ("block", "item", "entity"):
            return not is_coordinate(text) and not text.startswith("{")
        if kind == "nbt":
            return text.startswith("{") and text.endswith("}")
        return bool(text)


@lru_cache(maxsize=256)
def grammar(pattern):
    return tuple(Argument(word.removesuffix("?"), word.endswith("?")) for word in pattern.split())


def arguments(patterns, tokens, raw=None):
    """Return the first full match, keeping positions grouped and text intact."""
    if patterns is None:
        return tuple(token.text for token in tokens)
    for pattern in patterns:
        offset = 0
        values = []
        for arg in grammar(pattern):
            if offset == len(tokens):
                if arg.optional:
                    return tuple(values)
                break
            if arg.kind in _GREEDY:
                begin = tokens[offset].start
                values.append(raw[begin:].rstrip() if raw is not None else " ".join(t.text for t in tokens[offset:]))
                offset = len(tokens)
                continue
            group = tokens[offset:offset + arg.count]
            if len(group) != arg.count or not all(token.closed and arg.accepts(token.text) for token in group):
                break
            values.append(tuple(token.text for token in group) if arg.count > 1 else group[0].text)
            offset += arg.count
        else:
            if offset == len(tokens):
                return tuple(values)
    return None


def inspect_command(text, cursor, visible, definitions, propose):
    """Return replacement ranges and colored spans for a slash-prefixed line."""
    tokens = list(split_top_level(text))
    if not tokens or not tokens[0].text.startswith("/"):
        return [], []
    root = tokens[0]
    tokens[0] = Token(root.text[1:], root.start + 1, root.end, root.closed)
    before = [token for token in tokens if token.end < cursor]
    active = next((token for token in tokens if token.start <= cursor <= token.end and token not in before), None)
    if active is None:
        active = Token("", cursor, cursor)
    prefix = text[active.start:cursor]

    def complete(done, chain=False, depth=0):
        if depth > 24:
            return []
        if not chain and not done:
            return visible
        name = "execute" if chain else done[0].text.removeprefix("/").casefold()
        if name not in visible:
            return []
        remaining = done if chain else done[1:]
        suggestions = []
        for pattern in definitions[name].patterns or ():
            offset = 0
            for arg in grammar(pattern):
                if arg.kind in _GREEDY:
                    if arg.kind != "text":
                        suggestions.extend(complete(remaining[offset:], arg.kind == "chain", depth + 1))
                    break
                group = remaining[offset:offset + arg.count]
                if not all(token.closed and arg.accepts(token.text) for token in group):
                    break
                if len(group) < arg.count:
                    if not arg.typed:
                        suggestions.extend(arg.name.split("|"))
                    else:
                        suggestions.extend(propose(arg.kind, prefix, tuple(token.text for token in group)))
                    break
                offset += arg.count
        return suggestions

    def highlight(part, chain=False, depth=0, color_index=0):
        if not part or depth > 24:
            return []
        name = "execute" if chain else part[0].text.removeprefix("/").casefold()
        if name not in visible:
            return [(part[0].start, part[-1].end, ERROR)]
        remaining = part if chain else part[1:]
        best = []
        best_rank = (-1, -1)
        for pattern in definitions[name].patterns or ():
            spans = []
            offset = 0
            index = color_index
            for arg in grammar(pattern):
                if offset >= len(remaining):
                    break
                group = remaining[offset:offset + arg.count]
                if arg.kind in _GREEDY:
                    tail = remaining[offset:]
                    if arg.kind == "text":
                        spans.append((tail[0].start, tail[-1].end, PALETTE[index % len(PALETTE)]))
                    else:
                        spans.extend(highlight(tail, arg.kind == "chain", depth + 1, index))
                    offset = len(remaining)
                    break
                accepted = 0
                for token in group:
                    if not (arg.accepts(token.text) or
                            (token is remaining[-1] and not token.closed and arg.typed)):
                        break
                    accepted += 1
                if accepted:
                    color = PALETTE[index % len(PALETTE)] if arg.typed else _LITERAL
                    spans.append((group[0].start, group[accepted - 1].end, color))
                    index += int(arg.typed)
                offset += accepted
                if accepted < arg.count:
                    break
            # On ties prefer the first declared pattern, as dispatch does.
            rank = (offset, int(arguments((pattern,), remaining) is not None))
            if rank > best_rank:
                best_rank, best = rank, spans
        if 0 <= best_rank[0] < len(remaining):
            best.append((remaining[best_rank[0]].start, remaining[-1].end, ERROR))
        if not chain:
            best.insert(0, (part[0].start, part[0].end, _LITERAL))
        return best

    values = complete(before)
    if prefix.startswith("/"):
        values = ("/" + value for value in values)
    lower = prefix.casefold()
    matches = dict.fromkeys(value for value in values
                            if value.casefold().startswith(lower) and value != active.text)
    return [[active.start, active.end, value] for value in list(matches)[:40]], highlight(tokens)
