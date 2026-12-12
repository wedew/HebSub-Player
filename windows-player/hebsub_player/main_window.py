from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from PySide6.QtCore import QSettings, Qt
from PySide6.QtGui import QActionGroup, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QFileDialog, QHBoxLayout, QLabel, QMainWindow, QMenu, QMessageBox, QPushButton, QSlider, QStyle,
    QVBoxLayout, QWidget,
)

from .background import CoreNotifier, should_report
from .core_client import CoreClient, JobWatcher
from .icons import gear_icon
from .mpv_widget import SUBTITLE_SIZES, VIDEO_FILL_MODES, MpvWidget
from .settings_dialog import SettingsDialog
from .status import format_time, status_text
from .welcome import missing_keys, welcome_text

VIDEO_FILTER = "Video files (*.mkv *.mp4 *.avi *.mov *.m4v *.wmv *.ts *.m2ts *.webm *.mpg *.mpeg *.flv);;All files (*)"
_SLIDER_STEPS_PER_SECOND = 10


def about_text(version: str) -> str:
    return (
        f"<b>HebSub Player {version}</b><br>"
        "Plays a video with Hebrew subtitles, found or translated automatically.<br><br>"
        "Free software under the GNU General Public License, version 3 or later, with no warranty.<br>"
        "It includes mpv, FFmpeg, alass, Qt and other open-source components. Their licences and "
        "where to get their source code are in the <i>licenses</i> folder next to the program.<br><br>"
        "This product uses the TMDB API but is not endorsed or certified by TMDB.<br>"
        "Subtitles are provided by OpenSubtitles.com. Translation uses the Google Gemini API."
    )


