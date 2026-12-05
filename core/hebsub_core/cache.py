"""Per-file cache, keyed by OpenSubtitles moviehash.

<cache>/<moviehash>/
    meta.json          what the file is, where its subtitle came from, how it was synced
    source.<lang>.srt  the subtitle as found (downloaded, extracted or transcribed)
    synced.<lang>.srt  the same, aligned to this file's audio
    he.srt             the final Hebrew subtitle
    live.srt           Hebrew so far, English where translation is missing (work in progress)
    batches/<key>.json finished translation batches, so work is never repeated

Full-mode and metadata-only jobs share entries, so work done while the PC could read
the file is reused when a TV later asks about the same hash.
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path

from .config import cache_dir

_lock = threading.Lock()


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(tmp, path)


class CacheEntry:
    def __init__(self, directory: Path) -> None:
        self.dir = directory

    # --- subtitle files -----------------------------------------------------------
    def source_path(self, lang: str) -> Path:
        return self.dir / f"source.{lang}.srt"

    def synced_path(self, lang: str) -> Path:
        return self.dir / f"synced.{lang}.srt"

    @property
    def hebrew_path(self) -> Path:
        return self.dir / "he.srt"

    @property
    def live_path(self) -> Path:
        return self.dir / "live.srt"

    def read(self, path: Path) -> str | None:
        try:
            return path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None

    def write(self, path: Path, text: str) -> None:
        _write_atomic(path, text)

    def best_subtitle(self) -> tuple[str, Path] | None:
        """The subtitle to show right now: final Hebrew, else Hebrew in progress, else English."""
        if self.hebrew_path.is_file():
            return "he", self.hebrew_path
        if self.live_path.is_file():
            return "he", self.live_path
        if self.synced_path("en").is_file():
            return "en", self.synced_path("en")
        return None

    # --- metadata -------------------------------------------------------------------
    @property
    def _meta_path(self) -> Path:
        return self.dir / "meta.json"

    def meta(self) -> dict:
        try:
            return json.loads(self._meta_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            return {}

    def update_meta(self, **changes) -> dict:
        with _lock:
            meta = {**self.meta(), **changes}
            _write_atomic(self._meta_path, json.dumps(meta, ensure_ascii=False, indent=2))
            return meta


class CacheStore:
    def __init__(self, root: Path | None = None) -> None:
        self.root = root or cache_dir()

    def entry(self, moviehash: str) -> CacheEntry:
        moviehash = moviehash.lower()
        if len(moviehash) != 16 or any(c not in "0123456789abcdef" for c in moviehash):
            raise ValueError("invalid moviehash")
        return CacheEntry(self.root / moviehash)
