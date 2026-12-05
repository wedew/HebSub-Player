"""LAN access: off by default; other devices (a TV) must pair with a code before they get a token.

The player on this PC authenticates with its own per-launch token. A device on the
network sends the six-digit pairing code shown in the player's Settings once, and
receives a long random token that keeps working until it is removed. Only a hash of
each device token is stored.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import socket
import threading
import time
import uuid

from .config import SettingsStore

MAX_FAILED_ATTEMPTS = 5
LOCK_SECONDS = 60


class PairingError(Exception):
    def __init__(self, message: str, status: int = 403) -> None:
        super().__init__(message)
        self.status = status


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _new_code() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


def local_addresses() -> list[str]:
    """This PC's IPv4 addresses on the local network, the most likely one first."""
    found: list[str] = []
    try:
        # No packet is sent: connecting a UDP socket only makes the OS pick the outgoing interface.
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("10.255.255.255", 1))
            found.append(probe.getsockname()[0])
    except OSError:
        pass
    try:
        found += socket.gethostbyname_ex(socket.gethostname())[2]
    except OSError:
        pass
    unique = list(dict.fromkeys(a for a in found if not a.startswith("127.")))
    return unique


class LanAccess:
    def __init__(self, store: SettingsStore, clock=time.monotonic) -> None:
        self._store = store
        self._clock = clock
        self._lock = threading.Lock()
        self._failures = 0
        self._locked_until = 0.0
        self.code = _new_code()  # new on every start of the service
        self.listening = False  # set by the launcher once the LAN socket is bound

    @property
    def enabled(self) -> bool:
        return self._store.load().lan_enabled

    def pair(self, code: str, device_name: str) -> str:
        """Exchange the pairing code for a device token."""
        if not self.enabled:
            raise PairingError("LAN access is turned off on this PC")
        with self._lock:
            if self._clock() < self._locked_until:
                raise PairingError("Too many wrong codes. Wait a minute and use the new code shown on the PC.", 429)
            if not hmac.compare_digest(code.strip().encode(), self.code.encode()):
                self._failures += 1
                if self._failures >= MAX_FAILED_ATTEMPTS:
                    # Guessing is cut off: the old code dies and a pause is enforced.
                    self._failures = 0
                    self._locked_until = self._clock() + LOCK_SECONDS
                    self.code = _new_code()
                raise PairingError("Wrong pairing code")
            self._failures = 0
            token = secrets.token_urlsafe(32)
            device = {"id": uuid.uuid4().hex[:12], "name": (device_name or "Device").strip()[:60],
                      "token_hash": _hash(token), "paired_at": int(time.time())}
            devices = self._store.load().lan_devices + [device]
            self._store.update({"lan_devices": devices})
            return token

    def is_device_token(self, token: str) -> bool:
        if not token:
            return False
        digest = _hash(token)
        return any(hmac.compare_digest(digest, device.get("token_hash", ""))
                   for device in self._store.load().lan_devices)

    def devices(self) -> list[dict]:
        return [{"id": d["id"], "name": d["name"], "paired_at": d["paired_at"]}
                for d in self._store.load().lan_devices]

    def remove(self, device_id: str) -> bool:
        devices = self._store.load().lan_devices
        kept = [d for d in devices if d.get("id") != device_id]
        if len(kept) == len(devices):
            return False
        self._store.update({"lan_devices": kept})
        return True

    def status(self) -> dict:
        settings = self._store.load()
        return {"enabled": settings.lan_enabled, "listening": self.listening, "port": settings.lan_port,
                "addresses": local_addresses(), "pairing_code": self.code, "devices": self.devices()}
