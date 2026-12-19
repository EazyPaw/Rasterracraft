"""Rasterize resource-pack block models into side-view world textures."""

import json
import logging
import math
from pathlib import Path

import numpy as np
import pygame


# Corners select a component of the element's min or max bound. The winding
# starts at the UV's top left and travels down the left edge first.
_FACE_CORNERS = {
    "down": ((0, 0, 1), (0, 0, 0), (1, 0, 0), (1, 0, 1)),
    "up": ((0, 1, 0), (0, 1, 1), (1, 1, 1), (1, 1, 0)),
    "north": ((1, 1, 0), (1, 0, 0), (0, 0, 0), (0, 1, 0)),
    "south": ((0, 1, 1), (0, 0, 1), (1, 0, 1), (1, 1, 1)),
    "west": ((0, 1, 0), (0, 0, 0), (0, 0, 1), (0, 1, 1)),
    "east": ((1, 1, 1), (1, 0, 1), (1, 0, 0), (1, 1, 0)),
}
_AXES = {"x": 0, "y": 1, "z": 2}
_CENTER = np.array((8, 8, 8), dtype=float)
# A slight turn about Y keeps verticals aligned with the 2D world and gives
# the stand's three differently oriented arms distinct silhouettes.
_YAW = math.radians(-24)
_RIGHT = np.array((math.cos(_YAW), 0, -math.sin(_YAW)))
_TOWARD_CAMERA = np.array((math.sin(_YAW), 0, math.cos(_YAW)))


def _resource_id(reference, namespace="minecraft"):
    return tuple(reference.split(":", 1)) if ":" in reference else (namespace, reference)


def _matches(condition, properties):
    for key, value in condition.items():
        if key == "OR":
            if not any(_matches(part, properties) for part in value):
                return False
        elif key == "AND":
            if not all(_matches(part, properties) for part in value):
                return False
        else:
            choices = str(value)
            negated = choices.startswith("!")
            if (properties.get(key) in choices.lstrip("!").split("|")) == negated:
                return False
    return True


def _rotate(vertices, axis, angle, origin, rescale=False):
    if not angle:
        return vertices
    radians = math.radians(angle)
    cosine, sine = math.cos(radians), math.sin(radians)
    first = (_AXES[axis] + 1) % 3
    second = (_AXES[axis] + 2) % 3
    points = vertices - origin
    a, b = points[:, first].copy(), points[:, second].copy()
    scale = 1 / abs(cosine) if rescale else 1
    points[:, first] = (a * cosine - b * sine) * scale
    points[:, second] = (a * sine + b * cosine) * scale
    return points + origin


def _default_uv(corners, direction):
    x, y, z = corners.T
    u, v = {
        "down": (x, 16 - z), "up": (x, z),
        "north": (16 - x, 16 - y), "south": (x, 16 - y),
        "west": (z, 16 - y), "east": (16 - z, 16 - y),
    }[direction]
    return u.min(), v.min(), u.max(), v.max()


def paint_textured_face(canvas, depth_buffer, texture, points, uv):
    """Draw an affine quad using normalized UVs and a depth buffer."""
    origin = points[0]
    right = points[3] - origin
    down = points[1] - origin
    matrix = np.column_stack((right[:2], down[:2]))
    if abs(np.linalg.det(matrix)) < 1e-8:
        return
    low = np.maximum(np.floor(points[:, :2].min(axis=0)).astype(int), 0)
    high = np.minimum(np.ceil(points[:, :2].max(axis=0)).astype(int), canvas.shape[:2])
    if np.any(low >= high):
        return
    x, y = np.meshgrid(np.arange(low[0], high[0]) + .5,
                       np.arange(low[1], high[1]) + .5, indexing="ij")
    u, v = np.einsum("ij,jkl->ikl", np.linalg.inv(matrix),
                     (x - origin[0], y - origin[1]))
    depth = origin[2] + right[2] * u + down[2] * v
    region = np.s_[low[0]:high[0], low[1]:high[1]]
    current_depth = depth_buffer[region]
    visible = (0 <= u) & (u < 1) & (0 <= v) & (v < 1) & (depth > current_depth)
    if not visible.any():
        return
    coords = uv[0] + u[..., None] * (uv[3] - uv[0]) + v[..., None] * (uv[1] - uv[0])
    source_size = np.array(texture.shape[:2])
    index = np.clip((coords * source_size).astype(int), 0, source_size - 1)
    pixels = texture[index[..., 0], index[..., 1]]
    visible &= pixels[..., 3] != 0
    canvas[region][visible] = pixels[visible]
    current_depth[visible] = depth[visible]


