"""Seeded, disposable voxel worlds for distant scenery only.

These arrays are never ClientWorld regions, Block instances, collision data or
packets. They share the game's biome material/vegetation profiles, but contain
no gameplay state and have no disk representation.
"""

from dataclasses import dataclass
from functools import lru_cache
import hashlib
import math

import numpy as np

from src.server.biome import BIOME_PROFILES

from .world_models import SceneryClimate, SceneryTrees


WIDTH, FLOOR, CEILING = 32, 24, 208
NAMES = ("air", "grass_block", "dirt", "stone", "sand", "sandstone", "snow_block",
         "ice", "water", "oak_log", "oak_leaves", "spruce_log", "spruce_leaves",
         "birch_log", "birch_leaves", "jungle_log", "jungle_leaves", "acacia_log", "acacia_leaves",
         "netherrack", "nether_bricks", "glowstone", "lava", "cactus", "gravel",
         "hardened_clay", "mycelium", "red_sand", "tallgrass", "deadbush", "red_mushroom_block",
         "red_sandstone", "coarse_dirt", "dark_oak_log", "dark_oak_leaves",
         "orange_clay", "red_clay", "yellow_clay", "white_clay", "brown_clay")
CODES = {name: code for code, name in enumerate(NAMES)}
MASK = (1 << 64) - 1


def hash64(seed, x, salt=0):
    value = (int(seed) + int(x) * 0x9E3779B97F4A7C15 + int(salt) * 0xD1B54A32D192ED03) & MASK
    value = ((value ^ (value >> 30)) * 0xBF58476D1CE4E5B9) & MASK
    value = ((value ^ (value >> 27)) * 0x94D049BB133111EB) & MASK
    return value ^ (value >> 31)


def seed_number(value):
    try:
        return int(value)
    except (ValueError, TypeError):
        # Minecraft's stable Java string hash, not Python's process hash.
        result = 0
        for character in str(value):
            result = (result * 31 + ord(character)) & 0xFFFFFFFF
        return result - 2 ** 32 if result >= 2 ** 31 else result


def resolve_seed(client, override=None):
    if override is not None and str(override).strip():
        return seed_number(override), "seed.manual"
    for owner in (client.client_world, client):
        value = getattr(owner, "seed", None)
        if value is not None:
            return seed_number(value), "seed.world"
    if getattr(client, "integrated_session", False) and getattr(client, "current_save_id", None):
        from src.server.save_manager import load_level
        level = load_level(client.current_save_id) or {}
        meta = level.get("worlds", {}).get("overworld", {})
        if meta.get("seed") is not None:
            return seed_number(meta["seed"]), "seed.local"
    # The existing multiplayer protocol does not publish the world seed. This
    # stable fallback cannot reconstruct it; players can supply the real seed
    # in the config GUI without installing anything on the server.
    identity = repr((getattr(client, "connection_target", None), client.client_world.id_name))
    seed = int.from_bytes(hashlib.blake2b(identity.encode(), digest_size=8).digest(), "big")
    return seed, "seed.unknown"


@dataclass
class SceneryChunk:
    x: int
    blocks: np.ndarray
    biomes: tuple
    heights: tuple
    normals: np.ndarray
    foliage: np.ndarray


