"""Per-player official profiles, without changing gameplay state."""

from uuid import UUID
from weakref import WeakKeyDictionary
from src.client.client_main import Client
from src.client.entity_skeleton import PlayerSkeleton
from src.mods import ClientModContext
from .profiles import ProfileStore
from .config_gui import ProfileConfigGUI
from .skins import decode_skin, replace_skin
from .cape import Cape, decode_cape


def load(ctx: ClientModContext) -> None:
    store = ProfileStore(ctx.data_dir)
    surfaces = {}
    atlases = {}
    capes = WeakKeyDictionary()
    original_identity = (ctx.app.player_name, ctx.app.player_uuid)
    applied_identity = None

    def hello(next_call, client):
        nonlocal applied_identity
        # Snapshot the saved selection for this connection only.
        profile = store.selection
        if profile:
            client.player_name = profile.name
            client.player_uuid = UUID(profile.uuid)
            applied_identity = (client.player_name, client.player_uuid)
            player = getattr(client, "client_player", None)
            if player is not None:
                player.name, player.uuid = profile.name, UUID(profile.uuid)
        return next_call(client)

    def facing(next_call, model):
        if model.client is ctx.app and getattr(model.entity, "entity_id", "player") == "player":
            profile = store.request(getattr(model.entity, "name", ""))
            if profile and profile.cape:
                if profile.cape not in atlases:
                    atlases[profile.cape] = decode_cape(profile.cape)
                atlas = atlases[profile.cape]
            else:
                atlas = None
            if atlas is None:
                capes.pop(model, None)
            elif model not in capes or capes[model].atlas is not atlas:
                capes[model] = Cape(atlas)
            if profile:
                key = (profile.uuid, profile.skin)
                if key not in surfaces:
                    try:
                        surfaces[key] = decode_skin(profile.skin)
                    except ValueError:
                        surfaces[key] = None
                texture = surfaces[key]
                if texture is not None and (model.texture is not texture
                        or getattr(model, "_profile_patch_texture", None) is not texture):
                    replace_skin(model, texture, profile.model)
        return next_call(model)

    def parts(next_call, model):
        ordered = next_call(model)
        cape = capes.get(model)
        if cape is None:
            return ordered
        if (not model.body["body"].show or getattr(model.entity, "sleeping", False)
                or getattr(model.entity, "health", 20) <= 0):
            cape.reset()
            return ordered
        cape.follow(model)
        return sorted([cape, *ordered], key=lambda part: part.layer)

    ctx.patches.wrap(Client, "_send_client_hello", hello)
    ctx.patches.wrap(PlayerSkeleton, "_set_facing_textures", facing)
    ctx.patches.wrap(PlayerSkeleton, "_parts_in_draw_order", parts)
    ctx.config_menu(lambda render, parent: ProfileConfigGUI(render, parent, store))

    def cleanup():
        store.close()
        if applied_identity == (ctx.app.player_name, ctx.app.player_uuid):
            ctx.app.player_name, ctx.app.player_uuid = original_identity
        surfaces.clear()
        capes.clear()
        atlases.clear()

    ctx.action(lambda: None, cleanup)


def unload(ctx: ClientModContext) -> None:
    pass
