from src.server.block_class import Block
from src.server.location import Location
from src.server.utils import server_method


class GravityBlock(Block):
    def __init__(self, nbt=None):
        # 仅服务端运行期使用，不能作为方块 NBT 发给客户端或写入存档。
        self._fall_scheduled = False
        super().__init__(nbt)

    def get_safe_attributes(self):
        attributes = super().get_safe_attributes()
        attributes.pop("_fall_scheduled", None)
        return attributes

    def place_at(self, location: Location) -> bool:
        placed = super().place_at(location)
        if (
            placed
            and not getattr(location.world, "structure_build_mode", False)
            and hasattr(location.world, "spawn_entity")
        ):
            self.on_update()
        return placed

    @server_method
    def on_update(self, server=None):
        if self.location is None:
            return
        # 同一轮连锁更新可能多次通知同一个方块；下落事件尚未执行时只入队一次。
        if getattr(self, "_fall_scheduled", False):
            return
        below = self.location.world.get_block(self.location.add(0, -1, 0))
        if getattr(below, "has_collision_box", lambda: False)():
            return
        self._fall_scheduled = True
        server.register_event(self._start_falling)

    def _start_falling(self):
        if self.location is None or not hasattr(self.location.world, "spawn_entity"):
            return
        from src.server.entities.falling_block import FallingBlock
        from src.server.blocks import AIR

        world = self.location.world
        x, y, z = int(self.location.x), int(self.location.y), int(self.location.z)
        self._fall_scheduled = False

        # 事件延迟到下一 tick；此时方块可能已被替换或重新获得支撑。
        if world.get_block(x, y, z) is not self:
            return
        below = world.get_block(x, y - 1, z)
        if getattr(below, "has_collision_box", lambda: False)():
            return

        world.set_block(AIR(), self.location, send_packet=True, block_update=True)
        falling = FallingBlock(x + 0.01, y, z, world, self)
        world.spawn_entity(falling)
