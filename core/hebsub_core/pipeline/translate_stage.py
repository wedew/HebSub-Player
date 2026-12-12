from __future__ import annotations

import json
import logging
import threading
from typing import Callable

from ..cache import CacheStore
from ..config import Settings
from ..jobs import JobContext, StageName
from ..subs import Cue, compose_srt, parse_srt
from ..translate.audio import AUDIO_MIME, extract_clip
from ..translate.batching import Batch, make_batches
from ..translate.gemini import FallbackBackend, GeminiBackend
from ..translate.prompt import PROMPT_VERSION
from ..translate.translator import BackendError, BatchTranslator, LlmBackend
from .sync_stage import add_warning

log = logging.getLogger(__name__)

PARALLEL_REQUESTS = 3


def default_backend(settings: Settings, usage=None) -> LlmBackend:
    models = [settings.gemini_model]
    if settings.gemini_fallback_model and settings.gemini_fallback_model != settings.gemini_model:
        models.append(settings.gemini_fallback_model)
    if usage:
        usage.use_key(settings.gemini_api_key)
    return FallbackBackend([GeminiBackend(settings.gemini_api_key, model, usage=usage) for model in models])


def pick_next(pending: list[Batch], playhead_ms: int) -> Batch | None:
    """Which batch to translate next, given where the viewer is.

    First the batch on screen now, then the ones after it in order (what will be
    watched next). Only when nothing is left ahead, the ones behind, nearest first
    (the viewer may skip back a little; the very beginning is the least likely target).
    """
    if not pending:
        return None
    ahead = [batch for batch in pending if batch.end_ms >= playhead_ms]
    if ahead:
        return min(ahead, key=lambda batch: batch.start_ms)
    return max(pending, key=lambda batch: batch.start_ms)


def _model(backend_name: str) -> str:
    return backend_name.split(":", 1)[-1]


