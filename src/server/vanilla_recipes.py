"""Built-in crafting and furnace recipes for the registered 1.8.9 materials."""

from src.server.crafting import CraftingInput, CraftingRecipe, ShapedRecipe, ShapelessRecipe
from src.server.inventory import Inventory
from src.server.item_class import ItemStack
from src.server.materials import LeatherArmor
from src.server.recipe_registry import Ingredient, register_recipe
from src.server.smelting import SmeltingRecipe
from src.server.tags import ItemTag


def shaped(recipe_id, pattern, key, *, result=None, count=1):
    register_recipe(recipe_id)(
        lambda: ShapedRecipe(pattern, key, result or recipe_id, count=count)
    )


def shapeless(recipe_id, ingredients, *, result=None, count=1):
    register_recipe(recipe_id)(
        lambda: ShapelessRecipe(ingredients, result or recipe_id, count=count)
    )


WOOD_TYPES = ("oak", "spruce", "birch", "jungle", "acacia", "dark_oak")
PLANKS = Ingredient.of(*(f"{wood}_planks" for wood in WOOD_TYPES), "#planks")
WOODEN_SLABS = Ingredient.of(*(f"{wood}_slab" for wood in WOOD_TYPES), "#wooden_slabs")
COBBLESTONE = Ingredient.tag(ItemTag.COBBLESTONE)
COALS = Ingredient.of("coal", "charcoal")
DYES = {
    "black": ("ink_sac", 0x191919),
    "white": ("bone_meal", 0xFFFFFF),
    "blue": ("lapis_lazuli", 0x334CB2),
}
WOOL = Ingredient.of(
    *(f"{color}_wool" for color in (
        "white", "orange", "magenta", "light_blue", "yellow", "lime", "pink", "gray",
        "light_gray", "cyan", "purple", "blue", "brown", "green", "red", "black",
    ))
)

RING = ("###", "# #", "###")
SQUARE = ("##", "##")
FULL = ("###", "###", "###")
CENTER = ("###", "#X#", "###")
CROSS = (" # ", "#X#", " # ")
WALL = ("###", "###")
STAIRS = ("#  ", "## ", "###")

# Building blocks and furniture.
for wood in WOOD_TYPES:
    planks = f"{wood}_planks"
    shapeless(planks, (f"{wood}_log",), count=4)
    shaped(f"{wood}_slab", ("###",), {"#": planks}, count=6)
    shaped(f"{wood}_stairs", STAIRS, {"#": planks}, count=4)
    shaped(f"{wood}_fence", ("#S#", "#S#"), {"#": planks, "S": "stick"}, count=3)
    shaped(f"{wood}_fence_gate", ("S#S", "S#S"), {"#": planks, "S": "stick"})
    shaped(f"{wood}_door", ("##", "##", "##"), {"#": planks}, count=3)

for block, material in (
    ("sandstone", "sand"), ("red_sandstone", "red_sand"), ("smooth_sandstone", "sandstone"),
    ("stone_bricks", "stone"), ("quartz_block", "quartz"), ("nether_bricks", "nether_brick"),
    ("prismarine", "prismarine_shard"), ("glowstone", "glowstone_dust"),
    ("white_wool_from_string", "string"), ("snow_block", "snowball"), ("clay", "clay_ball"),
):
    result = "white_wool" if block == "white_wool_from_string" else block
    count = 4 if block in {"smooth_sandstone", "stone_bricks"} else 1
    shaped(block, SQUARE, {"#": material}, result=result, count=count)

for block, material in (
    ("cobblestone", COBBLESTONE), ("stone", "stone"), ("sandstone", "sandstone"),
    ("red_sandstone", "red_sandstone"), ("nether_brick", "nether_bricks"), ("quartz", "quartz_block"),
):
    shaped(f"{block}_slab", ("###",), {"#": material}, count=6)

for block, material in (
    ("cobblestone", COBBLESTONE), ("sandstone", "sandstone"), ("red_sandstone", "red_sandstone"),
    ("stone_brick", "stone_bricks"), ("nether_brick", "nether_bricks"), ("quartz", "quartz_block"),
):
    shaped(f"{block}_stairs", STAIRS, {"#": material}, count=4)

