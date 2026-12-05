"""OpenSubtitles moviehash.

hash = file size + sum of the first 64 KiB + sum of the last 64 KiB, each read as
little-endian unsigned 64-bit integers, wrapping at 64 bits; 16 lowercase hex digits.
Reference: https://opensubtitles.github.io/oshash
"""
from __future__ import annotations

import struct
from pathlib import Path

CHUNK_SIZE = 64 * 1024
MIN_FILE_SIZE = 2 * CHUNK_SIZE
_MASK = 0xFFFFFFFFFFFFFFFF
_WORDS = struct.Struct(f"<{CHUNK_SIZE // 8}Q")


class FileTooSmallError(ValueError):
    pass


def moviehash_from_parts(size: int, head: bytes, tail: bytes) -> str:
    """Hash from the pieces a remote client can supply: size, first and last 64 KiB."""
    if size < MIN_FILE_SIZE or len(head) != CHUNK_SIZE or len(tail) != CHUNK_SIZE:
        raise FileTooSmallError(f"moviehash needs a file of at least {MIN_FILE_SIZE} bytes")
    total = size + sum(_WORDS.unpack(head)) + sum(_WORDS.unpack(tail))
    return f"{total & _MASK:016x}"


def moviehash(path: str | Path) -> str:
    path = Path(path)
    size = path.stat().st_size
    if size < MIN_FILE_SIZE:
        raise FileTooSmallError(f"{path.name} is too small to hash ({size} bytes)")
    with path.open("rb") as f:
        head = f.read(CHUNK_SIZE)
        f.seek(size - CHUNK_SIZE)
        tail = f.read(CHUNK_SIZE)
    return moviehash_from_parts(size, head, tail)


def moviehash_from_url(url: str, timeout: float = 30) -> tuple[str, int]:
    """Hash and size of a file served over HTTP, read with two Range requests."""
    import httpx

    def piece(client: httpx.Client, first: int, last: int) -> httpx.Response:
        response = client.get(url, headers={"Range": f"bytes={first}-{last}"})
        if response.status_code != 206:
            raise OSError(f"the server answered {response.status_code} to a Range request")
        return response

    try:
        with httpx.Client(timeout=timeout) as client:
            head = piece(client, 0, CHUNK_SIZE - 1)
            size = int(head.headers.get("content-range", "").rpartition("/")[2] or 0)
            if size < MIN_FILE_SIZE:
                raise FileTooSmallError(f"The file is too small to hash ({size} bytes)")
            tail = piece(client, size - CHUNK_SIZE, size - 1)
    except (httpx.HTTPError, ValueError) as exc:
        raise OSError(str(exc) or type(exc).__name__) from exc
    return moviehash_from_parts(size, head.content, tail.content), size
