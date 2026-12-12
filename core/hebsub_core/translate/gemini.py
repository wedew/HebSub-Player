"""Gemini backend: the generateContent REST endpoint, called directly with httpx."""
from __future__ import annotations

import base64

import httpx

from .translator import BackendError

BASE_URL = "https://generativelanguage.googleapis.com/v1beta"


class GeminiBackend:
    def __init__(self, api_key: str, model: str, transport: httpx.BaseTransport | None = None,
                 usage=None) -> None:
        self.model = model
        self._usage = usage  # GeminiUsage: counts the requests, for the "words left today" estimate
        self.name = f"gemini:{model}"
        self._http = httpx.Client(base_url=BASE_URL, timeout=httpx.Timeout(180, connect=20),
                                  headers={"x-goog-api-key": api_key}, transport=transport)

    def generate(self, *, system: str, prompt: str, audio: bytes | None, audio_mime: str | None,
                 schema: dict) -> str:
        parts: list[dict] = []
        if audio:
            parts.append({"inline_data": {"mime_type": audio_mime or "audio/ogg",
                                          "data": base64.b64encode(audio).decode("ascii")}})
        parts.append({"text": prompt})
        body = {
            "system_instruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "responseJsonSchema": schema,
                "temperature": 0.3,
            },
        }
        try:
            response = self._http.post(f"/models/{self.model}:generateContent", json=body)
        except httpx.HTTPError as exc:  # network trouble: worth another try
            raise BackendError(f"Could not reach Gemini: {exc}") from exc
        if response.status_code != 200:
            error = _error(response, self.model)
            if error.daily_quota and self._usage:
                self._usage.daily_quota_spent(self.model, error.daily_limit)
            raise error
        if self._usage:
            self._usage.add_request(self.model)
        try:
            candidate = response.json()["candidates"][0]
            text = "".join(part.get("text", "") for part in candidate["content"]["parts"])
        except (ValueError, KeyError, IndexError, TypeError):
            text = ""
        if not text:
            # Blocked or empty answers are treated like any other unusable answer.
            raise BackendError("Gemini returned an empty answer")
        return text


def _error(response: httpx.Response, model: str) -> BackendError:
    code = response.status_code
    try:
        message = str(response.json()["error"]["message"]).strip()
    except (ValueError, KeyError, TypeError):
        message = response.text[:200]
    lowered = message.lower()
    if code in (401, 403) or "api key" in lowered or "api_key" in lowered:
        return BackendError("Gemini rejected the API key (check it in Settings)", fatal=True)
    if code == 404:
        return BackendError(f'Gemini does not know the model "{model}" (check it in Settings)', fatal=True)
    if code == 429:
        return _quota_error(response, model, message)
    if code == 400:
        return BackendError(f"Gemini refused the request: {message[:200]}", fatal=True)
    return BackendError(f"Gemini error {code}: {message[:200]}")


def _quota_error(response: httpx.Response, model: str, message: str) -> BackendError:
    """Tell a per-minute limit (wait and retry) from a spent daily quota (stop).

    Gemini's 429 text is the same for both; the difference is in the error details:
    the quota id names the period, and RetryInfo says how long to wait."""
    quota_ids: list[str] = []
    daily_limit: int | None = None
    retry_seconds: float | None = None
    try:
        details = response.json()["error"].get("details") or []
    except (ValueError, KeyError, TypeError, AttributeError):
        details = []
    for detail in details:
        kind = str(detail.get("@type", ""))
        if kind.endswith("QuotaFailure"):
            for violation in detail.get("violations") or []:
                quota_id = str(violation.get("quotaId", ""))
                quota_ids.append(quota_id)
                if "PerDay" in quota_id and "Request" in quota_id:
                    try:
                        daily_limit = int(violation.get("quotaValue", ""))
                    except (TypeError, ValueError):
                        pass
        elif kind.endswith("RetryInfo"):
            try:
                retry_seconds = float(str(detail.get("retryDelay", "")).rstrip("s"))
            except ValueError:
                pass
    daily = any("PerDay" in quota_id for quota_id in quota_ids) or "per day" in message.lower()
    if daily or (retry_seconds is not None and retry_seconds > 300):
        free = any("FreeTier" in quota_id for quota_id in quota_ids)
        hint = " (the free tier allows very few requests a day; enable billing in Google AI Studio for more)" if free else ""
        return BackendError(f'The daily Gemini quota for "{model}" is used up{hint}',
                            fatal=True, daily_quota=True, daily_limit=daily_limit)
    return BackendError("Gemini is rate-limiting requests", retry_after=min((retry_seconds or 20.0) + 1, 90.0))


class FallbackBackend:
    """Uses the first backend until its daily quota is spent, then the next one.
    Other failures are not masked: a bad key fails the same way on every model."""

    def __init__(self, backends: list) -> None:
        self._backends = list(backends)
        self._current = 0
        # Cache keys use the main model's name only, so batches finished earlier stay
        # valid whether or not a fallback is configured or was needed.
        self.name = self._backends[0].name

    @property
    def active(self):
        return self._backends[self._current]

    def generate(self, **kwargs) -> str:
        while True:
            index = self._current
            try:
                return self._backends[index].generate(**kwargs)
            except BackendError as exc:
                if not getattr(exc, "daily_quota", False) or index + 1 >= len(self._backends):
                    raise
                # Several requests run at once: only the first to fail moves the pointer.
                if self._current == index:
                    self._current = index + 1
