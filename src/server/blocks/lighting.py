import random

import pygame

import src.server.materials as materials
from src.server.block_class import Block
from src.server.block_collision import BlockCollisionBox, EMPTY
from src.server.location import Location
from src.server.utils import client_method

from . import register_block
from .support import SupportedBlock


class ParticleEmitterBlock(SupportedBlock):
    """带有持续粒子效果的支撑方块。

    子类只需提供 ``particle_id``、发射间隔和 ``get_particle_position``，
    就能获得放置时立即发射、服务端定时发射以及失去支撑后自动停止的行为。
    """

    particle_id = None
    particle_interval_ticks = 4
    particle_count = 1

    def __init__(self, nbt=None):
        self._particle_event_scheduled = False
        self._particles_active = False
        super().__init__(nbt)

    def get_safe_attributes(self):
        attributes = super().get_safe_attributes()
        attributes.pop("_particle_event_scheduled", None)
        attributes.pop("_particles_active", None)
        return attributes

    def place_at(self, location: Location) -> bool:
        """玩家/命令正常放置时才启用运行时粒子。"""
        self._particles_active = True
        placed = super().place_at(location)
        if not placed:
            self._particles_active = False
        return placed

    def get_particle_position(self) -> tuple[float, float, int]:
        if self.location is None:
            return 0.0, 0.0, 0
        return self.location.x + 0.5, self.location.y + 0.75, self.location.z

    def emit_particle(self) -> bool:
        if self.location is None or not self.can_survive() or not self.particle_id:
            return False
        play_particle = getattr(self.location.world, "play_particle", None)
        if not callable(play_particle):
            return False
        x, y, z = self.get_particle_position()
        play_particle(self.particle_id, x, y, z, count=self.particle_count)
        return True

    def _schedule_particle(self):
        if self._particle_event_scheduled or self.location is None:
            return
        server = getattr(self.location.world, "server", None)
        register_event = getattr(server, "register_event", None)
        if not callable(register_event):
            return
        self._particle_event_scheduled = True
        register_event(
            self._particle_tick, ticks=max(1, int(self.particle_interval_ticks))
        )

    def _particle_tick(self):
        self._particle_event_scheduled = False
        if self.location is None or not self._particles_active:
            return
        world = self.location.world
        if world.get_block(self.location) is not self:
            return
        if not self.can_survive():
            support_location = self.get_support_location()
            is_loaded = getattr(world, "is_position_loaded", None)
            if (
                callable(is_loaded)
                and support_location is not None
                and not is_loaded(
                    support_location.x, support_location.y, support_location.z
                )
            ):
                self._schedule_particle()
                return
            world.break_block(self.location)
            return
        self.emit_particle()
        self._schedule_particle()

    def on_update(self):
        if self.location is None or not self.can_survive():
            super().on_update()
            return
        if self._particles_active:
            self.emit_particle()
            self._schedule_particle()

    def on_generate(self):
        # 世界生成器如果通过 place_at 放置，状态已经启用；这里复用统一
        # 的更新入口，而不需要为每种粒子方块重复写初始化代码。
        self.on_update()

    def on_load(self):
        """存档/区块恢复后的初始化钩子。"""
        # 发射状态是方块固有行为，而非一次放置会话的临时状态。区块重新
        # 载入时会新建方块实例，若保留默认 False，它就再也不会主动安排
        # 粒子任务，直到玩家重新放置该方块。这里恢复状态并重新安排任务，
        # 使存档加载、区块卸载后重载以及玩家重新进入世界都走同一条路径。
        #
        # 不在这里直接调用 on_update()/emit_particle()：区块边界另一侧的
        # 支撑方块可能尚未加载；_particle_tick 会在其可用后校验并继续，
        # 同时避免区块恢复期间突发地向客户端发送大量粒子包。
        self._particles_active = True
        self._particle_event_scheduled = False
        self._schedule_particle()

    def on_random_tick(self):
        # 没有事件调度器的测试世界/工具世界也能看到粒子；正式服务端由
        # _particle_tick 提供固定间隔效果。
        if self._particles_active and not self._particle_event_scheduled:
            self.emit_particle()
            self._schedule_particle()

    def on_break(self):
        self._particles_active = False
        self._particle_event_scheduled = False


@register_block
class GLOWSTONE(Block):
    silk_harvest = True
    block_id = "glowstone"
    name = "tile.lightgem.name"
    _texture_path = "blocks.glowstone"
    light_source = 15
    light_attenuation = 0
    break_sound = "dig.glass"
    hardness = 0.3
    preferred_tool = "pickaxe"

    def get_drop_stacks(self, fortune=0):
        from src.server.item_class import ItemStack
        return [ItemStack(materials.GLOWSTONE_DUST(), min(4, random.randint(2, 4) + random.randint(0, fortune)))]


