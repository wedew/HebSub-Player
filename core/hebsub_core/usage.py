"""An estimate of how many words can still be translated today with the Gemini API key.

Gemini has no call that reports what is left of a key's quota, so the service keeps its
own count: the requests it sent today to each model, and how many English words they
translated. What matters on the free tier is the number of requests a day per model.
That limit is not published through the API either: it is taken from Settings when the
user entered it, and otherwise learned the first time Gemini refuses a request because
the day's quota is spent (the refusal names the limit).

It stays an estimate: requests made with the same key outside this program are not seen.
"""
from __future__ import annotations

import hashlib
import json
import logging
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from .config import Settings, config_dir

log = logging.getLogger(__name__)

# Used until enough requests were made to measure it: a batch is 40 subtitle lines.
DEFAULT_WORDS_PER_REQUEST = 250
MIN_REQUESTS_TO_MEASURE = 10


def pacific_time(now: datetime) -> datetime:
    """``now`` (UTC) on the clock of the US Pacific coast, where Gemini's day starts.
    Worked out by hand: Windows has no time zone database unless one is installed."""

    def sunday(month: int, which: int) -> int:
        first = datetime(now.year, month, 1)
        return 1 + (6 - first.weekday()) % 7 + 7 * (which - 1)

    # Summer time runs from the second Sunday of March to the first Sunday of November.
    summer_from = datetime(now.year, 3, sunday(3, 2), 10, tzinfo=timezone.utc)
    summer_to = datetime(now.year, 11, sunday(11, 1), 9, tzinfo=timezone.utc)
    return now + timedelta(hours=-7 if summer_from <= now < summer_to else -8)


def _round_words(words: int) -> int:
    return round(words, -2) if words >= 1000 else words


