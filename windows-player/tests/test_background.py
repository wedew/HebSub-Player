from hebsub_player.background import CoreNotifier, should_report


def test_playhead_is_reported_at_start_after_seeks_and_every_few_seconds():
    assert should_report(0.0, last_reported=None, last_seen=None)  # first position of a job
    assert not should_report(12.0, last_reported=10.0, last_seen=11.9)  # normal playback, 2 s on
    assert should_report(15.1, last_reported=10.0, last_seen=15.0)  # 5 s of playback
    assert should_report(900.0, last_reported=10.0, last_seen=12.0)  # a seek forward
    assert should_report(3.0, last_reported=10.0, last_seen=12.0)  # a seek back


def test_notifier_sends_only_the_newest_playhead_and_keeps_cancels():
    import threading

    class Client:
        def __init__(self):
            self.sent, self.release, self.done = [], threading.Event(), threading.Event()
        def set_playhead(self, job_id, position):
            self.release.wait(2)  # hold the first call so the others pile up behind it
            self.sent.append(("playhead", job_id, position))
        def cancel_job(self, job_id):
            self.sent.append(("cancel", job_id))
            self.done.set()

    client = Client()
    notifier = CoreNotifier(client)
    notifier.playhead("a", 1.0)
    for position in (2.0, 3.0, 4.0):
        notifier.playhead("a", position)
    notifier.cancel("a")
    client.release.set()
    assert client.done.wait(2)
    notifier.stop()
    positions = [item[2] for item in client.sent if item[0] == "playhead"]
    assert positions[-1] == 4.0 and set(positions) <= {1.0, 4.0}  # stale positions were skipped
    assert client.sent[-1] == ("cancel", "a")
