"""Block emission or completed scene highlights, filtered before HUD composition."""
from pathlib import Path

import moderngl


class Bloom:
    def __init__(self, ctx, vertex, buffer):
        self.ctx = ctx
        self.resources = []
        self.targets = []
        self.layout = None
        self.scene = None

        def stage(name):
            program = ctx.program(vertex_shader=vertex, fragment_shader=Path(__file__).with_name(name).read_text())
            self.resources.append(program)
            vao = ctx.vertex_array(program, [(buffer, "2f", "position")])
            self.resources.append(vao)
            return program, vao

        try:
            self.extract, self.extract_vao = stage("bloom.frag")
            self.blur, self.blur_vao = stage("blur.frag")
            for name, unit in (("blocksTexture",5), ("terrainTexture",0), ("emitterTexture",10), ("shadowTexture",2)):
                self.extract[name].value = unit
            self.blur["source"].value = 3
            self.extract["sceneTexture"].value = 0
            self.resolve, self.resolve_vao = stage("resolve.frag")
            self.resolve["sceneTexture"].value = 0
            self.resolve["bloomTexture"].value = 3
            self.resolve["guiTexture"].value = 4
        except BaseException:
            self.release()
            raise

    def _allocate(self, size, budget):
        layout = size, budget
        if self.layout == layout:
            return
        self._clear()
        for i in range(budget.bloom_levels):
            divisor = budget.bloom_divisor << i
            dims = tuple(max(1,(v+divisor-1)//divisor) for v in size)
            texture = self.ctx.texture(dims, 3, dtype="f2")
            texture.repeat_x = texture.repeat_y = False
            texture.filter = moderngl.LINEAR, moderngl.LINEAR
            self.targets.append((texture, self.ctx.framebuffer([texture])))
        self.layout = layout

    def begin_scene(self, size):
        # The compositor owns a fixed viewport and is recreated on resize.
        if self.scene is None:
            self.scene = self.ctx.texture(size, 4)
            self.scene.repeat_x = self.scene.repeat_y = False
            self.resources.append(self.scene)
            self.scene_fbo = self.ctx.framebuffer([self.scene])
            self.resources.append(self.scene_fbo)
        self.scene_fbo.use()

    def finish_scene(self, uniforms):
        for name in ("guiStrength", "guiRect", "bloomStrength"):
            self.resolve[name].value = uniforms[name]
        self.resolve_vao.render(mode=moderngl.TRIANGLE_STRIP)

    def draw(self, size, budget, uniforms, radius, threshold=None):
        self._allocate(size, budget)
        first, fbo = self.targets[0]
        self.extract["screenBloom"].value = threshold is not None
        if threshold is not None:
            self.scene.use(0)
            self.extract["threshold"].value = threshold
        for name in ("resolution","atlasOrigin","atlasSize","terrainRect","blockSize"):
            self.extract[name].value = size if name == "resolution" else uniforms[name]
        self.extract["footprint"].value = tuple(a/b for a,b in zip(size,first.size))
        fbo.use()
        self.extract_vao.render(mode=moderngl.TRIANGLE_STRIP)
        self.blur["expand"].value = False
        for i in range(1, len(self.targets)):
            source = self.targets[i-1][0]
            source.use(3)
            self.targets[i][1].use()
            self.blur["offset"].value = tuple(.85/v for v in source.size)
            self.blur_vao.render(mode=moderngl.TRIANGLE_STRIP)
        self.blur["expand"].value = True
        # Blend into the finer level in place. Never sample the draw target.
        # Overwrite level zero to keep unfiltered emitters out of the halo.
        self.ctx.enable(moderngl.BLEND)
        self.ctx.blend_func = moderngl.SRC_ALPHA, moderngl.ONE_MINUS_SRC_ALPHA
        spread = min(1.2, max(.35, radius*uniforms["blockSize"]/80))
        for i in reversed(range(len(self.targets)-1)):
            source = self.targets[i+1][0]
            source.use(3)
            self.targets[i][1].use()
            self.blur["offset"].value = tuple(spread/v for v in source.size)
            if i == 0:
                self.ctx.disable(moderngl.BLEND)
            self.blur_vao.render(mode=moderngl.TRIANGLE_STRIP)
        first.use(3)

    def _clear(self):
        for texture, fbo in self.targets:
            fbo.release()
            texture.release()
        self.targets.clear()
        self.layout = None

    def release(self):
        self._clear()
        for resource in reversed(self.resources):
            resource.release()
        self.resources.clear()
