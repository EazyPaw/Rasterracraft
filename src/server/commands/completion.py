"""Resolve argument suggestions from the registries and the player's view."""

from functools import lru_cache
import math

from src.server.attributes import ATTRIBUTE_REGISTRY
from src.server.biome import BIOME_PROFILES
from src.server.blocks import get_registered_block_ids
from src.server.enchantments import get_registered_enchantments
from src.server.entity_registry import get_entity_types
from src.server.game_rules import DEFAULT_GAME_RULES
from src.server.materials import get_registered_material_ids
from src.server.particles import get_registered_particle_ids
from src.server.status_effects import STATUS_EFFECTS
from src.server.structure import list_structures
from src.server.targeting import pick_hovered_block

from .presentation import sound_ids
from .selectors import entity_snapshot, selector_suggestions
from .syntax import inspect_command


def cursor_targets(player, cursor, fore_place, players):
    try:
        x, y = map(float, cursor)
    except (ValueError, TypeError, OverflowError):
        return None, None
    if not all(map(math.isfinite, (x, y))):
        return None, None
    world = player.world
    col, row = math.floor(x), math.floor(y)
    block = None
    if col // 16 not in player.client_loaded_regions or not world.is_chunk_loaded(col // 16):
        return None, None
    if 0 <= row < world.attribute.MAX_BUILD_HEIGHT:
        picked = pick_hovered_block(world, (x, y), fore_place is True)
        block = col, row, picked[1] if picked else int(fore_place is not True)

    def contains(entity):
        return (entity is not player and entity.world is world and not entity.removed
                and entity.health > 0 and getattr(entity, "z", 0) == getattr(player, "z", 0)
                and entity.x <= x <= entity.x + entity.width and entity.y <= y <= entity.y + entity.height)

    hovered = min(
        (entity for entity in (*players, *entity_snapshot(world)) if contains(entity)),
        key=lambda entity: math.hypot(x - entity.x - entity.width / 2, y - entity.y - entity.height / 2),
        default=None,
    )
    return block, hovered


def command_suggestions(executor, player, text, cursor, view=None, fore_place=False):
    players = tuple(executor.server.players)
    root = text[1:].split(None, 1)
    # On plain chat and command-name completion no world picking is needed.
    block, hovered = cursor_targets(player, view, fore_place, players) if root and any(char.isspace() for char in text) and view else (None, None)
    world = player.world

    @lru_cache(maxsize=64)
    def propose(kind, prefix, group):
        if kind in ("target", "players"):
            return selector_suggestions(prefix, players, hovered, players_only=kind == "players")
        if kind in ("pos", "pos2", "block_pos", "block_pos2"):
            count = 2 if kind.endswith("2") else 3
            index = len(group)
            values = []
            if block is not None and not any(token.startswith(("~", "^")) for token in group):
                values.append(" ".join(map(str, block[index:count])))
            if not group or all(token.startswith("~") for token in group):
                values.append(" ".join(["~"] * (count - index)))
            if not group or all(token.startswith("^") for token in group):
                values.append(" ".join(["^"] * (count - index)))
            return (*values, "~", "^") if not group else values
        if kind in ("block", "item", "entity", "attribute", "effect", "particle", "enchant", "biome", "dimension", "sound"):
            ids = {
                "block": get_registered_block_ids,
                "item": get_registered_material_ids,
                "entity": get_entity_types,
                "attribute": lambda: ATTRIBUTE_REGISTRY,
                "effect": lambda: STATUS_EFFECTS,
                "particle": get_registered_particle_ids,
                "enchant": lambda: (entry.id for entry in get_registered_enchantments()),
                "biome": lambda: BIOME_PROFILES,
                "sound": sound_ids,
                "dimension": lambda: tuple(dict.fromkeys(
                    {"nether": "the_nether", "end": "the_end"}.get(name, name)
                    for name in executor.server.worlds
                )),
            }[kind]()
            if ":" in prefix:
                return tuple(value if ":" in value else f"minecraft:{value}" for value in sorted(ids))
            return tuple(value.removeprefix("minecraft:") for value in sorted(ids))
        if kind == "slot":
            return ("weapon.mainhand", "weapon.offhand", "armor.head", "armor.chest", "armor.legs", "armor.feet",
                    *(f"hotbar.{i}" for i in range(9)), *(f"inventory.{i}" for i in range(27)))
        if kind == "damage":
            from src.server.damange_type import DamageType
            return tuple(entry.__name__.lower() for entry in DamageType.__subclasses__())
        if kind == "structure_file":
            return list_structures()
        if kind == "rule":
            return getattr(world, "game_rules", DEFAULT_GAME_RULES).keys()
        if kind == "registered":
            return executor.available_commands(player)
        if kind == "structure":
            return ("desert_pyramid", "fortress", "monument", "stronghold", "village")
        return ()

    return inspect_command(text, cursor, executor.available_commands(player), executor.definitions(), propose)