@register_block
class TORCH(ParticleEmitterBlock):
    block_id = "torch"
    name = "tile.torch.name"
    hardness = 0
    solid = False
    collision_box = EMPTY
    _texture_path = "blocks.torch_on"
    light_source = 15
    break_sound = "dig.wood"
    has_transparent_pixels = True

    FACING_UP = "up"
    FACING_BACK = "back"
    FACING_LEFT = "left"
    FACING_RIGHT = "right"
    FACING_FORWARD = FACING_BACK  # 深度层中的“向前”安装形态
    FACINGS = (FACING_UP, FACING_BACK, FACING_LEFT, FACING_RIGHT)
    # 短名称便于放置逻辑和未来的墙挂方块直接复用。
    UP, BACK, LEFT, RIGHT = FACINGS
    _FACING_ALIASES = {
        "upright": FACING_UP,
        "forward": FACING_BACK,
        "front": FACING_BACK,
        "behind": FACING_BACK,
        "backward": FACING_BACK,
        "rear": FACING_BACK,
    }
    # 侧向/向后的火把共用一个纵向长度，保持斜视角下的视觉基准一致。
    _NON_UP_HEIGHT_RATIO = 0.85
    _SIDE_TILT_ANGLE = 22.5
    _oriented_texture_cache = {}
    particle_id = "minecraft:flame"
    particle_interval_ticks = 4
    particle_count = 1

    def get_selection_box(self) -> BlockCollisionBox:
        return self.selection_for(self.facing)

    @classmethod
    def selection_for(cls, facing):
        bounds = {
            cls.FACING_UP: (0.35, 0, 0.65, 0.6),
            cls.FACING_BACK: (0.35, 0.2, 0.65, 0.8),
            cls.FACING_LEFT: (0.7, 0.2, 1, 0.8),
            cls.FACING_RIGHT: (0, 0.2, 0.3, 0.8),
        }
        return BlockCollisionBox.from_box(*bounds[facing])

    def __init__(self, facing="up", nbt=None, *, direction=None):
        # 允许 TORCH(nbt_dict) 保持 Block 的旧式构造习惯；direction 是
        # 面向未来 API 的别名，存档仍统一使用 facing 字段。
        if isinstance(facing, dict) and nbt is None:
            nbt, facing = facing, "up"
        self.facing = self.normalize_facing(
            direction if direction is not None else facing
        )
        super().__init__(nbt)
        self.facing = self.normalize_facing(self.facing)

    @classmethod
    def normalize_facing(cls, facing) -> str:
        facing = str(facing).lower() if facing is not None else cls.FACING_UP
        facing = cls._FACING_ALIASES.get(facing, facing)
        if facing not in cls.FACINGS:
            raise ValueError(f"Unknown torch facing: {facing}")
        return facing

    def apply_placement_nbt(self, nbt: dict) -> None:
        """应用客户端允许提交的放置状态，避免写入运行时内部字段。"""
        if isinstance(nbt, dict) and "facing" in nbt:
            self.facing = self.normalize_facing(nbt["facing"])

    @property
    def direction(self) -> str:
        return self.facing

    @direction.setter
    def direction(self, value):
        self.facing = self.normalize_facing(value)

    @property
    def orientation(self) -> str:
        return self.facing

    @orientation.setter
    def orientation(self, value):
        self.facing = self.normalize_facing(value)

    def get_particle_position(self) -> tuple[float, float, int]:
        if self.location is None:
            return 0.0, 0.0, 0
        offsets = {
            self.FACING_UP: (0.00, 0.7),
            self.FACING_BACK: (0.00, 0.70),
            self.FACING_LEFT: (0.30, 0.75),
            self.FACING_RIGHT: (-0.30, 0.75),
        }
        dx, dy = offsets[self.facing]
        return self.location.x + 0.5 + dx, self.location.y + dy, self.location.z

    def get_support_offset(self) -> tuple[int, int, int]:
        """根据火把朝向选择地面、深度面或左右墙面支撑。"""
        if self.facing == self.FACING_BACK:
            # z=0 是前景层，向前的火把由同格 z=1 背景方块支撑；
            # 反向使用时也允许 z=1 火把依赖 z=0 方块。
            return (0, 0, 1 if self.location is None or self.location.z == 0 else -1)
        if self.facing == self.FACING_LEFT:
            return (1, 0, 0)
        if self.facing == self.FACING_RIGHT:
            return (-1, 0, 0)
        return super().get_support_offset()

    def get_placement_location(
        self, target, *, player=None, fore_place=False, context=None
    ):
        """按射线命中面选择火把形态；支撑与可替换性仍由自身校验。"""
        target_location = getattr(target, "location", None)
        if target_location is None or not self.is_full_block(target):
            return None
        world = target_location.world
        fore_place = bool(fore_place or getattr(context, "fore_place", False))

        # 前景模式下点击背景块，明确表示要把火把插入同格前景层。
        if fore_place and target_location.z == 1:
            self.facing = self.FACING_FORWARD
            place_location = target_location.add(0, 0, -1)
        # 前景模式点击前景块时，优先将火把放在其上方；这避免把“前景
        # 放置”误解成永远覆盖/插入同一格。
        elif fore_place and target_location.z == 0:
            above = target_location.add(0, 1, 0)
            if not world.get_block(above).replaceable:
                return None
            self.facing = self.FACING_UP
            place_location = above
        else:
            hit_face = getattr(context, "hit_face", None) or "top"
            target_z = getattr(context, "target_z", target_location.z)
            if hit_face == "bottom":
                # 底面命中代表“向前插入”。两层世界中，前景/背景目标
                # 自动选择另一层，仍由 can_survive 检查实际支撑。
                self.facing = self.FACING_FORWARD
                forward_z = 0 if target_location.z == 1 else 1
                place_location = Location(
                    world, target_location.x, target_location.y, forward_z
                )
            elif hit_face == "left":
                self.facing = self.FACING_LEFT
                place_location = Location(
                    world, target_location.x - 1, target_location.y, target_z
                )
            elif hit_face == "right":
                self.facing = self.FACING_RIGHT
                place_location = Location(
                    world, target_location.x + 1, target_location.y, target_z
                )
            elif hit_face == "top":
                self.facing = self.FACING_UP
                place_location = Location(
                    world, target_location.x, target_location.y + 1, target_z
                )
            else:
                return None

        if not world.get_block(place_location).replaceable:
            if target_location.z == 1:
                self.facing = self.FACING_FORWARD
                return target_location.add(0, 0, -1)
            return None

        self.location = place_location
        if not self.can_survive():
            self.location = None
            return None
        return place_location

    @classmethod
    @client_method
    def _get_oriented_texture(cls, texture, size, facing, client=None):
        size = max(1, int(round(size)))
        m = size / 16
        scaled = pygame.transform.scale(texture, (size, size))
        if facing == cls.FACING_UP:
            return scaled

        if facing == cls.FACING_BACK:
            height = max(1, int(round(size * cls._NON_UP_HEIGHT_RATIO)))
            b = pygame.transform.scale(scaled, (size, height))
            result = pygame.Surface(b.get_size(), pygame.SRCALPHA)
            result.blit(b, (0, -3 * m))
            return result

        angle = (
            cls._SIDE_TILT_ANGLE if facing == cls.FACING_LEFT else -cls._SIDE_TILT_ANGLE
        )
        rotated = pygame.transform.rotate(scaled, angle)
        # 旋转后纹理居中，需要平移使火把根部紧贴支撑方块。
        # FACING_LEFT:  支撑方块在右侧，向右平移。正值越大越靠右。
        # FACING_RIGHT: 支撑方块在左侧，向左平移。负值越大越靠左。
        shift_x = 3 * m if facing == cls.FACING_LEFT else -7.7 * m
        result = pygame.Surface((size, size), pygame.SRCALPHA)
        result.blit(rotated, (shift_x, size - rotated.get_height()))
        return result

    @client_method
    def get_texture(self, size, client=None):
        texture = client.resources_manager.get_texture_img(self._texture_path)
        if texture is None:
            return None
        cls = type(self)
        if cls.has_transparent_pixels is None:
            cls.has_transparent_pixels = (
                client.resources_manager.has_transparent_pixels(texture)
            )
        return cls.oriented_texture(texture, size, self.facing)

    @classmethod
    def oriented_texture(cls, texture, size, facing):
        size = max(1, int(round(size)))
        cache = cls.__dict__.get("_oriented_texture_cache")
        if cache is None:
            cache = {}
            cls._oriented_texture_cache = cache
        # Surface 对象本身作为键可同时兼容静态纹理缓存和动画纹理换帧，
        # 不依赖 id 复用行为。
        key = (texture, size, facing)
        oriented = cache.get(key)
        if oriented is None:
            oriented = cls._get_oriented_texture(texture, size, facing)
            cache[key] = oriented
            if len(cache) > 32:
                cache.pop(next(iter(cache)))
        return oriented
