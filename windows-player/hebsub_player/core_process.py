"""Start and stop the local core service as a separate process."""
from __future__ import annotations

import os
import secrets
import shlex
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx


class CoreStartError(RuntimeError):
    pass


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class CoreProcess:
    """Owns one core service process listening on 127.0.0.1 with a per-launch access token."""

    def __init__(self) -> None:
        self.port = _free_port()
        self.token = secrets.token_urlsafe(24)
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._proc: subprocess.Popen | None = None

    def _command(self) -> list[str]:
        # HEBSUB_CORE_CMD lets a packaged build point at a bundled core executable.
        override = os.environ.get("HEBSUB_CORE_CMD")
        if override:
            # Windows paths keep their backslashes (posix=False), but that mode also keeps
            # the quote marks around a path with spaces, so those are removed here.
            base = [part.strip('"') for part in shlex.split(override, posix=False)]
        elif getattr(sys, "frozen", False):
            # Installed build: the core service is its own program next to the player.
            base = [str(Path(sys.executable).with_name("hebsub-core.exe"))]
        else:
            base = [sys.executable, "-m", "hebsub_core"]
        return [*base, "--port", str(self.port), "--parent-pid", str(os.getpid()), "--log-level", "warning"]

    def start(self, timeout: float = 20.0) -> None:
        env = {**os.environ, "HEBSUB_TOKEN": self.token}
        self._proc = subprocess.Popen(
            self._command(), env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._proc.poll() is not None:
                raise CoreStartError(f"The core service exited at startup (code {self._proc.returncode})")
            try:
                if httpx.get(f"{self.base_url}/health", timeout=1.0).status_code == 200:
                    return
            except httpx.HTTPError:
                time.sleep(0.1)
        self.stop()
        raise CoreStartError("The core service did not start in time")

    def stop(self) -> None:
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._proc.kill()
        self._proc = None
