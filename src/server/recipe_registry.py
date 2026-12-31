"""Namespaced recipe registration and shared item-stack matching."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, TypeGuard, TypeVar

from src.server.entity_registry import NamespacedKey
from src.server.inventory import Inventory
from src.server.item_class import ItemStack
from src.server.material_class import Material
from src.server.materials import get_material_by_id
from src.server.tags import ItemTag


Item = str | Material | type[Material]
StackSpec = Item | ItemStack


def _item_key(item: Item) -> str:
    if isinstance(item, str):
        material = get_material_by_id(item)
        item = material.name_id if material.name_id != "air" else item
    else:
        item = item.name_id
    return item.removeprefix("minecraft:")


def _contains_nbt(actual: Any, expected: Any) -> bool:
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(
            key in actual and _contains_nbt(actual[key], value)
            for key, value in expected.items()
        )
    return actual == expected


@dataclass(frozen=True)
class Ingredient:
    test: Callable[[ItemStack], bool]

    def matches(self, stack: ItemStack) -> bool:
        return not stack.is_empty() and stack.amount > 0 and self.test(stack)

    @classmethod
    def of(cls, *choices: Ingredient | StackSpec) -> Ingredient:
        """Accept any choice. ItemStack choices require equal NBT."""
        if not choices:
            raise ValueError("An ingredient needs at least one choice")
        tests = []
        for choice in choices:
            if isinstance(choice, Ingredient):
                tests.append(choice.test)
            elif isinstance(choice, ItemStack):
                tests.append(cls.of(choice.material).with_nbt(choice.nbt, exact=True).test)
            elif isinstance(choice, str) and choice.startswith("#"):
                tests.append(cls.tag(choice[1:]).test)
            else:
                item_key = _item_key(choice)
                tests.append(lambda stack, key=item_key: _item_key(stack.material) == key)
        return cls(lambda stack: any(test(stack) for test in tests))

    @classmethod
    def tag(cls, tag: str | ItemTag) -> Ingredient:
        tag_id = getattr(tag, "value", tag).removeprefix("minecraft:")
        return cls(
            lambda stack: any(
                getattr(value, "value", value).removeprefix("minecraft:") == tag_id
                for value in stack.material.Tags
            )
        )

    def with_nbt(self, nbt: Mapping[str, Any], *, exact: bool = False) -> Ingredient:
        template = deepcopy(dict(nbt))
        if exact:
            return Ingredient(lambda stack: self.test(stack) and stack.nbt == template)
        return Ingredient(lambda stack: self.test(stack) and _contains_nbt(stack.nbt, template))


def as_ingredient(value: Ingredient | StackSpec) -> Ingredient:
    return value if isinstance(value, Ingredient) else Ingredient.of(value)


def stack_factory(result: StackSpec, count: int | None = None) -> Callable[[], ItemStack]:
    """Snapshot a stack template and produce a fresh result per craft."""
    if isinstance(result, ItemStack):
        template = Inventory.copy_stack(result, count)
        return lambda: Inventory.copy_stack(template)
    amount = 1 if count is None else count
    if isinstance(result, str):
        return lambda: ItemStack(get_material_by_id(result), amount)
    if isinstance(result, type):
        return lambda: ItemStack(result(), amount)
    return lambda: ItemStack(result, amount)


def valid_result(stack: ItemStack | None) -> TypeGuard[ItemStack]:
    return isinstance(stack, ItemStack) and not stack.is_empty() and 0 < stack.amount <= stack.max_stack_size


class Recipe:
    """Base type for entries in the recipe registry."""


R = TypeVar("R", bound=Recipe)
RecipeFactory = TypeVar("RecipeFactory", bound=Callable[[], Recipe])


@dataclass(frozen=True)
class _RegisteredRecipe:
    recipe: Recipe
    priority: int


_recipe_registry: dict[NamespacedKey, _RegisteredRecipe] = {}


def register_recipe(
    key: str | NamespacedKey, *, priority: int = 0
) -> Callable[[RecipeFactory], RecipeFactory]:
    """Register a recipe factory or a recipe class with a no-argument constructor."""
    if not isinstance(priority, int):
        raise TypeError("Recipe priority must be an integer")

    def register(factory: RecipeFactory) -> RecipeFactory:
        from src.mods.effects import register_value, registration_context

        ctx = registration_context(factory)
        if ctx is not None:
            _load_builtins()
        recipe_key = NamespacedKey.parse(key, default_namespace=ctx.namespace if ctx else "minecraft")
        if ctx is not None and ctx.namespace != recipe_key.namespace:
            raise ValueError("Mods must register recipes in their own namespace")
        if recipe_key in _recipe_registry:
            raise ValueError(f"Duplicate recipe registration: {recipe_key}")
        recipe = factory()
        if not isinstance(recipe, Recipe):
            raise TypeError(f"{recipe_key} must define a Recipe")
        register_value(_recipe_registry, recipe_key, _RegisteredRecipe(recipe, priority), factory)
        return factory

    return register


def _load_builtins() -> None:
    from src.server import vanilla_recipes  # noqa: F401


def get_recipe(key: str | NamespacedKey) -> Recipe | None:
    _load_builtins()
    entry = _recipe_registry.get(NamespacedKey.parse(key))
    return entry.recipe if entry is not None else None


def recipes_of_type(recipe_type: type[R]) -> tuple[R, ...]:
    _load_builtins()
    entries = [
        (entry.priority, entry.recipe)
        for entry in _recipe_registry.copy().values()
        if isinstance(entry.recipe, recipe_type)
    ]
    entries.sort(key=lambda entry: entry[0], reverse=True)
    return tuple(recipe for _, recipe in entries)
