# Commented and arranged by ChatGPT
import pygame
import math
import random

from src.client.resources_manager import transkey
from src.server.utils import client_method
from src.server.location import Location
from src.server.status_effects import StatusEffectInstance


class Material:
    name_id = "null"
    name = "Null"
    max_stack_size = 64
    _texture_path = None
    texture_shadow = False
    texture_size = 1.0
    _original_texture = None
    _last_scaled = None
    _scaled_texture_cache = {}
    name_space_key = "minecraft"
    attribute_modifiers = ()
    Tags = ()
    crafting_remainder: str | None = None
    enchantment_glint = False
    tooltip_color = None

    def __init__(self):
        self.texture_cache = {}

    @classmethod
    @client_method
    def get_texture(cls, size: float, client):
        """
        获取缩放后的纹理（支持浮点倍率）
        (client 参数由 @client_only 自动注入)
        :param size: 缩放倍率（如 2.0 表示放大 2 倍）
        :param client: 客户端实例
        :return: 缩放后的 Surface
        """
        if cls._texture_path is None:
            return None

        original = client.resources_manager.get_texture_img(cls._texture_path)
        if original is None:
            return None
        cls._original_texture = original

        # 缩放结果必须按尺寸缓存。旧实现只记录最后一次尺寸，但命中时
        # 返回了未缩放原图，导致热栏/背包或全屏切换后苹果、面包等忽然变小。
        key = (round(float(size), 4), original)
        # 每种 Material 必须拥有独立缓存；直接使用继承来的类属性会让
        # 苹果与面包在相同 GUI 缩放下互相复用错误纹理。
        cache = cls.__dict__.get("_scaled_texture_cache")
        if cache is None:
            cache = {}
            cls._scaled_texture_cache = cache
        cached = cache.get(key)
        if cached is not None:
            return cached

        original_width = original.get_width()
        original_height = original.get_height()
        new_width = max(1, int(round(original_width * size)))
        new_height = max(1, int(round(original_height * size)))
        texture = pygame.transform.scale(original, (new_width, new_height))
        cls._last_scaled = key
        cache[key] = texture
        if len(cache) > 64:
            cache.pop(next(iter(cache)))
        return texture

    @classmethod
    @client_method
    def get_texture_animation_key(cls, client):
        if cls._texture_path is None:
            return None
        return client.resources_manager.get_texture_animation_key(cls._texture_path)

    def __eq__(self, other):
        """
        比较两个 Material 实例是否相等。
        基于 name_id 而非对象身份，确保不同实例的同种材料（如两个 DIRT()）可以互相堆叠。
        """
        if isinstance(other, Material):
            return self.name_id == other.name_id
        return NotImplemented

    def __hash__(self):
        """
        基于 name_id 的哈希值，与 __eq__ 保持一致。
        """
        return hash(self.name_id)

    def __str__(self):
        return self.name_id

    def get_name(self) -> str:
        """返回用于 HUD、背包等界面的可读物品名称。"""
        return transkey(self.name)

    @classmethod
    def get_default_attribute_modifiers(cls):
        return tuple(cls.attribute_modifiers)

    @client_method
    def get_anchor(self):
        return {"anchor": (0.5, 0.9), "offset": (0, 0), "scale": 0.5, "rotation": -90}

    def right_click(self, stack, holder, *, target=None, context=None) -> bool:
        """Use ``stack`` from ``holder`` after block interaction declined it.

        The server is the only caller allowed to turn this result into gameplay
        state.  Materials which support right-click use override this method.
        """
        if not getattr(self, "ignites_blocks", False) or target is None:
            return False
        from src.server.blocks import FIRE, activate_nether_portal

        world = holder.world
        fire = FIRE()
        location = fire.get_placement_location(target, context=context)
        if location is None or location.world is not world:
            return False
        x, y, z = int(location.x), int(location.y), int(location.z)
        if (not 0 <= y < world.attribute.MAX_BUILD_HEIGHT
                or z not in (0, 1)
                or x // 16 not in holder.client_loaded_regions
                or not world.is_chunk_loaded(x // 16)
                or not holder.can_reach_block(x, y, z)
                or world.get_block(x, y, z).block_id != "air"):
            return False
        if not activate_nether_portal(world, x, y, z):
            if not fire.can_survive_at(world, x, y, z):
                return False
            world.set_block(fire, location)
            if world.get_block(location) is not fire:
                return False
        self.on_successful_block_use(stack, holder, target)
        world.server.broadcast_sound(
            "fire.ignite", x + 0.5, y + 0.5, z, world=world
        )
        holder.sync_inventory()
        return True

    def consume(self, stack, consumer) -> bool:
        """Finish consuming ``stack``. Non-consumable materials return False."""
        return False


class DamageableItem(Material):
    max_stack_size = 1
    max_damage = 0

    def damage_stack(self, stack, amount: int, holder=None) -> bool:
        return stack.hurt_and_break(amount, holder)

    def on_mined_block(self, stack, holder, block) -> bool:
        return False

    def on_post_hurt_enemy(self, stack, holder, target) -> bool:
        return False

    def on_successful_block_use(self, stack, holder, block) -> bool:
        return False

    def on_successful_entity_interaction(self, stack, holder, target) -> bool:
        return False


class Food(Material):
    drink = False
    food_value = 0
    saturation_modifier = 0.0
    consume_duration_ticks = 32
    always_edible = False
    # (effect id, duration in ticks, zero-based amplifier, application chance)
    consumption_effects = ()

    def can_consume(self, consumer) -> bool:
        checker = getattr(consumer, "can_consume_food", None)
        if callable(checker):
            return bool(checker(self))
        food_level = getattr(consumer, "food_level", None)
        if food_level is None:
            return True
        return bool(self.always_edible or float(food_level) < 20.0)

    def on_consume(self, consumer) -> None:
        handler = getattr(consumer, "consume_food", None)
        if callable(handler):
            handler(self)
        add_effect = getattr(consumer, "add_status_effect", None)
        if not callable(add_effect):
            return
        for effect_id, duration, amplifier, chance in self.consumption_effects:
            chance = max(0.0, min(1.0, float(chance)))
            if chance < 1.0 and random.random() >= chance:
                continue
            add_effect(StatusEffectInstance(effect_id, duration, amplifier))

    def right_click(self, stack, holder, *, target=None, context=None) -> bool:
        if stack is None or stack.is_empty() or not self.can_consume(holder):
            return False
        request_eating = getattr(holder, "request_eating", None)
        return callable(request_eating) and bool(request_eating(stack))

    def consume(self, stack, consumer) -> bool:
        if stack is None or stack.is_empty() or not self.can_consume(consumer):
            return False
        self.on_consume(consumer)
        mode = getattr(getattr(consumer, "gamemode", None), "name_id", "survival")
        if mode != "creative":
            stack.reduce_amount(1)
        return True


def create_block_for_placement(stack):
    create_block = getattr(stack.material, "create_block", None)
    block = create_block() if callable(create_block) else None
    if getattr(block, "workstation_kind", None) == "anvil":
        block.damage = max(0, min(2, int(stack.nbt.get("anvil_damage", block.damage))))
    return block


class BlockItem(Material):
    target_block_id = None
    texture_size = 0.7
    texture_shadow = True

    @classmethod
    def create_block(cls):
        if cls.target_block_id is None:
            return None
        from src.server.blocks import get_block_by_id

        return get_block_by_id(cls.target_block_id)

    def right_click(self, stack, holder, *, target=None, context=None) -> bool:
        place = getattr(holder, "place_block_item", None)
        return callable(place) and bool(place(stack, target, context))

    @classmethod
    @client_method
    def get_texture(cls, size: float, client):
        block = cls.create_block()
        if block is None:
            return None
        block_size = max(1, int(round(16 * size)))

        player = getattr(client, "client_player", None)
        block.location = Location(
            client.client_world,
            math.floor(player.x) if player is not None else 0,
            math.floor(player.y) if player is not None else 0,
            0,
        )
        prepare_preview = getattr(block, "prepare_item_preview", None)
        if callable(prepare_preview):
            prepare_preview()
        return block.get_texture(block_size, client=client)

    @classmethod
    @client_method
    def get_texture_animation_key(cls, client):
        sentinel = object()
        texture_path = cls.__dict__.get("_animation_texture_path", sentinel)
        if texture_path is sentinel:
            block = cls.create_block()
            if block is None:
                texture_path = None
            else:
                path_getter = getattr(block, "get_texture_path", None)
                texture_path = (
                    path_getter() if callable(path_getter) else block._texture_path
                )
            cls._animation_texture_path = texture_path
        if texture_path is None:
            return None
        return client.resources_manager.get_texture_animation_key(texture_path)


class Projectile(Material): ...
