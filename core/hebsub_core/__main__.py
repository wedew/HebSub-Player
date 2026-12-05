"""Run the core service: ``python -m hebsub_core --port 8765``."""
from __future__ import annotations

import argparse
import logging
import os
import socket
import sys
import threading
import time


def _exit_when_parent_dies(pid: int) -> None:
    """Stop the service if the process that launched it (the player) goes away."""

    def watch() -> None:
        if os.name == "nt":
            import ctypes

            SYNCHRONIZE = 0x00100000
            kernel32 = ctypes.windll.kernel32
            kernel32.OpenProcess.restype = ctypes.c_void_p
            handle = kernel32.OpenProcess(SYNCHRONIZE, False, pid)
            if handle:
                kernel32.WaitForSingleObject(ctypes.c_void_p(handle), 0xFFFFFFFF)
        else:
            while True:
                try:
                    os.kill(pid, 0)
                except OSError:
                    break
                time.sleep(1)
        os._exit(0)

    threading.Thread(target=watch, name="parent-watch", daemon=True).start()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="hebsub-core", description="HebSub Player core service")
    parser.add_argument("--host", default="127.0.0.1", help="address to listen on (default: this PC only)")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--parent-pid", type=int, help="exit when this process exits")
    parser.add_argument("--log-level", default="info")
    args = parser.parse_args(argv)

    import uvicorn

    from .api import create_app

    if args.parent_pid:
        _exit_when_parent_dies(args.parent_pid)
    # The access token, if any, comes from the HEBSUB_TOKEN environment variable
    # so it never shows up in the process list.
    app = create_app()
    sockets = [_bind(args.host, args.port)]
    settings = app.state.settings.load()
    # LAN access is a second listener, opened only when the user turned it on in Settings.
    # Devices that connect through it still have to pair before they can do anything.
    if settings.lan_enabled and args.host in ("127.0.0.1", "localhost"):
        try:
            sockets.append(_bind("0.0.0.0", settings.lan_port))
            app.state.lan.listening = True
        except OSError as exc:
            logging.getLogger("hebsub_core").warning(
                "LAN access is on but port %d could not be opened: %s", settings.lan_port, exc)
    server = uvicorn.Server(uvicorn.Config(app, log_level=args.log_level))
    server.run(sockets=sockets)


def _bind(host: str, port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind((host, port))
    except OSError:
        sock.close()
        raise
    return sock


if __name__ == "__main__":
    sys.exit(main())
