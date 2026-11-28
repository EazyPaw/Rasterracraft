"""Generate a loader-compatible Mod without changing enabled Mods or game data."""

from dataclasses import dataclass
from itertools import chain
import json
from pathlib import Path
import re
import shutil
import struct
import xml.etree.ElementTree as ET
import zlib

from src.mods.manifest import INTEGRATED_MODS_PATH, ModInfo, SIDE_REQUIREMENTS, matches_versions, mod_paths
from src.version import GAME_VERSION


class ProjectValidationError(ValueError):
    pass


class ProjectExistsError(FileExistsError):
    pass


@dataclass(frozen=True)
class ProjectSpec:
    namespace: str
    name: str
    authors: str
    version: str = "1.0.0"
    description: str = "My first PyCraft2D Mod"
    game_versions: str = GAME_VERSION
    priority: str = "100"
    client: str = "required"
    server: str = "required"
    hot_load: bool = True
    hot_unload: bool = True

    def manifest(self):
        namespace = self.namespace.strip()
        if (not re.fullmatch(r"[a-z][a-z0-9_.-]{0,63}", namespace)
                or namespace in ("minecraft", "rasterracraft")
                or namespace.split(".")[0].upper() in {
                    "CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(10)),
                    *(f"LPT{i}" for i in range(10))}
                or namespace.endswith(".")):
            raise ProjectValidationError("namespace")
        for label, value in (("name", self.name), ("version", self.version),
                             ("description", self.description)):
            if not value.strip():
                raise ProjectValidationError("empty." + label)
        authors = [author.strip() for author in self.authors.replace("，", ",").split(",") if author.strip()]
        if not authors:
            raise ProjectValidationError("authors")
        matches_versions(self.game_versions.strip())
        try:
            priority = int(self.priority)
        except ValueError as error:
            raise ProjectValidationError("priority") from error
        if any(value not in SIDE_REQUIREMENTS for value in (self.client, self.server)):
            raise ProjectValidationError("runtime")
        if self.client == self.server == "unsupported":
            raise ProjectValidationError("unsupported")
        entries = {"common": "common"}
        for side in ("client", "server"):
            if getattr(self, side) != "unsupported":
                entries[side] = side
        return dict(namespace=namespace, name=self.name.strip(), authors=authors,
                    version=self.version.strip(), description=self.description.strip(),
                    game_versions=self.game_versions.strip(), priority=priority,
                    hot_load=self.hot_load, hot_unload=self.hot_unload,
                    client=self.client, server=self.server,
                    entrypoints=entries, dependencies=[])


def icon_png():
    """Small original pixel icon, encoded with the standard library."""
    rows = []
    for y in range(64):
        row = bytearray()
        for x in range(64):
            color = (35, 47, 62, 255)
            if 10 <= x < 54 and 10 <= y < 54:
                color = (78, 164, 124, 255) if y < 24 else (115, 87, 67, 255)
            if (29 <= x < 35 and 19 <= y < 45) or (19 <= x < 45 and 29 <= y < 35):
                color = (240, 237, 206, 255)
            row.extend(color)
        rows.append(b"\0" + row)

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 64, 64, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"".join(rows))) + chunk(b"IEND", b""))


def _json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _xml(path, element):
    path.parent.mkdir(parents=True, exist_ok=True)
    ET.indent(element, space="  ")
    ET.ElementTree(element).write(path, encoding="utf-8", xml_declaration=True)


def _ide_files(project, game_root, python, namespace):
    root = str(game_root)
    settings = {"python.analysis.extraPaths": [root, str(project)],
                "python.analysis.autoImportCompletions": True,
                "python.autoComplete.extraPaths": [root],
                "python.terminal.executeInFileDir": False}
    if python:
        settings["python.defaultInterpreterPath"] = str(python)
    _json(project / ".vscode/settings.json", settings)
    _json(project / ".vscode/extensions.json", {"recommendations": [
        "ms-python.python", "ms-python.vscode-pylance", "ms-python.debugpy"]})
    configurations = []
    for name, script in (("PyCraft2D Client", "main.py"), ("PyCraft2D Server", "start_server.py")):
        config = dict(name=name, type="debugpy", request="launch", program=str(game_root / script),
                      cwd=root, console="integratedTerminal", justMyCode=False, subProcess=True,
                      env={"PYTHONPATH": root})
        if python:
            config["python"] = str(python)
        configurations.append(config)
    _json(project / ".vscode/launch.json", {"version": "0.2.0", "configurations": configurations})

    module_name = namespace + ".iml"
    module = ET.Element("module", {"type": "PYTHON_MODULE", "version": "4"})
    manager = ET.SubElement(module, "component", {"name": "NewModuleRootManager"})
    content = ET.SubElement(manager, "content", {"url": "file://$MODULE_DIR$/.."})
    ET.SubElement(content, "sourceFolder", {"url": "file://$MODULE_DIR$/..", "isTestSource": "false"})
    # Refer to game sources without making the entire game a project content root.
    ET.SubElement(manager, "orderEntry", {"type": "inheritedJdk"})
    ET.SubElement(manager, "orderEntry", {"type": "sourceFolder", "forTests": "false"})
    library = ET.SubElement(ET.SubElement(manager, "orderEntry", {"type": "module-library"}), "library")
    for tag in ("CLASSES", "SOURCES"):
        ET.SubElement(ET.SubElement(library, tag), "root", {"url": game_root.as_uri()})
    _xml(project / ".idea" / module_name, module)
    modules = ET.Element("project", {"version": "4"})
    group = ET.SubElement(ET.SubElement(modules, "component", {"name": "ProjectModuleManager"}), "modules")
    ET.SubElement(group, "module", {"fileurl": "file://$PROJECT_DIR$/.idea/" + module_name,
                                    "filepath": "$PROJECT_DIR$/.idea/" + module_name})
    _xml(project / ".idea/modules.xml", modules)
    for name, script in (("PyCraft2D_Client", "main.py"), ("PyCraft2D_Server", "start_server.py")):
        component = ET.Element("component", {"name": "ProjectRunConfigurationManager"})
        configuration = ET.SubElement(component, "configuration", {"default": "false", "name": name,
                                      "type": "PythonConfigurationType", "factoryName": "Python"})
        ET.SubElement(configuration, "module", {"name": namespace})
        for key, value in {"SCRIPT_NAME": str(game_root / script), "WORKING_DIRECTORY": root,
                           "SDK_HOME": str(python) if python else "", "IS_MODULE_SDK": "false" if python else "true",
                           "ADD_CONTENT_ROOTS": "true", "ADD_SOURCE_ROOTS": "true"}.items():
            ET.SubElement(configuration, "option", {"name": key, "value": value})
        envs = ET.SubElement(configuration, "envs")
        ET.SubElement(envs, "env", {"name": "PYTHONPATH", "value": root})
        ET.SubElement(configuration, "method", {"v": "2"})
        _xml(project / ".idea/runConfigurations" / (name + ".xml"), component)


