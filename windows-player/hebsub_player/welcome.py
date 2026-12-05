"""The one-time note shown on first start when API keys are missing."""
from __future__ import annotations

# Setting name -> (service, what is lost without its key).
KEYS = {
    "opensubtitles_api_key": ("OpenSubtitles", "subtitles cannot be downloaded"),
    "gemini_api_key": ("Gemini", "subtitles stay in English"),
    "tmdb_api_key": ("TMDB", "Hebrew gender (he/she) is less accurate"),
}


def missing_keys(settings: dict) -> list[str]:
    """Names of the services whose key is not saved, given the service's view of the settings
    (it never sends the keys themselves, only '<name>_set' flags)."""
    return [service for name, (service, _) in KEYS.items() if not settings.get(f"{name}_set")]


def welcome_text(missing: list[str]) -> str:
    lines = [f"<li><b>{service}</b>: without it, {effect}.</li>"
             for service, effect in KEYS.values() if service in missing]
    return (
        "HebSub Player plays any video right away, but to find and translate subtitles "
        "it needs your own free API keys. Not set yet:"
        f"<ul>{''.join(lines)}</ul>"
        "You can add them now, or later with the gear button (Ctrl+,). "
        "The keys are stored only on this PC."
    )
