"""Bounded Mod transfer frames used during multiplayer login."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import os
from pathlib import Path
import re
import socket
import stat
import struct
import tempfile
from time import monotonic
from typing import BinaryIO, Callable
from urllib.parse import urlsplit
import zipfile

import msgpack

from .manager import ModManager
from .manifest import ModInfo, safe_member
from .network import ModMismatch, parse_client_mods, validate_client_mods


TRANSFER_VERSION = 1
CHUNK_SIZE = 64 * 1024
MAX_FRAME = 4 * CHUNK_SIZE
MAX_MODS = 64
MAX_PACKAGE = 32 * 1024**2
MAX_TOTAL = 128 * 1024**2
MAX_EXPANDED = 128 * 1024**2
MAX_MEMBERS = 4096
CONSENT_TIMEOUT = 120
TRANSFER_TIMEOUT = 120
LOAD_TIMEOUT = 45
_WINDOWS_DEVICE = re.compile(r"(?:con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³]|conin\$|conout\$)", re.I)


@dataclass(frozen=True)
class ModOffer:
    namespace: str
    version: str
    sha256: str
    size: int
    url: str | None = None

    @classmethod
    def parse(cls, value: object) -> ModOffer:
        if not isinstance(value, dict):
            raise ModMismatch("Invalid Mod package offer")
        namespace, version = value.get("namespace"), value.get("version")
        digest, size, url = value.get("sha256"), value.get("size"), value.get("url")
        if (not isinstance(namespace, str) or not re.fullmatch(r"[a-z][a-z0-9_.-]{0,95}", namespace)
                or namespace in ("minecraft", "rasterracraft")
                or not isinstance(version, str) or not 0 < len(version) <= 96 or not version.isprintable()
                or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)
                or type(size) is not int or not 0 < size <= MAX_PACKAGE):
            raise ModMismatch("Invalid Mod package offer")
        if url is not None:
            if not isinstance(url, str) or not 0 < len(url) <= 2048 or any(c.isspace() for c in url):
                raise ModMismatch("Invalid Mod package URL")
            parsed = urlsplit(url)
            if parsed.scheme != "https" or not parsed.hostname or parsed.username is not None or parsed.fragment:
                raise ModMismatch("Invalid Mod package HTTPS URL")
        return cls(namespace, version, digest, size, url)


def parse_offers(value: object) -> tuple[ModOffer, ...]:
    if not isinstance(value, list) or not 0 < len(value) <= MAX_MODS:
        raise ModMismatch("Invalid Mod offer list")
    offers = tuple(ModOffer.parse(entry) for entry in value)
    if (len({entry.namespace for entry in offers}) != len(offers)
            or len({entry.sha256 for entry in offers}) != len(offers)
            or sum(entry.size for entry in offers) > MAX_TOTAL):
        raise ModMismatch("Duplicate or oversized Mod offer")
    return offers


def _time_left(deadline: float) -> float:
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise TimeoutError("Mod login timed out")
    return remaining


def read_frame(connection: socket.socket, deadline: float, limit: int = MAX_FRAME) -> dict:
    def read(size: int) -> bytearray:
        result = bytearray()
        while len(result) < size:
            connection.settimeout(_time_left(deadline))
            chunk = connection.recv(size - len(result))
            if not chunk:
                raise ConnectionError("Disconnected during login")
            result.extend(chunk)
        return result

    size = struct.unpack(">I", read(4))[0]
    if not 0 < size <= limit:
        raise ModMismatch("Invalid login frame size")
    packet = msgpack.unpackb(read(size), raw=False)
    if not isinstance(packet, dict):
        raise ModMismatch("Invalid login frame")
    return packet


def send_frame(connection: socket.socket, deadline: float, name: str, **fields: object) -> None:
    data = msgpack.packb({"__class__": name, **fields}, use_bin_type=True)
    if len(data) > MAX_FRAME:
        raise ModMismatch("Login frame is too large")
    connection.settimeout(_time_left(deadline))
    connection.sendall(struct.pack(">I", len(data)) + data)


def expect_frame(connection: socket.socket, deadline: float, name: str) -> dict:
    packet = read_frame(connection, deadline)
    if packet.get("__class__") != name:
        raise ModMismatch(f"Expected {name} during Mod login")
    return packet


def package_digest(stream: BinaryIO, size: int) -> str:
    digest = hashlib.sha256()
    remaining = size
    while remaining:
        chunk = stream.read(min(remaining, CHUNK_SIZE))
        if not chunk:
            raise ModMismatch("Incomplete Mod package")
        digest.update(chunk)
        remaining -= len(chunk)
    if stream.read(1):
        raise ModMismatch("Oversized Mod package")
    return digest.hexdigest()


def read_package(path: Path) -> ModInfo:
    """Validate archive paths and extraction limits before the Mod loader sees it."""
    with zipfile.ZipFile(path) as archive:
        entries = archive.infolist()
        if len(entries) > MAX_MEMBERS or sum(entry.file_size for entry in entries) > MAX_EXPANDED:
            raise ModMismatch("Expanded Mod package exceeds the size limit")
        paths: dict[str, tuple[str, bool]] = {}
        files: set[str] = set()
        for entry in entries:
            member = safe_member(entry)
            if (not member.parts or len(member.parts) > 32 or len(entry.orig_filename) > 1024
                    or member.as_posix() != entry.orig_filename.rstrip("/")
                    or entry.flag_bits & 1):
                raise ModMismatch("Invalid Mod archive member")
            if member.name == "mod.json" and len(member.parts) <= 2 and entry.file_size > MAX_FRAME:
                raise ModMismatch("Mod manifest exceeds the size limit")
            parts = member.parts
            for index, part in enumerate(parts, 1):
                if (len(part) > 255 or any(c in '<>:"|?*' or ord(c) < 32 for c in part)
                        or part.endswith((" ", "."))
                        or _WINDOWS_DEVICE.fullmatch(part.split(".", 1)[0].rstrip())):
                    raise ModMismatch("Unsafe Mod archive path")
                spelling = "/".join(parts[:index])
                key = spelling.casefold()
                directory = index < len(parts) or entry.is_dir()
                if paths.setdefault(key, (spelling, directory)) != (spelling, directory):
                    raise ModMismatch("Conflicting Mod archive paths")
                if not directory:
                    if key in files:
                        raise ModMismatch("Duplicate Mod archive path")
                    files.add(key)
    info = ModInfo.read(path)
    if (not info.supports("client") or not info.supports("server") or not info.compatible
            or not info.hot_load or not info.hot_unload or info.render_backend != "software"):
        raise ModMismatch(f"{info.namespace} cannot be loaded for a remote session")
    return info


def _is_link(path: Path) -> bool:
    return path.is_symlink() or getattr(path, "is_junction", lambda: False)()


def _pack_source(root: Path, path: Path) -> ModInfo:
    # Stable filenames, timestamps and traversal order give unchanged files the same digest.
    size = count = 0
    if _is_link(root):
        raise ModMismatch("Cannot share a linked Mod root")
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for directory, folders, filenames in os.walk(root, onerror=_raise_walk_error):
            base = Path(directory)
            folders[:] = sorted(name for name in folders if not name.startswith(".")
                                and name != "__pycache__" and not _is_link(base / name))
            for name in sorted(filenames):
                source = base / name
                if name.startswith(".") or source.suffix in (".pyc", ".pyo") or _is_link(source):
                    continue
                metadata = source.stat()
                if not stat.S_ISREG(metadata.st_mode):
                    continue
                size += metadata.st_size
                count += 1
                if size > MAX_EXPANDED or count > MAX_MEMBERS:
                    raise ModMismatch("Mod source exceeds the package size limit")
                with source.open("rb") as stream, archive.open(source.relative_to(root).as_posix(), "w") as target:
                    remaining = metadata.st_size
                    while remaining:
                        chunk = stream.read(min(remaining, CHUNK_SIZE))
                        if not chunk:
                            raise ModMismatch("Mod source changed while preparing the package")
                        target.write(chunk)
                        remaining -= len(chunk)
                    if stream.read(1):
                        raise ModMismatch("Mod source changed while preparing the package")
                if archive.fp.tell() > MAX_PACKAGE:
                    raise ModMismatch("Mod package exceeds the download size limit")
    if path.stat().st_size > MAX_PACKAGE:
        raise ModMismatch("Mod package exceeds the download size limit")
    return read_package(path)


def _raise_walk_error(error: OSError) -> None:
    raise error


def negotiate_server_mods(connection: socket.socket, manager: ModManager, incoming: object,
                          get_url: Callable[[ModInfo, Path, str], str | None] | None) -> None:
    client = parse_client_mods(incoming)
    loaded = {record.ctx.namespace: record.ctx for record in manager.loaded}
    selected: dict[str, ModInfo] = {}

    def select(info: ModInfo) -> None:
        if info.namespace in selected:
            return
        present = client.get(info.namespace)
        if present and present["version"] == info.version and present["server"] != "unsupported":
            return
        if not info.supports("client") or not info.hot_load or not info.hot_unload:
            raise ModMismatch(f"{info.namespace} cannot be supplied for this remote session")
        if len(selected) >= MAX_MODS:
            raise ModMismatch("Too many Mods are required for this connection")
        selected[info.namespace] = info
        for key in info.dependencies:
            if key not in loaded:
                raise ModMismatch(f"{info.namespace} requires unavailable Mod {key}")
            select(loaded[key].info)

    for ctx in loaded.values():
        if ctx.info.requires("client"):
            select(ctx.info)

    expected = dict(client)
    for info in selected.values():
        expected[info.namespace] = {"namespace": info.namespace, "version": info.version,
                                    "client": info.client, "server": info.server}
    validate_client_mods(manager, list(expected.values()))
    if not selected:
        return
    with tempfile.TemporaryDirectory(prefix="pycraft-mod-offer-") as directory:
        offers = []
        paths = {}
        total_size = 0
        for info in selected.values():
            path = Path(directory) / f"{len(offers)}.zip"
            packed = _pack_source(loaded[info.namespace].root, path)
            if (packed.namespace, packed.version, packed.client, packed.server, packed.dependencies) != (
                    info.namespace, info.version, info.client, info.server, info.dependencies):
                raise ModMismatch(f"{info.namespace} changed on disk; reload the server Mod")
            size = path.stat().st_size
            total_size += size
            if total_size > MAX_TOTAL:
                raise ModMismatch("Combined Mod download exceeds the size limit")
            with path.open("rb") as stream:
                digest = package_digest(stream, size)
            url = get_url(info, path, digest) if get_url else None
            offers.append(asdict(ModOffer(info.namespace, info.version, digest, size, url)))
            paths[digest] = path
        parse_offers(offers)

        deadline = monotonic() + CONSENT_TIMEOUT
        send_frame(connection, deadline, "ModTransferOffer", mods=offers)
        request = expect_frame(connection, deadline, "ModTransferRequest").get("packages")
        if (not isinstance(request, list) or len(request) > len(paths)
                or any(not isinstance(digest, str) or digest not in paths for digest in request)
                or len(set(request)) != len(request)):
            raise ModMismatch("Invalid Mod package request")
        deadline = monotonic() + TRANSFER_TIMEOUT
        for digest in request:
            with paths[digest].open("rb") as stream:
                while chunk := stream.read(CHUNK_SIZE):
                    send_frame(connection, deadline, "ModTransferChunk", sha256=digest, data=chunk)
        ready = expect_frame(connection, monotonic() + LOAD_TIMEOUT, "ModTransferReady")
        reported = parse_client_mods(ready.get("mods"))
        for namespace in selected:
            if reported.get(namespace) != expected[namespace]:
                raise ModMismatch(f"{namespace} was not loaded for this connection")
        validate_client_mods(manager, list(reported.values()))
