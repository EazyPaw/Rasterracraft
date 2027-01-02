from copy import deepcopy
import json

from src.client.game_mode import get_gamemode_by_id
from src.server.experience import experience_to_next_level, total_experience_for_level
from src.server.inventory import Inventory
from src.server.item_class import EmptyItemStack, ItemStack
from src.server.enchantments import get_enchantment
from src.server.materials import get_material_by_id
from src.server.player import Player

from .components import parse_compound, parse_component, parse_value
from .lexer import split_top_level
from .registry import register_command


_ITEM_COMPONENTS = {
    "attribute_modifiers", "custom_data", "custom_name", "damage", "enchantments",
    "max_damage", "potion_contents", "repair_cost", "stored_enchantments", "unbreakable",
}


def item_spec(raw, executor):
    item_id = raw.split("{", 1)[0].split("[", 1)[0]
    material = get_material_by_id(item_id)
    if material.name_id == "air" and item_id.removeprefix("minecraft:") != "air":
        raise ValueError(f"Unknown item: {item_id}")
    suffix = raw[len(item_id):]
    if not suffix or suffix.startswith("{"):
        return material, parse_compound(suffix) if suffix else None
    if not suffix.startswith("[") or not suffix.endswith("]"):
        raise ValueError("Unclosed item components")
    data = {}
    for entry in split_top_level(suffix[1:-1], ",") if suffix[1:-1].strip() else ():
        key, equals, value = entry.text.partition("=")
        key = key.strip().removeprefix("minecraft:")
        if not equals or key not in _ITEM_COMPONENTS or not entry.closed:
            raise ValueError(f"Unsupported item component: {key}")
        if key == "custom_name":
            data_value = value.strip()
            unwrapped = parse_value(data_value)
            if isinstance(unwrapped, str) and unwrapped.startswith(("{", "[")):
                # In 1.21 a serialized JSON text component can itself be quoted SNBT.
                try:
                    json.loads(unwrapped)
                except (ValueError, RecursionError):
                    pass
                else:
                    data_value = unwrapped
            name = parse_component(data_value, executor)
            data.setdefault("display", {})["Name"] = name.to_plain_string()
        else:
            component = parse_value(value)
            if key in {"damage", "max_damage", "repair_cost"}:
                if type(component) is not int or component < 0:
                    raise ValueError(f"{key} requires a non-negative integer")
            elif not isinstance(component, dict):
                raise ValueError(f"{key} requires a compound")
            storage_key = {
                "repair_cost": "RepairCost", "potion_contents": "potion_contents",
                "stored_enchantments": "minecraft:enchantments",
            }.get(key, f"minecraft:{key}")
            if key == "potion_contents" and type(component.get("brew_flags")) is not int:
                raise ValueError("This project's potions require potion_contents={brew_flags:<integer>}")
            if key == "stored_enchantments" and material.name_id != "enchanted_book":
                raise ValueError("Stored enchantments require an enchanted book")
            data[storage_key] = component
    return material, data


def inventory_slot(player, slot):
    if slot.startswith("hotbar."):
        index = int(slot.split(".", 1)[1])
        if 0 <= index < 9:
            return player.inventory, index
    elif slot.startswith("inventory."):
        index = int(slot.split(".", 1)[1])
        if 0 <= index < len(player.inventory) - 9:
            return player.inventory, index + 9
    elif slot == "weapon.mainhand":
        return player.inventory, player.selected_slot
    equipment = {"weapon.offhand": "offhand", **{f"armor.{name}": name for name in ("head", "chest", "legs", "feet")}}
    if slot in equipment:
        return player.equipment, equipment[slot]
    raise ValueError(f"Unknown inventory slot: {slot}")