class TranslateStage:
    """Translate the English subtitle to Hebrew, batch by batch, nearest the playhead first.

    After every finished batch the job's subtitle is republished: Hebrew where it is
    ready, English elsewhere. Clients reload it when ``subtitle_version`` changes, so
    the viewer sees English turn into Hebrew section by section while playing.

    Each finished batch is cached on its own, so an interrupted, cancelled or partly
    failed run resumes where it stopped. In full mode every batch is sent with its
    slice of the audio; in metadata-only mode the text and the cast list are all the
    model gets. Failure here is never fatal for the job: English stays in place.
    """

    name = StageName.translating

    def __init__(self, get_settings: Callable[[], Settings], cache: CacheStore,
                 backend_factory: Callable[[Settings], LlmBackend] | None = None,
                 clip: Callable[[str, int, int], bytes | None] = extract_clip,
                 parallel: int = PARALLEL_REQUESTS, usage=None) -> None:
        self._get_settings = get_settings
        self._cache = cache
        self._usage = usage  # GeminiUsage, or None when nothing is counted
        self._backend_factory = backend_factory or (lambda settings: default_backend(settings, usage))
        self._clip = clip
        self._parallel = max(1, parallel)

    def run(self, ctx: JobContext) -> None:
        job = ctx.job
        if ctx.state["found"].lang == "he":
            return  # already Hebrew: nothing to translate
        settings = self._get_settings()
        if not settings.gemini_api_key:
            add_warning(ctx, "Showing English: the Gemini API key is not set (open Settings to add it)")
            return
        entry = self._cache.entry(job.media.moviehash)
        cues = parse_srt(entry.read(entry.synced_path("en")) or "")
        if not cues:
            return
        try:
            backend = self._backend_factory(settings)
        except BackendError as exc:
            add_warning(ctx, f"Showing English: {exc}")
            return

        if not settings.tmdb_api_key and not ctx.state.get("title_info"):
            add_warning(ctx, "The TMDB API key is not set, so he/she in the Hebrew may be wrong "
                             "(open Settings to add it)")
        # A remote video's audio may already be here as a local file (fetched for syncing).
        video = ctx.state.get("local_audio") or job.media.source
        translator = BatchTranslator(backend, ctx.state.get("title_info"),
                                     fallback_title=job.parsed.title if job.parsed else None)
        batches = make_batches(cues)
        # Text-only results are cached apart from audio-aware ones, which are better.
        salt = f"{backend.name}|prompt{PROMPT_VERSION}|{'audio' if video else 'text'}"

        lock = threading.Lock()
        hebrew: dict[int, str] = {}
        pending: list[Batch] = []
        fatal: list[BackendError] = []
        finished = 0

        def publish() -> None:
            """Write the subtitle as it stands and tell clients it changed. Caller holds the lock.
            Timings come from the original cues only; the model never sees or sets them."""
            mixed = [Cue(cue.start, cue.end, hebrew.get(number, cue.text)) for number, cue in enumerate(cues, 1)]
            entry.write(entry.live_path, compose_srt(mixed))
            ctx.update(subtitle_lang="he", subtitle_version=ctx.job.subtitle_version + 1,
                       progress=finished / len(batches))

        for batch in batches:
            cached = self._read_batch(entry, batch.key(salt), batch)
            if cached is None:
                pending.append(batch)
            else:
                hebrew.update(cached)
                finished += 1
        ctx.update(progress=finished / len(batches))
        resumed = bool(hebrew)
        if hebrew and pending:
            with lock:
                publish()  # an earlier, interrupted run: show what it finished straight away

        def take() -> Batch | None:
            with lock:
                if fatal or ctx.cancelled:
                    return None
                batch = pick_next(pending, ctx.playhead_ms)
                if batch is not None:
                    pending.remove(batch)
                return batch

        def worker() -> None:
            nonlocal finished
            while (batch := take()) is not None:
                start, end = batch.audio_window()
                try:
                    audio = self._clip(video, start, end) if video else None
                    with lock:
                        known = dict(hebrew)
                    result = translator.translate(batch, audio=audio, audio_mime=AUDIO_MIME,
                                                  audio_start_ms=start, known_hebrew=known)
                except BackendError as exc:  # fatal: wrong key, unknown model, quota spent
                    with lock:
                        fatal.append(exc)
                    return
                except Exception:
                    log.exception("Translation batch %d crashed", batch.index)
                    result = {}
                if self._usage:
                    self._usage.add_words(sum(len(line.cue.text.split()) for line in batch.lines
                                              if line.id in result))
                if len(result) == len(batch.lines):
                    entry.write(self._batch_path(entry, batch.key(salt)), json.dumps(result, ensure_ascii=False))
                with lock:
                    hebrew.update(result)
                    finished += 1
                    if result:
                        publish()
                    else:
                        ctx.update(progress=finished / len(batches))

        had_work = bool(pending)
        threads = [threading.Thread(target=worker, name=f"hebsub-translate-{n}", daemon=True)
                   for n in range(min(self._parallel, len(pending)))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        if ctx.cancelled:
            return  # finished batches are cached; the next play continues from them
        # The fallback model is weaker: say so, or its mistakes look like the app's own.
        used = getattr(backend, "active", backend).name
        if had_work and used != backend.name:
            add_warning(ctx, f"The daily quota of {_model(backend.name)} ran out, so {_model(used)} translated "
                             "part of this video; it gets he/she wrong more often")
        missing = len(cues) - len(hebrew)
        if not hebrew:
            add_warning(ctx, f"Showing English: {fatal[0] if fatal else 'the translation produced no usable lines'}")
            return
        if missing == 0:
            final = [Cue(cue.start, cue.end, hebrew[number]) for number, cue in enumerate(cues, 1)]
            entry.write(entry.hebrew_path, compose_srt(final))
            entry.update_meta(translation={"backend": backend.name, "finished_by": used, "audio": bool(video),
                                           "prompt_version": PROMPT_VERSION, "lines": len(cues)})
            entry.live_path.unlink(missing_ok=True)
            if resumed and not had_work:
                # Every batch came from the batch cache, so nothing was published on the way.
                ctx.update(subtitle_lang="he", subtitle_version=ctx.job.subtitle_version + 1)
        else:
            # Incomplete: what exists is shown, but it is not stored as the final result,
            # so the next play translates only what is missing.
            reason = f" ({fatal[0]})" if fatal else ""
            add_warning(ctx, f"{missing} of {len(cues)} lines could not be translated and are shown in English{reason}")
        ctx.update(progress=None)

    @staticmethod
    def _batch_path(entry, key: str):
        return entry.dir / "batches" / f"{key}.json"

    def _read_batch(self, entry, key: str, batch: Batch) -> dict[int, str] | None:
        raw = entry.read(self._batch_path(entry, key))
        if raw is None:
            return None
        try:
            data = {int(k): str(v) for k, v in json.loads(raw).items()}
        except (ValueError, AttributeError):
            return None
        return data if sorted(data) == batch.ids else None
