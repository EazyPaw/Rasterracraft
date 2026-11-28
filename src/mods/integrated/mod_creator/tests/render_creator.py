"""Render real game controls and exercise the wizard without opening an IDE.

Run from game root: python -m src.mods.integrated.mod_creator.tests.render_creator
"""

import os
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")

from pathlib import Path
import shutil
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

import pygame

from src.client.GUI.create_world_menu import _DirtMenu
from src.client.GUI.mods_menu import ModsMenu
from src.client.render.renderer import Render
from src.client.resources_manager import ResourcesManager
from src.mods.manager import ModManager
from src.server.utils import set_client


def main():
    pygame.init()
    pygame.display.set_mode((1, 1))
    output = Path("output/mod_creator_qa").resolve()
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="creator_visual_") as temporary:
        root = Path(temporary)
        shutil.copytree("src/mods/integrated/mod_creator", root / "mods/mod_creator", ignore=shutil.ignore_patterns("__pycache__", "tests"))
        app = SimpleNamespace(language="zh_CN", in_game=False, game_started=False)
        app.resources_manager = ResourcesManager(app)
        set_client(app)
        manager = ModManager(root, "client", app)
        service = SimpleNamespace(manager=manager, busy=False, desired={"mod_creator"},
                                  server_status={}, errors=[], refresh=manager.scan, pending_removals={})
        app.mod_service = service
        render = Render.__new__(Render)
        render.__dict__.update(client=app, SCREEN_WIDTH=960, SCREEN_HEIGHT=720,
            font_path="assets/minecraft/font/Minecraft_AE.ttf", font_cache={}, drawing_GUIs=[])
        app.render = render
        try:
            manager.prepare({"mod_creator"}).commit()
            menu = ModsMenu(render, _DirtMenu(render))
            menu.selected = root / "mods/mod_creator"
            for width, height in ((960, 720), (640, 480)):
                render.SCREEN_WIDTH, render.SCREEN_HEIGHT = width, height
                render.screen = pygame.Surface((width, height))
                render.blit = render.screen.blit
                menu.draw()
                pygame.image.save(render.screen, output / f"menu_{width}.png")
                menu.buttons[-2].callback()
                wizard = render.drawing_GUIs[-1]
                wizard.fields["authors"].set_text("PyCraft2D Developer")
                wizard.draw()
                pygame.image.save(render.screen, output / f"wizard_{width}.png")
                header = pygame.image.tobytes(render.screen.subsurface((0, 0, width, 88)), "RGB")
                wizard.scroll = 135
                wizard.draw()
                assert header == pygame.image.tobytes(render.screen.subsurface((0, 0, width, 88)), "RGB")
                wizard.scroll = 107
                wizard.draw()
                pygame.image.save(render.screen, output / f"wizard_scroll_{width}.png")
                wizard.scroll = float("inf")
                wizard.draw()
                pygame.image.save(render.screen, output / f"environment_{width}.png")
                if width == 640:
                    module = __import__(wizard.__class__.__module__, fromlist=["open_project"])
                    with patch.object(module, "open_project") as launch, patch.object(module, "open_folder"):
                        wizard.create()
                        if wizard.ide:
                            launch.assert_called_once()
                    assert wizard.project.is_dir()
                    wizard.draw()
                    pygame.image.save(render.screen, output / "created_640.png")
                wizard.back()
            manager.prepare(set()).commit()
            assert len(menu.buttons) == 6
        finally:
            manager.close()
    pygame.quit()
    print(output)


if __name__ == "__main__":
    main()