shaped("cobblestone_wall", WALL, {"#": COBBLESTONE}, count=6)
shaped("nether_brick_fence", WALL, {"#": "nether_bricks"}, count=6)
shaped("iron_bars", WALL, {"#": "iron_ingot"}, count=16)
shaped("snow", ("###",), {"#": "snow_block"}, count=6)
shaped("chiseled_sandstone", ("#", "#"), {"#": "sandstone_slab"})
shaped("chiseled_quartz_block", ("#", "#"), {"#": "quartz_slab"})
shaped("quartz_column", ("#", "#"), {"#": "quartz_block"}, count=2)
shaped("coarse_dirt", ("DG", "GD"), {"D": "dirt", "G": "gravel"}, count=4)
shaped("diorite", ("CQ", "QC"), {"C": COBBLESTONE, "Q": "quartz"}, count=2)
shapeless("granite", ("diorite", "quartz"))
shapeless("andesite", ("diorite", COBBLESTONE), count=2)
shapeless("mossy_stone_bricks", ("stone_bricks", "vine"))
shaped("prismarine_bricks", FULL, {"#": "prismarine_shard"})
shaped("dark_prismarine", CENTER, {"#": "prismarine_shard", "X": "ink_sac"})
shaped("sea_lantern", ("SCS", "CCC", "SCS"), {"S": "prismarine_shard", "C": "prismarine_crystals"})
for color, (dye, _) in DYES.items():
    shaped(f"{color}_stained_glass", CENTER, {"#": "glass", "X": dye}, count=8)
    shapeless(f"{color}_wool", ("white_wool", dye))
shaped("blue_stained_hardened_clay", CENTER, {"#": "hardened_clay", "X": "lapis_lazuli"}, count=8)

shaped("bed", ("WWW", "PPP"), {"W": WOOL, "P": PLANKS})
shaped("chest", RING, {"#": PLANKS})
shaped("trapped_chest", ("CH",), {"C": "chest", "H": "tripwire_hook"})
shaped("furnace", RING, {"#": COBBLESTONE})
shaped("crafting_table", SQUARE, {"#": PLANKS})
shaped("bookshelf", ("###", "BBB", "###"), {"#": PLANKS, "B": "book"})
shaped("ladder", ("# #", "###", "# #"), {"#": "stick"}, count=3)
shaped("oak_trapdoor", WALL, {"#": PLANKS}, count=2)
shaped("iron_trapdoor", SQUARE, {"#": "iron_ingot"})
shaped("iron_door", ("##", "##", "##"), {"#": "iron_ingot"}, count=3)
shaped("item_frame", CENTER, {"#": "stick", "X": "leather"})

# Storage and basic resources.
for block, item in (
    ("iron_block", "iron_ingot"), ("gold_block", "gold_ingot"), ("diamond_block", "diamond"),
    ("redstone_block", "redstone"), ("hay_block", "wheat"), ("slime_block", "slime_ball"),
):
    shaped(block, FULL, {"#": item})
    shapeless(f"{item}_from_{block}", (block,), result=item, count=9)
shaped("gold_ingot_from_nuggets", FULL, {"#": "gold_nugget"}, result="gold_ingot")
shapeless("gold_nugget", ("gold_ingot",), count=9)
shaped("stick", ("P", "P"), {"P": PLANKS}, count=4)
shaped("torch", ("C", "S"), {"C": COALS, "S": "stick"}, count=4)
shaped("paper", ("###",), {"#": "sugar_cane"}, count=3)
shapeless("book", ("paper", "paper", "paper", "leather"))
shapeless("bone_meal", ("bone",), count=3)

# Tools, armor and brewing supplies.
for tier, material in (
    ("wooden", PLANKS), ("stone", COBBLESTONE), ("iron", "iron_ingot"),
    ("golden", "gold_ingot"), ("diamond", "diamond"),
):
    shaped(f"{tier}_sword", ("X", "X", "S"), {"S": "stick", "X": material})
    shaped(f"{tier}_axe", ("XX", "XS", " S"), {"S": "stick", "X": material})
    shaped(f"{tier}_pickaxe", ("XXX", " S ", " S "), {"S": "stick", "X": material})
shaped("wooden_hoe", ("XX", " S", " S"), {"S": "stick", "X": PLANKS})
for tier, material in (
    ("leather", "leather"), ("iron", "iron_ingot"), ("golden", "gold_ingot"), ("diamond", "diamond"),
):
    for name, pattern in (
        ("helmet", ("###", "# #")), ("chestplate", ("# #", "###", "###")),
        ("leggings", ("###", "# #", "# #")), ("boots", ("# #", "# #")),
    ):
        shaped(f"{tier}_{name}", pattern, {"#": material})
