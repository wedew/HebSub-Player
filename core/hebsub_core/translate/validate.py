"""Check a model's answer for one batch before any of it is used."""
from __future__ import annotations

import json
import re

from .batching import Batch

_HEBREW = re.compile(r"[֐-׿]")
_LATIN_WORD = re.compile(r"[A-Za-z]{2,}")
_NIKUD = re.compile(r"[֑-ׇ]")
# Invisible direction controls a model may add; the renderers apply bidi rules themselves.
_BIDI_CONTROLS = re.compile(r"[‎‏‪-‮⁦-⁩]")
_MAX_LINES_PER_CUE = 3


class InvalidTranslation(ValueError):
    """The answer cannot be used. The message is sent back to the model on retry."""


def clean_hebrew(text: str) -> str:
    text = _BIDI_CONTROLS.sub("", _NIKUD.sub("", text))
    lines = [" ".join(line.split()) for line in text.replace("\r", "").split("\n")]
    return "\n".join(line for line in lines if line)


def foreign_letters(text: str) -> str:
    """The letters in ``text`` that are not Hebrew, in order of appearance, each once.
    Weaker models now and then slip an Arabic or Persian look-alike into a Hebrew word."""
    return "".join(dict.fromkeys(c for c in text if c.isalpha() and not "א" <= c <= "ת"))


def only_latin(letters: str) -> bool:
    return all(c.isascii() for c in letters)


def validate_translation(batch: Batch, raw: str) -> dict[int, str]:
    """Parse and check the model's JSON answer. Returns {cue id: Hebrew text} holding
    exactly the batch's ids, or raises InvalidTranslation saying what is wrong.
    Timings are never taken from the model, so they cannot change."""
    try:
        data = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise InvalidTranslation("The answer was not valid JSON.") from exc
    items = data.get("translations") if isinstance(data, dict) else data
    if not isinstance(items, list):
        raise InvalidTranslation('The answer had no "translations" list.')

    expected = batch.ids
    if len(items) != len(expected):
        raise InvalidTranslation(f"Expected {len(expected)} translations but got {len(items)}.")
    result: dict[int, str] = {}
    for position, (item, line) in enumerate(zip(items, batch.lines)):
        if not isinstance(item, dict) or not isinstance(item.get("he"), str):
            raise InvalidTranslation(f"Item {position + 1} is not an object with a text field \"he\".")
        if item.get("id") != line.id:
            raise InvalidTranslation(
                f"Item {position + 1} has id {item.get('id')!r} but id {line.id} was expected "
                "(ids must match the request, in the same order).")
        hebrew = clean_hebrew(item["he"])
        source = line.cue.text
        if not hebrew:
            raise InvalidTranslation(f"The translation for id {line.id} is empty.")
        if _LATIN_WORD.search(source) and not _HEBREW.search(hebrew):
            raise InvalidTranslation(f"The translation for id {line.id} is not in Hebrew.")
        if hebrew.count("\n") + 1 > _MAX_LINES_PER_CUE or len(hebrew) > 4 * len(source) + 60:
            raise InvalidTranslation(
                f"The translation for id {line.id} is far longer than its source line; "
                "it probably contains text from other lines.")
        result[line.id] = hebrew
    return result
