"""A Qt widget with mpv (libmpv) rendering inside it."""
from __future__ import annotations

import locale
import os
import sys
import time
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QWidget


def _add_libmpv_to_path() -> None:
    """python-mpv finds libmpv-2.dll through PATH; add the folder that holds it."""
    candidates: list[Path] = []
    if os.environ.get("HEBSUB_MPV_DIR"):
        candidates.append(Path(os.environ["HEBSUB_MPV_DIR"]))
    candidates.append(Path(sys.executable).resolve().parent)  # packaged build: next to the exe
    for parent in Path(__file__).resolve().parents:  # development checkout: <repo>/vendor/mpv
        candidates.append(parent / "vendor" / "mpv")
    for directory in candidates:
        if (directory / "libmpv-2.dll").is_file():
            os.environ["PATH"] = str(directory) + os.pathsep + os.environ.get("PATH", "")
            return


_add_libmpv_to_path()
import mpv  # noqa: E402  (must come after the PATH change)


CURSOR_HIDE_MS = 2000

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _ENUM_PROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _child_windows(parent: int) -> list[int]:
        found: list[int] = []
        callback = _ENUM_PROC(lambda handle, _param: found.append(handle) or True)
        ctypes.windll.user32.EnumChildWindows(wintypes.HWND(parent), callback, 0)
        return found


SUBTITLE_SIZES = {"small": 0.75, "medium": 1.0, "large": 1.35}
VIDEO_FILL_MODES = {"fit": "Fit (show everything)", "fill": "Fill screen (crop edges)", "stretch": "Stretch to screen"}


