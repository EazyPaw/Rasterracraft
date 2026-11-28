"""Integration tests exercise generated packages through the real Mod loader."""

from dataclasses import replace
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import xml.etree.ElementTree as ET
import zipfile

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")

import pygame

from src.mods.integrated.mod_creator import environment
from src.mods.integrated.mod_creator.creator_gui import CreateModMenu
from src.mods.integrated.mod_creator.project import ProjectSpec, create_project
from src.client.GUI.mods_menu import ModsMenu
from src.client.resources_manager import ResourcesManager
from src.mods.manager import ModManager
from src.mods.manifest import ModInfo


ROOT = Path(__file__).resolve().parents[5]


def fake_client():
    app = SimpleNamespace(language="zh_cn", in_game=False, game_started=False)
    app.resources_manager = ResourcesManager(app)
    return app


class CreatorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pygame.init()
        pygame.display.set_mode((1, 1))

    @classmethod
    def tearDownClass(cls):
        pygame.quit()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="mod creator 中文 ")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.directory = self.root / "mods"
        self.spec = ProjectSpec("test_mod", '测试 "Mod" <&>', "Alice，Bob")

    def test_generated_mod_loads_and_unloads_on_each_runtime(self):
        from itertools import product
        from src.mods.manifest import SIDE_REQUIREMENTS
        for client, server in product(SIDE_REQUIREMENTS, repeat=2):
            if client == server == "unsupported":
                continue
            with self.subTest(client=client, server=server):
                spec = replace(self.spec, namespace="test_" + client + "_" + server, client=client, server=server)
                path = create_project(self.directory, spec, self.root, Path(sys.executable))
                info = ModInfo.read(path)
                self.assertEqual(("Alice", "Bob"), info.authors)
                icon = pygame.image.load(path / "icon.png")
                self.assertEqual((64, 64), icon.get_size())
                for side in ("client", "server"):
                    manager = ModManager(self.root, side, fake_client() if side == "client" else None)
                    try:
                        manager.prepare({spec.namespace}).commit()
                        expected = 2 if getattr(spec, side) != "unsupported" else 0
                        modules = [module for record in manager.loaded for module in record.modules]
                        self.assertEqual(expected, len(modules))
                        for module in modules:
                            self.assertTrue(callable(module.load))
                            self.assertTrue(callable(module.unload))
                            from src.mods import ClientModContext, ModContext, ServerModContext
                            context = ModContext if module.__name__.endswith(".common") else (
                                ClientModContext if side == "client" else ServerModContext)
                            self.assertIs(context, module.load.__annotations__["ctx"])
                            self.assertIs(context, module.unload.__annotations__["ctx"])
                        manager.prepare(set()).commit()
                        self.assertEqual([], manager.loaded)
                    finally:
                        manager.close()
                self.assertFalse((self.directory / "enabled.json").exists())

    def test_configs_preserve_unicode_paths_and_reference_real_game(self):
        interpreter = self.root / ".venv/Scripts/python.exe"
        path = create_project(self.directory, self.spec, self.root, interpreter)
        settings = json.loads((path / ".vscode/settings.json").read_text(encoding="utf-8"))
        self.assertEqual(str(interpreter), settings["python.defaultInterpreterPath"])
        launches = json.loads((path / ".vscode/launch.json").read_text(encoding="utf-8"))["configurations"]
        self.assertEqual({"main.py", "start_server.py"}, {Path(item["program"]).name for item in launches})
        for config in launches:
            self.assertEqual(str(self.root), config["cwd"])
            self.assertTrue(config["subProcess"])
        for config in (path / ".idea/runConfigurations").glob("*.xml"):
            parsed = ET.parse(config)
            self.assertEqual(str(interpreter), parsed.find(".//option[@name='SDK_HOME']").get("value"))
            self.assertEqual(str(self.root), parsed.find(".//option[@name='WORKING_DIRECTORY']").get("value"))
        for file in path.rglob("*.xml"):
            ET.parse(file)
        self.assertTrue((path / "assets/test_mod/lang/zh_cn.lang").is_file())

    def test_invalid_metadata_and_paths_create_nothing(self):
        for namespace in ("../escape", "a/b", "a\\b", "minecraft", "rasterracraft", "UPPER",
                          "con", "nul.data", "com1", "trailing.", "", ".hidden", "a:b"):
            with self.subTest(namespace=namespace), self.assertRaises(ValueError):
                create_project(self.directory, replace(self.spec, namespace=namespace), self.root)
        for kwargs in ({"name": " "}, {"authors": "，,"}, {"description": ""}, {"version": ""},
                       {"game_versions": "wrong"}, {"priority": "1.5"},
                       {"client": "unsupported", "server": "unsupported"}, {"client": True}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                create_project(self.directory, replace(self.spec, **kwargs), self.root)
        self.assertFalse(self.directory.exists())

    def test_existing_projects_and_zip_namespaces_are_not_overwritten(self):
        path = create_project(self.directory, self.spec, self.root)
        marker = path / "common.py"
        marker.write_text("# User code\n", encoding="utf-8")
        with self.assertRaises(FileExistsError):
            create_project(self.directory, self.spec, self.root)
        self.assertEqual("# User code\n", marker.read_text(encoding="utf-8"))
        path.rename(self.directory / "other_folder")
        with self.assertRaises(FileExistsError):
            create_project(self.directory, self.spec, self.root)
        with zipfile.ZipFile(self.directory / "renamed.zip", "w") as archive:
            for file in (self.directory / "other_folder").rglob("*"):
                if file.is_file():
                    archive.write(file, str(file.relative_to(self.directory / "other_folder")))
        shutil.rmtree(self.directory / "other_folder")
        with self.assertRaises(FileExistsError):
            create_project(self.directory, self.spec, self.root)

    def test_partial_write_is_cleaned_and_unrelated_broken_zip_does_not_block(self):
        self.directory.mkdir()
        (self.directory / "broken.zip").write_text("not a zip")
        with patch("src.mods.integrated.mod_creator.project._ide_files", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                create_project(self.directory, self.spec, self.root)
        self.assertFalse((self.directory / self.spec.namespace).exists())
        self.assertTrue((self.directory / "broken.zip").exists())
        self.assertTrue(create_project(self.directory, self.spec, self.root).is_dir())

    def test_environment_prefers_venv_and_discovers_batch_wrapped_vscode(self):
        interpreter = self.root / ".venv/Scripts/python.exe"
        interpreter.parent.mkdir(parents=True)
        interpreter.touch()
        self.assertEqual(interpreter, environment.detect_python(self.root))
        install = self.root / "VS Code 中文"
        (install / "bin").mkdir(parents=True)
        (install / "bin/code.cmd").touch()
        (install / "Code.exe").touch()
        self.assertEqual(install / "Code.exe", environment.native_launcher(install / "bin/code.cmd", "Code.exe"))
        with patch.object(environment, "_locations", side_effect=lambda name, *args: [install / "bin/code.cmd"] if name == "Visual Studio Code" else []):
            editors = environment.detect_ides()
        self.assertEqual(["Visual Studio Code"], [ide.name for ide in editors])

    def test_open_uses_argument_list_with_no_shell_and_strips_host_secrets(self):
        ide = environment.IDE("VS Code", self.root / "Code.exe")
        with patch.object(environment.subprocess, "Popen") as popen, patch.dict(os.environ, {
                "PYCRAFT_MOD_HOST_SECRET": "secret", "ELECTRON_RUN_AS_NODE": "1"}):
            environment.open_project(ide, self.root)
        args, kwargs = popen.call_args
        self.assertEqual([str(ide.executable), "--new-window", str(self.root)], args[0])
        self.assertFalse(kwargs["shell"])
        self.assertNotIn("PYCRAFT_MOD_HOST_SECRET", kwargs["env"])
        self.assertNotIn("ELECTRON_RUN_AS_NODE", kwargs["env"])

    def test_creator_also_loads_as_a_zip_without_a_server_component(self):
        self.directory.mkdir()
        with zipfile.ZipFile(self.directory / "creator.zip", "w") as archive:
            source = ROOT / "src/mods/integrated/mod_creator"
            for file in source.rglob("*"):
                if file.is_file() and not {"tests", "__pycache__"}.intersection(file.relative_to(source).parts):
                    archive.write(file, file.relative_to(source).as_posix())
        manager = ModManager(self.root, "client", fake_client())
        self.addCleanup(manager.close)
        manager.prepare({"mod_creator"}).commit()
        self.assertEqual(["mod_creator"], [record.ctx.namespace for record in manager.loaded])
        self.assertEqual("unsupported", manager.loaded[0].ctx.info.server)
        manager.prepare(set()).commit()
        self.assertEqual([], manager.loaded)

    def test_no_python_environment_does_not_select_packaged_game_as_interpreter(self):
        with patch.object(environment.sys, "frozen", True, create=True), patch.object(environment.shutil, "which", return_value=None):
            self.assertIsNone(environment.detect_python(self.root))

    def test_menu_extension_is_hot_loadable_removable_and_reenable_safe(self):
        shutil.copytree(ROOT / "src/mods/integrated/mod_creator", self.directory / "mod_creator",
                        ignore=shutil.ignore_patterns("__pycache__", "tests"))
        app = fake_client()
        manager = ModManager(self.root, "client", app)
        self.addCleanup(manager.close)
        service = SimpleNamespace(manager=manager, busy=False, desired=set(), pending_removals={})
        app.mod_service = service
        render = SimpleNamespace(client=app, SCREEN_WIDTH=800, SCREEN_HEIGHT=600,
                                 get_font=lambda size: SimpleNamespace(size=lambda text: (len(text) * size, size)))
        with patch("src.client.GUI.mods_menu.transkey", side_effect=lambda key, *args: key):
            menu = ModsMenu(render, None)
            original = list(menu.buttons)
            for _ in range(2):
                manager.prepare({"mod_creator"}).commit()
                menu.layout()
                menu.layout()
                self.assertEqual(len(original) + 1, len(menu.buttons))
                self.assertEqual("新建 Mod", menu.buttons[-2].text)
                self.assertTrue(menu.buttons[-2].enabled)
                app.in_game = True
                menu.layout()
                self.assertFalse(menu.buttons[-2].enabled)
                app.in_game = False
                manager.prepare(set()).commit()
                self.assertEqual(original, menu.buttons)


class WizardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pygame.init()
        pygame.display.set_mode((1, 1))

    @classmethod
    def tearDownClass(cls):
        pygame.quit()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.parent = SimpleNamespace(service=SimpleNamespace(
            manager=SimpleNamespace(root=self.root, directory=self.root / "mods"), busy=False), in_world=False)
        self.render = SimpleNamespace(client=fake_client(), SCREEN_WIDTH=800, SCREEN_HEIGHT=600,
            get_font=lambda size: pygame.font.Font(None, size), request_text_input=Mock())
        with patch("src.mods.integrated.mod_creator.creator_gui.detect_ides", return_value=[]):
            self.gui = CreateModMenu(self.render, self.parent)

    def test_small_layout_tab_navigation_and_click_focus(self):
        for width, height in ((800, 600), (640, 480), (480, 360)):
            with self.subTest(size=(width, height)):
                self.render.SCREEN_WIDTH, self.render.SCREEN_HEIGHT = width, height
                self.gui.layout()
                self.assertTrue(all(button.rect.left >= 0 and button.rect.right <= width
                                    and button.rect.bottom <= height for button in self.gui.footer))
                self.gui.focus_field(0)
                for _ in range(len(self.gui.fields)):
                    self.gui.handle_events([pygame.event.Event(pygame.KEYDOWN, key=pygame.K_TAB, mod=0)])
                    self.gui.layout()
                    focused = [field for field in self.gui.fields.values() if field.focused]
                    self.assertEqual(1, len(focused))
                    self.assertGreaterEqual(focused[0].rect.top - 25, self.gui.content.top)
                    self.assertLessEqual(focused[0].rect.bottom, self.gui.content.bottom)
        self.render.SCREEN_WIDTH, self.render.SCREEN_HEIGHT = 800, 600
        self.gui.scroll = 0
        self.gui.layout()
        for field in self.gui.fields.values():
            field._render = self.render
            field._metrics_font = pygame.font.Font(None, 18)
        self.gui.handle_events([pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1,
                                                   pos=self.gui.fields["name"].rect.center)])
        self.assertTrue(self.gui.fields["name"].focused)
        self.assertFalse(self.gui.fields["namespace"].focused)
        self.assertTrue(self.render.request_text_input.call_args.args[0])

    def test_runtime_selectors_are_independent_and_cannot_create_with_neither_supported(self):
        from src.mods.manifest import SIDE_REQUIREMENTS
        for side in ("client", "server"):
            other = "server" if side == "client" else "client"
            original = getattr(self.gui, other)
            observed = set()
            for _ in SIDE_REQUIREMENTS:
                self.gui.cycle_requirement(side)
                observed.add(getattr(self.gui, side))
                self.assertEqual(original, getattr(self.gui, other))
            self.assertEqual(set(SIDE_REQUIREMENTS), observed)
        self.gui.client = self.gui.server = "unsupported"
        self.gui.fields["authors"].set_text("Tester")
        with self.assertLogs(level="ERROR"):
            self.gui.create()
        self.assertIsNone(self.gui.project)
        self.assertIn("至少支持一个运行端", self.gui.error)
        self.assertFalse((self.root / "mods").exists())

    def test_ide_launch_failure_keeps_project_and_allows_retry(self):
        self.gui.ides = [environment.IDE("VS Code", Path("missing.exe"))]
        self.gui.fields["authors"].set_text("Tester")
        with patch("src.mods.integrated.mod_creator.creator_gui.open_project", side_effect=OSError("missing editor")):
            self.gui.create()
        self.assertTrue((self.gui.project / "mod.json").is_file())
        self.assertIn("missing editor", self.gui.error)
        self.gui.layout()
        self.assertFalse(self.gui.create_button.enabled)
        self.assertTrue(self.gui.open_button.enabled)
        with patch("src.mods.integrated.mod_creator.creator_gui.open_project") as launch:
            self.gui.open_in_ide()
        launch.assert_called_once()
        self.assertEqual("", self.gui.error)
        self.assertFalse((self.root / "mods/enabled.json").exists())

    def test_no_ide_still_generates_and_reveals_project_and_return_selects_it(self):
        self.gui.fields["authors"].set_text("Tester")
        with patch("src.mods.integrated.mod_creator.creator_gui.open_folder") as folder:
            self.gui.create()
        folder.assert_called_once_with(self.gui.project)
        self.assertTrue(self.gui.project.is_dir())
        self.render.close_gui = Mock()
        self.render.show_gui = Mock()
        self.gui.back()
        self.assertEqual(self.gui.project, self.parent.selected)
        self.render.show_gui.assert_called_once_with(self.parent)


if __name__ == "__main__":
    unittest.main()