def create_project(directory, spec, game_root, python=None):
    data = spec.manifest()
    directory, game_root = Path(directory).resolve(), Path(game_root).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    namespace = data["namespace"]
    # Include ZIPs and differently named directories in duplicate detection.
    for candidate in chain(directory.iterdir(), mod_paths(game_root / INTEGRATED_MODS_PATH)):
        if candidate.name.casefold() in (namespace.casefold(), (namespace + ".zip").casefold()):
            raise ProjectExistsError(candidate.name)
        if (candidate.is_dir() and (candidate / "mod.json").is_file()) or candidate.suffix.lower() == ".zip":
            try:
                info = ModInfo.read(candidate)
            except Exception:
                # The browser also isolates malformed/encrypted/unsupported
                # packages; an unrelated invalid package cannot reserve a name.
                continue
            if info.namespace == namespace:
                raise ProjectExistsError(namespace)
    project = directory / namespace
    project.mkdir()  # Exclusive ownership; never overwrite an existing project.
    try:
        (project / "icon.png").write_bytes(icon_png())
        for side, filename in data["entrypoints"].items():
            comment = {"common": "Shared setup; runs separately on each supported runtime.",
                       "client": "Presentation and input only. Send gameplay requests to the server.",
                       "server": "Authoritative gameplay state and decisions belong here."}[side]
            context = {"common": "ModContext", "client": "ClientModContext", "server": "ServerModContext"}[side]
            source = ('"""' + comment + '"""\n\n'
                      f'from src.mods import {context}\n\n\n'
                      f'def load(ctx: {context}) -> None:\n'
                      '    """Entry point: register changes with ctx for automatic rollback."""\n    pass\n\n\n'
                      f'def unload(ctx: {context}) -> None:\n'
                      '    """Exit point: called before registered changes are removed."""\n    pass\n')
            (project / (filename + ".py")).write_text(source, encoding="utf-8")
        (project / "__init__.py").write_text('', encoding="utf-8")
        for lang in ("en_us", "zh_cn"):
            path = project / "assets" / namespace / "lang" / (lang + ".lang")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("# Add key=value translations here.\n", encoding="utf-8")
        (project / "assets" / namespace / "textures").mkdir()
        _ide_files(project, game_root, python, namespace)
        (project / ".gitignore").write_text("__pycache__/\n*.py[cod]\n.idea/workspace.xml\n", encoding="utf-8")
        readme = f"""# {data['name']}

{data['description']}

## 开发 / Development

- 游戏根目录 / Game root: `{game_root}`
- Python: `{python or '未检测到 / Not detected; install Python and game requirements'}`
- 在游戏主菜单的“模组”中启用本 Mod。生成操作不会自动启用它。
- Enable this Mod from the main-menu Mod browser before testing.
- VS Code / Cursor / VSCodium: use the recommended Python extensions and press F5.
- PyCharm: use the generated PyCraft2D_Client / PyCraft2D_Server run configurations.
  Run configurations use the detected interpreter; select it as the project interpreter
  too if PyCharm requests an SDK for code inspection.
- Debugging requires the game source files at the configured game root. A packaged
  game without main.py/start_server.py needs a source checkout and its dependencies.
- Change `mod.json` for metadata and runtime flags. Only declared modules are loaded.
- Every entry module has `load(ctx)` and `unload(ctx)` lifecycle callbacks.
- `client` / `server` in mod.json are unsupported, optional or required.
- Both optional and required sides load when enabled. In multiplayer, a server's
  client=required needs this Mod on visiting clients; a client's server=required
  needs it on the destination server. Optional peers may be absent. Shared Mods
  must have matching versions. Unsupported sides never execute code.
- `common.py` runs independently on each supported side; it does not share memory.
- Put authoritative gameplay in server.py and presentation/input in client.py.
- Use `ctx.patches`, `ctx.set_attr`, `ctx.set_item`, `ctx.action` for reversible changes.
- To reload edits, return to the main menu, disable and re-enable this Mod.
- Relative imports: `from .helpers import ...`; do not modify global sys.path.
- Full loader documentation: `{game_root / 'docs/mods.md'}`.
- Distribute the Mod directory or ZIP its contents. IDE configuration contains local
  paths and can be omitted when distributing.
"""
        (project / "README.md").write_text(readme, encoding="utf-8")
        # Publish the manifest only after every other file has been written.
        _json(project / "mod.json", data)
        ModInfo.read(project)
    except BaseException:
        shutil.rmtree(project)
        raise
    return project
