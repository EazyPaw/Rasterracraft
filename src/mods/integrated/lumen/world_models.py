"""Read-only reuse of the game's climate and two-plane tree shape rules.

No Generator, World or Block instances are created. Instance-owned bounded
caches disappear with the scenery, unlike shared method LRUs retaining worlds.
"""

from functools import lru_cache

from src.server.generator.terrain import TerrainMixin
from src.server.generator.decorations import DecorationMixin


class SceneryClimate(TerrainMixin):
    def __init__(self, seed):
        self.seed = int(seed)
        for name in ("_raw_river_candidate", "_is_wide_river_column",
                     "_get_column_biome_base", "get_column_biome"):
            method = getattr(TerrainMixin, name).__wrapped__.__get__(self, type(self))
            setattr(self, name, lru_cache(maxsize=2048)(method))


class SceneryTrees(DecorationMixin):
    def __init__(self, seed):
        self.seed = int(seed)
        self.tree_configs = self.default_tree_configs
        self._tree_height = lru_cache(maxsize=512)(self._tree_height)

    def trim(self):
        cache = getattr(self, "_acacia_geometry_cache", {})
        while len(cache) > 128:
            cache.pop(next(iter(cache)))
