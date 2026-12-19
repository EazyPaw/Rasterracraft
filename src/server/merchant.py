"""Minecraft 1.8.9 villager careers and server-owned merchant inventory."""

from dataclasses import dataclass, field
from threading import RLock
from uuid import uuid4

from src.server.enchanting import RULES, build_enchantments
from src.server.enchantments import get_enchantment
from src.server.inventory import Inventory, payload_to_stack, serialize_inventory
from src.server.item_class import EmptyItemStack, ItemStack
from src.server.materials import get_material_by_id


WOOL_COLORS = (
    "white", "orange", "magenta", "light_blue", "yellow", "lime", "pink", "gray",
    "light_gray", "cyan", "purple", "blue", "brown", "green", "red", "black",
)

# Socket handlers run on separate threads from the world tick. Closing a
# session and settling its result must agree on which inputs still belong to it.
MERCHANT_LOCK = RLock()

# Negative prices sell that many items for one emerald. Preserve the original
# endpoint order, including the reversed apple and cookie ranges in PriceInfo.
CAREERS = (
    (
        ("farmer", (
            (("buy", "wheat", 18, 22), ("buy", "potato", 15, 19),
             ("buy", "carrot", 15, 19), ("sell", "bread", -4, -2)),
            (("buy", "pumpkin", 8, 13), ("sell", "pumpkin_pie", -3, -2)),
            (("buy", "melon", 7, 12), ("sell", "apple", -5, -7)),
            (("sell", "cookie", -6, -10), ("sell", "cake", 1, 1)),
        )),
        ("fisherman", (
            (("buy", "string", 15, 20), ("buy", "coal", 16, 24),
             ("exchange", "cod", 6, 6, "cooked_cod", 6, 6)),
            (("gear", "fishing_rod", 7, 8),),
        )),
        ("shepherd", (
            (("buy", "white_wool", 16, 22), ("sell", "shears", 3, 4)),
            tuple(("sell", color + "_wool", 1, 2) for color in WOOL_COLORS),
        )),
        ("fletcher", (
            (("buy", "string", 15, 20), ("sell", "arrow", -12, -8)),
            (("sell", "bow", 2, 3), ("exchange", "gravel", 10, 10, "flint", 6, 10)),
        )),
    ),
    (
        ("librarian", (
            (("buy", "paper", 24, 36), ("book",)),
            (("buy", "book", 8, 10), ("sell", "compass", 10, 12), ("sell", "bookshelf", 3, 4)),
            (("buy", "written_book", 2, 2), ("sell", "clock", 10, 12), ("sell", "glass", -5, -3)),
            (("book",),),
            (("book",),),
            (("sell", "name_tag", 20, 22),),
        )),
    ),
    (
        ("cleric", (
            (("buy", "rotten_flesh", 36, 40), ("buy", "gold_ingot", 8, 10)),
            (("sell", "redstone", -4, -1), ("sell", "lapis_lazuli", -2, -1)),
            (("sell", "ender_eye", 7, 11), ("sell", "glowstone", -3, -1)),
            (("sell", "experience_bottle", 3, 11),),
        )),
    ),
    (
        ("armor", (
            (("buy", "coal", 16, 24), ("sell", "iron_helmet", 4, 6)),
            (("buy", "iron_ingot", 7, 9), ("sell", "iron_chestplate", 10, 14)),
            (("buy", "diamond", 3, 4), ("gear", "diamond_chestplate", 16, 19)),
            (("sell", "chainmail_boots", 5, 7), ("sell", "chainmail_leggings", 9, 11),
             ("sell", "chainmail_helmet", 5, 7), ("sell", "chainmail_chestplate", 11, 15)),
        )),
        ("weapon", (
            (("buy", "coal", 16, 24), ("sell", "iron_axe", 6, 8)),
            (("buy", "iron_ingot", 7, 9), ("gear", "iron_sword", 9, 10)),
            (("buy", "diamond", 3, 4), ("gear", "diamond_sword", 12, 15),
             ("gear", "diamond_axe", 9, 12)),
        )),
        ("tool", (
            (("buy", "coal", 16, 24), ("gear", "iron_shovel", 5, 7)),
            (("buy", "iron_ingot", 7, 9), ("gear", "iron_pickaxe", 9, 11)),
            (("buy", "diamond", 3, 4), ("gear", "diamond_pickaxe", 12, 15)),
        )),
    ),
    (
        ("butcher", (
            (("buy", "porkchop", 14, 18), ("buy", "chicken", 14, 18)),
            (("buy", "coal", 16, 24), ("sell", "cooked_porkchop", -7, -5),
             ("sell", "cooked_chicken", -8, -6)),
        )),
        ("leather", (
            (("buy", "leather", 9, 12), ("sell", "leather_leggings", 2, 4)),
            (("gear", "leather_chestplate", 7, 12),),
            (("sell", "saddle", 8, 10),),
        )),
    ),
)