class PlayerCommands:
    @register_command("gamemode", "creative|survival|spectator <players>?", operator=True)
    def switch_gamemode(self, args, executor: Player | str):
        gamemode = get_gamemode_by_id(args[0].lower())
        players = self.require_targets(args[1] if len(args) == 2 else "@s", executor, players_only=True)
        for player in players:
            player.set_gamemode(gamemode)
        return f"Gamemode set to {gamemode.name_id} for {len(players)} player(s)"

    @register_command("defaultgamemode", "creative|survival|spectator", operator=True)
    def default_gamemode_command(self, args, executor):
        mode = get_gamemode_by_id(args[0]).name_id
        self.server.default_command_gamemode = mode
        if self.server.level_data is not None:
            self.server.level_data["game_mode"] = mode
            self.server._save_level_metadata()
        return f"Default gamemode set to {mode}"

    @register_command("give", "<players> <item> <integer>?", operator=True)
    def give_command(self, args, executor: Player | str):
        players = self.require_targets(args[0], executor, players_only=True)
        material, nbt = item_spec(args[1], self)
        if material.name_id == "air":
            raise ValueError("Air is not an inventory item")
        count = int(args[2]) if len(args) > 2 else 1
        if not 1 <= count <= 100 * material.max_stack_size:
            raise ValueError(f"Item count must be between 1 and {100 * material.max_stack_size}")
        for player in players:
            remaining = count
            while remaining:
                amount = min(remaining, material.max_stack_size)
                stack = ItemStack(material, amount, deepcopy(nbt))
                player.give_item_stack(stack, sync=False)
                if not stack.is_empty():
                    player.drop_item_stack(stack, speed=0.1, pickup_delay=0)
                remaining -= amount
            player.sync_inventory()
        return f"Gave {count}x {material.name_id} to {len(players)} player(s)"

    @register_command("enchant", "<players> <enchant> <integer>?", operator=True)
    def enchant_command(self, args, executor: Player | str):
        """Apply an enchantment to each target player's selected item."""
        if len(args) not in (2, 3):
            raise ValueError("Usage: /enchant <targets> <enchantment> [<level>]")
        targets = self.target_selector(args[0], executor)
        if not targets:
            raise ValueError(f"No targets matched: {args[0]}")
        if any(not isinstance(target, Player) for target in targets):
            raise ValueError("Only players can be enchanted")

        enchantment = get_enchantment(args[1])
        if enchantment is None:
            raise ValueError(f"Unknown enchantment: {args[1]}")
        try:
            level = enchantment.validate_level(args[2] if len(args) == 3 else 1)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"Level must be between 1 and {enchantment.max_level}"
            ) from exc

        held_items = []
        for target in targets:
            held = target.get_equipped_item("mainhand")
            if held.is_empty():
                raise ValueError(f"{target} is not holding an item")
            if not enchantment.supports(held):
                raise ValueError(
                    f"{enchantment.id} cannot be applied to {held.material.name_id}"
                )
            held_items.append((target, held))

        for target, held in held_items:
            held.set_enchantment(enchantment.id, level)
            target._equipment_attribute_signature = None
            target.sync_inventory()
        return (
            f"Enchanted {len(held_items)} item(s) with "
            f"{enchantment.id} {level}"
        )

    @register_command("clear", "<players>? <item>? <integer>?", operator=True)
    def clear_command(self, args, executor):
        from src.server.recipe_registry import _contains_nbt

        players = self.require_targets(args[0] if args else "@s", executor, players_only=True)
        material, nbt = item_spec(args[1], self) if len(args) > 1 else (None, None)
        maximum = int(args[2]) if len(args) > 2 else None
        if maximum is not None and maximum < 0:
            raise ValueError("Maximum count must be non-negative")
        affected = 0
        for player in players:
            count = 0
            containers = ((player.inventory, range(len(player.inventory))),
                          (player.equipment, tuple(player.equipment)),
                          (player.crafting_grid, range(len(player.crafting_grid))))
            for inventory, slots in containers:
                for slot in slots:
                    stack = inventory[slot]
                    if (stack.is_empty() or (material and stack.material.name_id != material.name_id)
                            or (nbt and not _contains_nbt(stack.nbt, nbt))):
                        continue
                    amount = stack.amount if not maximum else min(stack.amount, maximum - count)
                    count += amount
                    if maximum != 0 and amount:
                        stack.reduce_amount(amount)
                        if stack.is_empty():
                            inventory[slot] = EmptyItemStack()
            if count and maximum != 0:
                player._equipment_attribute_signature = None
                player.sync_inventory()
            affected += count
        if not affected:
            raise ValueError("No matching items")
        return f"{'Found' if maximum == 0 else 'Removed'} {affected} item(s)"

    @register_command("experience", "query <players> points|levels",
                      "add|set <players> <integer> points|levels?", aliases=("xp",), operator=True)
    def experience_command(self, args, executor):
        action, target, amount, *units = args
        players = self.require_targets(target, executor, players_only=True, single=action == "query")
        if action == "query":
            player = players[0]
            return f"{player.name} has {player.experience if amount == 'points' else player.experience_level} {amount}"
        value = int(amount)
        if abs(value) > 2_147_483_647 or action == "set" and value < 0:
            raise ValueError("Experience is outside the supported range")
        unit = units[0] if units else "points"
        if unit == "points" and action == "set" and any(value >= player.experience_to_next_level() for player in players):
            raise ValueError("Points must fit inside the current level")
        for player in players:
            level, points = player.experience_level, player.experience
            if unit == "levels":
                progress = points / experience_to_next_level(level)
                level = max(0, level + value) if action == "add" else value
                points = int(progress * experience_to_next_level(level))
            elif action == "set":
                points = value
            else:
                total = max(0, total_experience_for_level(level) + points + value)
                low, high = 0, max(1, level + 1)
                while total_experience_for_level(high) <= total:
                    high *= 2
                while high - low > 1:
                    middle = (low + high) // 2
                    if total_experience_for_level(middle) <= total:
                        low = middle
                    else:
                        high = middle
                level = low
                points = total - total_experience_for_level(level)
                if value > 0:
                    player.score += value
            player.experience_level = level
            player.experience = points
            player.experience_total = total_experience_for_level(level) + points
            player.sync_experience()
        return f"{action.capitalize()} experience ({value} {unit}) for {len(players)} player(s)"

    @register_command("item", "replace entity <players> <slot> with <item> <integer>?",
                      "replace entity <players> <slot> from entity <players> <slot>", operator=True)
    def item_command(self, args, executor):
        _, _, target, slot, mode, *rest = args
        players = self.require_targets(target, executor, players_only=True)
        if mode == "with":
            material, nbt = item_spec(rest[0], self)
            count = int(rest[1]) if len(rest) > 1 else 1
            if not 1 <= count <= material.max_stack_size:
                raise ValueError("Item count exceeds the stack limit")
            stack = ItemStack(material, count, nbt) if material.name_id != "air" else EmptyItemStack()
        else:
            origin = self.require_targets(rest[1], executor, players_only=True, single=True)[0]
            inventory, source_slot = inventory_slot(origin, rest[2])
            stack = inventory[source_slot]
        destinations = []
        for player in players:
            inventory, index = inventory_slot(player, slot)
            if inventory is player.equipment and not player._is_valid_equipment_stack(index, stack):
                raise ValueError(f"Item cannot be equipped in {slot}")
            destinations.append((player, inventory, index))
        for player, inventory, index in destinations:
            inventory[index] = Inventory.copy_stack(stack)
            player._equipment_attribute_signature = None
            player.sync_inventory()
        return f"Replaced {len(destinations)} item slot(s)"
