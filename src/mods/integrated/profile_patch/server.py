"""Authoritative gameplay state and decisions belong here."""

import json
import logging
import threading
import time
from uuid import UUID
from src.mods import ServerModContext
from src.server.server_main import Server
from .profiles import lookup_identity, ProfileError, ProfileStore, NAME, TTL


def load(ctx: ServerModContext) -> None:
    cache = {}
    lock = threading.Lock()
    path = ctx.data_dir / "identities.json"
    try:
        saved = json.loads(path.read_text("utf-8"))
        for name, record in saved.items():
            if NAME.fullmatch(name):
                cache[name] = (UUID(record[0]), float(record[1]))
    except (OSError, ValueError, TypeError, AttributeError, IndexError):
        cache.clear()

    def hello(next_call, client_sock, mod_manager=None, **kwargs):
        offline_uuid, name = next_call(client_sock, mod_manager, **kwargs)
        if not NAME.fullmatch(name):
            return offline_uuid, name
        key = name.casefold()
        with lock:
            record = cache.get(key)
        if record and time.time() - record[1] < TTL:
            return record[0], name
        try:
            identifier, canonical = lookup_identity(name)
        except ProfileError:
            # Never change a known official identity just because the API is down.
            if record:
                return record[0], name
            return offline_uuid, name
        with lock:
            cache[key] = (UUID(identifier), time.time())
            try:
                ProfileStore._write(path, {n: [str(v[0]), v[1]] for n, v in cache.items()})
            except OSError:
                logging.warning("Profile Patch: could not persist server UUID cache", exc_info=True)
        return UUID(identifier), canonical

    ctx.patches.wrap(Server.SocketServer, "receive_client_hello", hello)


def unload(ctx: ServerModContext) -> None:
    """Exit point: called before registered changes are removed."""
    pass
