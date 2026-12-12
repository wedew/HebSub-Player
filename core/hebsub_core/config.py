"""User settings and data locations.

Settings (including API keys) are stored in the user's config folder,
%APPDATA%\\HebSubPlayer\\settings.json, never in the repository.
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path

from pydantic import BaseModel, Field

APP_DIR_NAME = "HebSubPlayer"

SECRET_FIELDS = (
    "opensubtitles_api_key",
    "opensubtitles_password",
    "tmdb_api_key",
    "gemini_api_key",
)


def config_dir() -> Path:
    override = os.environ.get("HEBSUB_CONFIG_DIR")
    if override:
        return Path(override)
    base = os.environ.get("APPDATA") or str(Path.home() / ".config")
    return Path(base) / APP_DIR_NAME


def cache_dir() -> Path:
    override = os.environ.get("HEBSUB_CACHE_DIR")
    if override:
        return Path(override)
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".cache")
    return Path(base) / APP_DIR_NAME / "cache"


class Settings(BaseModel):
    opensubtitles_api_key: str = ""
    opensubtitles_username: str = ""
    opensubtitles_password: str = ""
    tmdb_api_key: str = ""
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.8-flash"
    # Used automatically when the main model's daily quota runs out. Empty to disable.
    gemini_fallback_model: str = "gemini-3.5-flash-lite"
    # Requests a day each model allows, for the "words left today" estimate. 0: learn it
    # the first time the quota runs out.
    gemini_daily_requests: int = Field(20, ge=0)  # the free tier of the default model
    gemini_fallback_daily_requests: int = Field(0, ge=0)
    # Last-resort transcription. "small" is quick on a CPU; "large-v3-turbo" is more accurate.
    whisper_enabled: bool = True
    whisper_model: str = "small"
    # Write the finished Hebrew subtitle as an .srt file next to the video.
    save_next_to_video: bool = True
    library_folders: list[str] = Field(default_factory=list)
    # LAN access for other devices (a TV). Off by default; devices must pair with a code.
    lan_enabled: bool = False
    lan_port: int = 8765
    lan_devices: list[dict] = Field(default_factory=list)  # paired devices; token hashes only

    def public_view(self) -> dict:
        """Settings as shown to clients: secrets are replaced by '<name>_set' flags."""
        data = self.model_dump()
        data.pop("lan_devices")  # managed through /lan, never through /settings
        for name in SECRET_FIELDS:
            data[f"{name}_set"] = bool(data.pop(name))
        return data


class SettingsStore:
    def __init__(self, path: Path | None = None) -> None:
        self._path = path or (config_dir() / "settings.json")
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        return self._path

    def load(self) -> Settings:
        with self._lock:
            try:
                return Settings.model_validate_json(self._path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                return Settings()

    def save(self, settings: Settings) -> None:
        with self._lock:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(json.dumps(settings.model_dump(), indent=2), encoding="utf-8")
            tmp.replace(self._path)

    def update(self, changes: dict) -> Settings:
        current = self.load()
        merged = Settings.model_validate({**current.model_dump(), **changes})
        self.save(merged)
        return merged
