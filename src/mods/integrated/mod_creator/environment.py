"""Bounded IDE discovery; never execute detected programs while probing."""

from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import subprocess
import sys


@dataclass(frozen=True)
class IDE:
    name: str
    executable: Path
    family: str = "vscode"


EDITORS = (
    ("Visual Studio Code", "code", "Code.exe", "Microsoft VS Code", "Visual Studio Code.app"),
    ("PyCharm", "pycharm", "pycharm64.exe", "JetBrains", "PyCharm*.app"),
    ("Cursor", "cursor", "Cursor.exe", "cursor", "Cursor.app"),
    ("VSCodium", "codium", "VSCodium.exe", "VSCodium", "VSCodium.app"),
)


def native_launcher(path, executable):
    """Use native Windows executables instead of passing batch files to a shell."""
    path = Path(path).expanduser()
    if path.suffix.lower() in (".cmd", ".bat"):
        choices = (path.parent / executable, path.parent.parent / executable,
                   path.parent / "pycharm.exe")
        return next((p.resolve() for p in choices if p.is_file()), None)
    return path.resolve() if path.is_file() else None


def _registry_paths(executable, name):
    if sys.platform != "win32":
        return
    import winreg

    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                key_name = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{executable}"
                with winreg.OpenKey(hive, key_name, 0, winreg.KEY_READ | view) as key:
                    value = winreg.QueryValue(key, None)
                    yield Path(os.path.expandvars(value.strip('"')))
            except OSError:
                pass
            try:
                with winreg.OpenKey(hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall",
                                    0, winreg.KEY_READ | view) as key:
                    for index in range(winreg.QueryInfoKey(key)[0]):
                        try:
                            with winreg.OpenKey(key, winreg.EnumKey(key, index)) as item:
                                display = winreg.QueryValueEx(item, "DisplayName")[0]
                                if name.casefold() not in display.casefold():
                                    continue
                                location = Path(os.path.expandvars(winreg.QueryValueEx(item, "InstallLocation")[0]))
                                yield location / executable
                                yield location / "bin" / executable
                        except OSError:
                            continue
            except OSError:
                pass


def _locations(name, command, executable, folder, app):
    for alias in (command, command + "64", command + "-community", command + "-professional"):
        found = shutil.which(alias)
        if found:
            yield Path(found)
    yield from _registry_paths(executable, name)
    if sys.platform == "win32":
        for variable in ("LOCALAPPDATA", "ProgramFiles", "ProgramFiles(x86)"):
            base = os.environ.get(variable)
            if not base:
                continue
            root = Path(base)
            for parent in (root, root / "Programs"):
                yield parent / folder / executable
                if name == "PyCharm":
                    yield from parent.glob("JetBrains/PyCharm*/bin/pycharm64.exe")
                    yield from parent.glob("JetBrains/PyCharm*/bin/pycharm.exe")
                    yield from parent.glob("JetBrains/Toolbox/apps/pycharm*/bin/pycharm64.exe")
                    yield from parent.glob("JetBrains/Toolbox/apps/*/*/*/bin/pycharm64.exe")
    elif sys.platform == "darwin":
        binary = "pycharm" if name == "PyCharm" else "Electron"
        for root in (Path("/Applications"), Path.home() / "Applications"):
            for application in root.glob(app):
                yield application / "Contents" / "MacOS" / binary
    else:
        if name == "PyCharm":
            for root in (Path("/opt"), Path.home() / ".local/share/JetBrains/Toolbox/apps"):
                yield from root.glob("pycharm*/bin/pycharm.sh")
                yield from root.glob("pycharm*/*/*/bin/pycharm.sh")
        else:
            yield Path("/usr/share") / command / command


def detect_ides():
    """One usable installation per editor, in preferred order."""
    found = []
    for name, command, executable, folder, app in EDITORS:
        try:
            for candidate in _locations(name, command, executable, folder, app):
                launcher = native_launcher(candidate, executable)
                if launcher is not None:
                    found.append(IDE(name, launcher, "pycharm" if name == "PyCharm" else "vscode"))
                    break
        except OSError:
            # An inaccessible optional install location must not block creation.
            continue
    return found


def detect_python(game_root):
    root = Path(game_root)
    for folder in (".venv", "venv"):
        for relative in ("Scripts/python.exe", "bin/python"):
            candidate = root / folder / relative
            if candidate.is_file():
                return candidate.absolute()
    if not (getattr(sys, "frozen", False) or "__compiled__" in globals()
            or "__compiled__" in vars(sys.modules["__main__"])):
        return Path(sys.executable).absolute()
    for name in ("python3", "python"):
        executable = shutil.which(name)
        if executable and "windowsapps" not in executable.casefold():
            return Path(executable).absolute()
    return None


def open_project(ide, project):
    project = Path(project).resolve()
    command = [str(ide.executable)]
    if ide.family == "vscode":
        command.append("--new-window")
    command.append(str(project))
    # Remove embedded-server control credentials inherited by the game process.
    environment = {key: value for key, value in os.environ.items()
                   if not key.startswith("PYCRAFT_MOD_HOST_")
                   and key not in ("PYCRAFT_MOD_ROOT", "ELECTRON_RUN_AS_NODE")}
    return subprocess.Popen(command, cwd=project, env=environment, shell=False,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)


def open_folder(project):
    path = str(Path(project).resolve())
    if sys.platform == "win32":
        os.startfile(path)
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", path])
