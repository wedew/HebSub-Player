"""Settings screen. Values are sent to the core service, which stores them in the user's
config folder (%APPDATA%\\HebSubPlayer). Saved keys are never sent back to the player."""
from __future__ import annotations

from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMessageBox, QPushButton, QSpinBox, QTabWidget, QVBoxLayout, QWidget,
)

from .core_client import CoreClient

WHISPER_MODELS = ["tiny", "base", "small", "medium", "large-v3-turbo", "large-v3"]

# Where each service's API key is created.
KEY_LINKS = {
    "opensubtitles_api_key": "https://www.opensubtitles.com/he/consumers",
    "tmdb_api_key": "https://www.themoviedb.org/settings/api",
    "gemini_api_key": "https://aistudio.google.com/api-keys",
}


def lan_summary(lan: dict) -> str:
    """What a person needs to connect a TV, or why they cannot yet."""
    if not lan.get("enabled"):
        return "Off. Nothing outside this PC can reach HebSub Player."
    if not lan.get("listening"):
        return "Turned on, but not active yet: restart HebSub Player to open the network port."
    addresses = lan.get("addresses") or ["<this PC's address>"]
    where = " or ".join(f"http://{address}:{lan.get('port')}" for address in addresses[:2])
    return f"Active. On the TV enter the address {where} and the pairing code {lan.get('pairing_code')}."


def collect_changes(secrets: dict[str, str], plain: dict) -> dict:
    """What to send to the service: every plain value, and only the secrets the user typed.
    An empty secret field means "keep the saved one"."""
    changes = dict(plain)
    changes.update({name: value.strip() for name, value in secrets.items() if value.strip()})
    return changes


