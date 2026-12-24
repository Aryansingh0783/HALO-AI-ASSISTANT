"""The windows without a screen, joined to a real controller, router, registry and audit log."""

import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from threading import Event

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox, QTableWidgetItem

from halo import config, credentials, preferences
from halo.actions.apps import AppList
from halo.actions.catalog import build_specs
from halo.actions.registry import ActionRegistry
from halo.actions.windows import InstalledApp, WindowsBackend
from halo.audio.devices import AudioDevice, AudioDeviceError
from halo.audio.interfaces import SpeechError
from halo.audio.loop import VoiceLoop
from halo.audio.mic_test import MicTestResult
from halo.audio.silent import NoMicrophone
from halo.audio.vad import UtteranceSegmenter
from halo.brain.fast_path import Assistant
from halo.brain.mock import DemoLLM
from halo.brain.router import LLMRouter
from halo.config import Settings
from halo.controller import HaloState, Line
from halo.safety import approval
from halo.safety.approval import ApprovalProvider, CardApprovalProvider
from halo.safety.audit import AuditError, AuditLogger, AuditRecord
from halo.safety.policy import SafetyPolicy
from halo.ui import app as ui_app
from halo.ui import settings_dialog
from halo.ui.app import HaloApp
from halo.ui.overlay import Overlay
from halo.ui.settings_dialog import SettingsDialog
from tests.conftest import FakeBackend, FakeVault, Rows
from tests.voice_fakes import FakeOutput, FakeTTS

pytestmark = pytest.mark.usefixtures("opening_asks")


def pump() -> None:
    # Not QTest.qWait, which keeps other Python threads from running.
    QApplication.processEvents()
    time.sleep(0.005)


class HeldOutput(FakeOutput):
    """Keeps speaking until it is cancelled, if `hold` is set."""

    hold = False

    def drain(self, cancelled: Event) -> None:
        if self.hold:
            assert cancelled.wait(5)


class Rig:
    def __init__(self, backend: FakeBackend) -> None:
        self.backend = backend
        self.output = HeldOutput()
        self.opened: list[Settings] = []
        self.router_closes: list[bool] = []
        self.unavailable: dict[str, Exception] = {}
        self.escape: Callable[[], None] = lambda: None
        self.app = HaloApp(self.build_router, Settings())

    def build_router(
        self,
        *,
        settings: Settings,
        approver: ApprovalProvider,
        cancelled: Callable[[], bool],
        on_write: Callable[[AuditRecord], None],
        **_: object,
    ) -> Assistant:
        registry = ActionRegistry(
            build_specs(self.backend, settings, cancelled),
            SafetyPolicy(
                settings.policy_overrides(),
                read_only=settings.read_only,
                full_control=settings.full_control,
            ),
            approver,
            AuditLogger(settings.audit_path, on_write=on_write),
            cancelled,
        )
        return Assistant(
            LLMRouter(DemoLLM(), registry, cancelled),
            registry,
            AppList(self.backend, settings.allowed_apps),
            on_close=lambda: self.router_closes.append(True),
            cancelled=cancelled,
        )

    @contextmanager
    def open_loop(
        self,
        settings: Settings,
        *,
        show: Callable[[str], None],
        on_state: Callable[[HaloState], None],
        on_line: Callable[[Line], None],
    ) -> Iterator[VoiceLoop]:
        self.opened.append(settings)
        if settings.microphone and "microphone" in self.unavailable:
            raise self.unavailable["microphone"]
        if settings.voice != "off" and "voice" in self.unavailable:
            raise self.unavailable["voice"]
        silent = NoMicrophone("The microphone is off.")
        yield VoiceLoop(
            silent,
            self.output,
            UtteranceSegmenter(silent),
            silent,
            FakeTTS(),
            show=show,
            on_state=on_state,
            on_line=on_line,
        )

    @contextmanager
    def monitor(
        self,
        key: str,
        *,
        on_press: Callable[[float], None],
        on_release: Callable[[float], None],
        on_escape: Callable[[], None],
    ) -> Iterator[None]:
        self.escape = on_escape
        yield

    def wait(self, condition: Callable[[], object]) -> None:
        deadline = time.monotonic() + 5
        while not condition():
            assert time.monotonic() < deadline, self.app.overlay.transcript.toPlainText()
            pump()

    def start(self) -> None:
        self.app.start()
        self.wait(lambda: "Ready." in self.said and self.app.controller._conversation)

    @property
    def said(self) -> str:
        return self.app.overlay.transcript.toPlainText()

    @property
    def activity(self) -> str:
        return self.app.overlay.activity.toPlainText()

    def type(self, text: str) -> None:
        self.app.overlay.request.setText(text)
        QTest.keyClick(self.app.overlay.request, Qt.Key.Key_Return)

    def ask_to_open_notepad(self) -> None:
        self.type("open notepad")
        self.wait(self.app.card.isVisible)

    def wait_until_done(self) -> None:
        self.wait(lambda: self.app.controller.state is HaloState.IDLE and "Halo:" in self.said)