class MainWindow(QMainWindow):
    def __init__(self, client: CoreClient) -> None:
        super().__init__()
        self.client = client
        self.job: dict | None = None
        self._watcher: JobWatcher | None = None
        self._old_watchers: list[JobWatcher] = []
        self._duration: float | None = None
        self._path: str | None = None
        self._loaded_subtitle: tuple[str, int] | None = None  # (job id, subtitle version)
        self._subtitle_dir = Path(tempfile.mkdtemp(prefix="hebsub-player-"))
        self._notifier = CoreNotifier(client)
        self._reported_position: float | None = None
        self._last_position: float | None = None
        # View preferences (subtitle size, how the picture fills the window) are remembered.
        self._prefs = QSettings("HebSubPlayer", "Player")
        self._subtitle_size = str(self._prefs.value("subtitle_size", "medium"))
        self._video_fill = str(self._prefs.value("video_fill", "fit"))

        self.setWindowTitle("HebSub Player")
        self.resize(1100, 680)
        self.setAcceptDrops(True)

        self.video = MpvWidget(self)
        self.video.set_subtitle_size(self._subtitle_size)
        self.video.set_video_fill(self._video_fill)
        self.controls = self._build_controls()
        central = QWidget(self)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.video, 1)
        layout.addWidget(self.controls)
        self.setCentralWidget(central)

        v = self.video
        v.time_changed.connect(self._on_time)
        v.duration_changed.connect(self._on_duration)
        v.pause_changed.connect(self._on_pause)
        # mpv reports pause only when it changes, so a file that starts playing needs its own update.
        v.file_loaded.connect(lambda: self._on_pause(bool(v.player.pause)))
        v.volume_changed.connect(self._on_volume)
        v.double_clicked.connect(self.toggle_fullscreen)
        v.right_clicked.connect(v.toggle_pause)
        v.wheel_scrolled.connect(lambda step: v.change_volume(5 * step))
        self._bind_keys()

    # --- UI construction ----------------------------------------------------------
    def _build_controls(self) -> QWidget:
        bar = QWidget(self)
        icon = self.style().standardIcon

        self.play_button = QPushButton(icon(QStyle.SP_MediaPlay), "", bar)
        self.play_button.setToolTip("Play / pause (Space)")
        self.play_button.clicked.connect(lambda: self.video.toggle_pause())

        self.time_label = QLabel("--:--", bar)
        self.duration_label = QLabel("--:--", bar)

        self.seek_slider = QSlider(Qt.Horizontal, bar)
        self.seek_slider.setEnabled(False)
        self.seek_slider.setTracking(False)
        self.seek_slider.sliderMoved.connect(
            lambda value: self.time_label.setText(format_time(value / _SLIDER_STEPS_PER_SECOND)))
        self.seek_slider.sliderReleased.connect(
            lambda: self.video.seek_to(self.seek_slider.sliderPosition() / _SLIDER_STEPS_PER_SECOND))

        self.volume_slider = QSlider(Qt.Horizontal, bar)
        self.volume_slider.setRange(0, 100)
        self.volume_slider.setValue(100)
        self.volume_slider.setFixedWidth(90)
        self.volume_slider.setToolTip("Volume (Up / Down)")
        self.volume_slider.valueChanged.connect(self.video.set_volume)

        open_button = QPushButton(icon(QStyle.SP_DialogOpenButton), "", bar)
        open_button.setToolTip("Open video (Ctrl+O)")
        open_button.clicked.connect(self.open_dialog)

        full_button = QPushButton(icon(QStyle.SP_TitleBarMaxButton), "", bar)
        full_button.setToolTip("Full screen (F)")
        full_button.clicked.connect(self.toggle_fullscreen)

        settings_button = QPushButton(gear_icon(self.palette().buttonText().color()), "", bar)
        settings_button.setToolTip("Settings (Ctrl+,)")
        settings_button.clicked.connect(self.open_settings)

        export_button = QPushButton(icon(QStyle.SP_DialogSaveButton), "", bar)
        export_button.setToolTip("Export the Hebrew subtitle as an .srt file (Ctrl+E)")
        export_button.clicked.connect(self.export_subtitle)

        view_button = QPushButton(icon(QStyle.SP_FileDialogListView), "View", bar)
        view_button.setToolTip("Subtitle size and picture size")
        view_button.setMenu(self._build_view_menu(view_button))

        self.status_label = QLabel("Open a video, or drop one here", bar)
        self.status_label.setMinimumWidth(220)

        for button in (self.play_button, open_button, export_button, view_button, settings_button, full_button):
            button.setFocusPolicy(Qt.NoFocus)  # keep Space and arrows for the player hotkeys
        self.seek_slider.setFocusPolicy(Qt.NoFocus)
        self.volume_slider.setFocusPolicy(Qt.NoFocus)

        row = QHBoxLayout(bar)
        row.setContentsMargins(8, 6, 8, 6)
        row.addWidget(self.play_button)
        row.addWidget(self.time_label)
        row.addWidget(self.seek_slider, 1)
        row.addWidget(self.duration_label)
        row.addWidget(self.volume_slider)
        row.addWidget(self.status_label)
        row.addWidget(open_button)
        row.addWidget(export_button)
        row.addWidget(view_button)
        row.addWidget(settings_button)
        row.addWidget(full_button)
        return bar

    def _build_view_menu(self, parent: QWidget) -> QMenu:
        menu = QMenu(parent)

        def choices(title: str, options: dict[str, str], current: str, apply) -> dict:
            submenu = menu.addMenu(title)
            group = QActionGroup(submenu)
            actions = {}
            for key, label in options.items():
                action = submenu.addAction(label)
                action.setCheckable(True)
                action.setChecked(key == current)
                action.triggered.connect(lambda _checked=False, k=key: apply(k))
                group.addAction(action)
                actions[key] = action
            return actions

        sizes = {"small": "Small", "medium": "Medium", "large": "Large"}
        self._size_actions = choices("Subtitle size (S)", sizes, self._subtitle_size, self.set_subtitle_size)
        self._fill_actions = choices("Picture (V)", VIDEO_FILL_MODES, self._video_fill, self.set_video_fill)
        menu.addSeparator()
        menu.addAction("Export Hebrew subtitle... (Ctrl+E)").triggered.connect(self.export_subtitle)
        menu.addSeparator()
        # How many words can still be translated today; read again each time the menu opens.
        self._usage_action = menu.addAction("")
        self._usage_action.setEnabled(False)
        menu.aboutToShow.connect(self._refresh_usage)
        menu.addSeparator()
        menu.addAction("About HebSub Player").triggered.connect(self.show_about)
        return menu

    def _refresh_usage(self) -> None:
        try:
            text = self.client.get_usage().get("text", "")
        except Exception:
            text = ""
        self._usage_action.setText(text.rstrip("."))
        self._usage_action.setVisible(bool(text))

    def show_about(self) -> None:
        from . import __version__

        QMessageBox.about(self, "About HebSub Player", about_text(__version__))

    # --- view options -----------------------------------------------------------------
    def set_subtitle_size(self, size: str) -> None:
        self._subtitle_size = size
        self._prefs.setValue("subtitle_size", size)
        self.video.set_subtitle_size(size)
        self._size_actions[size].setChecked(True)
        self.video.show_text(f"Subtitle size: {size}")

    def set_video_fill(self, mode: str) -> None:
        self._video_fill = mode
        self._prefs.setValue("video_fill", mode)
        self.video.set_video_fill(mode)
        self._fill_actions[mode].setChecked(True)
        self.video.show_text(f"Picture: {VIDEO_FILL_MODES[mode]}")

    def _cycle(self, options, current: str, apply) -> None:
        keys = list(options)
        apply(keys[(keys.index(current) + 1) % len(keys)] if current in keys else keys[0])

    def export_subtitle(self) -> None:
        """Save the Hebrew subtitle as an .srt file, by default next to the video."""
        job = self.job or {}
        if not self._path or job.get("subtitle_lang") != "he":
            QMessageBox.information(self, "Export subtitle", "There is no Hebrew subtitle for this video yet.")
            return
        if job.get("status") == "running":
            answer = QMessageBox.question(
                self, "Export subtitle",
                "The translation is not finished yet, so some lines are still in English.\n\nExport what is ready?")
            if answer != QMessageBox.Yes:
                return
        video = Path(self._path)
        target, _ = QFileDialog.getSaveFileName(self, "Export Hebrew subtitle",
                                                str(video.with_name(f"{video.stem}.he.srt")),
                                                "SubRip subtitle (*.srt)")
        if not target:
            return
        try:
            text, _lang = self.client.get_subtitles(job["id"])
            # UTF-8 with a signature, which other players and TVs recognise most reliably.
            Path(target).write_text(text, encoding="utf-8-sig", newline="\r\n")
        except Exception as exc:
            QMessageBox.critical(self, "Export subtitle", f"Could not export the subtitle.\n\n{exc}")
            return
        self._set_status(f"Exported to {Path(target).name}", error=False)

    def _bind_keys(self) -> None:
        v = self.video
        keys = {
            "Space": v.toggle_pause,
            "Left": lambda: v.seek_relative(-5),
            "Right": lambda: v.seek_relative(5),
            "Shift+Left": lambda: v.seek_relative(-60),
            "Shift+Right": lambda: v.seek_relative(60),
            "Up": lambda: v.change_volume(5),
            "Down": lambda: v.change_volume(-5),
            "M": v.toggle_mute,
            "F": self.toggle_fullscreen,
            "F11": self.toggle_fullscreen,
            "Escape": self.exit_fullscreen,
            "Ctrl+O": self.open_dialog,
            "Ctrl+,": self.open_settings,
            "Ctrl+E": self.export_subtitle,
            "S": lambda: self._cycle(SUBTITLE_SIZES, self._subtitle_size, self.set_subtitle_size),
            "V": lambda: self._cycle(VIDEO_FILL_MODES, self._video_fill, self.set_video_fill),
            # Subtitle delay: Z earlier, X later, Shift+Z reset (0.1 s steps).
            "Z": lambda: v.change_sub_delay(-0.1),
            "X": lambda: v.change_sub_delay(0.1),
            "Shift+Z": lambda: v.change_sub_delay(None),
        }
        for sequence, action in keys.items():
            shortcut = QShortcut(QKeySequence(sequence), self)
            shortcut.setContext(Qt.ApplicationShortcut)
            shortcut.activated.connect(action)

    # --- opening files --------------------------------------------------------------
    def open_dialog(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Open video", "", VIDEO_FILTER)
        if path:
            self.open_file(path)

    def open_file(self, path: str) -> None:
        """Start playback immediately and ask the core service to prepare subtitles."""
        path = str(Path(path).resolve())
        self.setWindowTitle(f"{Path(path).name} - HebSub Player")
        self.video.play(path)
        self._path = path
        self._start_job()

    def _start_job(self) -> None:
        """Ask the core service for subtitles for the open file. Playback is not touched."""
        if not self._path:
            return
        path = self._path
        if self._watcher:
            self._watcher.cancel()
            self._old_watchers.append(self._watcher)
        self._cancel_job()  # stop translating the previous file
        self.job = None
        self._reported_position = None
        self._set_status("Starting", error=False)
        self._watcher = JobWatcher(self.client, path, self)
        self._watcher.updated.connect(self._on_job)
        self._watcher.failed.connect(lambda msg: self._set_status(f"Subtitle service error: {msg}", error=True))
        self._watcher.finished.connect(self._forget_finished_watchers)
        self._watcher.start()

    def _cancel_job(self) -> None:
        if self.job and self.job.get("status") in ("queued", "running"):
            self._notifier.cancel(self.job["id"])

    def _forget_finished_watchers(self) -> None:
        self._old_watchers = [w for w in self._old_watchers if w.isRunning()]

    def dragEnterEvent(self, event) -> None:
        if any(url.isLocalFile() for url in event.mimeData().urls()):
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:
        for url in event.mimeData().urls():
            if url.isLocalFile():
                event.acceptProposedAction()
                self.open_file(url.toLocalFile())
                return

    # --- job status -------------------------------------------------------------------
    def _on_job(self, job: dict) -> None:
        if self.sender() is not self._watcher:
            return  # an update for a file that is no longer open
        first_update = self.job is None
        self.job = job
        if first_update and self._last_position:
            self._report_playhead(self._last_position, force=True)
        text, is_error = status_text(job)
        if job.get("subtitles_ready"):
            try:
                self._load_subtitle(job)
            except Exception as exc:
                text, is_error = f"Could not load subtitles: {exc}", True
        self._set_status(text, error=is_error)

    def _load_subtitle(self, job: dict) -> None:
        version = (job["id"], job.get("subtitle_version", 0))
        if version == self._loaded_subtitle:
            return
        text, lang = self.client.get_subtitles(job["id"])
        # A new file name per version, so mpv never shows a stale cached copy.
        path = self._subtitle_dir / f"{job['id']}.{version[1]}.{lang or 'und'}.srt"
        path.write_text(text, encoding="utf-8")
        self.video.load_subtitle(str(path), lang, "HebSub Hebrew" if lang == "he" else "HebSub English")
        self._loaded_subtitle = version

    def show_welcome_once(self) -> None:
        """On the first start with keys missing, say so and offer Settings. Never shown again:
        after that the status line explains what a missing key costs."""
        if self._prefs.value("welcome_shown", False, type=bool):
            return
        try:
            missing = missing_keys(self.client.get_settings())
        except Exception:
            return  # the service did not answer: try again on the next start
        self._prefs.setValue("welcome_shown", True)
        if not missing:
            return
        box = QMessageBox(QMessageBox.Information, "Welcome to HebSub Player", welcome_text(missing),
                          parent=self)
        box.setTextFormat(Qt.RichText)
        settings = box.addButton("Open Settings", QMessageBox.AcceptRole)
        box.addButton("Later", QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() is settings:
            self.open_settings()

    def open_settings(self) -> None:
        dialog = SettingsDialog(self.client, self)
        if dialog.exec() and self.job and self.job.get("status") == "error":
            self._start_job()  # a missing key was the likely cause: try again

    def _set_status(self, text: str, *, error: bool) -> None:
        self.status_label.setText(text)
        self.status_label.setToolTip(text)
        self.status_label.setStyleSheet("color: #c62828;" if error else "")
        if text:  # also on the video itself, so it is visible in full screen
            self.video.show_text(text, 8.0 if error else 3.0)

    # --- player state -----------------------------------------------------------------
    def _report_playhead(self, seconds: float, force: bool = False) -> None:
        """Tell the service where the viewer is, so that part is translated first."""
        job = self.job
        if job and job.get("status") in ("queued", "running") and (
                force or should_report(seconds, self._reported_position, self._last_position)):
            self._notifier.playhead(job["id"], seconds)
            self._reported_position = seconds

    def _on_time(self, seconds) -> None:
        if seconds is None:
            return
        self._report_playhead(seconds)
        self._last_position = seconds
        if self.seek_slider.isSliderDown():
            return
        self.time_label.setText(format_time(seconds))
        self.seek_slider.setSliderPosition(int(seconds * _SLIDER_STEPS_PER_SECOND))

    def _on_duration(self, seconds) -> None:
        self._duration = seconds
        self.duration_label.setText(format_time(seconds))
        self.seek_slider.setEnabled(bool(seconds))
        self.seek_slider.setRange(0, int((seconds or 0) * _SLIDER_STEPS_PER_SECOND))

    def _on_pause(self, paused: bool) -> None:
        icon = QStyle.SP_MediaPlay if paused else QStyle.SP_MediaPause
        self.play_button.setIcon(self.style().standardIcon(icon))

    def _on_volume(self, volume) -> None:
        if volume is not None and not self.volume_slider.isSliderDown():
            self.volume_slider.blockSignals(True)
            self.volume_slider.setValue(round(volume))
            self.volume_slider.blockSignals(False)

    # --- window -----------------------------------------------------------------------
    def toggle_fullscreen(self) -> None:
        if self.isFullScreen():
            self.exit_fullscreen()
        else:
            self.controls.hide()
            self.showFullScreen()

    def exit_fullscreen(self) -> None:
        if self.isFullScreen():
            self.showNormal()
            self.controls.show()

    def stop_watchers(self) -> None:
        """Call after the core service has stopped, so open event streams have ended."""
        for watcher in [self._watcher, *self._old_watchers]:
            if watcher:
                watcher.cancel()
                if not watcher.wait(2000):
                    watcher.terminate()

    def closeEvent(self, event) -> None:
        self._cancel_job()
        self._notifier.stop()
        self.video.shutdown()
        shutil.rmtree(self._subtitle_dir, ignore_errors=True)
        super().closeEvent(event)
