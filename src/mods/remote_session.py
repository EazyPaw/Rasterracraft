"""Client-side consent, verified cache, and temporary Mod activation."""

from __future__ import annotations

from concurrent.futures import Future
import hashlib
import logging
from pathlib import Path
import select
import shutil
import socket
import tempfile
from threading import Event
from time import monotonic
from typing import BinaryIO, Callable

from .manager import ModManager
from .manifest import ModInfo
from .network import ModMismatch
from .transfer import (CHUNK_SIZE, CONSENT_TIMEOUT, LOAD_TIMEOUT, TRANSFER_TIMEOUT,
                       ModOffer, expect_frame, package_digest, parse_offers, read_package, send_frame)
from .types import NetworkMod


class RemoteModSession:
    def __init__(self, root: Path, address: tuple[str, int]) -> None:
        host, port = address
        self.cache = root / "data" / "remote_mods"
        endpoint = hashlib.sha256(f"{host.lower()}\n{port}".encode("utf-8")).hexdigest()
        self.approvals = self.cache / "approved" / endpoint
        self.prompt: tuple[ModOffer, ...] = ()
        self.decision: Future[bool] = Future()
        self.packages: tuple[ModInfo, ...] = ()
        self.ready: Future[list[NetworkMod]] = Future()
        self.finished = Event()
        self.baseline: tuple[ModInfo, ...] | None = None
        self.staging: tempfile.TemporaryDirectory[str] | None = None

    @staticmethod
    def _wait(result: Future, connection: socket.socket, stop: Event, seconds: int):
        deadline = monotonic() + seconds
        while not stop.is_set():
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError("Mod login timed out")
            if select.select([connection], [], [], 0)[0]:
                raise ConnectionError("Server ended Mod negotiation")
            if result.done():
                return result.result()
            stop.wait(min(0.1, remaining))
        raise ConnectionError("Mod login cancelled")

    def _from_cache(self, offer: ModOffer, path: Path) -> bool:
        cached = self.cache / path.name
        try:
            with cached.open("rb") as source, path.open("wb") as staged:
                remaining = offer.size
                while remaining:
                    chunk = source.read(min(CHUNK_SIZE, remaining))
                    if not chunk:
                        raise ModMismatch("Incomplete cached Mod package")
                    staged.write(chunk)
                    remaining -= len(chunk)
                if source.read(1):
                    raise ModMismatch("Oversized cached Mod package")
            self._check_digest(offer, path)
        except (ModMismatch, OSError):
            path.unlink(missing_ok=True)
            return False
        return True

    @staticmethod
    def _check_digest(offer: ModOffer, path: Path) -> None:
        with path.open("rb") as stream:
            if package_digest(stream, offer.size) != offer.sha256:
                raise ModMismatch(f"SHA-256 verification failed for {offer.namespace}")

    def _cache_package(self, path: Path) -> None:
        self.cache.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=self.cache, suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
        try:
            shutil.copyfile(path, temporary)
            temporary.replace(self.cache / path.name)
        finally:
            temporary.unlink(missing_ok=True)

    def exchange(self, connection: socket.socket, packet: dict, stop: Event,
                 fetch_url: Callable[[ModOffer], BinaryIO | None]) -> bool:
        offers = parse_offers(packet.get("mods"))
        self.staging = tempfile.TemporaryDirectory(prefix="pycraft-remote-mods-")
        root = Path(self.staging.name)
        paths = {offer.sha256: root / (offer.sha256 + ".zip") for offer in offers}
        cached = {offer.sha256 for offer in offers if self._from_cache(offer, paths[offer.sha256])}
        if any(offer.sha256 not in cached or not (self.approvals / offer.sha256).is_file() for offer in offers):
            self.prompt = offers
            if not self._wait(self.decision, connection, stop, CONSENT_TIMEOUT):
                return False
        if stop.is_set():
            return False

        downloads = []
        for offer in offers:
            if offer.sha256 in cached:
                continue
            source = fetch_url(offer) if offer.url else None
            if source is None:
                downloads.append(offer)
                continue
            with source, paths[offer.sha256].open("wb") as target:
                remaining = offer.size
                while remaining and not stop.is_set():
                    chunk = source.read(min(CHUNK_SIZE, remaining))
                    if not chunk or len(chunk) > remaining:
                        raise ModMismatch(f"Incorrect URL package size for {offer.namespace}")
                    target.write(chunk)
                    remaining -= len(chunk)
                if stop.is_set():
                    return False
                if source.read(1):
                    raise ModMismatch(f"Oversized URL package for {offer.namespace}")

        deadline = monotonic() + TRANSFER_TIMEOUT
        send_frame(connection, deadline, "ModTransferRequest", packages=[offer.sha256 for offer in downloads])
        for offer in downloads:
            with paths[offer.sha256].open("wb") as target:
                remaining = offer.size
                while remaining:
                    packet = expect_frame(connection, deadline, "ModTransferChunk")
                    chunk = packet.get("data")
                    if (packet.get("sha256") != offer.sha256 or not isinstance(chunk, bytes)
                            or len(chunk) != min(CHUNK_SIZE, remaining)):
                        raise ModMismatch(f"Invalid Mod download chunk for {offer.namespace}")
                    target.write(chunk)
                    remaining -= len(chunk)

        infos = []
        for offer in offers:
            path = paths[offer.sha256]
            self._check_digest(offer, path)
            info = read_package(path)
            if (info.namespace, info.version) != (offer.namespace, offer.version):
                raise ModMismatch(f"Mod package manifest does not match the offer for {offer.namespace}")
            infos.append(info)
            if offer.sha256 not in cached:
                try:
                    self._cache_package(path)
                except OSError:
                    logging.warning("Could not cache Mod package %s", offer.namespace, exc_info=True)
        self.packages = tuple(infos)
        mods = self._wait(self.ready, connection, stop, LOAD_TIMEOUT)
        try:
            self.approvals.mkdir(parents=True, exist_ok=True)
            for offer in offers:
                (self.approvals / offer.sha256).touch(exist_ok=True)
        except OSError:
            logging.warning("Could not remember Mod approval", exc_info=True)
        send_frame(connection, monotonic() + 5, "ModTransferReady", mods=mods)
        return True

    def activate(self, manager: ModManager) -> None:
        baseline = tuple(record.ctx.info for record in manager.loaded)
        replacements = {info.namespace: info for info in self.packages}
        target = {info.namespace: info for info in baseline} | replacements
        manager.in_game = False
        try:
            manager.prepare_session(target.values()).commit()
            self.baseline = baseline
        finally:
            manager.in_game = True

    def cleanup(self, manager: ModManager) -> None:
        was_in_game = manager.in_game
        try:
            if self.baseline is not None:
                manager.in_game = False
                try:
                    manager.prepare_session(self.baseline, ending=True).commit()
                except Exception:
                    # A local source can disappear during play. Still detach the
                    # server's Mods before reporting that local restoration failed.
                    retained = []
                    for record, info in zip(manager.loaded, self.baseline):
                        if record.ctx.info != info:
                            break
                        retained.append(info)
                    manager.prepare_session(retained, ending=True).commit()
                    self.baseline = None
                    raise
                self.baseline = None
        finally:
            manager.in_game = was_in_game
            if self.staging is not None and self.baseline is None:
                try:
                    self.staging.cleanup()
                except OSError:
                    logging.warning("Could not remove temporary Mod packages", exc_info=True)
                self.staging = None