@pytest.fixture
def rig(qt: QApplication, backend: FakeBackend, monkeypatch: pytest.MonkeyPatch) -> Iterator[Rig]:
    rig = Rig(backend)
    monkeypatch.setattr(ui_app, "open_loop", rig.open_loop)
    monkeypatch.setattr(ui_app, "HotkeyMonitor", rig.monitor)
    monkeypatch.setattr(settings_dialog, "list_devices", lambda: [])
    yield rig
    if rig.app.controller._thread.is_alive():
        rig.app.shut_down()
        assert not rig.app.controller._thread.is_alive()
    if rig.app._settings_dialog is not None:
        rig.app._settings_dialog.close()
    qt.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qt.processEvents()


def test_an_approved_action_runs_and_is_shown_and_logged(rig: Rig, audit_rows: Rows) -> None:
    rig.start()
    rig.ask_to_open_notepad()
    assert rig.app.overlay.state.text() == "● Awaiting approval"
    assert rig.backend.launched == [] and audit_rows() == []
    rig.app.card._arm()
    QTest.mouseClick(rig.app.card.approve, Qt.MouseButton.LeftButton)
    rig.wait_until_done()
    rig.wait(lambda: "Open app: done" in rig.activity)
    assert len(rig.backend.launched) == 1 and not rig.app.card.isVisible()
    assert [(r["event"], r["approval"]) for r in audit_rows()] == [
        ("intent", "approved"),
        ("ok", "approved"),
    ]


def test_cancel_denies_and_logs(rig: Rig, audit_rows: Rows) -> None:
    rig.start()
    rig.ask_to_open_notepad()
    QTest.mouseClick(rig.app.card.cancel, Qt.MouseButton.LeftButton)
    rig.wait_until_done()
    assert rig.backend.effects == []
    assert [(r["event"], r["approval"]) for r in audit_rows()] == [("denied", "denied")]