class SceneryWorld:
    """One separate world plane. Depth salts are derived from the world seed."""

    def __init__(self, seed, layer, nether=False):
        self.world_seed = int(seed)
        self.seed = hash64(seed, layer, 103 if nether else 17)
        self.nether = nether
        self.layer = layer
        self.climate = None if nether else SceneryClimate(seed)
        self.trees = None if nether else SceneryTrees(self.seed)
        # Per-instance caches disappear on unload, without retaining instances
        # through a shared @lru_cache on a global game generator method.
        self.column = lru_cache(maxsize=2048)(self._column)
        self.biome = lru_cache(maxsize=2048)(self._biome)

    def noise(self, x, scale, salt):
        # Climate varies continuously across depth planes instead of choosing
        # an unrelated climate for every layer (e.g. desert behind a tundra).
        climate = salt in (1, 2, 3, 4)
        if climate:
            x += self.layer * 48
        seed = self.world_seed if climate else self.seed
        cell, remainder = divmod(int(x), scale)
        t = remainder / scale
        t = t * t * (3 - 2 * t)
        a = (hash64(seed, cell, salt) >> 11) / 2 ** 53
        b = (hash64(seed, cell + 1, salt) >> 11) / 2 ** 53
        return (a + (b - a) * t) * 2 - 1

    def _biome(self, x):
        if self.nether:
            return "hell"
        # Use the real game's seed/climate classification, not a separate
        # lottery which never selected badlands or alpine biome families.
        return self.climate.get_column_biome(int(x))

    def _ridge(self, x):
        uplift = smooth = 0.0
        ridge_x = x + max(0, 3-self.layer)*64
        cell = ridge_x // 104
        for index in range(cell-1, cell+2):
            value = hash64(self.seed, index, 81)
            peak_x = index*104 + 20 + value % 64
            radius = 48 + (value >> 8) % 44
            ridge = max(0.0, 1.0-abs(ridge_x-peak_x)/radius)
            amplitude = (26+(value >> 17) % 53)*(1.20,.91,.50,.30)[min(self.layer,3)]
            crags = (self.noise(ridge_x,23,82)*12+self.noise(ridge_x,9,83)*5)*min(1,ridge*4)
            uplift = max(uplift,ridge**.85*amplitude+crags)
            smooth = max(smooth,ridge**1.3*amplitude)
        return uplift, smooth

    def _island(self, x):
        uplift = 0.0
        cell = x//176
        for index in range(cell-1,cell+2):
            value = hash64(self.seed,index,161)
            if value % 5 > 1:
                continue
            center = index*176+32+(value >> 8) % 112
            radius = 16+(value >> 17) % 23
            t = max(0,1-abs(x-center)/radius)
            uplift = max(uplift,(25+(value >> 25) % 10)*t*t*(3-2*t))
        return uplift

    def _height_for_biome(self, x, biome, broad, detail, uplift, smooth):
        profile = BIOME_PROFILES.get(biome,BIOME_PROFILES["plains"])
        if "ocean" in biome:
            return 50+broad*.15+self._island(x)
        if "beach" in biome or biome == "stony_shore":
            return 66+broad*.15
        if "river" in biome or "swamp" in biome:
            return 64+broad*.10
        if biome == "desert":
            return 76+broad*.35+smooth*.58+detail*.25
        if "badlands" in biome:
            # Broad buttes and flatter mesa tops retain the seeded ridge
            # positions. Colored strata supply detail instead of gray rock.
            return 74+broad*.60+uplift*.35+28*math.tanh(smooth/24)+detail*.3
        if "savanna" in biome:
            return 70+profile.elevation_bias+broad*.7+uplift*.78+detail
        if biome in {"frozen_peaks","jagged_peaks","stony_peaks","snowy_slopes"}:
            # Keep the existing distant ridge scale; full worldgen's alpine
            # elevation/amplitude would turn the nearest plane into a wall.
            return 82+broad*.65+uplift*(1.08 if biome == "jagged_peaks" else .96)+detail*1.2
        mountains = max(0,profile.amplitude-1.2)*(10+abs(self.noise(x,110,10))*20)
        return 68+profile.elevation_bias+broad+detail+mountains*.55+uplift

    def _column(self, x):
        biome = self.biome(x)
        broad = self.noise(x, 180, 7) * 12 + self.noise(x, 64, 8) * 5
        detail = self.noise(x, 19, 9) * 2
        if self.nether:
            return 46 + round(broad * 0.65 + detail), biome
        uplift, smooth = self._ridge(x)
        # Blend full height functions, including ocean/coast/mountain gates.
        # Continuous weights on a fixed world lattice avoid discrete jumps
        # when a biome boundary enters a moving three-sample window.
        weights = {}
        knot = x//8*8
        for sample in range(knot-64,knot+73,8):
            weight = max(0,1-abs(sample-x)/64)
            if weight:
                name = self.biome(sample)
                weights[name] = weights.get(name,0)+weight
        height = sum(w*self._height_for_biome(x,b,broad,detail,uplift,smooth)
                     for b,w in weights.items())/sum(weights.values())
        return max(FLOOR + 4, min(CEILING - 18, round(height))), biome

    def generate(self, chunk_x):
        start = int(chunk_x) * WIDTH
        blocks = np.zeros((WIDTH, CEILING - FLOOR), dtype=np.uint8)
        columns = [self.column(x) for x in range(start, start + WIDTH)]
        for lx, (height, biome) in enumerate(columns):
            x = start + lx
            if self.nether:
                blocks[lx, :height - FLOOR + 1] = CODES["netherrack"]
                roof = 113 + round(self.noise(x, 90, 22) * 14 + self.noise(x, 17, 23) * 4)
                blocks[lx, roof - FLOOR:] = CODES["netherrack"]
                if height < 48:
                    blocks[lx, height - FLOOR + 1:49 - FLOOR] = CODES["lava"]
                if hash64(self.seed, x // 2, 33) % 53 == 0:
                    blocks[lx, height - FLOOR + 1:roof - FLOOR] = CODES["lava"]
                if hash64(self.seed, x // 3, 34) % 43 == 0:
                    blocks[lx, roof - FLOOR - 2:roof - FLOOR + 1] = CODES["glowstone"]
                continue
            profile = BIOME_PROFILES.get(biome, BIOME_PROFILES["plains"])
            surface = CODES.get(profile.surface, CODES["grass_block"])
            filler = CODES.get(profile.filler, CODES["stone"])
            subsurface = CODES.get(profile.subsurface, CODES["dirt"])
            blocks[lx, :height - FLOOR + 1] = filler
            blocks[lx, max(0, height - FLOOR - 3):height - FLOOR] = subsurface
            blocks[lx, height - FLOOR] = surface
            if profile.is_cold or height >= 163:
                blocks[lx, height - FLOOR] = CODES["snow_block"]
            elif height >= 109:
                blocks[lx, max(0, height - FLOOR - 3):height - FLOOR + 1] = CODES["stone"]
            if height < 66:
                blocks[lx, height - FLOOR + 1:67 - FLOOR] = CODES["water"]
                if profile.freezes_ocean_surface or profile.is_cold:
                    blocks[lx, 66 - FLOOR] = CODES["ice"]
            elif profile.cactus_chance and hash64(self.seed, x, 53) % 31 == 0:
                blocks[lx, height - FLOOR + 1:height - FLOOR + 4] = CODES["cactus"]
            elif profile.is_arid and hash64(self.seed, x, 55) % 11 == 0:
                blocks[lx, height - FLOOR + 1] = CODES["deadbush"]
            elif profile.grass_chance > 0.05 and hash64(self.seed, x, 56) % 7 == 0:
                blocks[lx, height - FLOOR + 1] = CODES["tallgrass"]

        normals = self._surface_faces(start, blocks, columns)
        foliage = np.zeros_like(blocks)
        if not self.nether:
            self._vegetation(start, blocks, foliage, columns)
        return SceneryChunk(chunk_x, blocks, tuple(b for _, b in columns), tuple(h for h, _ in columns), normals, foliage)

    def _tree_anchor(self, x):
        height, biome = self.column(x)
        profile = BIOME_PROFILES.get(biome,BIOME_PROFILES["plains"])
        if height < 67 or height > (150 if profile.is_cold else 145) or profile.tree not in self.trees.tree_configs:
            return None
        spacing = self.trees._tree_spacing(profile)
        if self.trees._tree_candidate_x(x//spacing,spacing) != x:
            return None
        chance = min(.98,profile.tree_chance*spacing)
        if (hash64(self.seed,x,71) >> 11)/2**53 >= chance:
            return None
        # Trees grow on the generated surface; foliage cannot carve hills.
        heights = [self.column(x+dx)[0] for dx in (-2,-1,0,1,2)]
        if max(heights)-min(heights) > 6:
            return None
        return height,profile.tree

    def _vegetation(self, start, blocks, foliage, columns):
        leaf_codes = {CODES[n] for n in NAMES if n.endswith("_leaves")}
        # The game's background trunk/branches and smaller foreground crown
        # are generated separately, then composited at raster time. Query full
        # neighboring anchors too, so a canopy never stops at a chunk edge.
        for tree_x in range(start-14,start+WIDTH+14):
            anchor = self._tree_anchor(tree_x)
            if anchor is None:
                continue
            height, species = anchor
            config = self.trees.tree_configs[species]
            tree_h = self.trees._tree_height(config,tree_x)
            for dx in range(-7,8):
                lx = tree_x+dx-start
                if not 0 <= lx < WIDTH:
                    continue
                for dy in range(1,tree_h+3):
                    y = height+dy
                    if y >= CEILING or y <= columns[lx][0]:
                        continue
                    ly = y-FLOOR
                    name = self.trees.tree_block_at(species,tree_x,height,tree_x+dx,y)
                    if name:
                        code = CODES[name]
                        current = int(blocks[lx,ly])
                        if current == 0 or current in leaf_codes or (name == config.trunk and NAMES[current] in {"tallgrass","deadbush"}):
                            blocks[lx,ly] = code
                    if species == "acacia":
                        front = (dx,dy) in self.trees._acacia_geometry(tree_x,tree_h)[2]
                    else:
                        radius = self.trees._foreground_leaf_radius(config,tree_h,dy,species,tree_x)
                        front = radius is not None and abs(dx) <= radius
                    if front and y >= columns[lx][0]+2:
                        foliage[lx,ly] = CODES[config.leaves]
        self.trees.trim()

    def heightfield(self, start, width):
        """A small real depth field; orthographic projection preserves the ridge.

        The silhouette is the existing seeded world column. Depth bends its
        exposed slopes towards a wandering crest, introducing actual surface
        normals rather than painting unrelated stripes onto the rock face.
        All samples use world coordinates, including chunk-border neighbors.
        """
        field = np.empty((width, 49), dtype=np.float32)
        z = np.arange(49, dtype=np.float32)
        for i, x in enumerate(range(start, start + width)):
            height, _ = self.column(x)
            crest = 24 + round(self.noise(x, 90, 92) * 8)
            t = np.where(z <= crest, z / crest, (48-z) / (48-crest))
            detail = np.asarray([self.noise(x + int(d)*3, 21, 93) for d in z], dtype=np.float32)
            slope = np.clip(t ** .85 + detail * .16 * t * (1-t), 0, 1)
            field[i] = 68 + max(0, height-68) * slope + z * .60
        return field

    def nether_heightfield(self, start, width, ceiling=False):
        """Depth samples for an exposed floor ridge or an inverted roof ridge.

        The projection preserves both original silhouettes. The roof extends
        upwards behind its hanging lip instead of being an unlit solid slab.
        """
        z = np.arange(49, dtype=np.float32)
        field = np.empty((width, len(z)), dtype=np.float32)
        for i, x in enumerate(range(start, start+width)):
            crest = 24 + round(self.noise(x, 67, 151 if ceiling else 152)*9)
            t = np.where(z <= crest, z/crest, (48-z)/(48-crest))
            detail = np.asarray([self.noise(x+int(d)*3, 19, 153 if ceiling else 154) for d in z])
            shape = np.clip(t**.80 + detail*.38*t*(1-t), 0, 1)
            if ceiling:
                lip = 113 + round(self.noise(x, 90, 22)*14 + self.noise(x, 17, 23)*4)
                field[i] = CEILING-1 - (CEILING-1-lip)*shape + z*.60
            else:
                height, _ = self.column(x)
                field[i] = FLOOR + (height-FLOOR)*shape + z*.60
        return field

    def _nether_faces(self, start, blocks, columns, normals):
        rows = np.arange(FLOOR, CEILING, dtype=np.float32)
        for ceiling in (False, True):
            field = self.nether_heightfield(start-1, WIDTH+2, ceiling)
            dx, dz = np.gradient(field)
            length = np.sqrt(dx*dx + dz*dz + 1)
            vectors = np.stack((-dx/length, 1/length, -dz/length), axis=2)
            if ceiling:
                vectors *= -1
            projection = field[1:-1] - np.arange(49, dtype=np.float32)[None, :]*.60
            if ceiling:
                visible = projection[:, None, :] <= rows[None, :, None]+.01
                mask = rows[None, :] >= np.rint(projection.min(axis=1))[:, None]
            else:
                visible = projection[:, None, :] >= rows[None, :, None]-.01
                mask = rows[None, :] <= np.asarray([h for h, _ in columns])[:, None]
            depth = visible.argmax(axis=2)
            faces = np.take_along_axis(vectors[1:-1], depth[:, :, None], axis=1)
            mask &= blocks == CODES["netherrack"]
            normals[mask] = faces[mask]
        return normals

    def _surface_faces(self, start, blocks, columns):
        normals = np.zeros((*blocks.shape, 3), dtype=np.float16)
        normals[:, :, 1] = 1
        if self.nether:
            return self._nether_faces(start, blocks, columns, normals)
        field = self.heightfield(start-1, WIDTH+2)
        dx, dz = np.gradient(field)
        length = np.sqrt(dx*dx + dz*dz + 1)
        vectors = np.stack((-dx/length, 1/length, -dz/length), axis=2)
        projection = field - np.arange(49, dtype=np.float32)[None, :] * .60
        for lx, (height, biome) in enumerate(columns):
            if height <= 69:
                continue
            profile = BIOME_PROFILES.get(biome, BIOME_PROFILES["plains"])
            for y in range(69, height+1):
                # First depth sample to reach this row is the visible surface;
                # farther slopes are hidden by the front of the same mountain.
                z = int(np.argmax(projection[lx+1] >= y-.01))
                normal = vectors[lx+1, z]
                normals[lx, y-FLOOR] = normal
                material = CODES.get(profile.surface, CODES["grass_block"])
                if "badlands" in biome:
                    bands = ("orange_clay","orange_clay","hardened_clay","red_clay",
                             "orange_clay","yellow_clay","brown_clay","white_clay")
                    band = ((y+hash64(self.world_seed,0,171)%24)//3) % len(bands)
                    material = CODES["red_sand"] if y >= height-1 and normal[1] >= .50 else CODES[bands[band]]
                elif biome == "desert":
                    material = CODES["sandstone"] if normal[1] < .22 else CODES["sand"]
                elif "ocean" in biome and y >= 70:
                    material = CODES["snow_block"] if profile.is_cold else CODES["grass_block"]
                elif normal[1] < .32 or y > 135:
                    material = CODES["sandstone"] if profile.is_arid else CODES["stone"]
                if profile.is_cold:
                    # Snow blankets the projected slope, not just the nearly
                    # horizontal crest. Only exposed steep lateral cliffs
                    # retain rock, so snow peaks actually read as white peaks.
                    material = CODES["stone"] if abs(normal[0]) > .65 and y < height-4 else CODES["snow_block"]
                elif y >= 163 and not profile.is_arid and normal[1] >= .32:
                    material = CODES["snow_block"]
                blocks[lx, y-FLOOR] = material
        return normals
