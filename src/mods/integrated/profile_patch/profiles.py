"""Bounded HTTPS lookups and persistent cache; no SDL on workers."""

import base64
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, asdict
import json
import logging
from pathlib import Path
import re
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from uuid import UUID

NAME = re.compile(r"[A-Za-z0-9_]{1,16}\Z")
MAX_BYTES = 2 * 1024 * 1024
TTL = 24 * 60 * 60


class ProfileError(ValueError):
    def __init__(self, code, *details):
        super().__init__(code, *details)
        self.code = code
        self.details = details


def get_bytes(url):
    try:
        with urlopen(Request(url, headers={"User-Agent": "PyCraft2D-ProfilePatch/2.0"}), timeout=6) as response:
            if response.status != 200:
                raise ProfileError("unavailable")
            data = response.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise ProfileError("oversized")
            return data
    except HTTPError as error:
        messages = {404: "notFound", 204: "notFound", 429: "rateLimited"}
        if error.code in messages:
            raise ProfileError(messages[error.code]) from error
        raise ProfileError("http", error.code) from error
    except (URLError, TimeoutError, OSError) as error:
        raise ProfileError("network") from error


def get_json(url):
    data = get_bytes(url)
    try:
        return json.loads(data)
    except (ValueError, UnicodeError) as error:
        raise ProfileError("invalidData") from error


def lookup_identity(name):
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise ProfileError("invalidName")
    data = get_json("https://api.minecraftservices.com/minecraft/profile/lookup/name/" + name)
    try:
        canonical = data["name"]
        identifier = str(UUID(data["id"]))
        if not NAME.fullmatch(canonical) or canonical.casefold() != name.casefold():
            raise ValueError()
        return identifier, canonical
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        raise ProfileError("incomplete") from error


@dataclass(frozen=True)
class Profile:
    name: str
    uuid: str
    textures: str
    signature: str
    model: str
    skin: bytes
    fetched: float

    def record(self):
        data = asdict(self)
        data["skin"] = base64.b64encode(self.skin).decode("ascii")
        return data

    @classmethod
    def restore(cls, data):
        data = dict(data)
        data["skin"] = base64.b64decode(data["skin"], validate=True)
        profile = cls(**data)
        if not NAME.fullmatch(profile.name) or str(UUID(profile.uuid)) != profile.uuid:
            raise ValueError("Invalid cached identity")
        if profile.model not in ("default", "slim") or not isinstance(profile.fetched, (int, float)):
            raise ValueError("Invalid cached metadata")
        validate_png(profile.skin)
        return profile


def validate_png(data):
    if (not isinstance(data, bytes) or len(data) < 24 or len(data) > MAX_BYTES
            or data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR"
            or int.from_bytes(data[16:20], "big") != 64
            or int.from_bytes(data[20:24], "big") not in (32, 64)):
        raise ProfileError("invalidSkin")


def fetch_profile(name):
    identifier, canonical = lookup_identity(name)
    data = get_json("https://sessionserver.mojang.com/session/minecraft/profile/"
                    + UUID(identifier).hex + "?unsigned=false")
    try:
        if str(UUID(data["id"])) != identifier or data["name"].casefold() != canonical.casefold():
            raise ValueError("Profile mismatch")
        prop = next(p for p in data["properties"] if p["name"] == "textures")
        payload = json.loads(base64.b64decode(prop["value"], validate=True))
        if str(UUID(payload["profileId"])) != identifier:
            raise ValueError("Texture identity mismatch")
        skin = payload["textures"].get("SKIN")
        if skin is None:
            # DefaultPlayerSkin.getSkinType(UUID), Java 1.8.9 UUID.hashCode().
            bits = UUID(identifier).int
            slim = bool((bits ^ (bits >> 32) ^ (bits >> 64) ^ (bits >> 96)) & 1)
            image = (Path("assets/minecraft/textures/entity") / ("alex.png" if slim else "steve.png")).read_bytes()
            validate_png(image)
            return Profile(canonical, identifier, prop["value"], prop["signature"],
                           "slim" if slim else "default", image, time.time())
        url = urlsplit(skin["url"])
        if (url.scheme not in ("http", "https") or url.netloc != "textures.minecraft.net"
                or not re.fullmatch(r"/texture/[0-9a-fA-F]{32,64}", url.path)
                or url.query or url.fragment):
            raise ValueError("Invalid texture URL")
        model = skin.get("metadata", {}).get("model", "default")
        if model not in ("slim", "default") or not isinstance(prop["signature"], str):
            raise ValueError("Invalid texture metadata")
        image = get_bytes("https://textures.minecraft.net" + url.path)
        validate_png(image)
        return Profile(canonical, identifier, prop["value"], prop["signature"], model, image, time.time())
    except ProfileError:
        raise
    except OSError as error:
        raise ProfileError("defaultSkin") from error
    except (KeyError, TypeError, ValueError, StopIteration, AttributeError) as error:
        raise ProfileError("missingSkin") from error


class ProfileStore:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.lock = threading.RLock()
        self.pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="ProfilePatch")
        self.profiles = {}
        self.pending = {}
        self.retry = {}
        self.selection = None
        self.closed = False
        try:
            data = json.loads((self.directory / "settings.json").read_text("utf-8"))
            self.selection = Profile.restore(data["profile"])
            self.profiles[self.selection.name.casefold()] = self.selection
        except (OSError, ValueError, TypeError, KeyError):
            pass

    def lookup(self, name, force=False):
        name = name.strip()
        if not NAME.fullmatch(name):
            raise ProfileError("invalidName")
        key = name.casefold()
        with self.lock:
            if self.closed:
                raise ProfileError("closed")
            if key in self.pending:
                return self.pending[key]
            future = self.pool.submit(self._load, name, force)
            self.pending[key] = future
            future.add_done_callback(lambda job: self._done(key, job))
            return future

    def _load(self, name, force):
        path = self.directory / "cache" / (name.casefold() + ".json")
        cached = None
        try:
            cached = Profile.restore(json.loads(path.read_text("utf-8")))
            if cached.name.casefold() != name.casefold():
                raise ValueError("Cache name mismatch")
            if not force and time.time() - cached.fetched < TTL:
                return cached
        except (OSError, ValueError, TypeError, KeyError):
            cached = None
        try:
            profile = fetch_profile(name)
        except ProfileError:
            if cached and not force:
                return cached
            raise
        try:
            self._write(path, profile.record())
        except OSError:
            logging.warning("Profile Patch: could not save skin cache", exc_info=True)
        return profile

    @staticmethod
    def _write(path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
        temporary.replace(path)

    def _done(self, key, future):
        with self.lock:
            self.pending.pop(key, None)
            if self.closed:
                return
            try:
                profile = future.result()
                self.profiles[key] = profile
                self.retry[key] = time.monotonic() + max(60, TTL - (time.time() - profile.fetched))
            except Exception:
                self.retry[key] = time.monotonic() + 60

    def request(self, name):
        if not isinstance(name, str) or not NAME.fullmatch(name):
            return None
        key = name.casefold()
        with self.lock:
            profile = self.profiles.get(key)
            if not self.closed and key not in self.pending and time.monotonic() >= self.retry.get(key, 0):
                self.lookup(name)
            return profile

    def save(self, profile):
        with self.lock:
            self._write(self.directory / "settings.json", {"profile": profile.record()})
            self.selection = profile
            self.profiles[profile.name.casefold()] = profile

    def close(self):
        with self.lock:
            self.closed = True
        self.pool.shutdown(wait=False, cancel_futures=True)
