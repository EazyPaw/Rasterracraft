# Commented and arranged by ChatGPT
from abc import ABC

import ast
import logging
from dataclasses import dataclass

import pygame

from src.client.resources_manager import transkey
from src.server.utils import is_safe_value, client_method

from src.server.location import Location
from src.server.material_class import Material
from src.server.block_collision import (
    FULL_BLOCK,
    BlockCollisionBox,
    coerce_collision_shape,
)

BLOCK_EXPERIENCE = {
    "coal_ore": (0, 2),
    "diamond_ore": (3, 7),
    "emerald_ore": (3, 7),
    "lapis_ore": (2, 5),
    "redstone_ore": (1, 5),
}


@dataclass(frozen=True)
class PlacementContext:
    """射线选面后的通用放置上下文。

    ``hit_face`` 使用 ``top``、``bottom``、``left``、``right`` 表示射线
    进入目标方块的面；坐标系与世界方块一致，y 轴向上。方块只需消费
    自己关心的字段，新增需要定向放置的方块无需改动游戏模式。
    """

    hit_face: str | None
    ray_origin: tuple[float, float]
    ray_direction: tuple[float, float]
    target_z: int
    fore_place: bool = False

    @property
    def placement_face(self) -> str | None:
        """返回方块应贴着放置的目标面。"""
        return self.hit_face


@dataclass(frozen=True)
class BlockDrop:
    material_type: type[Material]
    amount: int = 1
    nbt: dict | None = None

    def create_stack(self):
        if self.amount <= 0:
            raise ValueError("Block drop amount must be positive")
        from src.server.item_class import ItemStack

        return ItemStack(
            self.material_type(),
            self.amount,
            dict(self.nbt) if self.nbt is not None else None,
        )


