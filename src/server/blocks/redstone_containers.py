"""Server-owned machine inventories and sided one-item transfers."""
import ast
import random

from src.server.block_class import Block
from src.server.inventory import Inventory, restore_inventory, serialize_inventory
from . import register_block
from .processing import TickingContainerBlock
from .redstone import Component, OFFSETS, OPPOSITE, sound


class MachineInventory(Inventory):
    def __init__(self, owner):
        super().__init__(owner.slots)
        self.owner_block = self.chest = owner

    def on_changed(self):
        self.owner_block.on_inventory_changed()


def container(block):
    if hasattr(block, "_menu_inventory"):
        return block._menu_inventory()
    return getattr(block, "inventory", None)


def insert(target, stack, side):
    inv = container(target)
    if inv is None:
        return False
    slots = None
    if target.block_id == "furnace":
        slots = [0] if side == 1 else [1] if side != 3 else []
    if target.block_id == "brewing_stand":
        slots = [3] if side == 1 else [0, 1, 2]
    if not inv.insert_stack(stack, slots):
        return False
    if target.block_id == "hopper" and not target.cooldown:
        target.cooldown = 8
    inv.on_changed()
    return True


def transfer_one(origin, target, side):
    inv = container(origin)
    if inv is None or container(target) is None:
        return False
    slots = range(len(inv))
    if origin.block_id == "furnace":
        slots = [2, 1] if inv[1].material.name_id == "bucket" else [2]
    elif origin.block_id == "brewing_stand":
        slots = [0, 1, 2]
    for slot in slots:
        stack = inv[slot]
        if not stack.is_empty() and insert(target, Inventory.copy_stack(stack, 1), side):
            stack.reduce_amount(1)
            inv.on_changed()
            return True
    return False


class Machine(Component, TickingContainerBlock):
    slots = 9
    directional = True
    preferred_tool = "pickaxe"
    requires_correct_tool = True
    hardness = 3.5
    open_packet_class = "ChestOpen"
    update_packet_class = "ChestUpdate"
    closed_packet_class = "ChestClosed"

    def __init__(self, nbt=None):
        self.inventory = MachineInventory(self)
        self._viewers = set()
        super().__init__(nbt)

    def on_load(self):
        # Only the circuit scheduler drives these blocks.
        pass

    def on_unload(self):
        self.close_all_viewers()

    def parse_nbt(self):
        return {**super().parse_nbt(), "items": serialize_inventory(self.inventory)}

    def write_nbt(self, nbt):
        data = dict(ast.literal_eval(nbt) if isinstance(nbt, str) else nbt)
        restore_inventory(self.inventory, data.pop("items", []))
        Block.write_nbt(self, data)

    def _state_packet(self, packet_class):
        return {"__class__": packet_class, "machine": self.block_id,
                "container": self.container_id, "slots": serialize_inventory(self.inventory)}

    def on_inventory_changed(self):
        self._mark_contents_dirty()
        if self._viewers:
            self.sync_viewers()

    def on_break(self):
        from src.server.entities.item import Item
        loc = self.location
        if getattr(loc.world, "server", None):
            self.close_all_viewers()
            for stack in self.inventory:
                if not stack.is_empty():
                    loc.world.spawn_entity(Item(loc.x+.5, loc.y+.45, loc.world, stack, loc.z))


@register_block
class HOPPER(Machine):
    has_transparent_pixels = True
    slots = 5
    block_id = "hopper"
    name = "tile.hopper.name"
    _texture_path = "blocks.hopper_outside"
    facing = 3
    redstone_conducting = suffocating = False
    light_attenuation = 1

    def has_open_container(self):
        # A drag can span several ticks. Keep only the affected line awake
        # until its last viewer finishes, including both halves of a chest.
        loc = self.location
        return self._viewers or any(
            getattr(loc.world.get_block(loc.add(*OFFSETS[d])), "_viewers", None)
            for d in (1, self.facing)
        )

    def open_for(self, player):
        super().open_for(player)
        self.location.world.redstone.changed(self)

    def transfer(self, network, p):
        if self.cooldown > 0:
            self.cooldown -= 1
        if self.cooldown or self.powered:
            return
        loc = self.location
        world = loc.world
        target = world.get_block(loc.add(*OFFSETS[self.facing]))
        moved = transfer_one(self, target, OPPOSITE[self.facing])
        above = world.get_block(loc.add(0, 1, 0))
        top = (p[0], p[1]+1, p[2])
        if container(above) is None:
            above = next((e for e in network.touching(top)
                          if "minecart" in e.entity_id and hasattr(e, "inventory")), above)
        if container(above) is not None:
            moved |= transfer_one(above, self, 1)
        else:
            for q in (p, top):
                for e in network.touching(q, "item"):
                    if self.inventory.insert_stack(e.item):
                        if e.item.is_empty():
                            world.remove_entity(e)
                        moved = True
                        self.on_inventory_changed()
                        break
        if moved:
            self.cooldown = 8


