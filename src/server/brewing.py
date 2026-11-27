"""Java 1.8.9 brewing rules and stack-local potion contents."""

from dataclasses import dataclass
from itertools import product

from src.server.status_effects import StatusEffectInstance


BREW_TICKS = 400
POTION_ITEMS = frozenset(("potion", "splash_potion"))
BOTTLE_ITEMS = POTION_ITEMS | {"glass_bottle"}
SPLASH = 1 << 14
_DRINKABLE = 1 << 13
_LONG = 1 << 6
_STRONG = 1 << 5
_AWKWARD = 1 << 4

# Each additive ingredient sets a low-nibble pattern after nether wart.
_EFFECT_INGREDIENTS = {
    "ghast_tear": 1, "sugar": 2, "magma_cream": 3, "spider_eye": 4,
    "glistering_melon_slice": 5, "golden_carrot": 6, "rabbit_foot": 11,
    "blaze_powder": 9, "pufferfish": 13,
}
_MODIFIERS = {"nether_wart", "redstone", "glowstone_dust", "fermented_spider_eye", "gunpowder"}
INGREDIENTS = frozenset(_EFFECT_INGREDIENTS.keys() | _MODIFIERS)


@dataclass(frozen=True)
class PotionEffect:
    effect_id: str
    translation_key: str
    color: int
    duration: int = 3600
    can_amplify: bool = False


_EFFECTS = {
    1: PotionEffect("regeneration", "regeneration", 0xCD5CAB, 900, True),
    2: PotionEffect("speed", "moveSpeed", 0x7CAFC6, can_amplify=True),
    3: PotionEffect("fire_resistance", "fireResistance", 0xE49A3A),
    4: PotionEffect("poison", "poison", 0x4E9331, 900, True),
    5: PotionEffect("instant_health", "heal", 0xF82423, 1, True),
    6: PotionEffect("night_vision", "nightVision", 0x1F1FA1),
    8: PotionEffect("weakness", "weakness", 0x484D48, 1800),
    9: PotionEffect("strength", "damageBoost", 0x932423, can_amplify=True),
    10: PotionEffect("slowness", "moveSlowdown", 0x5A6C81, 1800),
    11: PotionEffect("jump_boost", "jump", 0x22FF4C, can_amplify=True),
    12: PotionEffect("instant_damage", "harm", 0x430A09, 1, True),
    13: PotionEffect("water_breathing", "waterBreathing", 0x2E5299),
    14: PotionEffect("invisibility", "invisibility", 0x7F8392),
}