class MpvWidget(QWidget):
    """Video surface. mpv's callbacks run on mpv's own thread, so every change is
    passed on as a Qt signal, which Qt delivers on the GUI thread."""

    time_changed = Signal(object)  # seconds, or None when nothing is loaded
    duration_changed = Signal(object)
    pause_changed = Signal(bool)
    volume_changed = Signal(object)
    file_loaded = Signal()
    double_clicked = Signal()
    right_clicked = Signal()
    wheel_scrolled = Signal(int)  # +1 up, -1 down

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WA_DontCreateNativeAncestors)
        self.setAttribute(Qt.WA_NativeWindow)
        self.setStyleSheet("background: black;")
        self.setMinimumSize(320, 180)

        # Qt changes the numeric locale; libmpv requires the C locale.
        locale.setlocale(locale.LC_NUMERIC, "C")
        self.player = mpv.MPV(
            wid=str(int(self.winId())),
            input_default_bindings=False,  # keys are handled by the Qt window
            input_vo_keyboard=False,
            osc=False,
            drag_and_drop="no",  # drops go to the Qt window, which starts the subtitle job
            keep_open="yes",
            idle="yes",
            hwdec="auto-safe",
            ytdl=False,
            # mpv's own default (300 ms) is shorter than Windows' (500 ms), so slower double
            # clicks were missed.
            input_cursor=False,  # the mouse belongs to the Qt window, like the keys
            window_dragging=False,
        )
        self._file_ready = False
        self._pending_subtitle: tuple[str, str, str] | None = None
        self._subtitle_id: int | None = None
        p = self.player
        p.observe_property("time-pos", lambda _n, v: self.time_changed.emit(v))
        p.observe_property("duration", lambda _n, v: self.duration_changed.emit(v))
        p.observe_property("pause", lambda _n, v: self.pause_changed.emit(bool(v)))
        p.observe_property("volume", lambda _n, v: self.volume_changed.emit(v))
        p.event_callback("file-loaded")(lambda *_: self.file_loaded.emit())
        self.file_loaded.connect(self._on_file_loaded)

        # Mouse input is handled here, by Qt, and never by mpv: see _release_mouse. Having
        # both handle it made one double click arrive twice, which entered full screen and
        # left it again at once.
        self.setMouseTracking(True)
        self._cursor_timer = QTimer(self)
        self._cursor_timer.setSingleShot(True)
        self._cursor_timer.setInterval(CURSOR_HIDE_MS)
        self._cursor_timer.timeout.connect(lambda: self.setCursor(Qt.BlankCursor))
        self._mouse_timer = QTimer(self)
        self._mouse_timer.setInterval(250)
        self._last_double_click = 0.0
        self._mouse_timer.timeout.connect(self._release_mouse)
        self._mouse_timer.start()

    # --- mouse ----------------------------------------------------------------
    def _release_mouse(self) -> None:
        """Make mouse input go to this widget instead of mpv's own video window.

        mpv draws into a child window that it creates inside this widget, and that window
        took the mouse. mpv's handling of it is built for a stand-alone player window
        (it starts "drag the window" on a left click), and double clicks were lost.
        Windows skips a disabled window when it decides where a click goes, so disabling
        mpv's window hands every click to this widget. Drawing is not affected."""
        if sys.platform != "win32":
            self._mouse_timer.stop()
            return
        for handle in _child_windows(int(self.winId())):
            if ctypes.windll.user32.IsWindowEnabled(wintypes.HWND(handle)):
                ctypes.windll.user32.EnableWindow(wintypes.HWND(handle), False)

    def mouseDoubleClickEvent(self, event) -> None:
        # One double click must count once, whatever the mouse driver or Qt sends.
        now = time.monotonic()
        if event.button() == Qt.LeftButton and now - self._last_double_click > 0.3:
            self._last_double_click = now
            self.double_clicked.emit()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.RightButton:
            self.right_clicked.emit()

    def wheelEvent(self, event) -> None:
        delta = event.angleDelta().y()
        if delta:
            self.wheel_scrolled.emit(1 if delta > 0 else -1)

    def mouseMoveEvent(self, event) -> None:
        # Show the pointer while it moves and hide it again when it rests on the video.
        self.unsetCursor()
        self._cursor_timer.start()

    def leaveEvent(self, event) -> None:
        self._cursor_timer.stop()
        self.unsetCursor()

    # --- playback -------------------------------------------------------------
    def play(self, path: str) -> None:
        self._file_ready = False
        self._pending_subtitle = None
        self._subtitle_id = None
        self.player.pause = False
        self.player.play(path)

    def toggle_pause(self) -> None:
        self.player.pause = not self.player.pause

    def seek_relative(self, seconds: float) -> None:
        if self.player.duration is not None:
            self.player.seek(seconds, reference="relative")
            self.player.command("show-progress")

    def seek_to(self, seconds: float) -> None:
        if self.player.duration is not None:
            self.player.seek(seconds, reference="absolute")

    def set_volume(self, value: float) -> None:
        self.player.volume = max(0.0, min(100.0, float(value)))

    def change_volume(self, delta: float) -> None:
        self.set_volume((self.player.volume or 0.0) + delta)
        self.show_text(f"Volume: {round(self.player.volume)}%")

    def toggle_mute(self) -> None:
        self.player.mute = not self.player.mute
        self.show_text("Muted" if self.player.mute else "Sound on")

    # --- subtitles ------------------------------------------------------------
    def _on_file_loaded(self) -> None:
        self._file_ready = True
        if self._pending_subtitle:
            pending, self._pending_subtitle = self._pending_subtitle, None
            self.load_subtitle(*pending)

    def load_subtitle(self, path: str, lang: str, title: str) -> None:
        """Show this subtitle file, replacing the one loaded earlier by this method.
        Playback is not interrupted. If the video is still opening, it is applied once loaded."""
        if not self._file_ready:
            self._pending_subtitle = (path, lang, title)
            return
        previous = self._subtitle_id
        self.player.sub_add(path, "select", title, lang)
        self._subtitle_id = self.player.sid if isinstance(self.player.sid, int) else None
        if previous is not None and previous != self._subtitle_id:
            try:
                self.player.sub_remove(previous)
            except Exception:
                pass  # the old track is already gone

    def change_sub_delay(self, delta: float | None) -> None:
        """Shift subtitle timing; ``None`` resets it to zero."""
        new = 0.0 if delta is None else round((self.player.sub_delay or 0.0) + delta, 3)
        self.player.sub_delay = new
        self.show_text(f"Subtitle delay: {new:+.1f} s")

    # --- view -----------------------------------------------------------------
    def set_subtitle_size(self, size: str) -> None:
        self.player.sub_scale = SUBTITLE_SIZES.get(size, 1.0)

    def set_video_fill(self, mode: str) -> None:
        """"fit": whole picture, black bars where the shapes differ. "fill": enlarge until
        the window is full, cutting off the edges. "stretch": distort to the window's shape."""
        self.player.keepaspect = mode != "stretch"
        self.player.panscan = 1.0 if mode == "fill" else 0.0

    # --- misc -----------------------------------------------------------------
    def show_text(self, text: str, seconds: float = 2.0) -> None:
        self.player.show_text(text, int(seconds * 1000))

    def shutdown(self) -> None:
        self.player.terminate()
