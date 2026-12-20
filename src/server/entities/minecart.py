"""Rail vehicles. The 2.5D track follows the X axis of its own layer."""
import math

from src.server.blocks.processing import TickingContainerBlock
from src.server.blocks.redstone_containers import MachineInventory, transfer_one
from src.server.entity import Entity
from src.server.entity_registry import register_entity
from src.server.inventory import restore_inventory, serialize_inventory
from src.server.item_class import ItemStack
from src.server.location import Location
from src.server.materials import get_material_by_id


class CartRenderer:
    def __init__(self, entity):
        self.entity = entity
        self.sprite = get_material_by_id(entity.entity_id)

    def update(self):
        pass

    def draw(self):
        e = self.entity
        render = e.client.render
        size = round(render.block_size)
        image = self.sprite.get_texture(size / 16, client=e.client)
        image = render.get_tinted_surface(image, render.get_world_light_tint(e.x+.5, e.y))
        x, y = render.trans_world_location((e.x+.49, e.y+.4))
        render.blit(image, (round(x-size/2), round(y-size/2)))


@register_entity(renderer=CartRenderer)
class Minecart(Entity):
    entity_id = "minecart"
    translation_key = "entity.Minecart.name"
    slots = 0
    rider = None
    fuse = -1
    fuel = 0
    cooldown = 0

    def __init__(self, x, y, world, z=0):
        super().__init__(x, y, world)
        self.z = z
        self.width, self.height = .98, .7
        self.max_health = self.health = 4
        self.drops = [ItemStack(get_material_by_id(self.entity_id), 1)]
        self._viewers = set()
        if self.slots:
            self.inventory = MachineInventory(self)
            self.inventory.owner_block = None
            self.inventory.owner_entity = self

    @property
    def location(self):
        return Location(self.world, math.floor(self.x+.49), math.floor(self.y), self.z)

    @property
    def block_id(self):
        return self.entity_id

    @property
    def container_id(self):
        return "cart:" + str(self.uuid)

    open_packet_class = "ChestOpen"
    update_packet_class = "ChestUpdate"
    closed_packet_class = "ChestClosed"
    open_for = TickingContainerBlock.open_for
    close_for = TickingContainerBlock.close_for
    close_all_viewers = TickingContainerBlock.close_all_viewers
    sync_viewers = TickingContainerBlock.sync_viewers

    def _state_packet(self, packet_class):
        return {"__class__": packet_class, "container": self.container_id,
                "machine": "hopper" if self.slots == 5 else None,
                "slots": serialize_inventory(self.inventory)}

    def on_inventory_changed(self):
        if self._viewers:
            self.sync_viewers()
        self.world.redstone.changed(self)

    def get_persistent_data(self):
        return {"items": serialize_inventory(getattr(self, "inventory", ())),
                "fuse": self.fuse, "fuel": self.fuel, "cooldown": self.cooldown}

    def read_persistent_data(self, data):
        if self.slots:
            restore_inventory(self.inventory, data.get("items", ()))
        self.fuse = int(data.get("fuse", -1))
        self.fuel = max(0, int(data.get("fuel", 0)))
        self.cooldown = max(0, int(data.get("cooldown", 0)))

    def interact(self, player, held_stack):
        if self.slots:
            self.open_for(player)
        elif self.entity_id == "furnace_minecart":
            if held_stack.material.name_id in ("coal", "charcoal") and self.fuel <= 28400:
                if player.gamemode.name_id != "creative":
                    held_stack.reduce_amount(1)
                self.fuel += 3600
            self.motion.x = .2 if player.x < self.x else -.2
        elif self.entity_id == "minecart" and self.rider is None and not getattr(player, "_cart", None):
            self.rider = player
            player._cart = self
        else:
            self.motion.x = .2 if player.x < self.x else -.2
        return True

    def eject(self):
        if self.rider:
            self.rider._cart = None
            self.rider = None

    def die(self):
        self.eject()
        self.close_all_viewers()
        if self.slots:
            self.drops.extend(self.inventory)
        super().die()

    def update(self):
        if self.health <= 0:
            self.die()
            return
        self.tick_damage_state()
        loc = self.location
        rail = self.world.get_block(loc)
        if not rail.block_id.endswith("rail"):
            for dy in (-1, 1):
                candidate = self.world.get_block(loc.add(0, dy, 0))
                if candidate.block_id.endswith("rail") and (dy == 1 or candidate.mask):
                    loc, rail = candidate.location, candidate
                    break
        active = rail.block_id == "activator_rail" and rail.powered
        if self.rider and (active or self.rider.world is not self.world or self.rider.health <= 0
                           or self.rider not in self.world.server.players or self.rider.sneaking
                           or abs(self.rider.x-self.x) > 2 or abs(self.rider.y-self.y) > 2):
            self.eject()
        if self.entity_id == "tnt_minecart":
            if active and self.fuse < 0:
                self.fuse = 80
            if self.fuse == 0:
                self.world.remove_entity(self)
                self.world.spawn_explosion(loc.add(.5, .3, 0), power=4, source=self)
                return
            if self.fuse > 0:
                self.fuse -= 1
        if self.slots == 5 and not active:
            if self.cooldown > 0:
                self.cooldown -= 1
            elif transfer_one(self.world.get_block(loc.add(0, 1, 0)), self, 1):
                self.cooldown = 4
            else:
                for item in self.world.redstone.touching((loc.x, loc.y, loc.z), "item"):
                    if self.inventory.insert_stack(item.item):
                        if item.item.is_empty():
                            self.world.remove_entity(item)
                        self.on_inventory_changed()
                        self.cooldown = 4
                        break
        if not rail.block_id.endswith("rail"):
            self.move_update()
            return
        offset = self.x + .49 - loc.x
        self.y = loc.y + .0625 + (offset if rail.mask > 0 else 1-offset if rail.mask else 0)
        self.motion.y = 0
        speed = self.motion.x - rail.mask / 128
        if self.fuel > 0:
            self.fuel -= 1
            speed = math.copysign(.2, speed)
        if rail.block_id == "powered_rail":
            if not rail.powered:
                speed = speed*.5 if abs(speed) >= .03 else 0
            elif abs(speed) > .01:
                speed += math.copysign(.06, speed)
            else:
                for sign in (-1, 1):
                    if self.world.get_block(loc.add(sign, 0, 0)).solid:
                        speed = -.02 * sign
                        break
        speed = min(.4, max(-.4, speed))
        front = math.floor(self.x + speed + (.98 if speed > 0 else 0))
        uphill = rail.mask and front == loc.x + rail.mask
        if (not self.world.is_position_loaded(front, loc.y, loc.z)
                or self.world.get_block(front, loc.y + int(bool(uphill)), loc.z).solid):
            speed = 0
        self.x += speed
        self.motion.x = speed * (.997 if self.rider else .96)
        if self.rider:
            self.rider.x = self.x + (.98 - self.rider.width)/2
            self.rider.y = self.y + .35
            self.rider.fall_distance = 0


@register_entity
class ChestMinecart(Minecart):
    entity_id = "chest_minecart"
    slots = 27


@register_entity
class HopperMinecart(Minecart):
    entity_id = "hopper_minecart"
    slots = 5


@register_entity
class FurnaceMinecart(Minecart):
    entity_id = "furnace_minecart"


@register_entity
class TNTMinecart(Minecart):
    entity_id = "tnt_minecart"
