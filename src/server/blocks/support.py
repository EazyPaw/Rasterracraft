from src.server.block_class import Block
from src.server.block_collision import coerce_collision_shape
from src.server.location import Location


class BottomSupport(Block):
    """
    底部需要支撑的方块
    """

    def on_update(self):
        below = self.location.world.get_block(self.location.add(0, -1, 0))
        if not getattr(below, "has_collision_box", lambda: False)():
            self.location.world.break_block(self.location)


class SupportedBlock(Block):
    """需要完整方块支撑的装饰方块基类。

    ``support_offset`` 是相对于方块自身位置的支撑方向。默认值对应
    地面方块；挂壁方块只需要覆写这个属性即可复用存活检查和放置检查。
    """

    support_offset = (0, -1, 0)

    def get_support_offset(self) -> tuple[int, int, int]:
        """返回当前方块状态对应的支撑方向。"""
        return self.support_offset

    def get_support_location(self):
        if self.location is None or self.location.world is None:
            return None
        dx, dy, dz = self.get_support_offset()
        return self.location.add(dx, dy, dz)

    @staticmethod
    def is_full_block(block) -> bool:
        """返回方块是否能提供完整立方体支撑。

        ``solid`` 只表示碰撞/遮挡意义上的实体，半砖仍可能为 solid，
        所以支撑方块还要排除已知的半砖形态；特殊方块可显式提供
        ``full_block`` 覆盖这个默认判断。透明但占满整个格子的方块（如玻璃）
        仍然可以支撑火把。
        """
        if block is None:
            return False
        explicit = getattr(block, "full_block", None)
        if explicit is not None:
            return bool(explicit)
        getter = getattr(block, "get_collision_box", None)
        if not callable(getter):
            return False
        shape = coerce_collision_shape(getter())
        if len(shape) != 1:
            return False
        box = next(iter(shape))
        return box.min_x <= 0 and box.min_y <= 0 and box.max_x >= 1 and box.max_y >= 1

    def get_support_block(self):
        support_location = self.get_support_location()
        if support_location is None:
            return None
        return support_location.world.get_block(support_location)

    def can_survive(self) -> bool:
        return self.location is not None and self.is_full_block(
            self.get_support_block()
        )

    def can_place_at(self, location: Location) -> bool:
        """预检放置位置，避免短暂生成一个无支撑方块。"""
        if location is None or not location.world.get_block(location).replaceable:
            return False
        if getattr(location.world, "structure_build_mode", False):
            return True
        old_location = self.location
        self.location = location
        try:
            return self.can_survive()
        finally:
            self.location = old_location

    def place_at(self, location: Location) -> bool:
        if not self.can_place_at(location):
            return False
        placed = super().place_at(location)
        if placed and not getattr(location.world, "structure_build_mode", False):
            # Block.place_at 只负责写入世界；新方块本身不会收到邻居更新。
            self.on_update()
        return placed

    def on_update(self):
        if self.location is not None and not self.can_survive():
            self.location.world.break_block(self.location)
