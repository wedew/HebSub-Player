"""Pipeline stages. Each stage is a small object with ``name`` and ``run(ctx)``.

Identify -> search -> sync -> translate -> save next to the video.
"""
from __future__ import annotations

from typing import Sequence

from ..cache import CacheStore
from ..config import SettingsStore
from ..jobs import Stage
from ..providers.base import Step
from ..providers.local import CachedSource, EmbeddedSource, SidecarSource
from ..providers.opensubtitles import OpenSubtitlesSource
from ..providers.sync import AlassSyncer, FfsubsyncSyncer, Syncer
from ..providers.whisper import WhisperSource
from .identify_stage import IdentifyStage
from .save_stage import SaveStage
from .search_stage import SearchStage, build_steps
from .sync_stage import SyncStage
from .translate_stage import TranslateStage


def default_stages(settings: SettingsStore, cache: CacheStore, *,
                   steps: Sequence[Step] | None = None,
                   syncers: Sequence[Syncer] | None = None,
                   tmdb_transport=None, opensubtitles_transport=None,
                   backend_factory=None, clip=None, parallel: int | None = None,
                   usage=None) -> list[Stage]:
    """The real pipeline. ``steps``/``syncers`` and the transports can be replaced in tests."""
    if steps is None:
        steps = build_steps(
            cache=CachedSource(cache),
            embedded=EmbeddedSource(),
            sidecar=SidecarSource(),
            opensubtitles=OpenSubtitlesSource(settings.load, transport=opensubtitles_transport),
            whisper=WhisperSource(settings.load),
        )
    if syncers is None:
        syncers = [FfsubsyncSyncer(), AlassSyncer()]
    return [
        IdentifyStage(settings.load, cache, tmdb_transport=tmdb_transport),
        SearchStage(steps, cache),
        SyncStage(syncers, cache),
        TranslateStage(settings.load, cache, backend_factory=backend_factory, usage=usage,
                       **({"clip": clip} if clip else {}),
                       **({"parallel": parallel} if parallel else {})),
        SaveStage(settings.load, cache),
    ]
