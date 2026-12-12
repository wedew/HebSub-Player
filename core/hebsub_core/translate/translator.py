"""Translate one batch: build the prompt, call the backend, validate, retry, split."""
from __future__ import annotations

import logging
import time
from typing import Protocol

from ..providers.tmdb import TitleInfo
from .batching import CONTEXT_AFTER, CONTEXT_BEFORE, Batch
from .prompt import RESPONSE_SCHEMA, batch_prompt, system_prompt
from .validate import InvalidTranslation, foreign_letters, only_latin, validate_translation

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 3  # tries per batch before it is split in two
MIN_SPLIT_SIZE = 4  # batches this small are not split further
MAX_REPAIRS = 3  # extra requests for lines that came back with non-Hebrew letters


class BackendError(RuntimeError):
    """The language-model service failed. ``fatal`` means retrying cannot help
    (bad API key, unknown model, exhausted quota) and translation should stop."""

    def __init__(self, message: str, *, fatal: bool = False, retry_after: float | None = None,
                 daily_quota: bool = False, daily_limit: int | None = None) -> None:
        super().__init__(message)
        self.fatal = fatal
        self.retry_after = retry_after
        self.daily_quota = daily_quota  # another model may still have quota left
        self.daily_limit = daily_limit  # requests a day the model allows, when the service said


class LlmBackend(Protocol):
    name: str  # identifies provider and model; part of the cache key

    def generate(self, *, system: str, prompt: str, audio: bytes | None, audio_mime: str | None,
                 schema: dict) -> str:
        """Return the model's JSON text. Raise BackendError on failure."""
        ...


class BatchTranslator:
    """Works with or without audio: metadata-only jobs pass ``audio=None`` and the model
    relies on the text and the cast list alone."""

    def __init__(self, backend: LlmBackend, title: TitleInfo | None, fallback_title: str | None = None,
                 sleep=time.sleep) -> None:
        self.backend = backend
        self._system = system_prompt(title, fallback_title)
        self._sleep = sleep

    def translate(self, batch: Batch, *, audio: bytes | None = None, audio_mime: str | None = None,
                  audio_start_ms: int | None = None,
                  known_hebrew: dict[int, str] | None = None) -> dict[int, str]:
        """Return {cue id: Hebrew}. Lines that could not be translated after every retry
        are missing from the result; the caller keeps their English text.
        Raises BackendError only when it is fatal."""
        known = known_hebrew or {}
        feedback: str | None = None
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                raw = self._call(batch, known, audio, audio_mime, audio_start_ms, feedback)
                result = validate_translation(batch, raw)
                return self._hebrew_letters_only(batch, result, known, audio, audio_mime, audio_start_ms)
            except InvalidTranslation as exc:
                feedback = str(exc)
                log.warning("Batch %d attempt %d rejected: %s", batch.index, attempt, exc)
            except BackendError as exc:
                if exc.fatal:
                    raise
                feedback = None
                log.warning("Batch %d attempt %d failed: %s", batch.index, attempt, exc)
                if attempt < MAX_ATTEMPTS:
                    self._sleep(exc.retry_after or 2.0 * attempt)

        # Still wrong: smaller batches leave the model less room to merge or drop lines.
        if len(batch.lines) < MIN_SPLIT_SIZE * 2:
            return {}
        result: dict[int, str] = {}
        for half in batch.split():
            result.update(self.translate(half, audio=audio, audio_mime=audio_mime,
                                         audio_start_ms=audio_start_ms, known_hebrew={**known, **result}))
        return result

    def _hebrew_letters_only(self, batch: Batch, result: dict[int, str], known: dict[int, str],
                             audio, audio_mime, audio_start_ms) -> dict[int, str]:
        """Make sure no line carries a letter of another alphabet (an Arabic letter inside a
        Hebrew word, a name left in Latin). Only the offending lines are asked for again, with
        the rest of the batch as context. A line that still has foreign letters after every
        repair is dropped, so the caller keeps its English, unless they are all Latin: a
        Hebrew line with a Latin name in it is better than no translation."""
        for _ in range(MAX_REPAIRS):
            bad = {line_id: letters for line_id, text in result.items() if (letters := foreign_letters(text))}
            if not bad:
                return result
            positions = [n for n, line in enumerate(batch.lines) if line.id in bad]
            first, last = positions[0], positions[-1]
            repair = Batch(batch.index, [batch.lines[n] for n in positions],
                           (batch.before + batch.lines[:first])[-CONTEXT_BEFORE:],
                           (batch.lines[last + 1:] + batch.after)[:CONTEXT_AFTER])
            feedback = " ".join(
                f'The translation of id {line_id}, "{result[line_id]}", has letters that are not '
                f'Hebrew: "{letters}".' for line_id, letters in bad.items()
            ) + " Translate these lines again using Hebrew letters only."
            good = {line_id: text for line_id, text in result.items() if line_id not in bad}
            log.warning("Batch %d: non-Hebrew letters in lines %s, asking again", batch.index, sorted(bad))
            try:
                raw = self._call(repair, {**known, **good}, audio, audio_mime, audio_start_ms, feedback)
                result = {**result, **validate_translation(repair, raw)}
            except InvalidTranslation as exc:
                log.warning("Batch %d repair rejected: %s", batch.index, exc)
            except BackendError as exc:
                log.warning("Batch %d repair failed: %s", batch.index, exc)
                break  # the lines that are fine must not be lost to a service error
        return {line_id: text for line_id, text in result.items() if only_latin(foreign_letters(text))}

    def _call(self, batch, known, audio, audio_mime, audio_start_ms, feedback) -> str:
        prompt = batch_prompt(batch, known, audio_start_ms if audio else None, feedback)
        return self.backend.generate(system=self._system, prompt=prompt, audio=audio,
                                     audio_mime=audio_mime if audio else None, schema=RESPONSE_SCHEMA)
