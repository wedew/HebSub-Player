"""HebSub Player entry point: ``python -m hebsub_player [video file]``."""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ICON = Path(__file__).parent / "assets" / "icon.ico"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hebsub-player")
    parser.add_argument("file", nargs="?", help="video file to open")
    parser.add_argument("--smoke-test", action="store_true",
                        help="open FILE, check that it plays and that the core job finishes, then exit")
    args = parser.parse_args(argv)

    from PySide6.QtCore import QTimer
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication, QMessageBox

    from .core_client import CoreClient
    from .core_process import CoreProcess, CoreStartError

    app = QApplication(sys.argv[:1])
    app.setApplicationName("HebSub Player")
    app.setWindowIcon(QIcon(str(ICON)))
    if sys.platform == "win32":
        # Without its own ID, Windows groups the window under python.exe and shows Python's taskbar icon.
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("HebSubPlayer.Player")

    core = CoreProcess()
    try:
        core.start()
    except CoreStartError as exc:
        QMessageBox.critical(None, "HebSub Player", f"Could not start the subtitle service.\n\n{exc}")
        return 1

    from .main_window import MainWindow  # imports libmpv

    window = MainWindow(CoreClient(core.base_url, core.token))
    window.show()
    if args.file:
        window.open_file(args.file)

    result = {"ok": False}
    if not args.smoke_test:
        QTimer.singleShot(0, window.show_welcome_once)  # after the window is on screen
    if args.smoke_test:
        started = time.monotonic()

        def check() -> None:
            position = window.video.player.time_pos or 0.0
            job = window.job or {}
            finished = job.get("status") in ("done", "error")
            # With subtitles, keep playing until a cue is on screen so it can be reported.
            wanted = 1.0 if job.get("status") == "error" or not job.get("subtitles_ready") else 5.0
            shown = window.video.player.sub_text or ""
            if (position > wanted and finished and (shown or not job.get("subtitles_ready")))                     or time.monotonic() - started > 120:
                result.update(
                    ok=position > 1.0 and job.get("status") == "done",
                    position=round(position, 2),
                    video_size=[window.video.player.width, window.video.player.height],
                    job_status=job.get("status"), job_error=job.get("error"),
                    moviehash=(job.get("media") or {}).get("moviehash"),
                    parsed=job.get("parsed"),
                    match_type=job.get("match_type"), subtitle_lang=job.get("subtitle_lang"),
                    audio_synced=job.get("audio_synced"), warning=job.get("warning"),
                    subtitle_on_screen=shown,
                    subtitle_tracks=[f"{t.get('lang')}:{t.get('title')}:selected={t.get('selected')}"
                                     for t in window.video.player.track_list
                                     if t.get("type") == "sub" and t.get("external")],
                    status_text=window.status_label.text(),
                )
                timer.stop()
                window.close()

        timer = QTimer()
        timer.timeout.connect(check)
        timer.start(200)

    code = app.exec()
    core.stop()
    window.stop_watchers()
    if args.smoke_test:
        if sys.stdout is not None:  # the installed build has no console
            sys.stdout.reconfigure(encoding="utf-8")
            print(json.dumps(result, ensure_ascii=False))
        return 0 if result["ok"] else 1
    return code


if __name__ == "__main__":
    sys.exit(main())
