import random

import pygame

from src.server.block_class import Block
from src.server.brewing import BREW_TICKS, can_place_brewing_item, POTION_ITEMS, PotionContents
from src.server.inventory import Inventory, close_open_inventory_containers, restore_inventory, serialize_inventory
from src.server.utils import client_method

from . import register_block


class FurnaceInventory(Inventory):
    def __init__(self, furnace):
        super().__init__(3)
        self.furnace = furnace
        self.owner_block = furnace

    def can_place(self, slot, stack) -> bool:
        from src.server.smelting import find_smelting_match, is_fuel

        slot = int(slot)
        if stack is None or stack.is_empty():
            return True
        if slot == 0:
            return find_smelting_match(stack) is not None
        if slot == 1:
            return is_fuel(stack)
        return False

    def on_changed(self) -> None:
        self.furnace.on_inventory_changed()

    def on_take(self, slot: int, amount: int, player=None) -> None:
        if int(slot) == 2 and amount > 0:
            self.furnace.on_output_taken(int(amount), player)


class TickingContainerBlock(Block):
    """Shared lifecycle for persistent, server-ticked block inventories."""

    @property
    def container_id(self) -> str:
        if self.location is None:
            return f"{self.block_id}:unplaced"
        return "{}:{},{},{}".format(
            self.block_id,
            int(self.location.x),
            int(self.location.y),
            int(self.location.z),
        )

    def on_load(self) -> None:
        if self.location is not None:
            register = getattr(self.location.world, "register_ticking_block", None)
            if callable(register):
                register(self)

    def on_unload(self) -> None:
        if self.location is not None:
            unregister = getattr(self.location.world, "unregister_ticking_block", None)
            if callable(unregister):
                unregister(self)
        self.close_all_viewers()

    def sync_viewers(self, packet_class=None) -> None:
        if self.location is None:
            return
        server = getattr(self.location.world, "server", None)
        if server is None:
            return
        packet = self._state_packet(packet_class or self.update_packet_class)
        for player in tuple(self._viewers):
            if player.get_inventory_container(self.container_id) is not self.inventory:
                self._viewers.discard(player)
                continue
            server.send_client_socket(player, packet, "Forward")

    def open_for(self, player) -> None:
        close_open_inventory_containers(player, except_owner=self)
        player.register_inventory_container(self.container_id, self.inventory)
        self._viewers.add(player)
        server = getattr(self.location.world, "server", None)
        if server is not None:
            server.send_client_socket(
                player,
                self._state_packet(self.open_packet_class),
                "Forward",
            )

    def close_for(self, player) -> None:
        if player.open_inventory_containers.get(self.container_id) is self.inventory:
            player.unregister_inventory_container(self.container_id)
        self._viewers.discard(player)

    def close_all_viewers(self) -> None:
        for player in tuple(self._viewers):
            self.close_for(player)
            server = getattr(getattr(self.location, "world", None), "server", None)
            if server is not None:
                server.send_client_socket(
                    player,
                    {"__class__": self.closed_packet_class, "container": self.container_id},
                    "Forward",
                )

    def on_right_click(self, player) -> bool:
        self.open_for(player)
        return True

    def _mark_contents_dirty(self) -> None:
        if self.location is None:
            return
        world = self.location.world
        world.mark_chunk_dirty(int(self.location.x) // 16)
        world.invalidate_chunk_packet(int(self.location.x) // 16)
        if hasattr(world, "redstone"):
            world.redstone.changed(self)


class BrewingInventory(Inventory):
    def __init__(self, owner):
        super().__init__(4)
        self.owner_block = owner

    def can_place(self, slot, stack):
        return can_place_brewing_item(slot, stack)

    def slot_limit(self, slot, stack):
        return 1 if slot < 3 else stack.max_stack_size

    def on_changed(self):
        self.owner_block.on_inventory_changed()


@register_block
class BREWING_STAND(TickingContainerBlock):
    block_id = "brewing_stand"
    name = "item.brewingStand.name"
    _texture_path = "blocks.brewing_stand"
    has_transparent_pixels = True
    hardness = 0.5
    blast_resistance = 0.5
    preferred_tool = "pickaxe"
    requires_correct_tool = True
    solid = False
    suffocating = False
    collision_box = ((0, 0, 1, 0.125), (0.4375, 0, 0.5625, 0.875))
    light_source = 1
    open_packet_class = "BrewingStandOpen"
    update_packet_class = "BrewingStandUpdate"
    closed_packet_class = "BrewingStandClosed"

    def __init__(self, nbt=None):
        self.inventory = BrewingInventory(self)
        self.brew_time = 0
        self.brewing_ingredient = None
        self._viewers = set()
        super().__init__(nbt)
        self._last_bottles = self.bottles

    @property
    def bottles(self):
        return tuple(not self.inventory[slot].is_empty() for slot in range(3))

    @client_method
    def get_texture(self, size, client):
        properties = {f"has_bottle_{slot}": present
                      for slot, present in enumerate(self.bottles)}
        return client.resources_manager.get_block_model_texture(
            self.block_id, properties, size,
        )

    def parse_nbt(self):
        return {"items": serialize_inventory(self.inventory),
                "brew_time": self.brew_time, "ingredient": self.brewing_ingredient}

    def write_nbt(self, nbt):
        if not isinstance(nbt, dict):
            return
        restore_inventory(self.inventory, nbt.get("items", []))
        self._last_bottles = self.bottles
        self.brewing_ingredient = nbt.get("ingredient")
        time = nbt.get("brew_time", 0)
        self.brew_time = max(0, min(BREW_TICKS, time)) if type(time) is int else 0

    def _state_packet(self, packet_class):
        return {"__class__": packet_class, "container": self.container_id,
                "slots": serialize_inventory(self.inventory), "brew_time": self.brew_time}

    def _mixes(self, ingredient):
        return {
            slot: result
            for slot in range(3)
            if self.inventory[slot].material.name_id in POTION_ITEMS
            and not self.inventory[slot].is_empty()
            and (result := PotionContents.from_stack(self.inventory[slot]).mix(ingredient)) is not None
        }

    def on_inventory_changed(self):
        ingredient = self.inventory[3].material.name_id
        if self.brew_time and (ingredient != self.brewing_ingredient or not self._mixes(ingredient)):
            self.brew_time = 0
            self.brewing_ingredient = None
        bottles = self.bottles
        if bottles != self._last_bottles:
            self._last_bottles = bottles
            self.notify_state_changed()
            if self.location and hasattr(self.location.world, "redstone"):
                self.location.world.redstone.changed(self)
        else:
            self._mark_contents_dirty()
        self.sync_viewers()

    def tick_server(self):
        from src.server.item_class import EmptyItemStack

        ingredient_stack = self.inventory[3]
        ingredient = ingredient_stack.material.name_id
        if not self.brew_time and ingredient_stack.is_empty():
            return
        mixes = {} if ingredient_stack.is_empty() else self._mixes(ingredient)
        if self.brew_time:
            if not mixes or ingredient != self.brewing_ingredient:
                self.brew_time = 0
            else:
                self.brew_time -= 1
                if self.brew_time == 0:
                    for slot, result in mixes.items():
                        self.inventory[slot] = result.make_stack()
                    ingredient_stack.reduce_amount(1)
                    if ingredient_stack.is_empty():
                        self.inventory[3] = EmptyItemStack()
            if not self.brew_time:
                self.brewing_ingredient = None
        elif mixes:
            self.brew_time = BREW_TICKS
            self.brewing_ingredient = ingredient
        else:
            return
        self._mark_contents_dirty()
        self.sync_viewers()

    def on_break(self):
        from src.server.entities.item import Item
        from src.server.item_class import EmptyItemStack

        self.close_all_viewers()
        if self.location is None or getattr(self.location.world, "server", None) is None:
            return
        loc = self.location
        for slot, stack in enumerate(self.inventory):
            if not stack.is_empty():
                loc.world.spawn_entity(Item(loc.x + 0.5, loc.y + 0.25, loc.world, stack, int(loc.z)))
                self.inventory[slot] = EmptyItemStack()


@register_block
class FURNACE(TickingContainerBlock):
    open_packet_class = "FurnaceOpen"
    update_packet_class = "FurnaceUpdate"
    closed_packet_class = "FurnaceClosed"
    block_id = "furnace"
    name = "tile.furnace.name"
    _texture_path = "blocks.furnace_front_off"
    break_sound = "dig.stone"
    hardness = 3.5
    blast_resistance = 3.5
    preferred_tool = "pickaxe"
    requires_correct_tool = True
    lit = False
    _state_texture_cache = {}

    def __init__(self, nbt=None):
        self.inventory = FurnaceInventory(self)
        self.burn_time = 0
        self.burn_time_total = 0
        self.cook_time = 0
        self.cook_time_total = 200
        self._cooking_input = Inventory.copy_stack(self.inventory[0])
        self.stored_experience = 0.0
        self.stored_output_items = 0
        self._viewers = set()
        super().__init__()
        if nbt:
            self.write_nbt(nbt)

    def parse_nbt(self) -> dict:
        from src.server.inventory import serialize_inventory

        return {
            "items": serialize_inventory(self.inventory),
            "burn_time": max(0, int(self.burn_time)),
            "burn_time_total": max(0, int(self.burn_time_total)),
            "cook_time": max(0, int(self.cook_time)),
            "cook_time_total": max(1, int(self.cook_time_total)),
            "stored_experience": max(0.0, float(self.stored_experience)),
            "stored_output_items": max(0, int(self.stored_output_items)),
            "lit": bool(self.lit),
        }

    def write_nbt(self, nbt):
        import ast
        from src.server.inventory import restore_inventory

        if isinstance(nbt, str):
            nbt = ast.literal_eval(nbt)
        if not isinstance(nbt, dict):
            return
        restore_inventory(self.inventory, nbt.get("items", []))
        self._cooking_input = Inventory.copy_stack(self.inventory[0])
        for key in (
            "burn_time",
            "burn_time_total",
            "cook_time",
            "cook_time_total",
            "stored_output_items",
        ):
            try:
                value = int(nbt.get(key, getattr(self, key)))
            except (TypeError, ValueError):
                continue
            setattr(
                self, key, max(1, value) if key == "cook_time_total" else max(0, value)
            )
        try:
            self.stored_experience = max(
                0.0,
                float(nbt.get("stored_experience", self.stored_experience)),
            )
        except (TypeError, ValueError):
            pass
        self.lit = bool(nbt.get("lit", self.burn_time > 0))

    def get_texture_path(self) -> str:
        return "blocks.furnace_front_on" if self.lit else "blocks.furnace_front_off"

    @client_method
    def get_texture(self, size, client):
        size = max(1, int(round(size)))
        path = self.get_texture_path()
        original = client.resources_manager.get_texture_img(path)
        if original is None:
            return None
        key = (path, size, original)
        texture = self._state_texture_cache.get(key)
        if texture is None:
            texture = pygame.transform.scale(original, (size, size))
            self._state_texture_cache[key] = texture
            if len(self._state_texture_cache) > 16:
                self._state_texture_cache.pop(next(iter(self._state_texture_cache)))
        if self.has_transparent_pixels is None:
            self.has_transparent_pixels = (
                client.resources_manager.has_transparent_pixels(original)
            )
        return texture

    def get_light_state(self) -> tuple[bool, int, int]:
        return bool(self.solid), int(self.light_attenuation), 13 if self.lit else 0

    def _state_packet(self, packet_class="FurnaceUpdate") -> dict:
        from src.server.inventory import serialize_inventory

        packet = {
            "__class__": packet_class,
            "container": self.container_id,
            "slots": serialize_inventory(self.inventory),
            "burn_time": max(0, int(self.burn_time)),
            "burn_time_total": max(0, int(self.burn_time_total)),
            "cook_time": max(0, int(self.cook_time)),
            "cook_time_total": max(1, int(self.cook_time_total)),
            "lit": bool(self.lit),
        }
        if self.location is not None:
            packet["x"] = int(self.location.x)
            packet["y"] = int(self.location.y)
            packet["z"] = int(self.location.z)
        return packet

    def on_inventory_changed(self) -> None:
        self._update_cooking_input()
        self._mark_contents_dirty()
        self.sync_viewers()

    def _update_cooking_input(self) -> None:
        source = self.inventory[0]
        if not self._cooking_input.is_stackable_with(source, require_full_fit=False):
            self._cooking_input = Inventory.copy_stack(source)
            self.cook_time = 0

    def _set_lit(self, lit: bool) -> None:
        lit = bool(lit)
        if self.lit == lit:
            return
        self.lit = lit
        if self.location is not None:
            world = self.location.world
            world.schedule_light_recalculation(int(self.location.x) // 16)
        self.notify_state_changed()

    def _can_smelt(self, result) -> bool:
        output = self.inventory[2]
        return output.is_empty() or output.is_stackable_with(result)

    def _consume_fuel(self) -> int:
        from src.server.item_class import EmptyItemStack, ItemStack
        from src.server.materials import get_material_by_id
        from src.server.smelting import get_fuel_burn_time

        fuel = self.inventory[1]
        burn_time = get_fuel_burn_time(fuel)
        if burn_time <= 0:
            return 0
        fuel_id = fuel.material.name_id
        fuel.reduce_amount(1)
        if fuel.is_empty():
            if fuel_id == "lava_bucket":
                self.inventory[1] = ItemStack(get_material_by_id("bucket"), 1)
            else:
                self.inventory[1] = EmptyItemStack()
        self.burn_time = burn_time
        self.burn_time_total = burn_time
        return burn_time

    def _finish_smelt(self, recipe, result) -> None:
        from src.server.item_class import EmptyItemStack

        source = self.inventory[0]
        output = self.inventory[2]
        source.reduce_amount(1)
        if source.is_empty():
            self.inventory[0] = EmptyItemStack()
        if output.is_empty():
            self.inventory[2] = result
        else:
            output.amount += result.amount
        self.stored_experience += recipe.experience
        self.stored_output_items += result.amount

    def tick_server(self) -> None:
        from src.server.smelting import find_smelting_match

        old_state = (
            self.burn_time,
            self.burn_time_total,
            self.cook_time,
            self.cook_time_total,
            self.lit,
        )
        if self.burn_time > 0:
            self.burn_time -= 1

        self._update_cooking_input()
        match = find_smelting_match(self.inventory[0])
        if match is not None:
            self.cook_time_total = match[0].cooking_time
            if not self._can_smelt(match[1]):
                match = None

        if self.burn_time <= 0 and match is not None:
            self._consume_fuel()

        if self.burn_time > 0 and match is not None:
            self.cook_time += 1
            if self.cook_time >= self.cook_time_total:
                self.cook_time = 0
                self._finish_smelt(*match)
        else:
            self.cook_time = max(0, self.cook_time - 2)

        self._set_lit(self.burn_time > 0)
        new_state = (
            self.burn_time,
            self.burn_time_total,
            self.cook_time,
            self.cook_time_total,
            self.lit,
        )
        if old_state != new_state:
            self._mark_contents_dirty()
            self.sync_viewers()

    @staticmethod
    def _rounded_experience(value: float) -> int:
        base = int(value)
        return base + (1 if random.random() < value - base else 0)

    def on_output_taken(self, amount: int, player=None) -> None:
        amount = min(max(0, int(amount)), self.stored_output_items)
        if amount <= 0 or self.stored_output_items <= 0:
            return
        share = self.stored_experience * amount / self.stored_output_items
        self.stored_experience = max(0.0, self.stored_experience - share)
        self.stored_output_items -= amount
        experience = self._rounded_experience(share)
        if experience > 0 and player is not None:
            player.add_experience(experience)
        self._mark_contents_dirty()

    def on_break(self):
        if self.location is None:
            return
        from src.server.entities.item import Item
        from src.server.item_class import EmptyItemStack

        world = self.location.world
        for index in range(len(self.inventory)):
            stack = self.inventory[index]
            if stack.is_empty():
                continue
            world.spawn_entity(
                Item(
                    self.location.x + 0.5,
                    self.location.y + 0.45,
                    world,
                    stack,
                    int(self.location.z),
                )
            )
            self.inventory[index] = EmptyItemStack()
        experience = self._rounded_experience(self.stored_experience)
        if experience > 0:
            world.spawn_experience(
                self.location.x + 0.5,
                self.location.y + 0.5,
                int(self.location.z),
                experience,
            )
        self.stored_experience = 0.0
        self.stored_output_items = 0
        self.close_all_viewers()