@dataclass
class TradeOffer:
    payment: ItemStack
    result: ItemStack
    second: ItemStack = field(default_factory=EmptyItemStack)
    uses: int = 0
    max_uses: int = 7
    reward_exp: bool = True

    @property
    def disabled(self):
        return self.uses >= self.max_uses

    def to_dict(self):
        return {
            "stacks": serialize_inventory((self.payment, self.second, self.result)),
            "uses": self.uses, "max_uses": self.max_uses, "reward_exp": self.reward_exp,
        }

    @classmethod
    def from_dict(cls, data):
        payment, second, result = (payload_to_stack(entry) for entry in data["stacks"])
        if payment.is_empty() or result.is_empty():
            raise ValueError("Trade requires payment and result")
        return cls(payment, result, second, max(0, int(data.get("uses", 0))),
                   max(1, int(data.get("max_uses", 7))), bool(data.get("reward_exp", True)))

    def matches(self, first, second):
        return self._matches_stack(first, self.payment) and self._matches_stack(second, self.second)

    @staticmethod
    def _matches_stack(stack, required):
        if required.is_empty():
            return stack.is_empty()
        return (
            not stack.is_empty() and stack.material == required.material
            and stack.amount >= required.amount and stack.get_damage() == required.get_damage()
            and all(stack.nbt.get(key) == value for key, value in required.nbt.items())
        )


def create_offer(rule, rng):
    kind, *args = rule
    emerald = get_material_by_id("emerald")
    if kind == "book":
        enchantment = rng.choice([entry for key in RULES if (entry := get_enchantment(key))])
        level = rng.randint(1, enchantment.max_level)
        price = min(64, 2 + rng.randrange(5 + level * 10) + 3 * level)
        result = ItemStack(get_material_by_id("enchanted_book"))
        result.set_enchantment(enchantment.id, level)
        return TradeOffer(ItemStack(get_material_by_id("book")), result, ItemStack(emerald, price))

    item_id, low, high, *extra = args
    material = get_material_by_id(item_id)
    if material.name_id == "air":
        return None
    price = rng.randint(low, max(low, high))
    if kind == "buy":
        return TradeOffer(ItemStack(material, price), ItemStack(emerald))
    if kind == "exchange":
        output, low, high = extra
        result = get_material_by_id(output)
        if result.name_id == "air":
            return None
        return TradeOffer(ItemStack(material, price), ItemStack(result, rng.randint(low, high)),
                          ItemStack(emerald))
    if price < 0:
        return TradeOffer(ItemStack(emerald), ItemStack(material, -price))
    result = ItemStack(material)
    if kind == "gear":
        for key, level in build_enchantments(result, rng.randint(5, 19), rng).items():
            result.set_enchantment(key, level)
    return TradeOffer(ItemStack(emerald, price), result)


