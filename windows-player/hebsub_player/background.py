"""Small fire-and-forget calls to the core service, kept off the GUI thread."""
from __future__ import annotations

import queue
import threading

from .core_client import CoreClient

REPORT_EVERY_SECONDS = 5.0
SEEK_THRESHOLD_SECONDS = 3.0


def should_report(position: float, last_reported: float | None, last_seen: float | None) -> bool:
    """Report the playhead after a jump (a seek) and otherwise every few seconds of playback."""
    if last_reported is None:
        return True
    if last_seen is not None and abs(position - last_seen) > SEEK_THRESHOLD_SECONDS:
        return True  # the position jumped: the viewer seeked
    return abs(position - last_reported) >= REPORT_EVERY_SECONDS


class CoreNotifier:
    """Sends playhead updates and cancellations in the background. Failures are ignored:
    these calls only steer the order of work and are repeated or irrelevant soon after."""

    def __init__(self, client: CoreClient) -> None:
        self._client = client
        self._queue: queue.Queue = queue.Queue()
        self._thread = threading.Thread(target=self._run, name="core-notifier", daemon=True)
        self._thread.start()

    def playhead(self, job_id: str, position: float) -> None:
        self._queue.put(("playhead", job_id, position))

    def cancel(self, job_id: str) -> None:
        self._queue.put(("cancel", job_id, None))

    def stop(self) -> None:
        self._queue.put(None)

    def _run(self) -> None:
        while (item := self._queue.get()) is not None:
            kind, job_id, value = item
            if kind == "playhead":
                # Only the newest position matters: skip ones that are already stale.
                while True:
                    try:
                        newer = self._queue.get_nowait()
                    except queue.Empty:
                        break
                    if newer is None:
                        return
                    if newer[0] == "playhead" and newer[1] == job_id:
                        value = newer[2]
                    else:
                        self._send(kind, job_id, value)
                        kind, job_id, value = newer
            self._send(kind, job_id, value)

    def _send(self, kind: str, job_id: str, value) -> None:
        try:
            if kind == "playhead":
                self._client.set_playhead(job_id, value)
            else:
                self._client.cancel_job(job_id)
        except Exception:
            pass
