"""Weighted structure chest contents using the Java Edition 1.8.9 rules."""

from copy import deepcopy

from src.server.enchanting import build_enchantments
from src.server.item_class import ItemStack
from src.server.materials import get_material_by_id


def fill_loot_chest(inventory, rng, entries, rolls, *, enchanted_book=None):
    if any(not stack.is_empty() for stack in inventory):
        return

    pool = [
        (ItemStack(get_material_by_id(item)), minimum, maximum, weight)
        for item, minimum, maximum, weight in entries
    ]
    if enchanted_book is not None:
        minimum, maximum, weight = enchanted_book
        plain_book = ItemStack(get_material_by_id("book"))
        book = ItemStack(get_material_by_id("enchanted_book"))
        for enchantment, level in build_enchantments(plain_book, 30, rng).items():
            book.set_enchantment(enchantment, level)
        pool.append((book, minimum, maximum, weight))

    weights = [entry[3] for entry in pool]
    for _ in range(rng.randint(*rolls)):
        template, minimum, maximum, _ = rng.choices(pool, weights)[0]
        amount = rng.randint(minimum, maximum)
        if amount <= template.max_stack_size:
            inventory[rng.randrange(len(inventory))] = ItemStack(template.material, amount, deepcopy(template.nbt))
        else:
            for _ in range(amount):
                inventory[rng.randrange(len(inventory))] = ItemStack(template.material, 1, deepcopy(template.nbt))
