"""Lumen is entirely local: no packets, registries, or gameplay patches."""

from src.mods import ClientModContext

from .pipeline import Lumen
from .config_gui import LumenConfigGUI


def load(ctx: ClientModContext) -> None:
    translate = getattr(getattr(ctx.app, "resources_manager", None), "get_translation_key", None)
    visual = Lumen(ctx.data_dir / "settings.json", translate) if translate else Lumen(ctx.data_dir / "settings.json")
    ctx.render_hook("requirements", visual.requirements)
    ctx.render_hook("sky", visual.sky)
    ctx.render_hook("events", visual.events)
    ctx.render_hook("background", visual.background)
    ctx.render_hook("pre_terrain", visual.pre_terrain)
    ctx.render_hook("block_animation", visual.block_animation)
    ctx.render_hook("block_precompose", visual.block_precompose)
    ctx.render_hook("occluders", visual.occluders)
    ctx.render_hook("player_occluder", visual.player_occluder)
    ctx.render_hook("terrain", visual.terrain)
    ctx.render_hook("precipitation", visual.precipitation)
    ctx.render_hook("world", visual.world)
    ctx.render_hook("overlay", visual.overlay)
    ctx.render_hook("composite", visual.composite)
    ctx.render_hook("capture", visual.capture)
    ctx.render_hook("display_reset", visual.release)
    ctx.render_hook("world_transform", visual.transform)
    ctx.render_hook("block_batch", visual.block_batch)
    ctx.render_hook("block_section", visual.block_section)
    ctx.render_hook("block_texture", visual.block_texture)
    ctx.config_menu(lambda render, parent: LumenConfigGUI(render, parent, visual))
    ctx.action(lambda: None, lambda: ctx.app.render.extensions.defer(visual.release))


def unload(ctx: ClientModContext) -> None:
    # The loader removes all hooks transactionally, dropping their caches.
    pass
