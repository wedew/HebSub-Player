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
