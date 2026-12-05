from __future__ import annotations

from hebsub_core.providers.sync import SyncResult, sync_with_fallback
from samples import ENGLISH_SRT


class Recorder:
    def __init__(self, name: str, ok: bool = True, crash: bool = False) -> None:
        self.name, self.ok, self.crash, self.calls = name, ok, crash, 0

    def sync(self, video, subtitle_in, subtitle_out) -> SyncResult:
        self.calls += 1
        if self.crash:
            raise RuntimeError("boom")
        subtitle_out.write_text(f"written by {self.name}", encoding="utf-8")
        return SyncResult(self.ok, self.name, detail="" if self.ok else "looks wrong")


def run(tmp_path, *syncers):
    source, out = tmp_path / "in.srt", tmp_path / "out.srt"
    source.write_text(ENGLISH_SRT, encoding="utf-8")
    winner, attempts = sync_with_fallback(syncers, tmp_path / "video.mkv", source, out)
    return winner, attempts, out


def test_fallback_is_not_used_when_the_first_syncer_succeeds(tmp_path):
    ffsubsync, alass = Recorder("ffsubsync"), Recorder("alass")
    winner, attempts, out = run(tmp_path, ffsubsync, alass)
    assert winner.method == "ffsubsync" and alass.calls == 0
    assert out.read_text(encoding="utf-8") == "written by ffsubsync"


def test_alass_is_used_when_ffsubsync_fails_or_looks_wrong(tmp_path):
    ffsubsync, alass = Recorder("ffsubsync", ok=False), Recorder("alass")
    winner, attempts, out = run(tmp_path, ffsubsync, alass)
    assert winner.method == "alass" and [a.method for a in attempts] == ["ffsubsync", "alass"]
    assert out.read_text(encoding="utf-8") == "written by alass"  # the rejected output was discarded


def test_a_crashing_syncer_counts_as_a_failure(tmp_path):
    winner, attempts, _ = run(tmp_path, Recorder("ffsubsync", crash=True), Recorder("alass"))
    assert winner.method == "alass" and attempts[0].detail == "boom"


def test_no_output_is_left_behind_when_every_syncer_fails(tmp_path):
    winner, attempts, out = run(tmp_path, Recorder("ffsubsync", ok=False), Recorder("alass", ok=False))
    assert winner is None and len(attempts) == 2 and not out.exists()


# --- judging an alignment ---------------------------------------------------------
def _write(path, starts):
    from hebsub_core.subs import Cue, compose_srt
    path.write_text(compose_srt([Cue(int(s * 1000), int(s * 1000) + 1500, f"line {n}") for n, s in enumerate(starts)]),
                    encoding="utf-8")


def _plausible(tmp_path, shift):
    from hebsub_core.providers.sync import alignment_is_plausible
    starts = [10 + 3.2 * n for n in range(900)]  # a 48-minute episode
    _write(tmp_path / "in.srt", starts)
    _write(tmp_path / "out.srt", [s + shift(n, s) for n, s in enumerate(starts)])
    return alignment_is_plausible(tmp_path / "in.srt", tmp_path / "out.srt")[0]


def test_constant_shift_is_plausible(tmp_path):
    assert _plausible(tmp_path, lambda n, s: -2.7)


def test_a_few_advert_break_jumps_are_plausible(tmp_path):
    assert _plausible(tmp_path, lambda n, s: 1.0 + 30 * (n > 300) + 28 * (n > 600))


def test_frame_rate_drift_is_plausible(tmp_path):
    assert _plausible(tmp_path, lambda n, s: 0.5 + s * (25 / 23.976 - 1))


def test_subtitle_for_another_episode_is_rejected(tmp_path):
    # What alass really did with the wrong Dexter episode: first line moved 106 s,
    # then hundreds of different shifts growing to 454 s.
    assert not _plausible(tmp_path, lambda n, s: 106 + n * 0.39)
    assert not _plausible(tmp_path, lambda n, s: 5 + n * 0.39)
    assert not _plausible(tmp_path, lambda n, s: 5 + (n * 7919 % 97))  # scattered
