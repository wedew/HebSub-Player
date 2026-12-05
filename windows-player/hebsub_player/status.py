"""Turn a job snapshot from the core service into the short text shown to the user."""
from __future__ import annotations

_STAGE_TEXT = {
    "queued": "Starting",
    "identifying": "Identifying",
    "searching": "Searching subtitles",
    "syncing": "Syncing",
    "translating": "Translating",
    "saving": "Saving the subtitle",
}


def status_text(job: dict) -> tuple[str, bool]:
    """Return (text, is_error). Empty text means there is nothing to show."""
    if job.get("status") == "error":
        return f"Subtitles failed: {job.get('error') or 'unknown error'}", True
    if job.get("status") == "done":
        if not job.get("subtitles_ready"):
            return "", False
        text = "Hebrew subtitles ready" if job.get("subtitle_lang") == "he" else "English subtitles loaded"
        if job.get("saved_subtitle"):
            text += ", saved next to the video"
        if job.get("timing_may_be_off", not job.get("audio_synced")):
            text += " (timing may be off: Z / X to adjust)"
        if job.get("warning"):
            # Non-fatal problems, such as "Showing English: the Gemini API key is not set".
            text = f"{text}. {job['warning']}" if job.get("subtitle_lang") == "he" else job["warning"]
        return text, False
    stage = job.get("stage", "")
    # The service sends a message for long sub-steps such as "Transcribing audio".
    text = job.get("message") or _STAGE_TEXT.get(stage, stage.capitalize())
    progress = job.get("progress")
    if progress is not None:
        text = f"{text} {round(progress * 100)}%"
    return text, False


def format_time(seconds: float | None) -> str:
    if seconds is None or seconds < 0:
        return "--:--"
    total = int(seconds)
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"