def test_no_answer_denies_and_logs(
    rig: Rig, audit_rows: Rows, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert approval.APPROVAL_TIMEOUT_S == 45
    monkeypatch.setattr(ui_app, "CardApprovalProvider", partial(CardApprovalProvider, timeout=0.2))
    rig.start()
    rig.ask_to_open_notepad()
    rig.wait_until_done()
    rig.wait(lambda: not rig.app.card.isVisible())
    assert rig.backend.effects == []
    assert [(r["event"], r["approval"]) for r in audit_rows()] == [("denied", "timed_out")]


@pytest.mark.parametrize("how", ["button", "tray", "escape", "typed"])
def test_every_emergency_stop_ends_a_waiting_approval(rig: Rig, audit_rows: Rows, how: str) -> None:
    rig.start()
    rig.ask_to_open_notepad()
    if how == "button":
        QTest.mouseClick(rig.app.overlay.stop, Qt.MouseButton.LeftButton)
    elif how == "tray":
        rig.app.tray.menu.actions()[1].trigger()
    elif how == "escape":
        rig.escape()
    else:
        rig.type("stop")
    rig.wait(lambda: rig.app.controller.state is HaloState.IDLE and not rig.app.card.isVisible())
    assert rig.backend.effects == []
    assert [r["event"] for r in audit_rows()] == ["denied"]


def test_stop_cancels_speech(rig: Rig) -> None:
    rig.output.hold = True
    rig.start()
    rig.type("what time is it")
    rig.wait(lambda: rig.app.overlay.state.text() == "● Speaking")
    QTest.mouseClick(rig.app.overlay.stop, Qt.MouseButton.LeftButton)
    rig.wait(lambda: rig.app.overlay.state.text() == "● Idle")
    assert all(clip.cancelled.is_set() for clip in rig.output.clips)


def test_stop_ends_typing_midway(
    rig: Rig, audit_rows: Rows, monkeypatch: pytest.MonkeyPatch
) -> None:
    def stop_after_two() -> None:
        if len(rig.backend.typed) == 2:
            rig.escape()

    rig.backend.on_type = stop_after_two
    rig.start()
    rig.type("type hello into notepad")
    rig.wait(rig.app.card.isVisible)
    rig.app.card._arm()
    QTest.mouseClick(rig.app.card.approve, Qt.MouseButton.LeftButton)
    rig.wait(lambda: rig.app.controller.state is HaloState.IDLE)
    assert rig.backend.typed == "he"
    assert audit_rows()[-1]["event"] != "ok"


def test_a_request_while_busy_is_kept_in_the_box(rig: Rig) -> None:
    rig.start()
    rig.ask_to_open_notepad()
    rig.type("yes, approve it")
    assert rig.app.overlay.request.text() == "yes, approve it"
    assert "Halo is busy." in rig.said and rig.app.card.isVisible()
    assert rig.backend.launched == []


@pytest.mark.parametrize(
    ("missing", "used"),
    [
        ({"microphone"}, (False, "lewis")),
        ({"voice"}, (True, "off")),
        ({"microphone", "voice"}, (False, "off")),
    ],
)
def test_it_starts_without_what_is_missing(
    rig: Rig, missing: set[str], used: tuple[bool, str]
) -> None:
    errors = {"microphone": AudioDeviceError("No microphone."), "voice": SpeechError("No voice.")}
    rig.unavailable = {name: errors[name] for name in missing}
    rig.start()
    assert (rig.opened[-1].microphone, rig.opened[-1].voice) == used
    assert all(rig.said.count(str(errors[name])) == 1 for name in missing)
    rig.type("what time is it")
    rig.wait_until_done()


def test_a_missing_key_is_explained_and_can_be_added(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, vault: FakeVault
) -> None:
    real = rig.build_router

    def needs_key(**kwargs: object) -> Assistant:
        if credentials.load_api_key() is None:
            raise ValueError("No Anthropic API key.")
        return real(**kwargs)  # type: ignore[arg-type]

    rig.app._build_router = needs_key
    rig.app.start()
    rig.wait(lambda: "No Anthropic API key." in rig.said)
    assert rig.app.overlay.state.text() == "● Error"
    rig.app.show_settings()
    dialog = rig.app._settings_dialog
    assert dialog is not None
    dialog.key.setText("sk-ant-test")
    dialog._save()
    rig.wait(lambda: "Ready." in rig.said)
    assert vault.passwords and not config.SAVED_PATH.exists()


def test_a_request_after_an_error_starts_again(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    real = AuditLogger.write

    def fail(*_: object) -> None:
        raise AuditError("disk full")

    monkeypatch.setattr(AuditLogger, "write", fail)
    rig.start()
    rig.type("what time is it")
    rig.wait(lambda: "disk full" in rig.said)
    monkeypatch.setattr(AuditLogger, "write", real)
    rig.type("what time is it")
    assert rig.app.overlay.request.text() == "what time is it"
    rig.wait(lambda: rig.said.count("Ready.") == 2 and rig.app.controller._conversation)
    rig.type("what time is it")
    rig.wait_until_done()


def test_an_unrecorded_outcome_does_not_end_the_session(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = AuditLogger.write

    def fail_on_outcome(log: AuditLogger, record: AuditRecord) -> None:
        if record.event == "ok":
            raise AuditError("locked")
        real(log, record)

    monkeypatch.setattr(AuditLogger, "write", fail_on_outcome)
    rig.start()
    rig.type("what time is it")
    rig.wait_until_done()
    assert "Something went wrong" not in rig.said and rig.output.clips


@pytest.mark.parametrize("text", ["{bad", '{"foo": 1}', '{"voice": "mary"}'])
def test_a_damaged_settings_file_is_named_before_and_after_the_start(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, qt: QApplication, text: str
) -> None:
    shown: list[str] = []
    monkeypatch.setattr(ui_app, "QApplication", lambda _: qt)
    monkeypatch.setattr(QMessageBox, "critical", lambda *args: shown.append(args[2]))
    config.SAVED_PATH.write_text(text)
    with pytest.raises(ValueError):
        ui_app.run_ui(rig.build_router)
    assert str(config.SAVED_PATH) in shown[0]
    rig.app.show_settings()
    assert "settings.json" in rig.said and rig.app._settings_dialog is None


def test_the_key_from_the_environment_survives_a_restart(
    qt: QApplication, rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-from-env")
    rig.app._environment_key = Settings().anthropic_api_key
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    rig.start()
    key = rig.opened[-1].anthropic_api_key
    assert key is not None and key.get_secret_value() == "sk-from-env"


def test_quitting_during_an_approval_denies(rig: Rig, audit_rows: Rows) -> None:
    rig.start()
    rig.ask_to_open_notepad()
    rig.app.shut_down()
    assert not rig.app.controller._thread.is_alive()
    assert rig.backend.effects == []
    assert [r["event"] for r in audit_rows()] == ["denied"]


def test_the_tray_shows_the_state_and_toggles_the_window(rig: Rig) -> None:
    rig.start()
    rig.app.tray.menu.actions()[0].trigger()
    assert not rig.app.overlay.isVisible()
    rig.app.tray.menu.actions()[0].trigger()
    assert rig.app.overlay.isVisible()
    rig.app.tray.set_state("acting")
    assert rig.app.tray.icon.toolTip() == "Halo: acting"
    rig.app.overlay.close()
    assert not rig.app.overlay.isVisible() and rig.app.controller._thread.is_alive()


@pytest.mark.parametrize("state", HaloState)
def test_the_overlay_shows_every_state(qt: QApplication, state: HaloState) -> None:
    overlay = Overlay()
    overlay.set_state(state)
    assert overlay.state.text() == f"● {state.capitalize()}"


def test_the_overlay_never_reads_text_as_markup(qt: QApplication) -> None:
    overlay = Overlay()
    overlay.add_message("Halo: <b>bold</b>\u202e")
    assert overlay.transcript.toPlainText() == "Halo: <b>bold</b>⟨U+202E⟩"


MIC = AudioDevice.model_validate(
    {
        "index": 1,
        "name": "USB mic",
        "host_api": "Windows WASAPI",
        "input_channels": 1,
        "output_channels": 0,
        "default_sample_rate": 48_000,
        "is_default_input": True,
        "is_default_output": False,
    }
)


@pytest.fixture
def dialog(qt: QApplication, monkeypatch: pytest.MonkeyPatch) -> Iterator[SettingsDialog]:
    monkeypatch.setattr(settings_dialog, "list_devices", lambda: [MIC])
    dialog = SettingsDialog()
    dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
    yield dialog
    dialog.close()
    dialog.deleteLater()


def test_settings_are_saved(dialog: SettingsDialog) -> None:
    saved: list[bool] = []
    dialog.saved.connect(lambda: saved.append(True))
    dialog.provider.setCurrentIndex(dialog.provider.findData("anthropic"))
    dialog.model.setCurrentText("claude-haiku-5-5")
    dialog.microphone.setCurrentIndex(dialog.microphone.findData("USB mic"))
    dialog.voice.setCurrentIndex(dialog.voice.findData("off"))
    dialog.listen.setChecked(False)
    dialog._add_app_row("Paint", r"C:\x\mspaint.exe")
    dialog.folders.addItem(r"C:\x\docs")
    dialog._save()
    settings = Settings()
    assert saved == [True] and dialog.message.text() == ""
    assert settings.llm_model == "claude-haiku-5-5" and settings.input_device == "USB mic"
    assert settings.voice == "off" and settings.microphone is False
    assert settings.allowed_apps["paint"] == r"C:\x\mspaint.exe"
    assert settings.file_roots == [Path(r"C:\x\docs")]


def test_saving_without_a_change_writes_nothing(dialog: SettingsDialog) -> None:
    saved: list[bool] = []
    dialog.saved.connect(lambda: saved.append(True))
    dialog._save()
    assert saved == [] and not config.SAVED_PATH.exists()


def test_an_invalid_key_saves_nothing_at_all(dialog: SettingsDialog, vault: FakeVault) -> None:
    dialog.voice.setCurrentIndex(dialog.voice.findData("off"))
    dialog.key.setText("two words")
    dialog._save()
    assert dialog.message.text().startswith("Not saved.")
    assert vault.passwords == {} and not config.SAVED_PATH.exists()


def test_a_refused_key_saves_nothing_at_all(
    dialog: SettingsDialog, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(_: str) -> None:
        raise credentials.CredentialError("Refused.")

    monkeypatch.setattr(credentials, "save_api_key", refuse)
    dialog.voice.setCurrentIndex(dialog.voice.findData("off"))
    dialog.key.setText("sk-ant-test")
    dialog._save()
    assert dialog.message.text() == "Not saved. Refused." and not config.SAVED_PATH.exists()


def test_a_model_is_required(dialog: SettingsDialog) -> None:
    dialog.provider.setCurrentIndex(dialog.provider.findData("anthropic"))
    dialog.local_model.setCurrentText("hidden:cloud")
    dialog.model.setCurrentText(" ")
    dialog._save()
    assert "llm_model" in dialog.message.text() and not config.SAVED_PATH.exists()


@pytest.mark.parametrize("folder", [True, False])
def test_choosing_a_file_blocks_only_the_settings_window(
    dialog: SettingsDialog, folder: bool
) -> None:
    (dialog._choose_folder if folder else dialog._choose_app)()
    (chooser,) = dialog.findChildren(QFileDialog)
    assert chooser.windowModality() is Qt.WindowModality.WindowModal
    chooser.fileSelected.emit("C:/x/Some App.exe")
    chooser.close()
    if folder:
        assert dialog.folders.item(0).text() == r"C:\x\Some App.exe"
    else:
        assert dialog._values()["allowed_apps"]["some app"] == r"C:\x\Some App.exe"


@pytest.mark.parametrize("name", ["notepad", ""])
def test_unclear_app_names_are_refused(dialog: SettingsDialog, name: str) -> None:
    dialog._add_app_row(name, r"C:\x\other.exe")
    dialog._save()
    assert dialog.message.text().startswith("Not saved.") and not config.SAVED_PATH.exists()


def test_an_app_can_be_renamed_and_removed(dialog: SettingsDialog) -> None:
    dialog._add_app_row("paint", r"C:\x\mspaint.exe")
    dialog.apps.selectRow(0)
    dialog._remove_apps()
    dialog.apps.setItem(0, 0, QTableWidgetItem("drawing"))
    dialog._save()
    assert Settings().allowed_apps == {"drawing": r"C:\x\mspaint.exe"}


def test_what_the_environment_sets_is_locked(
    qt: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings_dialog, "list_devices", lambda: [])
    monkeypatch.setenv("HALO_VOICE", "off")
    dialog = SettingsDialog(key_is_fixed=True)
    assert not dialog.voice.isEnabled() and not dialog.key.isEnabled()
    assert dialog.model.isEnabled()
    dialog.close()


def test_the_key_field_is_masked_and_a_saved_key_is_never_shown(
    qt: QApplication, vault: FakeVault, monkeypatch: pytest.MonkeyPatch
) -> None:
    credentials.save_api_key("sk-ant-test")
    monkeypatch.setattr(settings_dialog, "list_devices", lambda: [])
    dialog = SettingsDialog()
    assert dialog.key.echoMode() is dialog.key.EchoMode.Password and dialog.key.text() == ""
    assert "sk-ant" not in dialog.key_status.text()
    dialog._remove_key()
    assert vault.passwords == {} and dialog.key_status.text() == "No key is saved."
    dialog.close()


@pytest.mark.parametrize(
    ("outcome", "shown"),
    [
        (MicTestResult(peak_percent=40, text="hello"), "Heard: hello"),
        (AudioDeviceError("No microphone."), "No microphone."),
        (ImportError("DLL"), "The test failed (ImportError)."),
    ],
)
def test_the_microphone_test_reports_back(
    dialog: SettingsDialog,
    monkeypatch: pytest.MonkeyPatch,
    outcome: MicTestResult | Exception,
    shown: str,
) -> None:
    tested: list[object] = []

    def run(settings: Settings, **_: object) -> MicTestResult:
        tested.append(settings.input_device)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(settings_dialog, "run_mic_test", run)
    dialog.microphone.setCurrentIndex(dialog.microphone.findData("USB mic"))
    dialog.test.click()
    deadline = time.monotonic() + 5
    while not dialog.test.isEnabled():
        assert time.monotonic() < deadline
        pump()
    assert dialog.test_result.text() == shown and tested == ["USB mic"]


def test_closing_the_window_ends_the_microphone_test(
    dialog: SettingsDialog, monkeypatch: pytest.MonkeyPatch
) -> None:
    ended = Event()

    def run(_: Settings, *, cancelled: Callable[[], bool], **__: object) -> MicTestResult:
        while not cancelled():
            time.sleep(0.005)
        ended.set()
        return MicTestResult(peak_percent=0, text=None)

    monkeypatch.setattr(settings_dialog, "run_mic_test", run)
    dialog.test.click()
    dialog.reject()
    assert ended.wait(5)


def test_the_ai_choice_is_saved_and_changes_the_privacy_text(dialog: SettingsDialog) -> None:
    form = dialog._model_form
    assert form.isRowVisible(dialog.local_model) and not form.isRowVisible(dialog.key)
    assert "do not leave it" in dialog.privacy.text()
    dialog.provider.setCurrentIndex(dialog.provider.findData("anthropic"))
    assert not form.isRowVisible(dialog.local_model) and form.isRowVisible(dialog.key)
    assert "Anthropic" in dialog.privacy.text() and "do not leave" not in dialog.privacy.text()
    dialog._save()
    assert Settings().llm_provider == "anthropic"


def test_the_local_model_settings_are_saved(dialog: SettingsDialog) -> None:
    dialog.keep.setValue(5)
    dialog.local_model.setCurrentText("qwen3:4b")
    dialog._save()
    settings = Settings()
    assert (settings.ollama_model, settings.ollama_keep_minutes) == ("qwen3:4b", 5)


def test_the_model_is_released_when_halo_quits(rig: Rig) -> None:
    rig.start()
    assert rig.router_closes == []
    rig.app.shut_down()
    assert rig.router_closes == [True]


@pytest.mark.parametrize(
    "provider", ["ollama", "anthropic", "openai", "compatible", "local_server"]
)
def test_the_settings_open_and_save_whichever_ai_is_chosen(
    qt: QApplication, monkeypatch: pytest.MonkeyPatch, provider: str
) -> None:
    preferences.save({"llm_provider": provider, "local_server_model": "m"})
    monkeypatch.setattr(settings_dialog, "list_devices", lambda: [])
    dialog = SettingsDialog()
    dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
    assert dialog.provider.currentData() == provider
    assert dialog._model_form.isRowVisible(dialog.key) is (provider == "anthropic")
    dialog.voice.setCurrentIndex(dialog.voice.findData("off"))
    dialog._save()
    assert dialog.message.text() == ""
    assert (Settings().llm_provider, Settings().voice) == (provider, "off")
    dialog.deleteLater()


def test_a_voice_from_voicestudio_can_be_chosen(
    qt: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings_dialog, "list_devices", lambda: [MIC])
    monkeypatch.setattr(settings_dialog, "list_voices", lambda _: {"abc": "Mine"})
    installed = [InstalledApp(name="Paint", id="paint")]
    monkeypatch.setattr(WindowsBackend, "installed_apps", lambda _: installed)
    for _ in range(2):
        # The second time it is already the saved one.
        dialog = SettingsDialog()
        deadline = time.monotonic() + 5
        while dialog.voice.findText("VoiceStudio: Mine") < 0 and time.monotonic() < deadline:
            pump()
        assert dialog.found.item(0).text() == "Paint"
        assert "without asking" in dialog.found_label.text()
        labels = [dialog.voice.itemText(index) for index in range(dialog.voice.count())]
        assert "VoiceStudio" not in " ".join(labels[1:4])
        dialog.voice.setCurrentIndex(dialog.voice.findText("VoiceStudio: Mine"))
        dialog._save()
        settings = Settings()
        assert (settings.voice, settings.voicestudio_voice) == ("voicestudio", "abc")


def test_a_settings_window_is_kept_until_its_thread_has_ended(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Or the thread could be the last to let go of it, and destroy it, which crashes Qt."""
    release = Event()
    monkeypatch.setattr(SettingsDialog, "_look_around", lambda _: release.wait(5))
    first = SettingsDialog()
    second = SettingsDialog()
    assert {first, second} <= {window for window, _ in settings_dialog._kept}
    release.set()
    for _, thread in settings_dialog._kept:
        thread.join(5)
    third = SettingsDialog()
    assert [window for window, _ in settings_dialog._kept] == [third]
