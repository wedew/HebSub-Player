"""The translation prompt: fixed rules, then what is known about the title and its cast."""
from __future__ import annotations

import json

from ..providers.tmdb import TitleInfo
from .batching import Batch

PROMPT_VERSION = "2"  # bump to invalidate cached batch translations when the rules change

RULES = """\
You are a professional subtitle translator for Israeli television. Translate English subtitle \
lines into Hebrew.

GRAMMATICAL GENDER (the most important rule)
Hebrew marks gender on verbs, adjectives, pronouns and possessives, for the speaker and for the \
person being spoken to. English does not, so you must work it out for every line:
- Who is speaking: a woman says "אני רוצה ללכת" / "אני עייפה" / "הייתי בטוחה"; a man says \
"אני רוצה ללכת" / "אני עייף" / "הייתי בטוח".
- Who is being addressed: to a woman "את רוצה ללכת?", "תגידי לי", "שלך" (shelakh), "ראית"; to a man \
"אתה רוצה ללכת?", "תגיד לי", "שלך" (shelkha), "ראית". To several people use the plural \
("אתם רוצים", "תגידו").
- Who is being talked about: "she said" is "היא אמרה", "he said" is "הוא אמר".
Decide using, in this order: the attached audio (the speakers' voices), the cast list below \
(character names with genders), names and titles used in the dialogue ("Mrs.", "sir", "mom"), \
and the surrounding lines. When the audio is provided, listen to it for every line.
The speaker and the listener are different people, and each word takes the gender of the person \
it describes: "I" forms follow the speaker, "you" forms follow the listener. Never let the \
speaker's gender spread to the "you" forms. A woman talking to a man: "אני בטוחה שאתה יודע". \
A man talking to a woman: "אני בטוח שאת יודעת".
Follow the scene: work out which characters are in it (from names in the dialogue, the cast list \
and the voices) and who is talking to whom. In a conversation between two people the listener is \
the other one; a person mentioned as "he" or "she" is a third person, not the listener.
Speakers do not alternate on every line. One person often goes on for several lines in a row: a \
line that continues or adds to the line before it ("by the way...", "so is...", "and...", the \
rest of a sentence) belongs to the same speaker, talking to the same listener. Change the speaker \
only when the voice changes or the line is clearly a reply.
For every line, before you write the Hebrew, fill in "speaker" and "listener" (a character name, \
or a short description such as "older woman") and their genders. Then write Hebrew that agrees \
with exactly those genders.
If the gender of a speaker or listener truly cannot be determined, phrase the line so that it \
avoids a gendered form; only if that is impossible, use the masculine.

STYLE
- Natural, spoken, contemporary Israeli Hebrew, as people really talk. Translate the meaning and \
the tone, not word by word. Keep slang, humour, rudeness and register.
- Short and readable: at most two lines per subtitle, about 42 characters per line. Keep a line \
break where the source has one if it reads well.
- Write names in Hebrew letters and spell each name the same way every time.
- When one subtitle holds two speakers, keep the leading "- " on each of their lines.
- No vowel points (nikud). Normal Hebrew punctuation in logical order. No explanations or notes.
- Hebrew letters only. Never use a letter from any other alphabet (Arabic, Persian, Latin, \
Cyrillic or any other), not even one letter inside a Hebrew word. Write names, places, brands and \
abbreviations in Hebrew letters too ("FBI" is "אף-בי-איי", "DNA" is "די-אן-איי"). Digits and \
punctuation are fine.
- Leave music symbols and sound descriptions in the same position; translate lyrics and \
descriptions that are in English.

STRUCTURE (your answer is checked by a program)
- Translate only the lines under "translate". Lines under "context_before" and "context_after" \
are there to help you understand the scene; never include them in your answer.
- Return exactly one item for every id under "translate", with the same id. Never merge two \
lines, split a line, skip a line or change the order, even when a sentence continues across lines.
- Answer with JSON only: {"translations": [{"id": <number>, "speaker": "<who says the line>", \
"speaker_gender": "male|female|group|unknown", "listener": "<who it is said to>", \
"listener_gender": "male|female|group|unknown", "he": "<Hebrew text>"}, ...]}
"""

AUDIO_NOTE = ('The attached audio is the soundtrack for the lines under "translate". Each line has '
              '"at": its position in that audio as minutes:seconds. Use the voices to tell who is '
              "speaking and to whom.")
NO_AUDIO_NOTE = ("No audio is available for these lines. Rely on the cast list, names and context "
                 "to decide grammatical gender.")

_GENDER = {"type": "string", "enum": ["male", "female", "group", "unknown"]}

RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "translations": {
            "type": "array",
            "items": {
                "type": "object",
                # The speaker and listener come before the Hebrew on purpose: the model has to
                # commit to who is talking to whom, and only then write the gendered forms.
                "properties": {
                    "id": {"type": "integer"},
                    "speaker": {"type": "string"},
                    "speaker_gender": _GENDER,
                    "listener": {"type": "string"},
                    "listener_gender": _GENDER,
                    "he": {"type": "string"},
                },
                "required": ["id", "speaker", "speaker_gender", "listener", "listener_gender", "he"],
                "propertyOrdering": ["id", "speaker", "speaker_gender", "listener", "listener_gender", "he"],
            },
        },
    },
    "required": ["translations"],
}


def system_prompt(title: TitleInfo | None, fallback_title: str | None = None) -> str:
    """The rules plus the title, genre and cast. Identical for every batch of one video,
    so the provider can cache it."""
    parts = [RULES, "ABOUT THIS VIDEO"]
    if title is None:
        parts.append(f"Title: {fallback_title or 'unknown'}\nNo cast list is available.")
        return "\n".join(parts)
    kind = "TV series episode" if title.type == "episode" else "Film"
    parts.append(f"Title: {title.title}" + (f" ({title.year})" if title.year else "") + f". {kind}.")
    if title.genres:
        parts.append(f"Genre: {', '.join(title.genres)}")
    if title.overview:
        parts.append(f"Synopsis: {title.overview}")
    if title.cast:
        parts.append("Cast (character: gender), use it to choose grammatical gender:")
        parts += [f"- {m.character}: {m.gender or 'unknown'} (played by {m.actor})" for m in title.cast]
    return "\n".join(parts)


def _clock(ms: int) -> str:
    seconds = max(0, ms) // 1000
    return f"{seconds // 60}:{seconds % 60:02d}"


def batch_prompt(batch: Batch, known_hebrew: dict[int, str], audio_start_ms: int | None,
                 feedback: str | None = None) -> str:
    """The per-batch request. ``known_hebrew`` holds earlier translations, shown with the
    context lines so names and genders stay consistent. ``feedback`` describes what was
    wrong with the previous answer when this is a retry."""

    def context(lines):
        return [{"en": line.cue.text, **({"he": known_hebrew[line.id]} if line.id in known_hebrew else {})}
                for line in lines]

    translate = []
    for line in batch.lines:
        item = {"id": line.id, "en": line.cue.text}
        if audio_start_ms is not None:
            item["at"] = _clock(line.cue.start - audio_start_ms)
        translate.append(item)
    payload = {"context_before": context(batch.before), "translate": translate,
               "context_after": context(batch.after)}
    parts = [AUDIO_NOTE if audio_start_ms is not None else NO_AUDIO_NOTE]
    if feedback:
        parts.append(f"Your previous answer was rejected: {feedback} "
                     f"Return exactly {len(batch.lines)} items, one per id, in the same order.")
    parts.append(json.dumps(payload, ensure_ascii=False, indent=1))
    return "\n\n".join(parts)
