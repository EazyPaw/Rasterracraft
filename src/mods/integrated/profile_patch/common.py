"""Shared setup; runs separately on each required runtime."""

from src.mods import ModContext


def load(ctx: ModContext) -> None:
    """Entry point: register changes with ctx for automatic rollback."""
    pass


def unload(ctx: ModContext) -> None:
    """Exit point: called before registered changes are removed."""
    pass
