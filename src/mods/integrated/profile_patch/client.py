"""Per-player official profiles, without changing gameplay state."""

from uuid import UUID
from src.client.client_main import Client
from src.client.entity_skeleton import PlayerSkeleton
from src.mods import ClientModContext
from .profiles import ProfileStore
from .config_gui import ProfileConfigGUI
from .skins import decode_skin, replace_skin


def load(ctx: ClientModContext) -> None:
    store = ProfileStore(ctx.data_dir)
    surfaces = {}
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

    ctx.patches.wrap(Client, "_send_client_hello", hello)
    ctx.patches.wrap(PlayerSkeleton, "_set_facing_textures", facing)
    ctx.config_menu(lambda render, parent: ProfileConfigGUI(render, parent, store))

    def cleanup():
        store.close()
        if applied_identity == (ctx.app.player_name, ctx.app.player_uuid):
            ctx.app.player_name, ctx.app.player_uuid = original_identity
        surfaces.clear()

    ctx.action(lambda: None, cleanup)


def unload(ctx: ClientModContext) -> None:
    pass
