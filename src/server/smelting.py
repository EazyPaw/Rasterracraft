"""Furnace recipes and fuel rules."""

from collections.abc import Callable
from math import isfinite

from src.server.inventory import Inventory
from src.server.item_class import ItemStack
from src.server.recipe_registry import (
    Ingredient,
    Recipe,
    StackSpec,
    as_ingredient,
    recipes_of_type,
    stack_factory,
    valid_result,
)


class SmeltingRecipe(Recipe):
    def __init__(
        self,
        ingredient: Ingredient | StackSpec,
        result: StackSpec | Callable[[ItemStack], ItemStack | None],
        *,
        cooking_time: int = 200,
        experience: float = 0.0,
    ) -> None:
        if not isinstance(cooking_time, int) or cooking_time <= 0:
            raise ValueError("Cooking time must be a positive tick count")
        if not isfinite(experience) or experience < 0:
            raise ValueError("Smelting experience must be finite and non-negative")
        self.ingredient = as_ingredient(ingredient)
        self.cooking_time = cooking_time
        self.experience = experience
        if callable(result) and not isinstance(result, type):
            self._assemble = lambda stack: result(Inventory.copy_stack(stack)) if stack is not None else None
        else:
            static_result = stack_factory(result)
            self._assemble = lambda stack: static_result()

    def matches(self, stack: ItemStack) -> bool:
        return self.ingredient.matches(stack)

    def create_result(self, stack: ItemStack | None = None) -> ItemStack | None:
        result = self._assemble(stack)
        return Inventory.copy_stack(result) if valid_result(result) else None


def load_smelting_recipes() -> tuple[SmeltingRecipe, ...]:
    return recipes_of_type(SmeltingRecipe)


def find_smelting_recipe(stack: ItemStack | None) -> SmeltingRecipe | None:
    match = find_smelting_match(stack)
    return match[0] if match is not None else None


def find_smelting_match(stack: ItemStack | None) -> tuple[SmeltingRecipe, ItemStack] | None:
    if stack is None or stack.is_empty():
        return None
    for recipe in load_smelting_recipes():
        if recipe.matches(stack):
            result = recipe.create_result(stack)
            if result is not None:
                return recipe, result
    return None


def get_fuel_burn_time(stack: ItemStack | None) -> int:
    if stack is None or stack.is_empty():
        return 0
    item_id = stack.material.name_id
    explicit = {
        "lava_bucket": 20_000,
        "coal_block": 16_000,
        "blaze_rod": 2_400,
        "coal": 1_600,
        "charcoal": 1_600,
        "bamboo": 50,
        "stick": 100,
        "bowl": 100,
        "wool": 100,
    }
    if item_id in explicit:
        return explicit[item_id]
    if item_id.endswith("_wool"):
        return 100
    if item_id.endswith("_slab") and any(
        wood in item_id
        for wood in ("oak", "birch", "spruce", "jungle", "acacia", "dark_oak")
    ):
        return 150
    if item_id.endswith("_stairs") and any(
        item_id == f"{wood}_stairs"
        for wood in ("oak", "birch", "spruce", "jungle", "acacia", "dark_oak")
    ):
        return 300
    if item_id.endswith("_fence") and any(
        item_id == f"{wood}_fence"
        for wood in ("oak", "birch", "spruce", "jungle", "acacia", "dark_oak")
    ):
        return 300
    if item_id.endswith(("_log", "_plank", "_planks")):
        return 300
    if item_id in {
        "crafting_table",
        "chest",
        "trapped_chest",
        "bookshelf",
        "jukebox",
        "note_block",
        "ladder",
    }:
        return 300
    if item_id.startswith("wooden_") or item_id in {
        "bow",
        "fishing_rod",
        "sign",
        "oak_sign",
    }:
        return 200
    return 0


def is_fuel(stack: ItemStack | None) -> bool:
    return get_fuel_burn_time(stack) > 0
