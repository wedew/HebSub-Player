"""Split a subtitle into translation batches with surrounding context lines."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

from ..subs import Cue

BATCH_SIZE = 40  # cues translated per request (about two to three minutes of dialogue)
CONTEXT_BEFORE = 10  # earlier lines sent along for continuity (who is speaking to whom)
CONTEXT_AFTER = 3
AUDIO_PADDING_MS = 1500


@dataclass(frozen=True)
class Line:
    id: int  # 1-based cue number in the whole subtitle
    cue: Cue


@dataclass
class Batch:
    index: int
    lines: list[Line]
    before: list[Line] = field(default_factory=list)
    after: list[Line] = field(default_factory=list)

    @property
    def ids(self) -> list[int]:
        return [line.id for line in self.lines]

    @property
    def start_ms(self) -> int:
        return self.lines[0].cue.start

    @property
    def end_ms(self) -> int:
        return max(line.cue.end for line in self.lines)

    def audio_window(self) -> tuple[int, int]:
        """(start, end) in ms of the audio to send with this batch."""
        return max(0, self.start_ms - AUDIO_PADDING_MS), self.end_ms + AUDIO_PADDING_MS

    def key(self, salt: str) -> str:
        """Cache key: changes when the lines, the model or the prompt version change."""
        digest = hashlib.sha1(salt.encode())
        for line in self.lines:
            digest.update(f"{line.id}\0{line.cue.text}\0".encode())
        return digest.hexdigest()[:16]

    def split(self) -> list["Batch"]:
        """Two halves, used when the model keeps returning a wrong line count."""
        middle = len(self.lines) // 2
        first, second = self.lines[:middle], self.lines[middle:]
        return [
            Batch(self.index, first, self.before, second[:CONTEXT_AFTER]),
            Batch(self.index, second, (self.before + first)[-CONTEXT_BEFORE:], self.after),
        ]


def make_batches(cues: list[Cue], size: int = BATCH_SIZE) -> list[Batch]:
    lines = [Line(n, cue) for n, cue in enumerate(cues, 1)]
    batches = []
    for index, start in enumerate(range(0, len(lines), size)):
        batches.append(Batch(
            index=index,
            lines=lines[start:start + size],
            before=lines[max(0, start - CONTEXT_BEFORE):start],
            after=lines[start + size:start + size + CONTEXT_AFTER],
        ))
    return batches