def _duration(seconds: int) -> str:
    hours, minutes = divmod(max(0, seconds) // 60, 60)
    return f"{hours} h {minutes} min" if hours else f"{minutes} min"


class GeminiUsage:
    def __init__(self, path: Path | None = None,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
        self._path = path or (config_dir() / "gemini_usage.json")
        self._now = now
        self._lock = threading.Lock()
        self._data = self._read()

    # --- storage ----------------------------------------------------------------------
    def _read(self) -> dict:
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            return {
                "key": str(raw.get("key", "")),
                "day": str(raw.get("day", "")),
                "words_today": int(raw.get("words_today", 0)),
                "today": {str(model): {"requests": int(row.get("requests", 0)), "spent": bool(row.get("spent"))}
                          for model, row in raw.get("today", {}).items()},
                "limits": {str(model): int(limit) for model, limit in raw.get("limits", {}).items()},
                "total_words": int(raw.get("total_words", 0)),
                "total_requests": int(raw.get("total_requests", 0)),
            }
        except (OSError, ValueError, TypeError, AttributeError):  # missing or damaged: start again
            return {"key": "", "day": "", "words_today": 0, "today": {}, "limits": {},
                    "total_words": 0, "total_requests": 0}

    def _save(self) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._data, indent=2), encoding="utf-8")
            tmp.replace(self._path)
        except OSError as exc:  # the count is a convenience: never fail a translation over it
            log.warning("Could not save the Gemini usage count: %s", exc)

    def _roll(self) -> None:
        """Start a new count when Gemini's day has changed. Caller holds the lock."""
        day = pacific_time(self._now()).date().isoformat()
        if self._data["day"] != day:
            self._data.update(day=day, words_today=0, today={})

    def _model_today(self, model: str) -> dict:
        return self._data["today"].setdefault(model, {"requests": 0, "spent": False})

    def _use_key(self, api_key: str) -> None:
        # The quota belongs to the key's project, so another key starts from nothing.
        # Only a fingerprint is stored here; the key itself stays in settings.json.
        fingerprint = hashlib.sha256(api_key.encode()).hexdigest()[:12] if api_key else ""
        if self._data["key"] != fingerprint:
            self._data.update(key=fingerprint, words_today=0, today={}, limits={})

    # --- counting ---------------------------------------------------------------------
    def use_key(self, api_key: str) -> None:
        with self._lock:
            self._use_key(api_key)
            self._save()

    def add_request(self, model: str) -> None:
        """Gemini answered a request to ``model``."""
        with self._lock:
            self._roll()
            row = self._model_today(model)
            row["requests"] += 1
            self._data["total_requests"] += 1
            learned = self._data["limits"].get(model)
            if learned and row["requests"] > learned:
                del self._data["limits"][model]  # the limit went up (a paid plan): learn it again
            self._save()

    def add_words(self, words: int) -> None:
        """``words`` English words came back translated."""
        if words <= 0:
            return
        with self._lock:
            self._roll()
            self._data["words_today"] += words
            self._data["total_words"] += words
            self._save()

    def daily_quota_spent(self, model: str, limit: int | None) -> None:
        """Gemini refused a request to ``model`` because its day's quota is used up.
        ``limit`` is the number of requests a day, when the refusal named it."""
        with self._lock:
            self._roll()
            row = self._model_today(model)
            row["spent"] = True
            if limit and limit > 0:
                self._data["limits"][model] = limit
            elif row["requests"] > 0 and model not in self._data["limits"]:
                self._data["limits"][model] = row["requests"]
            self._save()

    # --- what the clients show --------------------------------------------------------
    def report(self, settings: Settings) -> dict:
        with self._lock:
            self._use_key(settings.gemini_api_key)
            self._roll()
            self._save()
            data = self._data
            entered = {settings.gemini_model: settings.gemini_daily_requests}
            models = [settings.gemini_model]
            fallback = settings.gemini_fallback_model
            if fallback and fallback != settings.gemini_model:
                models.append(fallback)
                entered[fallback] = settings.gemini_fallback_daily_requests
            rows = []
            for model in models:
                today = data["today"].get(model, {})
                used, spent = today.get("requests", 0), bool(today.get("spent"))
                limit = entered.get(model) or data["limits"].get(model)
                left = 0 if spent else max(0, limit - used) if limit else None
                rows.append({"model": model, "requests_today": used, "daily_limit": limit,
                             "requests_left": left, "spent": spent})
            measured = data["total_requests"] >= MIN_REQUESTS_TO_MEASURE and data["total_words"] > 0
            per_request = (max(1, round(data["total_words"] / data["total_requests"])) if measured
                           else DEFAULT_WORDS_PER_REQUEST)
            words_today = data["words_today"]

        pacific = pacific_time(self._now())
        midnight = (pacific + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        resets_in = int((midnight - pacific).total_seconds())
        known = [row for row in rows if row["requests_left"] is not None]
        unknown = [row["model"] for row in rows if row["requests_left"] is None]
        requests_left = sum(row["requests_left"] for row in known)
        requests_today = sum(row["requests_today"] for row in rows)
        words_left = _round_words(requests_left * per_request) if known else None

        if not settings.gemini_api_key:
            text = "The Gemini API key is not set."
        elif words_left:
            text = (f"{'At least' if unknown else 'About'} {words_left:,} words left to translate today "
                    f"({requests_left} Gemini requests)")
            if unknown:
                text += f"; the daily limit of {', '.join(unknown)} is not known yet"
            text += "."
        elif not unknown:
            text = f"Today's Gemini quota is used up. It starts again in {_duration(resets_in)}."
        else:
            done = (f"{words_today:,} words translated today in {requests_today} Gemini requests."
                    if requests_today else "Nothing translated today yet.")
            text = (f"{done} How many are left is not known yet: enter the daily limit in Settings, "
                    "or it is learned the first time the quota runs out.")
        return {"key_set": bool(settings.gemini_api_key), "text": text,
                "words_left": words_left if settings.gemini_api_key else None, "exact_limits": not unknown,
                "requests_left": requests_left if known else None,
                "words_today": words_today, "requests_today": requests_today,
                "words_per_request": per_request, "resets_in": resets_in, "models": rows}