class BlockModelProjector:
    """Resolve model JSON and cache the projected sprites for a resource manager."""

    def __init__(self, resources):
        self.resources = resources
        self._json = {}
        self._faces = {}
        self._sprites = {}

    def clear(self):
        self._json.clear()
        self._faces.clear()
        self._sprites.clear()

    def _root(self, namespace):
        return Path("assets/minecraft") if namespace == "minecraft" else self.resources.mod_roots.get(namespace)

    def _read(self, namespace, category, name):
        key = namespace, category, name
        if key not in self._json:
            root = self._root(namespace)
            if root is None:
                raise ValueError(f"Unknown resource namespace {namespace}")
            folder = (root / category).resolve()
            path = (folder / (name + ".json")).resolve()
            if not path.is_relative_to(folder):
                raise ValueError(f"Invalid model resource path {name}")
            self._json[key] = json.loads(path.read_text(encoding="utf-8"))
        return self._json[key]

    def _models(self, namespace, block, properties):
        state = self._read(namespace, "blockstates", block)
        for variant, model in state.get("variants", {}).items():
            condition = dict(pair.split("=", 1) for pair in variant.split(",") if pair)
            if _matches(condition, properties):
                yield model
                break
        for part in state.get("multipart", ()):
            if _matches(part.get("when", {}), properties):
                yield part["apply"]

    def _model(self, namespace, name, visited=()):
        name = name if "/" in name else f"block/{name}"
        if (namespace, name) in visited:
            raise ValueError(f"Circular block model parent {name}")
        model = self._read(namespace, "models", name)
        elements, textures = [], {}
        if parent := model.get("parent"):
            elements, textures = self._model(
                *_resource_id(parent, namespace), (*visited, (namespace, name)),
            )
        textures = textures | {
            key: value if value.startswith("#") else ":".join(_resource_id(value, namespace))
            for key, value in model.get("textures", {}).items()
        }
        if "elements" in model:
            elements = [(namespace, element) for element in model["elements"]]
        return elements, textures

    def _texture_key(self, reference, namespace, textures):
        visited = set()
        while reference.startswith("#"):
            if reference in visited:
                raise ValueError(f"Circular block texture reference {reference}")
            visited.add(reference)
            reference = textures[reference[1:]]
        namespace, path = _resource_id(reference, namespace)
        root = self._root(namespace)
        if root is not None and not (root / "textures" / (path + ".png")).is_file():
            folder, _, name = path.partition("/")
            alternate = {"block": "blocks", "blocks": "block", "item": "items", "items": "item"}
            if folder in alternate:
                path = f"{alternate[folder]}/{name}"
        key = path.replace("/", ".")
        return key if namespace == "minecraft" else f"{namespace}:{key}"

    def _geometry(self, namespace, block, properties):
        for variant in self._models(namespace, block, properties):
            if isinstance(variant, list):
                variant = variant[0]
            elements, textures = self._model(*_resource_id(variant["model"], namespace))
            for element_namespace, element in elements:
                low, high = np.array((element["from"], element["to"]), dtype=float)
                for direction, face in element["faces"].items():
                    corners = np.where(_FACE_CORNERS[direction], high, low)
                    left, top, right, bottom = face["uv"] if "uv" in face else _default_uv(corners, direction)
                    uv = np.array(((left, top), (left, bottom), (right, bottom), (right, top)))
                    uv = np.roll(uv, -(face.get("rotation", 0) // 90), axis=0)
                    if rotation := element.get("rotation"):
                        corners = _rotate(corners, rotation["axis"], rotation["angle"],
                                          rotation["origin"], rotation.get("rescale", False))
                    corners = _rotate(corners, "x", -variant.get("x", 0), _CENTER)
                    corners = _rotate(corners, "y", -variant.get("y", 0), _CENTER)
                    normal = np.cross(corners[1] - corners[0], corners[3] - corners[0])
                    if normal @ _TOWARD_CAMERA <= 1e-8:
                        continue
                    points = np.column_stack(((corners - _CENTER) @ _RIGHT + 8,
                                              16 - corners[:, 1], corners @ _TOWARD_CAMERA))
                    yield self._texture_key(face["texture"], element_namespace, textures), points, uv

    def render(self, block_id, properties, size):
        size = max(1, round(size))
        properties = {key: str(value).lower() for key, value in properties.items()}
        state = block_id, tuple(sorted(properties.items()))
        if state not in self._faces:
            try:
                self._faces[state] = tuple(self._geometry(*_resource_id(block_id), properties))
            except (OSError, ValueError, KeyError, TypeError, IndexError) as error:
                logging.warning("Cannot project block model %s: %s", block_id, error)
                self._faces[state] = ()
        faces = self._faces[state]
        if not faces:
            missing = self.resources.missing_texture
            return pygame.transform.scale(missing, (size, size))
        texture_keys = dict.fromkeys(key for key, _, _ in faces)
        textures = {key: self.resources.get_texture_img(key) for key in texture_keys}
        key = state, size, tuple(textures.values())
        if key in self._sprites:
            return self._sprites[key]
        # Render enough samples to retain the source detail and scale with
        # nearest-neighbour sampling so zooming preserves the texture's pixels.
        native_size = min(size, max(32, *(max(texture.get_size()) for texture in textures.values())))
        canvas = np.zeros((native_size, native_size, 4), dtype=np.uint8)
        depth = np.full(canvas.shape[:2], -np.inf)
        samples = {name: np.dstack((pygame.surfarray.array3d(texture),
                                    pygame.surfarray.array_alpha(texture)))
                   for name, texture in textures.items()}
        for name, points, uv in faces:
            paint_textured_face(canvas, depth, samples[name], points * (native_size / 16), uv / 16)
        surface = pygame.image.frombytes(canvas.transpose(1, 0, 2).tobytes(),
                                         (native_size, native_size), "RGBA")
        result = pygame.transform.scale(surface, (size, size)) if size != native_size else surface
        self._sprites[key] = result
        if len(self._sprites) > 128:
            self._sprites.pop(next(iter(self._sprites)))
        return result
