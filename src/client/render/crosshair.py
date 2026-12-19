"""Draw the gameplay cursor by inverting the finished frame under its mask."""

import numpy as np
import pygame


class Crosshair:
    def __init__(self, sprite: pygame.Surface):
        self._sprite = sprite
        self._scale = 1.0
        self.size = sprite.get_size()
        self._mask = pygame.surfarray.array_alpha(sprite) != 0
        self._opaque_pixels = self._mask.nonzero()
        self._gl_resources = ()

    def set_scale(self, scale: float) -> None:
        if scale == self._scale:
            return
        self._scale = scale
        size = tuple(max(1, int(length * scale)) for length in self._sprite.get_size())
        if size != self.size:
            sprite = pygame.transform.scale(self._sprite, size)
            self._mask = pygame.surfarray.array_alpha(sprite) != 0
            self._opaque_pixels = self._mask.nonzero()
            self.size = size
            self.release()

    def draw(self, surface: pygame.Surface, position: tuple[int, int]) -> None:
        bounds = pygame.Rect((0, 0), self.size)
        bounds.center = position
        clipped = bounds.clip(surface.get_rect())
        if not clipped:
            return
        pixels = pygame.surfarray.pixels3d(surface.subsurface(clipped))
        if clipped == bounds:
            pixels[self._opaque_pixels] ^= 255
            return
        mask_x, mask_y = clipped.x - bounds.x, clipped.y - bounds.y
        mask = self._mask[mask_x:mask_x + clipped.width, mask_y:mask_y + clipped.height]
        np.bitwise_not(pixels, out=pixels, where=mask[..., None])

    def draw_gl(self, context, position: tuple[int, int]) -> None:
        import moderngl

        if not self._gl_resources:
            self._init_gl(context)
        scope, vao, _, texture = self._gl_resources
        viewport = context.viewport
        frame_height = viewport[3]
        bounds = pygame.Rect((0, 0), self.size)
        bounds.center = position

        try:
            with scope:
                context.viewport = (bounds.x, frame_height - bounds.bottom, *self.size)
                texture.use(0)
                # Minecraft's RGB blend inverts the destination for white texels.
                context.blend_func = (
                    moderngl.ONE_MINUS_DST_COLOR, moderngl.ONE_MINUS_SRC_COLOR,
                    moderngl.ZERO, moderngl.ONE,
                )
                vao.render(vertices=3)
        finally:
            context.viewport = viewport
            context.blend_func = (
                moderngl.SRC_ALPHA, moderngl.ONE_MINUS_SRC_ALPHA,
                moderngl.ONE, moderngl.ONE_MINUS_SRC_ALPHA,
            )

    def _init_gl(self, context) -> None:
        import moderngl

        mask_data = self._mask.T.astype(np.uint8).tobytes()
        texture = context.texture(self.size, 1, mask_data, dtype="u1")
        texture.filter = (moderngl.NEAREST, moderngl.NEAREST)
        program = context.program(
            vertex_shader="""
                #version 330 core
                out vec2 uv;
                void main() {
                    vec2 corner = vec2((gl_VertexID << 1) & 2, gl_VertexID & 2);
                    uv = vec2(corner.x, 1.0 - corner.y);
                    gl_Position = vec4(corner * 2.0 - 1.0, 0.0, 1.0);
                }
            """,
            fragment_shader="""
                #version 330 core
                uniform usampler2D cursorMask;
                in vec2 uv;
                out vec4 color;
                void main() {
                    if (texture(cursorMask, uv).r == 0u) discard;
                    color = vec4(1.0);
                }
            """,
        )
        program["cursorMask"].value = 0
        vao = context.vertex_array(program, [])
        scope = context.scope(framebuffer=context.screen, enable_only=moderngl.BLEND)
        self._gl_resources = (scope, vao, program, texture)

    def release(self) -> None:
        for resource in self._gl_resources:
            resource.release()
        self._gl_resources = ()
