"""Built-in server blocks and the block registry."""

from importlib import import_module as _import_module
import math
import os
from pkgutil import iter_modules as _iter_modules
import random

from pygame import Surface

import src.server.materials as materials
from src.server.biome import get_biome_by_id, get_precipitation_type
from src.server.damange_type import IN_FIRE

# Preserve the names previously exported by src.server.blocks.
from src.server.block_class import *
from src.server.block_collision import CollisionBox, EMPTY, HALF_BOTTOM, HALF_TOP
from src.server.materials import (
    CARROT as CARROT_ITEM,
    COBBLESTONE as COBBLESTONE_ITEM,
    POISONOUS_POTATO as POISONOUS_POTATO_ITEM,
    POTATO as POTATO_ITEM,
    WHEAT as WHEAT_ITEM,
    WHEAT_SEEDS as WHEAT_SEEDS_ITEM,
)
from src.server.tags import BlockTag
from src.server.utils import client_method, server_method
from src.server.inventory import Inventory, restore_inventory, serialize_inventory
from src.server.brewing import BREW_TICKS, POTION_ITEMS, PotionContents, can_place_brewing_item
from src.server.workstations import WorkstationBlockMixin


_BLOCK_REGISTRY: dict[str, type[Block]] = {}


def register_block(cls=None, /, *, key=None, namespace=None):
    """Register a block class by its ``block_id``.

    Used as ``@register_block`` in the same way materials and entities are
    registered. Duplicate IDs fail immediately during module import instead
    of silently replacing a class in a lazy subclass scan.
    """
    if cls is None:
        return lambda block_cls: register_block(block_cls, key=key, namespace=namespace)

    from src.mods.effects import register_value, registration_context

    ctx = registration_context(cls)
    block_id = key if key is not None else getattr(cls, "block_id", None)
    if block_id is None:
        raise ValueError(f"{cls.__name__} must define block_id")
    block_id = str(block_id)
    namespace = namespace or (ctx.namespace if ctx else "minecraft")
    if ":" in block_id:
        namespace, block_id = block_id.split(":", 1)
    if ctx and namespace != ctx.namespace:
        raise ValueError("Mods must register blocks in their own namespace")
    block_id = block_id if namespace == "minecraft" else f"{namespace}:{block_id}"
    if ctx:
        ctx.set_attr(cls, "block_id", block_id)
    else:
        cls.block_id = block_id
    register_value(_BLOCK_REGISTRY, block_id, cls, cls)
    return cls


def get_block_by_id(block_id: str) -> Block:
    """Return a new block instance registered under ``block_id``."""
    cls = _BLOCK_REGISTRY.get(str(block_id))
    if cls is not None:
        return cls()
    from .farming import DIRT

    logging.error(f"Unknown block ID: {block_id}")
    return DIRT()


def has_block_id(block_id: str) -> bool:
    return str(block_id) in _BLOCK_REGISTRY


def get_registered_block_ids() -> tuple[str, ...]:
    """Return every currently registered block id in registration order."""
    return tuple(_BLOCK_REGISTRY)


def _load_builtin_blocks():
    """Import built-in modules so their decorators run at package startup."""
    for module_info in sorted(_iter_modules(__path__), key=lambda info: info.name):
        if module_info.name.startswith("_"):
            continue
        module = _import_module(f"{__name__}.{module_info.name}")
        # Re-export locally defined classes for existing package-level imports.
        for name, value in vars(module).items():
            if isinstance(value, type) and value.__module__ == module.__name__ and not name.startswith("_"):
                globals()[name] = value


_load_builtin_blocks()

from .portals import activate_nether_portal