class MerchantInventory(Inventory):
    persist_player_inputs = True
    inventory_quick_move_only = True

    def __init__(self, villager, player):
        super().__init__(3)
        self.villager = villager
        self.player = player
        self.container_id = "merchant:" + uuid4().hex
        self.selected = 0
        self.match = None
        self.closed = False
        self.sound_cooldown = 0

    def can_use(self):
        v, p = self.villager, self.player
        return (
            not self.closed and v.trade_session is self and not v.removed and v.health > 0
            and p.world is v.world and getattr(p, "z", 0) == v.z
            and p.health > 0 and not p.sleeping and not v.in_fluid
            and getattr(p.gamemode, "name_id", None) != "spectator"
            and v.calc_entity_distance(p) <= 4
        )

    def can_place(self, slot, stack):
        return slot in (0, 1)

    def can_take(self, slot, player):
        # The preview is settled by take_result, which requires room for the
        # entire output before it consumes any input.
        return slot in (0, 1)

    def select(self, index):
        if type(index) is int and 0 <= index < len(self.villager.offers):
            self.selected = index
        self.on_changed()

    def refresh(self):
        with MERCHANT_LOCK:
            self.match = None
            offers = self.villager.offers
            candidates = offers[self.selected:self.selected + 1] if self.selected else offers
            orders = ((1, 0),) if self[0].is_empty() else ((0, 1), (1, 0))
            for first, second in orders:
                offer = next((offer for offer in candidates if offer.matches(self[first], self[second])), None)
                if offer is not None and not offer.disabled:
                    self.match = (offer, first, second)
                    break
            self[2] = Inventory.copy_stack(self.match[0].result) if self.match else EmptyItemStack()

    def send(self, packet_class="MerchantUpdate"):
        self.player.world.server.send_client_socket(self.player, {
            "__class__": packet_class, "container": self.container_id,
            "title": self.villager.get_display_name_data(), "selected": self.selected,
            "slots": serialize_inventory(self),
            "offers": [offer.to_dict() for offer in self.villager.offers],
        }, "Forward")

    def tick(self):
        if not self.can_use():
            self.close()
            return
        self.sound_cooldown = max(0, self.sound_cooldown - 1)

    def on_changed(self):
        self.refresh()
        if not self.sound_cooldown and any(not self[i].is_empty() for i in (0, 1)):
            self.villager.trade_sound("yes" if self.match else "no")
            self.sound_cooldown = 20
        self.send()

    def take_result(self, destination, slot=None):
        with MERCHANT_LOCK:
            if not self.can_use():
                return
            self.refresh()
            if not self.match:
                return
            offer = self.match[0]
            repeat = destination == "inventory" and slot is None
            while self.match and self.match[0] is offer:
                if not self._take_one(destination, slot) or not repeat:
                    break
            self.send()
            self.player.sync_inventory()

    def _take_one(self, destination, slot):
        offer, first, second = self.match
        stack = Inventory.copy_stack(offer.result)
        player = self.player
        if destination == "inventory":
            slots = player.PLAYER_JAVA_RECEIVE_ORDER if slot is None else (slot,)
            if player.inventory.capacity_for(stack, slots) < stack.amount:
                return False
            player.inventory.insert_stack(stack, slots)
        elif destination == "cursor":
            cursor = player.cursor_stack
            if cursor.is_empty():
                player.cursor_stack = stack
            elif cursor.is_stackable_with(stack):
                cursor.amount += stack.amount
            else:
                return False
        elif destination != "drop":
            return False

        for index, cost in ((first, offer.payment), (second, offer.second)):
            if not cost.is_empty():
                self[index].reduce_amount(cost.amount)
                if self[index].is_empty():
                    self[index] = EmptyItemStack()
        if destination == "drop":
            player.drop_item_stack(stack, pickup_delay=40)
        self.sound_cooldown = 20
        self.villager.complete_trade(offer)
        self.refresh()
        return True

    def close(self):
        with MERCHANT_LOCK:
            if self.closed:
                return
            self.closed = True
            p = self.player
            if self.villager.trade_session is self:
                self.villager.trade_session = None
            cursor = p.cursor_stack
            p.cursor_stack = EmptyItemStack()
            if not cursor.is_empty():
                p.drop_item_stack(cursor, pickup_delay=40)
            for index in (0, 1):
                stack = self[index]
                self[index] = EmptyItemStack()
                if not stack.is_empty():
                    p.drop_item_stack(stack, pickup_delay=40)
            self[2] = EmptyItemStack()
            p.unregister_inventory_container(self.container_id)
            p.sync_inventory()
            p.world.server.send_client_socket(p, {
                "__class__": "MerchantClosed", "container": self.container_id,
            }, "Forward")