class Block(ABC):
    block_id = None
    name = None
    _texture_path = None  # 图片文件路径
    _texture = None  # 原始 Surface（懒加载）
    _last_scaled = -1
    _last_tex_id = -1  # 用于检测动画帧变化（id(tex)）
    solid = True

    collision_box = FULL_BLOCK

    # 方块属性
    hardness = 1.5
    blast_resistance = 0.5
    friction = 0.6
    speed_factor = 1.0
    jump_factor = 1.0
    bounce_restitution = 0
    climbable = False
    replaceable = False
    flame_odds = 0
    burn_odds = 0
    lava_flammable = False
    suffocating = True
    redstone_conducting = True

    preferred_tool = None
    requires_correct_tool = False
    required_tool_tier = "wood"
    break_sound = "dig.stone"
    place_sound = None  # 放置时播放的音效，默认 None 与 break_sound 一样
    step_sound = None
    step_sound_volume = 1.0
    step_sound_pitch = 1.0
    breakable = True
    light_attenuation = 5
    light_source = 0
    Tags = []
    has_transparent_pixels = None  # None = 自动从纹理检测，也可手动覆盖为 True/False
    silk_harvest = False
    shears_harvest = False
    drops: tuple[BlockDrop, ...] | None = None
    debug_nbt_defaults: tuple[str, ...] = ()
    # 世界方块单位中的纯渲染偏移；正 x 向右、正 y 向上。碰撞和逻辑坐标
    # 不受影响。渲染器按区块中实际最大偏移动态预留缓存边距。
    render_offset_blocks = (0.0, 0.0)

    def __init__(self, nbt=None):
        # 每个方块应该独立带有的属性
        self.location = None
        if nbt:
            self.write_nbt(nbt)

    def get_place_sound(self):
        """Return the effective placement sound without creating NBT state."""
        return self.place_sound or self.break_sound

    def get_step_sound(self) -> str:
        if self.step_sound is not None:
            return self.step_sound
        if self.break_sound in (
            "dig.cloth", "dig.grass", "dig.gravel", "dig.sand", "dig.snow", "dig.wood",
        ):
            return "step." + self.break_sound[4:]
        return "step.stone"

    def can_player_break(self, creative: bool = False) -> bool:
        if self.block_id == "air" or getattr(self, "is_fluid", False):
            return False
        return creative or (self.breakable and self.hardness >= 0)

    def get_collision_box(self) -> BlockCollisionBox:
        return coerce_collision_shape(self.collision_box)

    def has_collision_box(self) -> bool:
        return bool(self.get_collision_box())

    def has_solid_top_surface(self) -> bool:
        return self.solid and self.get_collision_box() == FULL_BLOCK

    def get_selection_box(self) -> BlockCollisionBox:
        """Return the local shape used for block picking and its outline."""
        return self.get_collision_box() or FULL_BLOCK

    def get_name(self):
        return transkey(self.name)

    def can_precompose_with(self, rear_block: "Block") -> bool:
        return False

    def get_precomposed_texture(self, size, rear_block: "Block"):
        return None

    @classmethod
    @client_method
    def get_texture(cls, size, client=None):
        """
        返回方块的材质 (client 参数由 @client_only 自动注入)
        :param size:
        :param client:
        :return:
        """
        size = max(1, int(round(size)))

        # 每帧都调用 get_texture_img：静态纹理返回缓存的同一 Surface（id 不变），
        # 动画纹理每帧返回不同的 frame subsurface（id 不同）
        tex = client.resources_manager.get_texture_img(cls._texture_path)
        if tex is None:
            return cls._texture

        # 首次加载纹理时自动检测是否存在透明像素
        if cls.has_transparent_pixels is None:
            cls.has_transparent_pixels = (
                client.resources_manager.has_transparent_pixels(tex)
            )

        # 使用 tex 的 id 作为帧标识：静态纹理 id 不变跳过缩放，动画纹理 id 变化则重新缩放
        if id(tex) != cls._last_tex_id or size != cls._last_scaled:
            cls._texture = pygame.transform.scale(tex, (size, size))
            cls._last_scaled = size
            cls._last_tex_id = id(tex)
        return cls._texture

    def get_safe_attributes(self):
        """
        获取当前实例的所有安全属性，返回一个字典。
        """
        safe_data = {}
        # 使用 vars(self) 获取实例变量（适用于普通类，不处理 __slots__）
        for key, value in vars(self).items():
            # World attachment and private implementation details are runtime
            # state, not persistent block NBT.
            if key == "location" or key.startswith("_"):
                continue
            if is_safe_value(value):
                safe_data[key] = value
        return safe_data

    def parse_nbt(self) -> dict:
        nbt = self.get_safe_attributes()
        return nbt

    def write_nbt(self, nbt: str | dict):
        if isinstance(nbt, str):
            nbt = ast.literal_eval(nbt)
        for key, value in nbt.items():
            if hasattr(self, key):
                current_attr = getattr(self, key)
                current_type = type(current_attr)
                if type(value) is current_type:  # 严格类型相等
                    setattr(self, key, value)
                else:
                    logging.warning(
                        f"There exists a incorrect type nbt, expect {type(current_attr)}, but got {type(value)}."
                    )
            else:
                logging.warning(f"Block {self.block_id} has no attribute {key}.")

    def place_at(self, location: Location) -> bool:
        """
        在指定位置放置该方块对象，返回是否放置成功
        :param location:
        :return:
        """
        if location.world.get_block(location).replaceable:
            location.world.set_block(self, location)
            return True
        return False

    def get_placement_location(
        self,
        target,
        *,
        player=None,
        fore_place=False,
        context: PlacementContext | None = None,
    ):
        """根据命中方块及其命中面返回实际放置位置。

        与原版 ``BlockPlaceContext`` 一致：可替换的目标格直接被替换；
        否则普通方块放到命中面外侧的相邻格。特殊方块可以覆写此接口，
        例如火把会同时检查支撑面并选择自己的安装形态。
        """
        target_location = getattr(target, "location", None)
        if target_location is None:
            return None
        world = target_location.world
        fore_place = bool(fore_place or getattr(context, "fore_place", False))

        # 前景放置时，背景方块朝向玩家的一面就是同一 (x, y) 的前景格。
        # 这一步必须早于二维命中面偏移，否则点击背景墙中央会错误地把
        # 方块放到前景层相邻格，而不是墙面正前方。
        if fore_place and target_location.z == 1:
            foreground = Location(
                world, target_location.x, target_location.y, 0
            )
            if world.get_block(foreground).replaceable:
                return foreground

        if world.get_block(target_location).replaceable:
            return target_location

        hit_face = getattr(
            context, "placement_face", getattr(context, "hit_face", None)
        )
        face_offsets = {
            "top": (0, 1),
            "bottom": (0, -1),
            "left": (-1, 0),
            "right": (1, 0),
        }
        if hit_face in face_offsets:
            dx, dy = face_offsets[hit_face]
            adjacent = Location(
                world,
                target_location.x + dx,
                target_location.y + dy,
                target_location.z,
            )
            if world.get_block(adjacent).replaceable:
                return adjacent

        # 命中面外侧已被占用时，改为贴到目标方块的另一深度层。这也是
        # 没有命中面上下文的旧客户端所使用的兼容放置路径。
        other_z = 1 if target_location.z == 0 else 0
        alternative = target_location.add(0, 0, other_z - target_location.z)
        return alternative if world.get_block(alternative).replaceable else None

    def resolve_placement_location(self, target, *, player, context):
        fore_place = bool(getattr(context, "fore_place", False))
        location = self.get_placement_location(
            target, player=player, fore_place=fore_place, context=context
        )
        if location is None and getattr(target.location.world, "structure_build_mode", False):
            location = Block.get_placement_location(
                self, target, player=player, fore_place=fore_place, context=context
            )
        return location

    def get_state_for_placement(
        self,
        location: Location,
        *,
        placement_face: str | None = None,
        player=None,
        context: PlacementContext | None = None,
    ):
        """返回带有放置状态的方块，返回 ``None`` 可拒绝本次放置。

        默认方块没有方向状态，直接返回自身。未来的原木、活塞等定向
        方块可覆写此接口，并依据 ``placement_face`` 生成朝向；调用方会在
        碰撞检查和写入世界之前使用返回的方块实例。
        """
        return self

    def on_generate(self):
        """
        当方块在被生成时执行的操作
        :return:
        """
        pass

    def on_break(self):
        pass

    def can_harvest(self, material) -> bool:
        if not self.requires_correct_tool:
            return True
        tiers = {
            "wood": 0,
            "gold": 0,
            "stone": 1,
            "iron": 2,
            "diamond": 3,
            "netherite": 4,
        }
        return getattr(
            material, "tool_type", None
        ) == self.preferred_tool and tiers.get(
            getattr(material, "tier", ""), -1
        ) >= tiers.get(self.required_tool_tier, 0)

    def get_drops(self, material):
        return self.get_drop_stacks() if self.can_harvest(material) else []

    def get_drop_stacks(self, fortune=0):
        from src.server.item_class import ItemStack
        from src.server.materials import get_block_item

        if self.drops is None:
            stack = ItemStack(get_block_item(self))
            return [] if stack.is_empty() else [stack]
        return [drop.create_stack() for drop in self.drops]

    def get_explosion_drops(self):
        return self.get_drop_stacks()

    def filter_explosion_drops(self, drops, chance):
        import random

        for stack in drops:
            stack.amount = sum(random.random() <= chance for _ in range(stack.amount))
        return drops

    def get_harvest_drops(self, tool, tool_stack):
        if not self.can_harvest(tool):
            return [], 0

        if tool_stack is not None:
            silk_touch = self.silk_harvest and tool_stack.get_enchantment_level("silk_touch")
            shears = self.shears_harvest and tool.name_id == "shears"
            if silk_touch or shears:
                from src.server.item_class import ItemStack
                from src.server.materials import get_block_item

                stack = ItemStack(get_block_item(self))
                return ([] if stack.is_empty() else [stack]), 0

            fortune = tool_stack.get_enchantment_level("fortune")
            if fortune > 0:
                return self.get_fortune_drops(tool, fortune), self.get_experience(tool)

        return self.get_drops(tool), self.get_experience(tool)

    def get_fortune_drops(self, tool, fortune):
        # Keep existing mod overrides of get_drops working with enchanted tools.
        if type(self).get_drops is not Block.get_drops:
            return self.get_drops(tool)
        return self.get_drop_stacks(fortune)

    def get_experience(self, material) -> int:
        if not self.can_harvest(material):
            return 0
        return self.get_explosion_experience()

    def get_explosion_experience(self) -> int:
        import random

        bounds = BLOCK_EXPERIENCE.get(self.block_id)
        return random.randint(*bounds) if bounds else 0

    def on_use(self, player, material) -> bool:
        return False

    def accepts_item_use(self, material) -> bool:
        return False

    def may_handle_right_click(self, material) -> bool:
        """Whether a click might interact with this block before placing an item."""
        return (
            self.accepts_item_use(material)
            or type(self).on_right_click is not Block.on_right_click
        )

    def on_exploded(self, power: float, source=None) -> bool:
        return self.breakable

    def on_right_click(self, player) -> bool:
        """
        执行方块被右键交互时的操作，返回方块交互是否成功（如果方块不可交互则始终返回 False ）
        :return:
        """
        return False  # 返回此方块能否被交互

    def on_left_click(self, player) -> bool:
        return False

    def on_entity_inside(self, entity) -> None:
        """Called once per tick while an entity's bounds overlap this block."""

    def on_fallen_on(self, entity, fall_distance: float) -> bool:
        """Handle fall effects; return true only if this block changed shape/state."""
        cause_fall_damage = getattr(entity, "cause_fall_damage", None)
        if callable(cause_fall_damage):
            cause_fall_damage(fall_distance, 1.0)
        return False

    def on_landed(self, entity, impact_velocity: float) -> None:
        """Update vertical movement after landing; override for bounce blocks."""
        entity.motion.y = 0.0

    def notify_state_changed(self) -> None:
        if self.location is None:
            return
        world = self.location.world
        mark_dirty = getattr(world, "mark_chunk_dirty", None)
        if callable(mark_dirty):
            mark_dirty(int(self.location.x) // 16)
        invalidate_packet = getattr(world, "invalidate_chunk_packet", None)
        if callable(invalidate_packet):
            invalidate_packet(int(self.location.x) // 16)
        server = getattr(world, "server", None)
        if server is None:
            return
        for player in tuple(getattr(server, "players", ())):
            if player.world is world and player.is_loading_position(
                self.location.x, self.location.y, self.location.z
            ):
                server.send_client_socket(player, self, "BlockUpdate")

    def get_light_state(self) -> tuple[bool, int, int]:
        return bool(self.solid), int(self.light_attenuation), int(self.light_source)

    def on_update(self):
        pass

    def to_dict(self):
        rst = {
            "id": self.block_id,
        }
        if nbt := self.parse_nbt():
            rst["nbt"] = nbt
        return rst

    def on_random_tick(self):
        pass

    def get_server(self):
        """
        返回方块属于的服务端对象，如果没有(是客户端方块)则返回 None
        """
        server = getattr(getattr(self.location, "world", None), "server", None)
        return server


def __getattr__(name):
    # Keep older imports working while the derived classes live with their blocks.
    if name in {
        "BottomSupport",
        "ConnectableBarrier",
        "Crop",
        "FENCES",
        "FluidBlock",
        "GrassStain",
        "GravityBlock",
        "Leaves",
        "Log",
        "ParticleEmitterBlock",
        "Plant",
        "SLABS",
        "STAIRS",
        "SupportedBlock",
        "WALLS",
    }:
        from src.server import blocks

        return getattr(blocks, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