@register_block
class DROPPER(Machine):
    block_id = "dropper"
    name = "tile.dropper.name"
    _texture_path = "blocks.dropper_front_horizontal"

    def dispense(self):
        from src.server.entities.item import Item
        loc = self.location
        world = loc.world
        dx, dy, dz = OFFSETS[self.facing]
        dest = loc.add(dx, dy, dz)
        choices = [s for s in self.inventory if not s.is_empty()]
        if not choices or not world.is_position_loaded(dest.x, dest.y, dest.z):
            sound(self, pitch=.8)
            return
        stack = random.choice(choices)
        target = world.get_block(dest)
        if self.block_id == "dropper" and container(target) is not None:
            if not insert(target, Inventory.copy_stack(stack, 1), OPPOSITE[self.facing]):
                return
        elif self.block_id == "dispenser" and self.activate(stack, dest, target, dx, dy):
            self.on_inventory_changed()
            return
        else:
            item = Item(loc.x+.375+dx*.72, loc.y+.375+dy*.72, world, Inventory.copy_stack(stack, 1), loc.z)
            item.motion.x, item.motion.y = dx*.2, dy*.2+.1
            world.spawn_entity(item)
        stack.reduce_amount(1)
        self.on_inventory_changed()
        sound(self)


@register_block
class DISPENSER(DROPPER):
    block_id = "dispenser"
    name = "tile.dispenser.name"
    _texture_path = "blocks.dispenser_front_horizontal"

    def activate(self, stack, dest, target, dx, dy):
        from src.server.brewing import PotionContents
        from src.server.entities.arrow import Arrow
        from src.server.entities.egg import Egg
        from src.server.entities.nether import SmallFireball
        from src.server.entities.primed_tnt import PrimedTNT
        from src.server.entities.snow_ball import SnowBall
        from src.server.entities.splash_potion import SplashPotion
        from src.server.item_class import ItemStack
        from src.server.materials import get_material_by_id
        from . import get_block_by_id
        from .fire import FIRE

        key = stack.material.name_id
        projectile = {"arrow": Arrow, "egg": Egg, "snowball": SnowBall,
                      "splash_potion": SplashPotion, "fire_charge": SmallFireball}.get(key)
        world = dest.world
        if projectile:
            kwargs = {"contents": PotionContents.from_stack(stack)} if key == "splash_potion" else {}
            entity = projectile(dest.x+.5, dest.y+.5, world, dest.z, **kwargs)
            entity.x -= entity.width / 2
            entity.y -= entity.height / 2
            entity.shoot(dx, dy+.1, speed=1.1)
            world.spawn_entity(entity)
            sound(self, "random.bow")
        elif key == "bone_meal":
            if not stack.material.fertilize(target):
                return True
        elif getattr(stack.material, "equipment_slot", None) in ("head", "chest", "legs", "feet"):
            slot = stack.material.equipment_slot
            for player in tuple(world.server.players):
                if (player.world is world and getattr(player, "z", 0) == dest.z and player.health > 0
                        and player.gamemode.name_id != "spectator" and player.equipment[slot].is_empty()
                        and player.x < dest.x+1 and player.x+player.width > dest.x
                        and player.y < dest.y+1 and player.y+player.height > dest.y):
                    player.set_equipped_item(slot, Inventory.copy_stack(stack, 1))
                    break
            else:
                return False
        elif key == "bucket" and getattr(target, "is_source", False):
            from src.server.entities.item import Item
            world.set_block(get_block_by_id("air"), dest)
            result = ItemStack(get_material_by_id(target.block_id + "_bucket"))
            stack.reduce_amount(1)
            if not self.inventory.insert_stack(result):
                world.spawn_entity(Item(dest.x+.4, dest.y+.4, world, result, dest.z))
            return True
        elif key in ("water_bucket", "lava_bucket"):
            if not get_block_by_id(key.removesuffix("_bucket")).place_at(dest):
                return False
            stack.reduce_amount(1)
            self.inventory.insert_stack(ItemStack(get_material_by_id("bucket")))
            return True
        elif key.endswith("minecart") and target.block_id.endswith("rail"):
            from src.server.entity_registry import create_entity
            world.spawn_entity(create_entity(key, dest.x+.01, dest.y+.0625, world, dest.z))
        elif key == "tnt":
            world.spawn_entity(PrimedTNT(dest.x+.01, dest.y, dest.z, world))
            sound(self, "game.tnt.primed")
        elif key == "flint_and_steel":
            if target.block_id == "air":
                world.set_block(FIRE(), dest)
            elif target.block_id == "tnt":
                target.prime()
            else:
                return True
            stack.hurt_and_break(1)
            return True
        else:
            return False
        stack.reduce_amount(1)
        return True
