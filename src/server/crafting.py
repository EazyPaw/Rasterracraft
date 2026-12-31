"""Positioned crafting inputs, recipe matching, and assembly."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from src.server.inventory import Inventory
from src.server.item_class import ItemStack
from src.server.materials import get_material_by_id
from src.server.recipe_registry import (
    Ingredient,
    Recipe,
    StackSpec,
    as_ingredient,
    recipes_of_type,
    stack_factory,
    valid_result,
)

if TYPE_CHECKING:
    from src.server.world_class import World


@dataclass(frozen=True)
class CraftingInput:
    width: int
    height: int
    stacks: tuple[ItemStack, ...]
    world: World | None = None
    occupied: tuple[int, ...] = field(init=False)
    bounds: tuple[int, int, int, int] = field(init=False)

    def __post_init__(self) -> None:
        if self.width < 1 or self.height < 1 or len(self.stacks) != self.width * self.height:
            raise ValueError("Crafting grid dimensions do not match its slots")
        occupied = tuple(i for i, stack in enumerate(self.stacks) if not stack.is_empty())
        object.__setattr__(self, "occupied", occupied)
        if occupied:
            columns, rows = zip(*((i % self.width, i // self.width) for i in occupied))
            left, top = min(columns), min(rows)
            bounds = left, top, max(columns) - left + 1, max(rows) - top + 1
        else:
            bounds = (0, 0, 0, 0)
        object.__setattr__(self, "bounds", bounds)

    def at(self, column: int, row: int) -> ItemStack:
        return self.stacks[row * self.width + column]


class CraftingRecipe(Recipe):
    def matches(self, grid: CraftingInput) -> bool:
        raise NotImplementedError

    def assemble(self, grid: CraftingInput) -> ItemStack | None:
        raise NotImplementedError

    def consumption(self, grid: CraftingInput) -> Mapping[int, int]:
        return dict.fromkeys(grid.occupied, 1)

    def remaining_items(
        self, grid: CraftingInput, consumed: Mapping[int, int]
    ) -> Mapping[int, ItemStack]:
        remainders = {}
        for slot in consumed:
            remainder = grid.stacks[slot].material.crafting_remainder
            if remainder:
                remainders[slot] = ItemStack(get_material_by_id(remainder))
        return remainders


class ShapedRecipe(CraftingRecipe):
    def __init__(
        self,
        pattern: Sequence[str],
        key: Mapping[str, Ingredient | StackSpec],
        result: StackSpec,
        *,
        count: int | None = None,
        mirror: bool = True,
        offset: tuple[int, int] | None = None,
    ) -> None:
        rows = tuple(pattern)
        if (not rows or not rows[0] or len(rows) > 3 or len(rows[0]) > 3
                or any(len(row) != len(rows[0]) for row in rows)):
            raise ValueError("Shaped recipe must have a rectangular pattern up to 3x3")
        symbols = set("".join(rows)) - {" "}
        if not symbols or symbols != set(key):
            raise ValueError("Shaped recipe key must define exactly the non-space pattern symbols")
        if offset is None:
            # Trim blank borders while keeping the holes inside the pattern.
            filled_rows = [i for i, row in enumerate(rows) if row.strip()]
            rows = rows[filled_rows[0]:filled_rows[-1] + 1]
            filled_cols = [i for i, column in enumerate(zip(*rows)) if any(c != " " for c in column)]
            rows = tuple(row[filled_cols[0]:filled_cols[-1] + 1] for row in rows)
        elif (min(offset) < 0 or offset[0] + len(rows[0]) > 3 or offset[1] + len(rows) > 3):
            raise ValueError("Fixed pattern must fit inside the 3x3 crafting grid")

        ingredients = {symbol: as_ingredient(value) for symbol, value in key.items()}
        self.pattern = tuple(tuple(ingredients.get(symbol) for symbol in row) for row in rows)
        self.width, self.height = len(rows[0]), len(rows)
        self.ingredient_count = sum(symbol != " " for row in rows for symbol in row)
        self.mirror = mirror
        self.offset = offset
        self._result = stack_factory(result, count)

    def matches(self, grid: CraftingInput) -> bool:
        if len(grid.occupied) != self.ingredient_count:
            return False
        if self.offset is None:
            left, top, width, height = grid.bounds
            if (width, height) != (self.width, self.height):
                return False
        else:
            left, top = self.offset
            if left + self.width > grid.width or top + self.height > grid.height:
                return False

        def matches_at(mirrored: bool) -> bool:
            for y, row in enumerate(self.pattern, top):
                for x, ingredient in enumerate(reversed(row) if mirrored else row, left):
                    stack = grid.at(x, y)
                    if not (stack.is_empty() if ingredient is None else ingredient.matches(stack)):
                        return False
            return True

        return matches_at(False) or (self.mirror and matches_at(True))

    def assemble(self, grid: CraftingInput) -> ItemStack:
        return self._result()


class ShapelessRecipe(CraftingRecipe):
    def __init__(
        self, ingredients: Sequence[Ingredient | StackSpec], result: StackSpec, *, count: int | None = None
    ) -> None:
        if not 1 <= len(ingredients) <= 9:
            raise ValueError("Shapeless recipes must have 1 to 9 ingredients")
        self.ingredients = tuple(as_ingredient(value) for value in ingredients)
        self._result = stack_factory(result, count)

    def matches(self, grid: CraftingInput) -> bool:
        if len(grid.occupied) != len(self.ingredients):
            return False
        candidates = [
            [slot for slot in grid.occupied if ingredient.matches(grid.stacks[slot])]
            for ingredient in self.ingredients
        ]
        assignments: dict[int, int] = {}

        def assign(ingredient: int, visited: set[int]) -> bool:
            for slot in candidates[ingredient]:
                if slot in visited:
                    continue
                visited.add(slot)
                if slot not in assignments or assign(assignments[slot], visited):
                    assignments[slot] = ingredient
                    return True
            return False

        return all(assign(i, set()) for i in range(len(candidates)))

    def assemble(self, grid: CraftingInput) -> ItemStack:
        return self._result()


@dataclass(frozen=True)
class CraftingMatch:
    recipe: CraftingRecipe
    result: ItemStack
    consumption: Mapping[int, int]
    remainders: Mapping[int, ItemStack]


def load_recipes() -> tuple[CraftingRecipe, ...]:
    return recipes_of_type(CraftingRecipe)


def find_crafting_match(
    stacks: Sequence[ItemStack], width: int, height: int, *, world: World | None = None
) -> CraftingMatch | None:
    if all(stack.is_empty() for stack in stacks):
        return None
    grid = CraftingInput(width, height, tuple(Inventory.copy_stack(stack) for stack in stacks), world)
    for recipe in load_recipes():
        if not recipe.matches(grid):
            continue
        result = recipe.assemble(grid)
        if not valid_result(result):
            continue
        consumption = dict(recipe.consumption(grid))
        if not consumption or any(
            slot not in grid.occupied or not isinstance(amount, int)
            or not 0 < amount <= grid.stacks[slot].amount
            for slot, amount in consumption.items()
        ):
            raise ValueError("Recipe consumption must refer to occupied slots and available amounts")
        remainders = recipe.remaining_items(grid, consumption)
        if any(slot not in consumption or not valid_result(stack) for slot, stack in remainders.items()):
            raise ValueError("Crafting remainders must be valid stacks returned to consumed slots")
        return CraftingMatch(
            recipe,
            Inventory.copy_stack(result),
            consumption,
            {slot: Inventory.copy_stack(stack) for slot, stack in remainders.items()},
        )
    return None


def find_recipe(
    stacks: Sequence[ItemStack], width: int, height: int
) -> tuple[ItemStack, list[int]] | None:
    """Compatibility query for callers that only need output and consumed slots."""
    match = find_crafting_match(stacks, width, height)
    if match is None:
        return None
    return match.result, list(match.consumption)