shaped("bow", (" SX", "S X", " SX"), {"S": "stick", "X": "string"})
shaped("arrow", ("F", "S", "W"), {"F": "flint", "S": "stick", "W": "feather"}, count=4)
shaped("shears", (" #", "# "), {"#": "iron_ingot"})
shapeless("flint_and_steel", ("iron_ingot", "flint"))
shaped("bucket", ("# #", " # "), {"#": "iron_ingot"})
shaped("compass", CROSS, {"#": "iron_ingot", "X": "redstone"})
shaped("map", CENTER, {"#": "paper", "X": "compass"})
shaped("enchanting_table", (" B ", "DOD", "OOO"), {"B": "book", "D": "diamond", "O": "obsidian"})
shaped("anvil", ("BBB", " I ", "III"), {"B": "iron_block", "I": "iron_ingot"})
shaped("brewing_stand", (" B ", "###"), {"B": "blaze_rod", "#": COBBLESTONE})
shaped("cauldron", ("# #", "# #", "###"), {"#": "iron_ingot"})
shaped("glass_bottle", ("# #", " # "), {"#": "glass"}, count=3)
shapeless("blaze_powder", ("blaze_rod",), count=2)
shapeless("magma_cream", ("slime_ball", "blaze_powder"))
shapeless("fermented_spider_eye", ("spider_eye", "brown_mushroom", "sugar"))
shapeless("ender_eye", ("ender_pearl", "blaze_powder"))
shapeless("fire_charge", ("gunpowder", "blaze_powder", COALS), count=3)

# Food.
shaped("bread", ("###",), {"#": "wheat"})
shaped("cake", ("MMM", "SES", "WWW"), {"M": "milk_bucket", "S": "sugar", "E": "egg", "W": "wheat"})
shapeless("sugar", ("sugar_cane",))
shaped("melon", FULL, {"#": "melon_slice"})
shapeless("melon_seeds", ("melon_slice",))
for result, surround, center in (
    ("golden_apple", "gold_ingot", "apple"),
    ("enchanted_golden_apple", "gold_block", "apple"),
    ("golden_carrot", "gold_nugget", "carrot"),
    ("glistering_melon_slice", "gold_nugget", "melon_slice"),
):
    shaped(result, CENTER, {"#": surround, "X": center})

# Redstone and transport.
shaped("tnt", ("X#X", "#X#", "X#X"), {"#": Ingredient.of("sand", "red_sand"), "X": "gunpowder"})
shaped("redstone_torch", ("R", "S"), {"R": "redstone", "S": "stick"})
shaped("redstone_lamp", CROSS, {"#": "redstone", "X": "glowstone"})
shaped("lever", ("S", "C"), {"S": "stick", "C": COBBLESTONE})
shapeless("stone_button", ("stone",))
shapeless("oak_button", (PLANKS,))
for plate, item in (
    ("stone_pressure_plate", "stone"), ("oak_pressure_plate", PLANKS),
    ("heavy_weighted_pressure_plate", "iron_ingot"), ("light_weighted_pressure_plate", "gold_ingot"),
):
    shaped(plate, ("##",), {"#": item})
shaped("tripwire_hook", ("I", "S", "P"), {"I": "iron_ingot", "S": "stick", "P": PLANKS}, count=2)
shaped("daylight_detector", ("GGG", "QQQ", "WWW"), {"G": "glass", "Q": "quartz", "W": WOODEN_SLABS})
shaped("note_block", CENTER, {"#": PLANKS, "X": "redstone"})
shaped("jukebox", CENTER, {"#": PLANKS, "X": "diamond"})
shaped("repeater", ("TRT", "SSS"), {"T": "redstone_torch", "R": "redstone", "S": "stone"})
shaped("comparator", (" T ", "TQT", "SSS"), {"T": "redstone_torch", "Q": "quartz", "S": "stone"})
shaped("dispenser", ("###", "#B#", "#R#"), {"#": COBBLESTONE, "B": "bow", "R": "redstone"})
shaped("dropper", ("###", "# #", "#R#"), {"#": COBBLESTONE, "R": "redstone"})
shaped("piston", ("PPP", "#I#", "#R#"), {"#": COBBLESTONE, "P": PLANKS, "I": "iron_ingot", "R": "redstone"})
shaped("sticky_piston", ("S", "P"), {"S": "slime_ball", "P": "piston"})
shaped("hopper", ("I I", "ICI", " I "), {"I": "iron_ingot", "C": "chest"})
shaped("minecart", ("# #", "###"), {"#": "iron_ingot"})
for cargo in ("chest", "furnace", "tnt", "hopper"):
    shaped(f"{cargo}_minecart", ("C", "M"), {"C": cargo, "M": "minecart"})
