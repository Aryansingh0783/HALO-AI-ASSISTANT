"""The settings window. Only the user can change settings; Halo has no tool for it."""

from collections.abc import Callable
from contextlib import suppress
from pathlib import Path, PureWindowsPath
from threading import Event, Thread
from typing import Any

from PySide6.QtCore import Qt, Signal, Slot
from PySide6.QtGui import QShowEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from halo import credentials, preferences
from halo.actions import win32
from halo.actions.apps import AppList
from halo.actions.windows import WindowsBackend
from halo.audio.devices import AudioDevice, AudioDeviceError, devices_in_use, list_devices
from halo.audio.interfaces import SpeechError
from halo.audio.mic_test import run_mic_test
from halo.audio.voicestudio import list_voices
from halo.config import Settings
from halo.ui.theme import visible

MODELS = ("claude-opus-5-6", "claude-sonnet-5-6", "claude-haiku-5-5", "claude-fable-5-2")
LOCAL_MODELS = ("qwen3:8b", "qwen3:4b")
_PROVIDERS = {"On this PC, with Ollama (free)": "ollama", "Claude, over the internet": "anthropic"}
# Set up on the Connections page, and only listed here while one of them is in use.
_OTHER_PROVIDERS = {
    "local_server": "Another server on this PC",
    "openai": "OpenAI, over the internet",
    "compatible": "Compatible service, over the internet",
}
# The value is the voice, and after a slash the id of one that the user made in VoiceStudio.
_VOICES = {
    "Lewis (British)": "lewis",
    "George (British)": "george",
    "Fable (British)": "fable",
    "Daniel (British)": "daniel",
    "VoiceStudio: British man": "voicestudio/",
    "Off, show text only": "off",
}
_DESTINATIONS = {
    "ollama": "the AI model on this PC, and do not leave it",
    "anthropic": "Anthropic over the internet",
    "local_server": "the AI server on this PC",
    "openai": "OpenAI over the internet",
    "compatible": "the service you entered in Connections, over the internet",
}
_FIXED = "Set in the environment or .env, so it cannot be changed here."
_PRIVACY = (
    "Speech is recognised on this PC. While the microphone is on, the last 5 seconds are kept in "
    "memory, and used only when you hold the talk key.\n\n"
    "Your requests, and what the tools return, go to {destination}. That can include window "
    "titles, file names in the folders below, and clipboard text you approve.\n\n"
    "Every action and the request behind it are logged on this PC in:\n{path}"
)


def device_names(devices: list[AudioDevice], channels: str) -> list[str]:
    # Windows lists each device once per interface, and only these names are complete.
    return [d.name for d in devices if d.host_api == "Windows WASAPI" and getattr(d, channels)]


# Each window with its thread. A window must not be destroyed on another thread, which happens if
# the thread is the last to let go of it, so it is kept here until the thread has ended.
_kept: list[tuple[QDialog, Thread]] = []


def _start(window: QDialog, thread: Thread) -> None:
    _kept[:] = [(kept, its) for kept, its in _kept if its.is_alive()]
    _kept.append((window, thread))
    thread.start()


