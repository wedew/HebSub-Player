import struct

import pytest

from hebsub_core.moviehash import CHUNK_SIZE, FileTooSmallError, moviehash, moviehash_from_parts


def test_all_zero_file_hashes_to_its_size(tmp_path):
    f = tmp_path / "zeros.bin"
    size = CHUNK_SIZE * 3
    f.write_bytes(b"\0" * size)
    assert moviehash(f) == f"{size:016x}"


def test_sums_first_and_last_chunk_little_endian(tmp_path):
    head = struct.pack("<Q", 1) + b"\0" * (CHUNK_SIZE - 8)
    middle = b"\xff" * 1000  # must be ignored
    tail = b"\0" * (CHUNK_SIZE - 8) + struct.pack("<Q", 0x0100)
    f = tmp_path / "v.bin"
    f.write_bytes(head + middle + tail)
    size = 2 * CHUNK_SIZE + 1000
    assert moviehash(f) == f"{size + 1 + 0x0100:016x}"
    assert moviehash_from_parts(size, head, tail) == moviehash(f)


def test_wraps_at_64_bits(tmp_path):
    chunk = struct.pack("<Q", 0xFFFFFFFFFFFFFFFF) + b"\0" * (CHUNK_SIZE - 8)
    f = tmp_path / "wrap.bin"
    f.write_bytes(chunk + chunk)
    size = 2 * CHUNK_SIZE
    assert moviehash(f) == f"{(size + 2 * 0xFFFFFFFFFFFFFFFF) & 0xFFFFFFFFFFFFFFFF:016x}"


def test_small_file_is_rejected(tmp_path):
    f = tmp_path / "tiny.bin"
    f.write_bytes(b"x" * (2 * CHUNK_SIZE - 1))
    with pytest.raises(FileTooSmallError):
        moviehash(f)