@dataclass(frozen=True)
class PotionContents:
    # Keep 1.8's recipe flags inside the stack component. Identically named
    # bases can react differently to the next ingredient.
    flags: int = 0

    @classmethod
    def from_stack(cls, stack):
        raw = stack.nbt.get("potion_contents")
        flags = raw.get("brew_flags", 0) if isinstance(raw, dict) else 0
        flags = flags & 0x7FFF if type(flags) is int else 0
        if stack.material.name_id == "splash_potion":
            return cls(flags | SPLASH)
        return cls(flags & ~SPLASH)

    def make_stack(self):
        from src.server.item_class import ItemStack
        from src.server.materials import get_material_by_id

        item_id = "splash_potion" if self.flags & SPLASH else "potion"
        return ItemStack(get_material_by_id(item_id), 1, {
            "potion_contents": {"brew_flags": self.flags},
        })

    @property
    def definition(self):
        return _EFFECTS.get(self.flags & 15)

    @property
    def color(self):
        return self.definition.color if self.definition else 0x385DC6

    @property
    def name_key(self):
        if self.definition:
            return f"potion.{self.definition.translation_key}.postfix"
        if self.flags & ~SPLASH == 0:
            return "item.emptyPotion.name"
        prefix = "mundane"
        if self.flags & _AWKWARD:
            prefix = "awkward"
        elif self.flags & _STRONG:
            prefix = "thick"
        return f"potion.prefix.{prefix}"

    def display_name(self, translate):
        key = self.name_key
        name = translate(key)
        if key.startswith("potion.prefix."):
            name = f"{name} {translate('item.potion.name')}"
        if self.flags & SPLASH:
            name = f"{translate('potion.prefix.grenade')} {name}"
        return name

    def effect(self):
        definition = self.definition
        if definition is None:
            return None
        amplifier = int(definition.can_amplify and bool(self.flags & _STRONG))
        duration = definition.duration
        if duration > 1:
            if self.flags & _LONG:
                duration = duration * 8 // 3
            duration >>= amplifier
            if self.flags & SPLASH:
                duration = int(duration * 0.75 + 1)
        return StatusEffectInstance(definition.effect_id, duration, amplifier)

    def mix(self, ingredient):
        flags = self.flags
        if ingredient in _EFFECT_INGREDIENTS:
            if flags & _AWKWARD:
                flags = (flags & ~(_AWKWARD | 15)) | _EFFECT_INGREDIENTS[ingredient] | _DRINKABLE
            else:
                flags = _DRINKABLE
        elif ingredient == "nether_wart":
            flags |= _AWKWARD
        elif ingredient == "redstone":
            flags = (flags & ~(_STRONG | 128)) | _LONG
        elif ingredient == "glowstone_dust":
            flags = (flags & ~(_LONG | 128)) | _STRONG
        elif ingredient == "fermented_spider_eye":
            flags = (flags & ~(_AWKWARD | 1)) | 8 | _DRINKABLE
        elif ingredient == "gunpowder" and flags & _DRINKABLE:
            flags = (flags & ~_DRINKABLE) | SPLASH

        if flags == self.flags:
            return None
        result = PotionContents(flags)
        if not self.flags & SPLASH and flags & SPLASH:
            return result
        previous = self.effect()
        brewed = result.effect()
        if previous is None:
            return result if self.flags == 0 or brewed is not None else None
        if brewed is not None and brewed != previous:
            return result
        return None

    def apply(self, target, *, intensity=1.0, source=None):
        effect = self.effect()
        if effect is None:
            return
        undead = getattr(target, "undead", False)
        if getattr(target, "immune_to_potions", False):
            return
        if effect.effect_id in ("instant_health", "instant_damage"):
            healing = (effect.effect_id == "instant_health") != undead
            amount = int(((4 if healing else 6) << effect.amplifier) * intensity + 0.5)
            if amount <= 0:
                return
            if healing:
                target.health = min(target.max_health, target.health + amount)
                sync = getattr(target, "sync_effects", None)
                if callable(sync):
                    sync()
            else:
                from src.server.damange_type import INDIRECT_MAGIC, MAGIC

                target.apply_damage(amount, INDIRECT_MAGIC if source else MAGIC, source=source)
            return
        if effect.effect_id == "poison" and (undead or target.entity_id in {"spider", "cave_spider"}):
            return
        if effect.effect_id == "regeneration" and undead:
            return
        if self.flags & SPLASH:
            effect.duration = int(effect.duration * intensity + 0.5)
            if effect.duration <= 20:
                return
        target.add_status_effect(effect)


def creative_potions():
    """Expose the distinct obtainable effects and the four basic mixtures."""
    seen = set()
    for flags in (0, _AWKWARD, _DRINKABLE, _STRONG, SPLASH):
        yield PotionContents(flags).make_stack()
    for base, variant, delivery in product(
        _EFFECTS, (0, _LONG, _STRONG), (_DRINKABLE, SPLASH)
    ):
        contents = PotionContents(base | variant | delivery)
        effect = contents.effect()
        key = (delivery, effect.effect_id, effect.duration, effect.amplifier)
        if key not in seen:
            seen.add(key)
            yield contents.make_stack()


def can_place_brewing_item(slot, stack):
    if stack.is_empty():
        return True
    allowed = INGREDIENTS if slot == 3 else BOTTLE_ITEMS
    return stack.material.name_id in allowed