shaped("rail", ("I I", "ISI", "I I"), {"I": "iron_ingot", "S": "stick"}, count=16)
shaped("powered_rail", ("G G", "GSG", "GRG"), {"G": "gold_ingot", "S": "stick", "R": "redstone"}, count=6)
shaped("detector_rail", ("I I", "IPI", "IRI"), {"I": "iron_ingot", "P": "stone_pressure_plate", "R": "redstone"}, count=6)
shaped("activator_rail", ("ISI", "ITI", "ISI"), {"I": "iron_ingot", "S": "stick", "T": "redstone_torch"}, count=6)


@register_recipe("repair_item")
class RepairItemRecipe(CraftingRecipe):
    def matches(self, grid: CraftingInput) -> bool:
        if len(grid.occupied) != 2:
            return False
        first, second = (grid.stacks[slot] for slot in grid.occupied)
        return (
            first.material == second.material
            and first.amount == second.amount == 1
            and first.is_damageable() and second.is_damageable()
            and getattr(first.material, "max_damage", 0) > 0
        )

    def assemble(self, grid: CraftingInput) -> ItemStack:
        first, second = (grid.stacks[slot] for slot in grid.occupied)
        result = ItemStack(first.material)
        maximum = result.get_max_damage()
        remaining = first.get_remaining_durability() + second.get_remaining_durability()
        result.set_damage(maximum - remaining - maximum * 5 // 100)
        return result


@register_recipe("leather_armor_dye")
class LeatherArmorDyeRecipe(CraftingRecipe):
    dye_colors = {item: color for item, color in DYES.values()}

    def matches(self, grid: CraftingInput) -> bool:
        items = [grid.stacks[slot].material for slot in grid.occupied]
        return (
            len(items) >= 2
            and sum(isinstance(item, LeatherArmor) for item in items) == 1
            and all(isinstance(item, LeatherArmor) or item.name_id in self.dye_colors for item in items)
        )

    def assemble(self, grid: CraftingInput) -> ItemStack:
        items = [grid.stacks[slot] for slot in grid.occupied]
        armor = next(stack for stack in items if isinstance(stack.material, LeatherArmor))
        result = Inventory.copy_stack(armor, 1)
        colors = [self.dye_colors[stack.material.name_id] for stack in items if stack is not armor]
        dyed = result.nbt.get("minecraft:dyed_color")
        previous = dyed.get("rgb") if isinstance(dyed, dict) else dyed
        if previous is None and isinstance(result.nbt.get("display"), dict):
            previous = result.nbt["display"].get("color")
        if isinstance(previous, int):
            colors.append(previous)

        channels = [(color >> 16 & 255, color >> 8 & 255, color & 255) for color in colors]
        averages = [sum(channel) // len(channels) for channel in zip(*channels)]
        peak = max(averages)
        if peak:
            brightness = sum(map(max, channels)) / len(channels)
            averages = [int(channel * brightness / peak) for channel in averages]
        red, green, blue = averages
        component = dict(dyed) if isinstance(dyed, dict) else {}
        component["rgb"] = (red << 16) | (green << 8) | blue
        result.nbt["minecraft:dyed_color"] = component
        return result


for source, product, experience in (
    ("iron_ore", "iron_ingot", 0.7), ("gold_ore", "gold_ingot", 1.0),
    ("diamond_ore", "diamond", 1.0), ("emerald_ore", "emerald", 1.0),
    ("coal_ore", "coal", 0.1), ("redstone_ore", "redstone", 0.7),
    ("lapis_ore", "lapis_lazuli", 0.2), ("nether_quartz_ore", "quartz", 0.2),
    ("netherrack", "nether_brick", 0.1), ("cobblestone", "stone", 0.1),
    ("stone_bricks", "cracked_stone_bricks", 0.1), ("clay", "hardened_clay", 0.35),
    ("wet_sponge", "sponge", 0.15), ("potato", "baked_potato", 0.35),
    ("porkchop", "cooked_porkchop", 0.35), ("beef", "cooked_beef", 0.35),
    ("chicken", "cooked_chicken", 0.35), ("mutton", "cooked_mutton", 0.35),
    ("cod", "cooked_cod", 0.35), ("salmon", "cooked_salmon", 0.35),
    (Ingredient.of("sand", "red_sand"), "glass", 0.1),
    (Ingredient.of(*(f"{wood}_log" for wood in WOOD_TYPES), "#logs"), "charcoal", 0.15),
):
    register_recipe(f"smelting/{product}")(lambda: SmeltingRecipe(source, product, experience=experience))