class SettingsDialog(QDialog):
    """Emits `saved` after something changed."""

    saved = Signal()
    _level = Signal(int)
    _test_ready = Signal()
    _test_done = Signal(str)
    _voices_found = Signal(object)
    _apps_found = Signal(object)

    def __init__(self, *, key_is_fixed: bool = False) -> None:
        super().__init__(None, Qt.WindowType.Dialog | Qt.WindowType.WindowStaysOnTopHint)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle("Halo settings")
        self.resize(560, 480)
        self._settings = Settings()
        self._fixed = preferences.fixed_by_environment()
        if key_is_fixed:
            self._fixed.add("ANTHROPIC_API_KEY")
        self._test_cancelled = Event()
        try:
            with devices_in_use():
                self._devices, problem = list_devices(), ""
        except AudioDeviceError as exc:
            self._devices, problem = [], str(exc)

        tabs = QTabWidget()
        tabs.addTab(self._build_model_tab(), "Model")
        tabs.addTab(self._build_voice_tab(), "Voice")
        tabs.addTab(self._build_apps_tab(), "Apps")
        tabs.addTab(self._build_privacy_tab(), "Privacy")
        self.message = QLabel()
        self.message.setWordWrap(True)
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        self.message.setStyleSheet("color: #d03b3b;")
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        self.buttons.accepted.connect(self._save)
        self.buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(tabs)
        layout.addWidget(self.message)
        layout.addWidget(self.buttons)
        self._show_message(problem)

        queued = Qt.ConnectionType.QueuedConnection
        self._level.connect(self.level.setValue, queued)
        self._test_ready.connect(self._on_test_ready, queued)
        self._test_done.connect(self._on_test_done, queued)
        self._voices_found.connect(self._add_voices, queued)
        self._apps_found.connect(self._show_apps, queued)
        _start(self, Thread(target=self._look_around, name="settings", daemon=True))
        self.finished.connect(self._test_cancelled.set)

    def _lock_if_fixed(self, field: str, *widgets: QWidget) -> None:
        if field in self._fixed:
            for widget in widgets:
                widget.setEnabled(False)
                widget.setToolTip(_FIXED)

    def _build_model_tab(self) -> QWidget:
        self.provider = QComboBox()
        for label, value in _PROVIDERS.items():
            self.provider.addItem(label, value)
        if other := _OTHER_PROVIDERS.get(self._settings.llm_provider):
            self.provider.addItem(other, self._settings.llm_provider)
        self.provider.setCurrentIndex(self.provider.findData(self._settings.llm_provider))
        self.provider.currentIndexChanged.connect(self._on_provider_changed)
        self.local_model = QComboBox()
        self.local_model.setEditable(True)
        self.local_model.addItems(list(dict.fromkeys([self._settings.ollama_model, *LOCAL_MODELS])))
        self.keep = QSpinBox()
        self.keep.setRange(1, 1440)
        self.keep.setSuffix(" min")
        self.keep.setToolTip("Until then the model occupies graphics memory, but answers at once.")
        self.keep.setValue(self._settings.ollama_keep_minutes)
        self.model = QComboBox()
        self.model.setEditable(True)
        self.model.addItems(list(dict.fromkeys([self._settings.llm_model, *MODELS])))
        self.key = QLineEdit()
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        self.key_status = QLabel()
        self.key_status.setWordWrap(True)
        self.remove_key = QPushButton("Remove the saved key")
        self.remove_key.setAutoDefault(False)
        self.remove_key.clicked.connect(self._remove_key)
        self._lock_if_fixed("llm_provider", self.provider)
        self._lock_if_fixed("ollama_model", self.local_model)
        self._lock_if_fixed("ollama_keep_minutes", self.keep)
        self._lock_if_fixed("llm_model", self.model)
        self._lock_if_fixed("ANTHROPIC_API_KEY", self.key)
        self._show_key_status()
        page = QWidget()
        self._model_form = form = QFormLayout(page)
        form.addRow("AI", self.provider)
        form.addRow("Model in Ollama", self.local_model)
        form.addRow("Keep it loaded for", self.keep)
        form.addRow("Claude model", self.model)
        form.addRow("New Anthropic API key", self.key)
        form.addRow("", self.key_status)
        form.addRow("", self.remove_key)
        self._show_provider_rows()
        return page

    @Slot()
    def _on_provider_changed(self) -> None:
        self._show_provider_rows()
        self._show_privacy()

    def _show_provider_rows(self) -> None:
        provider = self.provider.currentData()
        self._model_form.setRowVisible(self.local_model, provider == "ollama")
        self._model_form.setRowVisible(self.keep, provider == "ollama")
        # A saved key can be removed whichever AI is chosen.
        self._model_form.setRowVisible(self.model, provider == "anthropic")
        self._model_form.setRowVisible(self.key, provider == "anthropic")

    def _show_privacy(self) -> None:
        self.privacy.setText(
            _PRIVACY.format(
                destination=_DESTINATIONS[self.provider.currentData()],
                path=self._settings.audit_path,
            )
        )

    def _show_key_status(self) -> None:
        try:
            saved = credentials.load_api_key() is not None
            status = (
                "A key is saved in Windows Credential Manager." if saved else "No key is saved."
            )
        except credentials.CredentialError as exc:
            saved, status = False, str(exc)
        if "ANTHROPIC_API_KEY" in self._fixed:
            status += " The key set in the environment or .env is used."
        self.key_status.setText(status)
        self.remove_key.setEnabled(saved)

    def _build_voice_tab(self) -> QWidget:
        self.microphone = self._device_box(self._settings.input_device, "input_channels")
        self.speaker = self._device_box(self._settings.output_device, "output_channels")
        self.voice = QComboBox()
        for label, value in _VOICES.items():
            self.voice.addItem(label, value)
        current: str = self._settings.voice
        if current == "voicestudio":
            own = self._settings.voicestudio_voice
            current = f"voicestudio/{own}"
            if own:
                self.voice.insertItem(0, f"VoiceStudio: {own}", current)
        self.voice.setCurrentIndex(self.voice.findData(current))
        self._lock_if_fixed("input_device", self.microphone)
        self._lock_if_fixed("output_device", self.speaker)
        self._lock_if_fixed("voice", self.voice)
        self._lock_if_fixed("voicestudio_voice", self.voice)
        self.test = QPushButton("Test the microphone")
        self.test.setAutoDefault(False)
        self.test.clicked.connect(self._start_test)
        self.level = QProgressBar()
        self.level.setFormat("Level %v%")
        self.test_result = QLabel("Records one sentence, and shows what Halo understood.")
        self.test_result.setWordWrap(True)
        self.test_result.setTextFormat(Qt.TextFormat.PlainText)
        page = QWidget()
        form = QFormLayout(page)
        form.addRow("Microphone", self.microphone)
        form.addRow("Speaker", self.speaker)
        form.addRow("Voice", self.voice)
        form.addRow("Talk key", QLabel(self._settings.ptt_key.capitalize()))
        form.addRow(self.test)
        form.addRow(self.level)
        form.addRow(self.test_result)
        return page

    def _device_box(self, current: int | str | None, channels: str) -> QComboBox:
        box = QComboBox()
        box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        box.setMinimumContentsLength(30)
        box.addItem("Windows default", None)
        for name in dict.fromkeys(device_names(self._devices, channels)):
            box.addItem(name, name)
        if box.findData(current) < 0:
            box.addItem(f"Device {current}" if isinstance(current, int) else str(current), current)
        box.setCurrentIndex(box.findData(current))
        return box

    def _build_apps_tab(self) -> QWidget:
        self.apps = QTableWidget(0, 2)
        self.apps.setHorizontalHeaderLabels(["Name you say", "Program"])
        self.apps.verticalHeader().hide()
        self.apps.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.apps.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        for name, path in self._settings.allowed_apps.items():
            self._add_app_row(name, path)
        add = QPushButton("Add a program...")
        add.clicked.connect(self._choose_app)
        remove = QPushButton("Remove")
        remove.clicked.connect(self._remove_apps)
        self._lock_if_fixed("allowed_apps", self.apps, add, remove)
        page = self._page_with_list(
            "Other programs, or other names for them:", self.apps, add, remove
        )
        self.found = QListWidget()
        self.found.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.found_label = QLabel("Looking for the apps on this PC...")
        self.found_label.setWordWrap(True)
        layout = page.layout()
        if isinstance(layout, QVBoxLayout):
            layout.insertWidget(0, self.found_label)
            layout.insertWidget(1, self.found, 2)
        return page

    def _look_around(self) -> None:
        """Find the apps and voices without holding up the window."""
        apps = AppList(WindowsBackend(), {}).names()
        voices = list_voices(self._settings.voicestudio_url)
        # The window may be gone by now.
        with suppress(RuntimeError):
            self._apps_found.emit(apps)
            self._voices_found.emit(voices)

    @Slot(object)
    def _show_apps(self, names: list[str]) -> None:
        self.found.addItems(names)
        self.found_label.setText(
            f"Halo found {len(names)} apps on this PC. It opens them without asking, and asks "
            "before it closes one."
            if names
            else "The apps on this PC could not be listed."
        )

    @Slot(object)
    def _add_voices(self, voices: dict[str, str]) -> None:
        first = self.voice.findData("voicestudio/") + 1
        for place, (identity, name) in enumerate(voices.items(), start=first):
            value = f"voicestudio/{identity}"
            if (index := self.voice.findData(value)) >= 0:
                self.voice.setItemText(index, f"VoiceStudio: {name}")
            else:
                self.voice.insertItem(place, f"VoiceStudio: {name}", value)

    def _build_privacy_tab(self) -> QWidget:
        self.listen = QCheckBox("Keep the microphone ready for the talk key")
        self.listen.setChecked(self._settings.microphone)
        self._lock_if_fixed("microphone", self.listen)
        self.folders = QListWidget()
        self.folders.addItems([str(folder) for folder in self._settings.file_roots])
        add = QPushButton("Add a folder...")
        add.clicked.connect(self._choose_folder)
        remove = QPushButton("Remove")
        remove.clicked.connect(self._remove_folder)
        self._lock_if_fixed("file_roots", self.folders, add, remove)
        page = self._page_with_list(
            f"Folders whose files Halo may use, besides {self._settings.workspace_dir}:",
            self.folders,
            add,
            remove,
        )
        layout = page.layout()
        if isinstance(layout, QVBoxLayout):
            self.privacy = QLabel()
            self.privacy.setWordWrap(True)
            self.privacy.setTextFormat(Qt.TextFormat.PlainText)
            self._show_privacy()
            layout.insertWidget(0, self.listen)
            layout.insertWidget(1, self.privacy)
        return page

    @staticmethod
    def _page_with_list(text: str, view: QWidget, *buttons: QPushButton) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        heading = QLabel(text)
        heading.setWordWrap(True)
        row = QHBoxLayout()
        for button in buttons:
            button.setAutoDefault(False)
            row.addWidget(button)
        row.addStretch()
        layout.addWidget(heading)
        layout.addWidget(view, 1)
        layout.addLayout(row)
        return page

    def _add_app_row(self, name: str, path: str) -> None:
        row = self.apps.rowCount()
        self.apps.insertRow(row)
        self.apps.setItem(row, 0, QTableWidgetItem(name))
        program = QTableWidgetItem(path)
        program.setFlags(program.flags() & ~Qt.ItemFlag.ItemIsEditable)
        self.apps.setItem(row, 1, program)

    def _choose_app(self) -> None:
        chooser = QFileDialog(self, "Choose a program", "", "Programs (*.exe)")
        chooser.setFileMode(QFileDialog.FileMode.ExistingFile)
        self._open_chooser(chooser, self._add_app)

    def _add_app(self, path: str) -> None:
        self._add_app_row(PureWindowsPath(path).stem.lower(), str(PureWindowsPath(path)))

    @staticmethod
    def _open_chooser(chooser: QFileDialog, chosen: Callable[[str], None]) -> None:
        """Blocks only the settings window, so that the approval card and Stop still work."""
        chooser.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        chooser.fileSelected.connect(chosen)
        chooser.open()

    def _remove_apps(self) -> None:
        for row in sorted({index.row() for index in self.apps.selectedIndexes()}, reverse=True):
            self.apps.removeRow(row)

    def _choose_folder(self) -> None:
        chooser = QFileDialog(self, "Choose a folder")
        chooser.setFileMode(QFileDialog.FileMode.Directory)
        chooser.setOption(QFileDialog.Option.ShowDirsOnly)
        self._open_chooser(chooser, self._add_folder)

    def _add_folder(self, path: str) -> None:
        self.folders.addItem(str(Path(path)))

    def _remove_folder(self) -> None:
        for item in self.folders.selectedItems():
            self.folders.takeItem(self.folders.row(item))

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802
        super().showEvent(event)
        win32.mark_as_halo(int(self.winId()))

    def _show_message(self, text: str) -> None:
        self.message.setText(text)
        self.message.setVisible(bool(text))

    def _remove_key(self) -> None:
        try:
            credentials.delete_api_key()
        except credentials.CredentialError as exc:
            self._show_message(str(exc))
            return
        self._show_key_status()
        self.saved.emit()

    def _values(self) -> dict[str, Any]:
        """Raises ValueError if two programs have the same name."""
        apps: dict[str, str] = {}
        for row in range(self.apps.rowCount()):
            cells = [self.apps.item(row, column) for column in (0, 1)]
            name, path = (cell.text() if cell else "" for cell in cells)
            if name in apps:
                raise ValueError(f'Two programs are called "{name}".')
            apps[name] = path
        voice, _, own = str(self.voice.currentData()).partition("/")
        provider = self.provider.currentData()
        # A mistake in a hidden field could not be found.
        model: dict[str, Any] = {}
        if provider == "ollama":
            model = {
                "local_kind": provider,
                "ollama_model": self.local_model.currentText().strip(),
                "ollama_keep_minutes": self.keep.value(),
            }
        elif provider == "anthropic":
            model = {"llm_model": self.model.currentText().strip()}
        return {
            "llm_provider": provider,
            **model,
            "input_device": self.microphone.currentData(),
            "output_device": self.speaker.currentData(),
            "voice": voice,
            "voicestudio_voice": (
                own if voice == "voicestudio" else self._settings.voicestudio_voice
            ),
            "microphone": self.listen.isChecked(),
            "allowed_apps": apps,
            "file_roots": [self.folders.item(row).text() for row in range(self.folders.count())],
        }

    def _save(self) -> None:
        now = self._settings.model_dump(mode="json")
        try:
            changes = {
                name: value
                for name, value in self._values().items()
                if name not in self._fixed and value != now[name]
            }
            # The key comes before the file, because Credential Manager is likelier to refuse.
            preferences.check(changes)
            if self.key.text():
                credentials.save_api_key(self.key.text())
            if changes:
                preferences.save(changes)
        except (ValueError, OSError) as exc:
            self._show_message(f"Not saved. {preferences.summarize(exc)}")
            return
        if changes or self.key.text():
            self.saved.emit()
        self.accept()

    def _start_test(self) -> None:
        self.test.setEnabled(False)
        self.test_result.setText("Loading speech recognition...")
        settings = self._settings.model_copy(update={"input_device": self.microphone.currentData()})
        _start(self, Thread(target=self._run_test, args=[settings], name="mic test", daemon=True))

    def _run_test(self, settings: Settings) -> None:
        def report(signal: Callable[..., None], *values: object) -> None:
            # The window is destroyed when it closes, while this thread may still run.
            if not self._test_cancelled.is_set():
                with suppress(RuntimeError):
                    signal(*values)

        try:
            result = str(
                run_mic_test(
                    settings,
                    on_ready=lambda: report(self._test_ready.emit),
                    on_level=lambda level: report(self._level.emit, level),
                    cancelled=self._test_cancelled.is_set,
                )
            )
        except (AudioDeviceError, SpeechError) as exc:
            result = str(exc)
        except Exception as exc:
            result = f"The test failed ({type(exc).__name__})."
        report(self._test_done.emit, result)

    @Slot()
    def _on_test_ready(self) -> None:
        self.test_result.setText("Say something, then pause.")

    @Slot(str)
    def _on_test_done(self, result: str) -> None:
        self.level.setValue(0)
        self.test_result.setText(visible(result))
        self.test.setEnabled(True)