class SettingsDialog(QDialog):
    def __init__(self, client: CoreClient, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.setMinimumWidth(520)
        self._client = client
        try:
            current = client.get_settings()
        except Exception as exc:
            current = {}
            QMessageBox.warning(self, "Settings", f"Could not read the current settings.\n\n{exc}")

        self._secrets: dict[str, QLineEdit] = {}

        def secret(name: str) -> QLineEdit:
            field = QLineEdit(self)
            field.setEchoMode(QLineEdit.Password)
            field.setPlaceholderText("Saved. Leave empty to keep it." if current.get(f"{name}_set") else "Not set")
            self._secrets[name] = field
            return field

        outer = QVBoxLayout(self)
        tabs = QTabWidget(self)
        outer.addWidget(tabs)
        services = QWidget(self)
        layout = QVBoxLayout(services)
        tabs.addTab(services, "Subtitles and translation")

        subs = QGroupBox("OpenSubtitles (subtitle downloads)", self)
        form = QFormLayout(subs)
        form.addRow("API key", secret("opensubtitles_api_key"))
        form.addRow("", self._key_link("opensubtitles_api_key"))
        self._os_user = QLineEdit(current.get("opensubtitles_username", ""), self)
        form.addRow("Username (optional)", self._os_user)
        form.addRow("Password (optional)", secret("opensubtitles_password"))
        form.addRow(self._note("Without a username, OpenSubtitles allows 5 downloads a day. "
                               "The key is created under API consumers."))
        layout.addWidget(subs)

        tmdb = QGroupBox("TMDB (cast list for correct Hebrew gender)", self)
        form = QFormLayout(tmdb)
        form.addRow("API key", secret("tmdb_api_key"))
        form.addRow("", self._key_link("tmdb_api_key"))
        form.addRow(self._note("This product uses the TMDB API but is not endorsed or certified by TMDB."))
        layout.addWidget(tmdb)

        gemini = QGroupBox("Gemini (translation to Hebrew)", self)
        form = QFormLayout(gemini)
        form.addRow("API key", secret("gemini_api_key"))
        form.addRow("", self._key_link("gemini_api_key"))
        self._gemini_model = QLineEdit(current.get("gemini_model", ""), self)
        form.addRow("Model", self._gemini_model)
        self._gemini_fallback = QLineEdit(current.get("gemini_fallback_model", ""), self)
        form.addRow("Fallback model", self._gemini_fallback)
        form.addRow(self._note("The fallback model takes over when the main model's daily quota runs out. "
                               "The free tier allows only about 20 requests a day per model; "
                               "an episode needs about 30."))
        self._daily_requests = self._limit_box(current.get("gemini_daily_requests", 0))
        form.addRow("Requests a day", self._daily_requests)
        self._fallback_daily_requests = self._limit_box(current.get("gemini_fallback_daily_requests", 0))
        form.addRow("Fallback requests a day", self._fallback_daily_requests)
        try:
            usage = client.get_usage().get("text", "")
        except Exception:
            usage = ""
        form.addRow(self._note(
            (f"{usage} " if usage else "") +
            "This is an estimate: Gemini does not report what is left of a key's quota, so HebSub Player "
            "counts its own requests. The daily limits are on the rate limit page of Google AI Studio; "
            "left on Automatic, a limit is learned the first time the quota runs out."))
        layout.addWidget(gemini)

        whisper = QGroupBox("When no subtitle can be found", self)
        form = QFormLayout(whisper)
        self._whisper_enabled = QCheckBox("Write subtitles from the audio (slow; downloads a speech model)", self)
        self._whisper_enabled.setChecked(bool(current.get("whisper_enabled", True)))
        form.addRow(self._whisper_enabled)
        self._whisper_model = QComboBox(self)
        self._whisper_model.setEditable(True)
        self._whisper_model.addItems(WHISPER_MODELS)
        self._whisper_model.setCurrentText(current.get("whisper_model", "small"))
        form.addRow("Speech model", self._whisper_model)
        layout.addWidget(whisper)

        self._save_next_to_video = QCheckBox(
            "Save the finished Hebrew subtitle as an .srt file next to the video", self)
        self._save_next_to_video.setChecked(bool(current.get("save_next_to_video", True)))
        layout.addWidget(self._save_next_to_video)
        layout.addStretch(1)

        sharing = QWidget(self)
        layout = QVBoxLayout(sharing)
        tabs.addTab(sharing, "TV and network")

        library = QGroupBox("Library folders (what a paired TV may play)", self)
        row = QHBoxLayout(library)
        self._folders = QListWidget(self)
        self._folders.setMaximumHeight(90)
        self._folders.addItems(current.get("library_folders", []))
        row.addWidget(self._folders, 1)
        buttons_column = QVBoxLayout()
        add_folder = QPushButton("Add folder...", self)
        add_folder.clicked.connect(self._add_folder)
        remove_folder = QPushButton("Remove", self)
        remove_folder.clicked.connect(lambda: self._folders.takeItem(self._folders.currentRow()))
        buttons_column.addWidget(add_folder)
        buttons_column.addWidget(remove_folder)
        buttons_column.addStretch(1)
        row.addLayout(buttons_column)
        layout.addWidget(library)

        try:
            lan = client.get_lan()
        except Exception:
            lan = {}
        network = QGroupBox("Network access (for a TV on your home network)", self)
        form = QFormLayout(network)
        self._lan_enabled = QCheckBox("Let paired devices on my network use HebSub Player", self)
        self._lan_enabled.setChecked(bool(current.get("lan_enabled", False)))
        form.addRow(self._lan_enabled)
        self._lan_port = QSpinBox(self)
        self._lan_port.setRange(1024, 65535)
        self._lan_port.setValue(int(current.get("lan_port", 8765)))
        form.addRow("Port", self._lan_port)
        form.addRow(self._note(lan_summary(lan)))
        form.addRow(self._note("Changes here take effect the next time HebSub Player starts. Windows may ask "
                               "to allow network access; allow it for private networks only. Paired devices "
                               "can play videos from your library folders; they cannot see your API keys."))
        self._devices = QListWidget(self)
        self._devices.setMaximumHeight(70)
        for device in lan.get("devices", []):
            item = QListWidgetItem(device["name"], self._devices)
            item.setData(256, device["id"])  # Qt.UserRole
        forget = QPushButton("Remove selected device", self)
        forget.clicked.connect(self._forget_device)
        row = QHBoxLayout()
        row.addWidget(self._devices, 1)
        row.addWidget(forget)
        form.addRow("Paired devices", row)
        layout.addWidget(network)
        layout.addStretch(1)

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel, self)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        outer.addWidget(buttons)

    def _key_link(self, name: str) -> QLabel:
        """A clickable link, opened in the browser, to the page where the key is created."""
        url = KEY_LINKS[name]
        label = QLabel(f'<a href="{url}">Create an API key</a>', self)
        label.setOpenExternalLinks(True)
        label.setToolTip(url)
        return label

    def _limit_box(self, value) -> QSpinBox:
        """Requests a day a Gemini model allows; 0 is shown as "Automatic"."""
        box = QSpinBox(self)
        box.setRange(0, 1_000_000)
        box.setSpecialValueText("Automatic")
        box.setValue(int(value or 0))
        return box

    def _note(self, text: str) -> QLabel:
        label = QLabel(text, self)
        label.setWordWrap(True)
        label.setStyleSheet("color: gray;")
        return label

    def _add_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Add a library folder")
        existing = [self._folders.item(i).text() for i in range(self._folders.count())]
        if folder and folder not in existing:
            self._folders.addItem(folder)

    def _forget_device(self) -> None:
        item = self._devices.currentItem()
        if item is None:
            return
        try:
            self._client.forget_device(item.data(256))
        except Exception as exc:
            QMessageBox.warning(self, "Settings", f"Could not remove the device.\n\n{exc}")
            return
        self._devices.takeItem(self._devices.row(item))

    def _save(self) -> None:
        changes = collect_changes(
            {name: field.text() for name, field in self._secrets.items()},
            {
                "opensubtitles_username": self._os_user.text().strip(),
                "gemini_model": self._gemini_model.text().strip() or "gemini-3.8-flash",
                "gemini_fallback_model": self._gemini_fallback.text().strip(),
                "gemini_daily_requests": self._daily_requests.value(),
                "gemini_fallback_daily_requests": self._fallback_daily_requests.value(),
                "whisper_enabled": self._whisper_enabled.isChecked(),
                "whisper_model": self._whisper_model.currentText().strip() or "small",
                "save_next_to_video": self._save_next_to_video.isChecked(),
                "lan_enabled": self._lan_enabled.isChecked(),
                "lan_port": self._lan_port.value(),
                "library_folders": [self._folders.item(i).text() for i in range(self._folders.count())],
            },
        )
        try:
            self._client.put_settings(changes)
        except Exception as exc:
            QMessageBox.critical(self, "Settings", f"Could not save the settings.\n\n{exc}")
            return
        self.accept()
