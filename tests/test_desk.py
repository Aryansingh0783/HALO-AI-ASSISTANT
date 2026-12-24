"""The web windows' logic, joined to a real controller, router, registry and audit log.

The pages and their windows are replaced by `FakeHost`.
"""

import json
import sqlite3
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from threading import Event
from typing import Any, cast

import httpx2
import pytest
from pydantic import SecretStr
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from halo import config, credentials
from halo.actions.screen import Target
from halo.audio.devices import AudioDevice, AudioDeviceError
from halo.audio.mic_test import MicTestResult
from halo.brain.fast_path import Assistant
from halo.brain.provider import RequestCancelled
from halo.config import Settings
from halo.controller import HaloState
from halo.safety.approval import PendingApproval
from halo.safety.audit import AuditRecord
from halo.services import pc
from halo.services.pc import Ollama
from halo.services.research import Table
from halo.store import ChatTurn, Store, timestamp
from halo.ui import app as ui_app
from halo.ui import settings_dialog
from halo.ui.camera import Seen
from halo.ui.web import desk as desk_module
from halo.ui.web import panels, setup
from halo.ui.web.desk import Desk
from halo.ui.web.host import WebHost
from halo.ui.web.placement import Box
from halo.ui.web.prefs import settings_id, to_changes, to_prefs
from tests.conftest import FakeBackend, FakeVault, Rows
from tests.test_ui import Rig as PlainRig
from tests.test_ui import pump

pytestmark = pytest.mark.usefixtures("opening_asks")


class FakeHost(QObject):
    called = Signal(str, int, str, str)
    close_requested = Signal(str)
    focus_changed = Signal(bool)
    died = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self.replies: dict[int, tuple[bool, Any]] = {}
        self.told: list[tuple[str, str, Any]] = []
        self.visible: set[str] = set()
        self.armed = True
        self.focused = False
        self.view = ""

    def load(self) -> None: ...

    def close(self) -> None: ...

    def reply(self, surface: str, call: int, ok: bool, value: object) -> None:
        assert call not in self.replies, "answered twice"
        self.replies[call] = ok, json.loads(json.dumps(value))

    def emit(self, surface: str, kind: str, payload: object) -> None:  # type: ignore[override]
        self.told.append((surface, kind, json.loads(json.dumps(payload))))

    def show_console(self, *, focus: bool = True) -> None:
        self.visible.add("console")

    def show_widget(self, *, focus: bool = False) -> None:
        self.visible.add("widget")
        self.focused |= focus

    def hide(self, surface: str) -> None:
        self.visible.discard(surface)

    def minimize_console(self) -> None: ...

    def is_visible(self, surface: str) -> bool:
        return surface in self.visible

    def widget_has_focus(self) -> bool:
        return self.focused

    def resize_widget(self, view: str, **_: object) -> None:
        self.view = view

    def move_widget(self, x: float, y: float) -> tuple[float, float]:
        return 800.0, 40.0

    def show_card(self, height: int = 0) -> None:
        self.visible.add("confirm")

    def card_is_armed(self) -> bool:
        return self.armed

    def show_target(self, target: Box, seconds: float) -> None:
        self.visible.add("overlay")

    def set_theme(self, theme: str) -> bool:
        return False


class FakeOllama(Ollama):
    """Not installed, unless a test says so."""

    def __init__(self) -> None:
        super().__init__(httpx2.MockTransport(lambda _: pytest.fail("Ollama was asked")))
        self.installed: list[str] | None = None
        self.is_there = False
        self.steps: list[str] = []
        self.on_pull: Callable[[Callable[[], bool]], None] = lambda _: None

    def program(self) -> Path | None:
        return Path("ollama.exe") if self.is_there else None

    def models(self) -> list[str] | None:
        return self.installed

    def start(self, cancelled: Callable[[], bool] = lambda: False) -> bool:
        self.steps.append("start")
        if self.is_there and self.installed is None:
            self.installed = []
        return self.is_there

    def pull(
        self,
        model: str,
        progress: Callable[[int, int], None],
        cancelled: Callable[[], bool] = lambda: False,
    ) -> None:
        self.steps.append(f"pull {model}")
        progress(3_000_000_000, 5_000_000_000)
        self.on_pull(cancelled)
        progress(5_000_000_000, 5_000_000_000)
        self.installed = [*(self.installed or []), model]

    def close(self) -> None:
        self.steps.append("close")


class Rig(PlainRig):
    def __init__(self, backend: FakeBackend, tmp_path: Path) -> None:
        super().__init__(backend)
        self.host = FakeHost()
        self.store = Store(tmp_path / "halo.db")
        self.opened_pages: list[str] = []
        self.ollama = FakeOllama()
        self.assistants = 0
        self.ready = {"speech"}
        self.extra: list[str] = []
        self.desk = Desk(
            self.build,
            Settings(),
            self.store,
            cast(WebHost, self.host),
            open_page=self.opened_pages.append,
            downloads=tmp_path,
            backend=backend,
            ollama=self.ollama,
        )
        self.calls = 0

    def build(self, **kwargs: Any) -> Assistant:
        self.assistants += 1
        self.extra = [spec.name for spec in kwargs["extra"]]
        names = ("settings", "approver", "cancelled", "on_write")
        return self.build_router(**{name: kwargs[name] for name in names})

    def wait(self, condition: Callable[[], object]) -> None:
        import time

        deadline = time.monotonic() + 5
        while not condition():
            assert time.monotonic() < deadline, (self.host.told[-8:], self.host.replies)
            pump()

    def start(self) -> None:
        self.desk.start()
        self.wait(lambda: self.desk._relay is not None and self.desk.controller._conversation)
        pump()
        self.ask("confirm", "card")

    def send(self, surface: str, op: str, /, **data: object) -> int:
        self.calls += 1
        self.host.called.emit(surface, self.calls, op, json.dumps(data))
        return self.calls

    def ask(self, surface: str, op: str, /, **data: object) -> Any:
        """Return the reply, or raise what the page would show."""
        call = self.send(surface, op, **data)
        self.wait(lambda: call in self.host.replies)
        ok, value = self.host.replies[call]
        if not ok:
            assert isinstance(value, str), value
            raise RuntimeError(value)
        return value

    def events(self, surface: str, kind: str) -> list[Any]:
        return [payload for s, k, payload in self.host.told if (s, k) == (surface, kind)]

    @property
    def expected(self) -> str:
        return settings_id(to_prefs(self.desk.settings))

    def request(self, goal: str, surface: str = "widget") -> int:
        return self.send(surface, "run", id=f"id-{self.calls}", goal=goal)

    def wait_for_card(self) -> dict[str, Any]:
        self.wait(lambda: "confirm" in self.host.visible)
        card = self.events("confirm", "review")[-1]
        assert isinstance(card, dict)
        return card

    def idle(self) -> bool:
        return self.desk.controller.state is HaloState.IDLE and not self.desk._requests


@pytest.fixture
def rig(
    qt: QApplication,
    backend: FakeBackend,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    vault: FakeVault,
) -> Iterator[Rig]:
    rig = Rig(backend, tmp_path)
    monkeypatch.setattr(ui_app, "open_loop", rig.open_loop)
    monkeypatch.setattr(ui_app, "HotkeyMonitor", rig.monitor)
    monkeypatch.setattr(settings_dialog, "list_devices", lambda: [])
    monkeypatch.setattr(desk_module, "list_devices", lambda: [])
    monkeypatch.setattr(setup, "is_ready", lambda _, part: part in rig.ready)
    yield rig
    if rig.desk.controller._thread.is_alive():
        rig.desk.shut_down()
        assert not rig.desk.controller._thread.is_alive()
    rig.store.close()


def test_the_start_shows_the_command_bar_and_a_complete_snapshot(rig: Rig) -> None:
    rig.start()
    assert rig.host.visible == {"widget"} and rig.host.view == "welcome"
    snapshot = rig.ask("console", "snapshot")
    assert snapshot["prefs"]["vessel"] == "local" and snapshot["mode"] == "drive"
    assert snapshot["state"] == "idle" and snapshot["needs"] == ""
    assert snapshot["settings_id"] == rig.expected
    assert rig.ask("console", "conversation") == [] == rig.ask("console", "history")
    assert rig.ask("console", "chat_index")["chats"][0]["title"] == "Current chat"


def test_an_answer_goes_to_the_asking_window_and_the_other_one(rig: Rig) -> None:
    rig.start()
    call = rig.request("what time is it")
    rig.wait(lambda: call in rig.host.replies and rig.idle())
    ok, result = rig.host.replies[call]
    assert ok and result["answer"] == "It is 14:05." and result["via"] == ""
    assert rig.events("console", "result") == [result] and rig.events("widget", "result") == []
    assert [e["goal"] for e in rig.events("console", "request")] == ["what time is it"]
    assert len(rig.events("widget", "settled")) == 1
    (turn,) = rig.ask("console", "conversation")
    assert (turn["goal"], turn["text"]) == ("what time is it", "It is 14:05.")
    (step,) = rig.ask("console", "history")
    assert step["message"] == "Get time" and step["phase"] == "verified"
    # Typed answers are read, not heard.
    assert rig.output.clips == []


def test_an_approved_action_runs(rig: Rig, audit_rows: Rows) -> None:
    rig.start()
    call = rig.request("open notepad")
    card = rig.wait_for_card()
    assert card["label"] == "Open app"
    assert card["details"][0] == {
        "label": "Name",
        "value": "notepad",
    }
    assert card["probability"] is None and rig.backend.launched == []
    assert rig.events("widget", "state")[-1] == {"state": "review"}
    assert rig.ask("confirm", "review", nonce=card["nonce"], allow=True) == {"acked": True}
    rig.wait(lambda: call in rig.host.replies and rig.idle())
    assert len(rig.backend.launched) == 1 and "confirm" not in rig.host.visible
    assert [(r["event"], r["approval"]) for r in audit_rows()] == [
        ("intent", "approved"),
        ("ok", "approved"),
    ]
    assert not any(s != "confirm" and card["nonce"] in str(p) for s, _, p in rig.host.told)


def test_only_a_correct_answer_from_the_card_counts(rig: Rig) -> None:
    rig.start()
    rig.request("open notepad")
    nonce = rig.wait_for_card()["nonce"]
    for surface in ("console", "widget"):
        for op in ("review", "card"):
            with pytest.raises(RuntimeError, match="Only the review window"):
                rig.ask(surface, op, nonce=nonce, allow=True)
    with pytest.raises(RuntimeError, match="incorrect"):
        rig.ask("confirm", "review", nonce="wrong", allow=True)
    with pytest.raises(RuntimeError, match="Missing"):
        rig.ask("confirm", "review", nonce=nonce, allow="yes")
    rig.host.armed = False
    with pytest.raises(RuntimeError, match="Wait a moment"):
        rig.ask("confirm", "review", nonce=nonce, allow=True)
    with pytest.raises(RuntimeError, match="Review window only"):
        rig.ask("confirm", "mode", mode="drive")
    with pytest.raises(RuntimeError, match="no controls"):
        rig.ask("overlay", "run", id="x", goal="open notepad")
    assert rig.backend.launched == [] and rig.desk.controller.state.value == "awaiting approval"
    # A refusal needs no waiting.
    rig.ask("confirm", "review", nonce=nonce, allow=False)
    rig.wait(rig.idle)
    assert rig.backend.effects == []
    with pytest.raises(RuntimeError, match="No pending action"):
        rig.ask("confirm", "review", nonce=nonce, allow=True)


@pytest.mark.parametrize("how", ["stop", "tray", "escape", "close", "crash", "quit"])
def test_everything_that_ends_the_card_denies(rig: Rig, audit_rows: Rows, how: str) -> None:
    rig.start()
    call = rig.request("open notepad")
    rig.wait_for_card()
    if how == "stop":
        rig.ask("widget", "stop")
    elif how == "tray":
        rig.desk.tray.stop_requested.emit()
    elif how == "escape":
        rig.escape()
    elif how == "close":
        rig.host.close_requested.emit("confirm")
    elif how == "crash":
        rig.host.died.emit("confirm")
    else:
        rig.desk.shut_down()
    if how != "quit":
        rig.wait(rig.idle)
        assert "confirm" not in rig.host.visible
    assert call in rig.host.replies
    assert rig.backend.effects == [] and [r["event"] for r in audit_rows()] == ["denied"]


def test_without_a_working_card_page_the_plain_card_asks(rig: Rig) -> None:
    rig.start()
    rig.host.died.emit("confirm")
    rig.request("open notepad")
    rig.wait(rig.desk.fallback_card.isVisible)
    assert "confirm" not in rig.host.visible
    rig.ask("widget", "stop")
    rig.wait(lambda: rig.idle() and not rig.desk.fallback_card.isVisible())
    assert rig.backend.effects == []


def test_a_busy_halo_refuses_a_second_request(rig: Rig) -> None:
    rig.start()
    rig.request("open notepad")
    rig.wait_for_card()
    with pytest.raises(RuntimeError, match="Finish or stop"):
        rig.ask("console", "run", id="second", goal="yes, approve it")
    for op, data in (("mode", {"mode": "background"}), ("new_chat", {})):
        with pytest.raises(RuntimeError, match="(Stop|Finish)"):
            rig.ask("console", op, **data)
    assert rig.backend.launched == []


def test_read_only_blocks_changes_at_once_and_is_saved(rig: Rig, audit_rows: Rows) -> None:
    rig.start()
    rig.ask("widget", "mode", mode="background", setup=True)
    assert Settings().read_only and Settings().onboarded
    call = rig.request("open notepad")
    rig.wait(lambda: call in rig.host.replies)
    assert "read only" in rig.host.replies[call][1]["answer"]
    assert rig.backend.effects == [] and audit_rows()[-1]["event"] == "blocked"
    call = rig.request("what time is it")
    rig.wait(lambda: call in rig.host.replies)
    assert rig.host.replies[call][1]["answer"].startswith("It is")


def test_full_control_does_what_is_asked_and_is_saved(rig: Rig) -> None:
    rig.start()
    rig.ask("console", "mode", mode="full")
    assert Settings().full_control and not Settings().read_only
    call = rig.request("close notepad")
    rig.wait(lambda: call in rig.host.replies)
    assert [effect[0] for effect in rig.backend.effects] == ["close"]
    rig.ask("console", "mode", mode="drive")
    assert not Settings().full_control


@pytest.mark.parametrize("mode", ["yolo", "dry_run", "", None])
def test_an_unknown_mode_is_refused(rig: Rig, mode: object) -> None:
    rig.start()
    with pytest.raises(RuntimeError):
        rig.ask("console", "mode", mode=mode)
    assert not Settings().read_only


def test_a_new_model_is_used_without_a_restart_of_the_audio(rig: Rig) -> None:
    rig.start()
    draft = to_prefs(rig.desk.settings) | {"local_model": "qwen3:4b"}
    rig.ask("console", "prefs", expected=rig.expected, draft=draft)
    assert Settings().ollama_model == "qwen3:4b"
    call = rig.request("what time is it")
    rig.wait(lambda: call in rig.host.replies)
    assert rig.assistants == 2 and len(rig.opened) == 1


def test_a_new_microphone_restarts_the_audio(rig: Rig) -> None:
    rig.start()
    draft = to_prefs(rig.desk.settings) | {"mic": "USB mic"}
    rig.ask("console", "prefs", expected=rig.expected, draft=draft)
    rig.wait(lambda: len(rig.opened) == 2 and rig.desk._relay is not None)
    assert rig.opened[-1].input_device == "USB mic"


def test_settings_from_an_old_page_are_refused(rig: Rig) -> None:
    rig.start()
    old = rig.expected
    rig.ask("console", "prefs", expected=old, draft=to_prefs(Settings()) | {"theme": "dark"})
    with pytest.raises(RuntimeError, match="another window"):
        rig.ask("console", "prefs", expected=old, draft=to_prefs(Settings()))
    assert Settings().theme == "dark"


@pytest.mark.parametrize(
    "change",
    [
        {"control_mode": "background"},
        {"client_yolo": True},
        {"budget": 5},
        {"vessel": "codex"},
        {"local_url": "http://192.168.0.5:11434"},
        {"local_protocol": "chat", "local_url": "http://example.com/v1"},
        {"vessel": "compatible", "compatible_url": "http://example.com/v1"},
        {"voice": "fish"},
        {"theme": "omarchy"},
        {"extra": 1},
        {"local_only": True, "vessel": "anthropic"},
        {"display_name": "sk-ant-api03-" + "a" * 20},
    ],
)
def test_unacceptable_preferences_are_refused(rig: Rig, change: dict[str, object]) -> None:
    rig.start()
    draft = to_prefs(rig.desk.settings) | change
    with pytest.raises(RuntimeError):
        rig.ask("console", "prefs", expected=rig.expected, draft=draft)
    assert not config.SAVED_PATH.exists()


def test_preferences_survive_the_round_trip() -> None:
    settings = Settings()
    assert to_changes(to_prefs(settings), settings) == {}
    server = to_prefs(settings) | {
        "local_protocol": "chat",
        "local_url": "http://127.0.0.1:1234/v1",
        "local_model": "m",
    }
    changes = to_changes(server, settings)
    assert changes["llm_provider"] == "local_server"
    changed = settings.model_copy(update=changes)
    assert to_prefs(changed) == server


def test_keys_are_saved_and_never_sent_back(rig: Rig, vault: FakeVault) -> None:
    rig.start()
    secret = "sk-ant-secret-value"  # noqa: S105
    rig.ask("console", "key", name="anthropic", value=secret, expected=rig.expected)
    assert credentials.load_key("anthropic") == secret
    assert rig.ask("console", "snapshot")["keys"]["anthropic"] is True
    assert secret not in str(rig.host.told) + str(rig.host.replies)
    rig.ask("console", "key", name="anthropic", value="", expected=rig.expected)
    assert credentials.load_key("anthropic") is None
    with pytest.raises(RuntimeError, match="Open the console"):
        rig.ask("widget", "key", name="anthropic", value=secret, expected=rig.expected)


def test_chats_can_be_switched_and_cleared(rig: Rig) -> None:
    rig.start()
    call = rig.request("what time is it")
    rig.wait(lambda: call in rig.host.replies and rig.idle())
    first = rig.ask("console", "chat_index")["active"]
    rig.ask("console", "new_chat")
    assert rig.ask("console", "conversation") == []
    assert rig.events("widget", "chat_changed")[-1]["action"] == "new_chat"
    rig.ask("console", "switch_chat", id=first)
    assert len(rig.ask("console", "conversation")) == 1
    rig.ask("console", "clear_chat")
    assert rig.ask("console", "conversation") == []


def test_a_spoken_new_conversation_opens_a_new_chat(rig: Rig) -> None:
    rig.store.save_turn(ChatTurn(id="a", at=timestamp(), goal="g", text="t", via=""))
    rig.start()
    call = rig.request("new conversation")
    rig.wait(lambda: call in rig.host.replies and rig.idle())
    assert [t["goal"] for t in rig.ask("console", "conversation")] == ["new conversation"]
    assert len(rig.ask("console", "chat_index")["chats"]) == 2


def test_a_chat_link_needs_approval(rig: Rig) -> None:
    rig.start()
    rig.send("console", "open_chat_link", url="https://example.com/a")
    assert rig.wait_for_card()["details"][0]["value"] == "https://example.com/a"
    assert rig.backend.effects == []
    rig.ask("widget", "stop")
    rig.wait(rig.idle)


def test_a_call_opens_sends_levels_and_ends(rig: Rig) -> None:
    rig.start()
    assert rig.ask("widget", "voice_open", id="c1", service="halo", muted=True) == {"id": "c1"}
    with pytest.raises(RuntimeError, match="already active"):
        rig.ask("widget", "voice_open", id="c2", service="halo")
    rig.wait(lambda: rig.events("widget", "voice_meter_tick"))
    tick = rig.events("widget", "voice_meter_tick")[0]
    assert tick["id"] == "c1" and len(tick["mic_bands"]) == 20
    rig.host.show_console()
    meter = {"input": 0.2, "output": 0, "status": "Listening", "muted": True}
    rig.ask("widget", "voice_meter", id="c1", **meter, mic_bands=[1] * 20, reply_bands=None)
    assert rig.events("console", "voice_meter")[-1]["input"] == 0.2
    with pytest.raises(RuntimeError):
        rig.ask("widget", "voice_meter", id="c1", **meter, mic_bands=[999] * 20)
    rig.ask("widget", "voice_close", id="c1")
    assert rig.events("console", "voice_state")[-1] == {"active": False, "id": "c1"}
    with pytest.raises(RuntimeError, match="closed"):
        rig.ask("widget", "voice_input", id="c1", kind="mute", value="0")


def test_a_call_without_a_microphone_ends_with_the_reason(rig: Rig) -> None:
    rig.start()
    rig.ask("widget", "voice_open", id="c1", service="halo")
    rig.wait(lambda: rig.events("widget", "voice_state")[-1]["active"] is False)
    ended = [e for e in rig.events("widget", "voice") if e["type"] == "ended"]
    assert ended[0]["message"] == "The microphone is off."


def test_the_console_starts_a_call_through_the_command_bar(rig: Rig) -> None:
    rig.start()
    call = rig.send("console", "voice_toggle", want="start")
    asked = rig.events("widget", "voice_toggle")[-1]
    with pytest.raises(RuntimeError, match="No matching"):
        rig.ask("console", "ack", reqId=asked["reqId"], acked=True)
    rig.ask("widget", "ack", reqId=asked["reqId"], acked=False, error="No microphone")
    assert rig.host.replies[call] == (False, "No microphone")


def test_the_microphone_test_reports_and_stops(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    def test(_: Settings, **callbacks: Any) -> MicTestResult:
        callbacks["on_ready"]()
        callbacks["on_level"](40)
        while not callbacks["cancelled"]():
            pass
        return MicTestResult(peak_percent=40, text=None)

    monkeypatch.setattr(desk_module, "run_mic_test", test)
    rig.start()
    rig.ask("console", "mic_test", action="start")
    rig.wait(lambda: any(e["level"] == 0.4 for e in rig.events("console", "mic_test")))
    rig.ask("console", "mic_test", action="stop")
    rig.wait(lambda: rig.events("console", "mic_test")[-1]["active"] is False)
    assert "no speech" in rig.events("console", "mic_test")[-1]["message"]


def test_research_needs_a_key_is_logged_and_can_be_exported(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, audit_rows: Rows, tmp_path: Path
) -> None:
    def fake(key: str, query: str, *_: object, **__: object) -> Table:
        return Table(mode="search", pages=1, rows=[{"title": query, "source": "https://a.example"}])

    monkeypatch.setattr(panels, "research", fake)
    rig.start()
    ask: dict[str, Any] = {"query": "owls", "mode": "search", "limit": 3, "columns": ""}
    with pytest.raises(RuntimeError, match="Firecrawl key"):
        rig.ask("console", "research", **ask)
    credentials.save_key("firecrawl", "fc-key-value")
    dataset = rig.ask("console", "research", **ask)
    assert rig.events("console", "dataset") == [dataset] == rig.ask("console", "datasets")
    assert [r["event"] for r in audit_rows()] == ["intent", "ok"]
    file = Path(rig.ask("console", "export", format="csv", id=dataset["id"])["file"])
    assert file.parent == tmp_path and "owls" in file.read_text("utf-8")
    assert rig.ask("console", "forget_datasets") == {"through": 1}
    with pytest.raises(RuntimeError, match="expired"):
        rig.ask("console", "export", format="csv", id=dataset["id"])


def test_read_only_and_device_only_stop_the_paid_pages(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(panels, "research", lambda *_, **__: pytest.fail("contacted"))
    credentials.save_key("firecrawl", "fc-key-value")
    rig.start()
    rig.ask("console", "mode", mode="background")
    with pytest.raises(RuntimeError, match="read only"):
        rig.ask("console", "research", query="owls")
    rig.ask("console", "mode", mode="drive")
    draft = to_prefs(rig.desk.settings) | {"local_only": True}
    rig.ask("console", "prefs", expected=rig.expected, draft=draft)
    with pytest.raises(RuntimeError, match="Device only"):
        rig.ask("console", "research", query="owls")
    call = rig.request("what time is it")
    rig.wait(lambda: call in rig.host.replies)
    assert rig.extra == []


def test_stop_answers_work_that_is_still_running(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    def wait(_: str, *__: object, cancelled: Callable[[], bool]) -> Table:
        while not cancelled():
            pass
        raise ValueError("late")

    monkeypatch.setattr(panels, "research", wait)
    credentials.save_key("firecrawl", "fc-key-value")
    rig.start()
    call = rig.send("console", "research", query="owls")
    rig.ask("console", "stop")
    assert rig.host.replies[call] == (False, "Stopped")


def test_memories_are_saved_found_and_forgotten(rig: Rig) -> None:
    rig.start()
    rig.ask("console", "memory", save=True, query="My desk is blue")
    (note,) = rig.ask("console", "memory", save=False, query="desk")["matches"]
    assert note["body"] == "My desk is blue"
    with pytest.raises(RuntimeError):
        rig.ask("console", "memory", save=True, query="password: hunter2-very-secret")
    rig.ask("console", "edit_note", id=note["id"], text="My desk is green")
    (note,) = rig.ask("console", "memory", save=False, query="desk")["matches"]
    assert note["body"] == "My desk is green"
    file = rig.ask("console", "export", format="md")["file"]
    assert "My desk is green" in (rig.desk._downloads / file).read_text("utf-8")
    rig.ask("console", "forget", id=note["id"])
    assert rig.ask("console", "memory", save=False, query="")["matches"] == []


@pytest.mark.parametrize(
    ("op", "data"),
    [
        ("_stop", {}),
        ("__class__", {}),
        ("phone", {"action": "start"}),
        ("bridge", {"enabled": True}),
        ("login", {"name": "codex"}),
        ("export", {"format": "exe"}),
        ("add_plan", {"kind": "bomb", "when": "in 5 minutes", "about": "x"}),
        ("add_plan", {"kind": "alarm", "when": "whenever", "about": ""}),
        ("remove_plan", {"id": 7}),
        ("tick_todo", {"id": "1", "done": True}),
        ("edit_note", {"id": 7, "text": "x"}),
        ("export", {"format": "png", "data": "data:image/png;base64,AAAA"}),
        ("resume", {}),
        ("run", {"id": "a"}),
        ("run", {"id": "a", "goal": "x" * 5000}),
        ("show", {"surface": "confirm"}),
        ("permission", {"kind": "capture"}),
    ],
)
def test_what_halo_cannot_do_is_refused(rig: Rig, op: str, data: dict[str, object]) -> None:
    rig.start()
    with pytest.raises(RuntimeError):
        rig.ask("console", op, **data)
    assert rig.backend.effects == [] and rig.opened_pages == []


def test_a_damaged_message_is_refused(rig: Rig) -> None:
    rig.start()
    for call, body in ((9001, "[1]"), (9002, "{")):
        rig.host.called.emit("console", call, "snapshot", body)
        assert rig.host.replies[call][0] is False


def test_the_windows_follow_the_shortcut_and_the_close_buttons(rig: Rig) -> None:
    rig.start()
    rig.ask("widget", "dismiss_intro")
    rig.desk.toggle()
    assert "widget" not in rig.host.visible
    rig.desk.toggle()
    assert "widget" in rig.host.visible and rig.host.view == "compose"
    rig.ask("widget", "show", surface="console", tab="research")
    assert rig.events("console", "navigate")[-1]["tab"] == "research"
    rig.host.close_requested.emit("console")
    assert "console" not in rig.host.visible
    rig.ask("widget", "move_widget", x=10, y=10, done=True)
    rig.ask("widget", "widget_size", width=500)
    assert rig.store.place() == {"pin": [800.0, 40.0], "width": 500}


def test_a_missing_model_is_explained_and_can_be_repaired(rig: Rig) -> None:
    real = rig.desk._build_router

    def needs_key(**kwargs: Any) -> Assistant:
        if credentials.load_key("anthropic") is None:
            raise ValueError("No Anthropic API key.")
        return real(**kwargs)

    rig.desk._build_router = cast(Any, needs_key)
    rig.desk.start()
    rig.wait(lambda: rig.desk._problem)
    assert rig.ask("console", "snapshot")["needs"] == "No Anthropic API key."
    rig.ask("console", "key", name="anthropic", value="sk-ant-test", expected=rig.expected)
    rig.wait(lambda: rig.desk._relay is not None)
    pump()
    assert rig.ask("console", "snapshot")["needs"] == ""


def test_steps_never_show_what_the_log_leaves_out() -> None:
    record = AuditRecord(
        call_id="a", event="ok", tool="type_text", transcript="", args={"text": "[5 characters]"}
    )
    assert desk_module._step_name(record) == "Type text"


def test_a_chat_with_the_local_ai_is_not_sent_to_an_online_one(rig: Rig, vault: FakeVault) -> None:
    rig.start()
    call = rig.request("what time is it")
    rig.wait(lambda: call in rig.host.replies and rig.idle())
    assert len(rig.desk._remembered()) == 1
    credentials.save_key("openai", "sk-test-1234567890abcdef")
    rig.ask("console", "select_model", expected=rig.expected, field="vessel", choice="openai")
    assert rig.desk.settings.llm_provider == "openai" and rig.desk._remembered() == []
    assert "not sent" in rig.events("widget", "notice")[-1]["message"]
    assert len(rig.ask("console", "conversation")) == 1
    call = rig.request("what time is it")
    rig.wait(lambda: call in rig.host.replies and rig.idle())
    assert len(rig.desk._remembered()) == 1


def test_secrets_are_not_kept_in_the_chat(rig: Rig) -> None:
    rig.start()
    key = "sk-ant-api03-" + "a" * 30
    call = rig.request(f"my key is {key}")
    rig.wait(lambda: call in rig.host.replies and rig.idle())
    (turn,) = rig.store.conversation()
    assert key not in turn.model_dump_json() and "[redacted]" in turn.goal


def test_an_answer_arrives_even_if_the_chat_cannot_be_saved(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(_: object) -> None:
        raise sqlite3.OperationalError("disk is full")

    rig.start()
    monkeypatch.setattr(rig.store, "save_turn", fail)
    monkeypatch.setattr(rig.store, "log_step", fail)
    call = rig.request("what time is it")
    rig.wait(lambda: call in rig.host.replies and rig.idle())
    assert rig.host.replies[call][0] and rig.events("console", "step")
    assert any("not be saved" in n["message"] for n in rig.events("widget", "notice"))


def test_forgetting_is_logged_and_read_only_stops_it(rig: Rig, audit_rows: Rows) -> None:
    rig.start()
    note = rig.store.save_note("My desk is blue")
    rig.ask("console", "mode", mode="background")
    with pytest.raises(RuntimeError):
        rig.ask("console", "forget", id=note)
    assert rig.store.find_notes() and audit_rows()[-1]["event"] == "blocked"
    rig.ask("console", "mode", mode="drive")
    rig.ask("console", "forget", id=note)
    assert audit_rows()[-1]["tool"] == "forget_memory" and not rig.store.find_notes()


def test_the_local_key_is_tested_against_the_local_server(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    tested: list[str] = []

    def test(settings: Settings, **_: object) -> int:
        tested.append(settings.llm_provider)
        return 1

    monkeypatch.setattr(desk_module, "test_model", test)
    rig.start()
    with pytest.raises(RuntimeError, match="Enter the model"):
        rig.ask("console", "local_key", expected=rig.expected, action="test", value="new-key")
    assert credentials.load_key("local") is None
    assert rig.ask("console", "snapshot")["local_key_url"] == rig.desk.settings.local_server_url
    rig.desk.settings = rig.desk.settings.model_copy(update={"local_server_model": "m"})
    rig.ask("console", "local_key", expected=rig.expected, action="test")
    assert tested == ["local_server"]


def test_a_key_from_the_environment_is_used_for_tests_too(rig: Rig) -> None:
    rig.desk._environment_key = SecretStr("sk-ant-environment")
    rig.start()
    draft = to_prefs(rig.desk.settings) | {"vessel": "anthropic"}
    drafted = rig.desk._drafted(desk_module.Data(draft=draft))
    assert drafted.anthropic_api_key == rig.desk._environment_key
    rig.ask("console", "prefs", expected=rig.expected, draft=draft)
    assert rig.desk.settings.anthropic_api_key == rig.desk._environment_key


def test_a_key_does_not_count_for_another_address(rig: Rig, vault: FakeVault) -> None:
    rig.start()
    rig.desk._save_key("compatible", "abcdef1234567890")
    assert rig.ask("console", "snapshot")["keys"]["compatible"] is True
    draft = to_prefs(rig.desk.settings) | {"compatible_url": "https://other.example/v1"}
    rig.ask("console", "prefs", expected=rig.expected, draft=draft)
    assert rig.ask("console", "snapshot")["keys"]["compatible"] is False


def test_the_kind_of_local_ai_is_remembered() -> None:
    settings = Settings().model_copy(update={"local_server_model": "m"})
    for kind in ("ollama", "local_server"):
        settings = settings.model_copy(update={"llm_provider": kind, "local_kind": "ollama"})
        online = to_changes(to_prefs(settings) | {"vessel": "openai"}, settings)
        away = settings.model_copy(update=online)
        back = to_changes(to_prefs(away) | {"vessel": "local"}, away)
        assert back["llm_provider"] == kind


def test_a_call_keeps_a_window_when_the_console_makes_way(rig: Rig) -> None:
    rig.start()
    rig.ask("widget", "voice_open", id="c1", service="halo", muted=True)
    rig.host.show_console()
    rig.ask("console", "voice_workspace", active=True)
    assert "widget" not in rig.host.visible
    rig.desk._show_target(Target(x=1, y=1, width=9, height=9, label="Save"))
    assert "widget" in rig.host.visible and "console" not in rig.host.visible


def test_a_missing_microphone_is_explained_when_a_call_starts(rig: Rig) -> None:
    rig.unavailable["microphone"] = AudioDeviceError("Run setup-voice first.")
    rig.start()
    assert rig.ask("widget", "snapshot")["permissions"]["microphone"] is False
    del rig.unavailable["microphone"]
    with pytest.raises(RuntimeError, match=r"setup-voice first\. Trying again"):
        rig.ask("widget", "voice_open", id="c1", service="halo")
    rig.wait(lambda: rig.desk._loop is not None and not rig.desk._microphone_problem)
    assert rig.ask("widget", "voice_open", id="c1", service="halo") == {"id": "c1"}


def test_a_lost_microphone_is_opened_again_for_the_wake_phrase(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    count = 0
    monkeypatch.setattr(desk_module, "count_microphones", lambda: count)
    rig.unavailable["microphone"] = AudioDeviceError("No microphone.")
    rig.start()
    rig.wait(lambda: rig.desk._microphone_problem and not rig.desk.controller.opening)
    restarts: list[int] = []
    restart = rig.desk.controller.restart
    monkeypatch.setattr(rig.desk.controller, "restart", lambda: restarts.append(1))
    count = 1
    rig.desk._recover_microphone()
    assert restarts == []

    rig.desk.settings = rig.desk.settings.model_copy(update={"wake_word": True})
    rig.desk._recover_microphone()
    rig.desk._recover_microphone()
    assert restarts == [1]
    count = 2
    rig.desk._recover_microphone()
    assert restarts == [1, 1]

    monkeypatch.setattr(rig.desk.controller, "restart", restart)
    del rig.unavailable["microphone"]
    rig.desk._mic_retry_at = 0
    rig.desk._recover_microphone()
    rig.wait(lambda: rig.desk._loop is not None and not rig.desk._microphone_problem)


def test_the_microphone_test_pauses_the_wake_phrase(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.start()
    loop = rig.desk._loop
    assert loop is not None
    seen: list[bool] = []

    def run(*_: object, **__: object) -> str:
        seen.append(loop._resting)
        return "Heard: hello"

    monkeypatch.setattr(desk_module, "run_mic_test", run)
    rig.ask("console", "mic_test", action="start")
    rig.wait(lambda: seen and rig.desk._mic_test is None)
    assert seen == [True] and not loop._resting


def test_a_call_shows_the_tools_that_run(rig: Rig) -> None:
    rig.start()
    rig.ask("widget", "voice_open", id="c1", service="halo", muted=True)
    rig.desk._requests["r"] = desk_module._Request("time", in_call=True)
    record = AuditRecord(call_id="1", event="intent", tool="recall_memory", transcript="t")
    rig.desk._on_tool_started((record, "r"))
    rig.desk._on_step((record.model_copy(update={"event": "ok"}), 0.0, 0.0, "r"))
    rig.desk._on_step((record.model_copy(update={"event": "ok"}), 0.0, 0.0, "typed"))
    started, done = [e for e in rig.events("console", "voice") if e["type"].startswith("tool")]
    assert (started["type"], started["callId"], started["name"]) == (
        "tool_started",
        "1",
        "recall_memory",
    )
    assert done["ok"] is True and done["receipt"] == "searched"


def test_each_microphone_is_listed_once(monkeypatch: pytest.MonkeyPatch) -> None:
    def device(api: str, name: str, inputs: int = 1) -> AudioDevice:
        return AudioDevice(
            index=1,
            name=name,
            host_api=api,
            input_channels=inputs,
            output_channels=0,
            default_sample_rate=48_000,
            is_default_input=False,
            is_default_output=False,
        )

    found = [device("MME", "USB mic (cut"), device("Windows WASAPI", "USB mic (complete)")]
    found.append(device("Windows WASAPI", "Speaker", 0))
    monkeypatch.setattr(desk_module, "list_devices", lambda: found)
    assert desk_module._microphone_names(lambda: False) == ["USB mic (complete)"]


def test_trying_again_does_not_start_over_what_is_opening(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    restarts: list[bool] = []
    rig.start()
    monkeypatch.setattr(rig.desk.controller, "submit", lambda *_: False)
    monkeypatch.setattr(rig.desk.controller, "restart", lambda: restarts.append(True))
    monkeypatch.setattr(rig.desk.controller, "_state", HaloState.ERROR)
    for opening in (True, False):
        monkeypatch.setattr(rig.desk.controller, "_opening", opening)
        with pytest.raises(RuntimeError):
            rig.ask("widget", "run", id=f"r{opening}", goal="hello")
        assert len(restarts) == (not opening)
    monkeypatch.undo()


def test_plans_are_changed_on_their_page(rig: Rig) -> None:
    rig.start()
    said = rig.ask("console", "add_plan", kind="reminder", when="in 5 minutes", about="Call Anna")
    assert said == {"message": "Reminder set for 14:10 today. Call Anna."}
    rig.ask("console", "add_todo", item="Buy milk")
    plans = rig.ask("console", "plans")
    (reminder,), (todo,) = plans["reminders"], plans["todos"]
    assert (reminder["body"], todo["body"], todo["done"]) == ("Call Anna", "Buy milk", None)
    rig.ask("console", "tick_todo", id=todo["id"], done=True)
    assert rig.ask("console", "plans")["todos"][0]["done"]
    rig.ask("console", "remove_todo", id=todo["id"])
    rig.ask("console", "remove_plan", id=reminder["id"])
    assert rig.ask("console", "plans") == {"reminders": [], "todos": []}


def test_what_is_due_is_said_and_shown(
    rig: Rig, backend: FakeBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.start()
    said: list[tuple[str, int]] = []
    shown: list[str] = []
    assert rig.desk._loop is not None
    monkeypatch.setattr(
        rig.desk._loop, "announce", lambda text, rings=1: said.append((text, rings))
    )
    monkeypatch.setattr(rig.desk.tray, "show_message", shown.append)
    now = backend.now().timestamp()
    rig.store.add_reminder("timer", "tea", now, "", now)
    rig.store.add_reminder("briefing", "", now, "daily", now)
    rig.desk._ring_due()
    rig.wait(lambda: len(said) == 2)
    assert said[0] == ("Time's up. Tea.", 2)
    assert said[1][0].startswith("Good afternoon.") and said[1][1] == 1
    assert shown == [text for text, _ in said]
    alerts = [payload for _, kind, payload in rig.host.told if kind == "alert"]
    assert alerts[0]["text"] == "Time's up. Tea."
    rig.desk._ring_due()
    assert len(said) == 2


class FakeCamera(QObject):
    seen = Signal(object)
    gesture = Signal(str)
    changed = Signal(str, str)

    def __init__(self, models_dir: Path) -> None:
        super().__init__()
        self.running = False

    def start(self) -> None:
        self.running = True

    def stop(self) -> None:
        self.running = False


@pytest.fixture
def watching(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> FakeCamera:
    """The desk with gestures on, and the camera that it uses."""
    monkeypatch.setattr(desk_module, "missing_hand_files", lambda _: [])
    monkeypatch.setattr(rig.desk, "_open_camera", FakeCamera)
    rig.start()
    assert rig.desk._camera is None
    rig.desk._change({"gestures": True})
    return cast(FakeCamera, rig.desk._camera)


def told(rig: Rig, kind: str) -> list[Any]:
    return [
        payload for surface, name, payload in rig.host.told if (surface, name) == ("console", kind)
    ]


def test_the_camera_runs_only_while_gestures_are_on(rig: Rig, watching: FakeCamera) -> None:
    assistants = rig.assistants
    assert watching.running
    rig.desk._change({"gestures": False})
    assert not watching.running
    rig.desk._change({"gestures": True})
    assert watching.running and rig.assistants == assistants
    rig.desk.shut_down()
    assert not watching.running


def test_the_camera_stays_off_without_its_files(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rig.desk, "_open_camera", FakeCamera)
    rig.start()
    rig.desk._change({"gestures": True})
    assert rig.desk._camera is None
    assert rig.ask("console", "snapshot")["camera"]["ready"] is False


def test_the_hand_is_only_sent_to_a_page_that_shows_it(rig: Rig, watching: FakeCamera) -> None:
    seen = Seen([[0.5, 0.5]], "open", None, False)
    rig.host.show_console()
    watching.seen.emit(seen)
    assert told(rig, "hand") == []
    rig.ask("console", "watch_hand", on=True)
    watching.seen.emit(seen)
    assert told(rig, "hand") == [{"points": [[0.5, 0.5]], "pose": "open"}]
    with pytest.raises(RuntimeError, match="console"):
        rig.ask("widget", "watch_hand", on=True)


def test_gestures_listen_stop_and_turn_pages(
    rig: Rig, watching: FakeCamera, monkeypatch: pytest.MonkeyPatch
) -> None:
    done: list[str] = []
    assert rig.desk._loop is not None
    monkeypatch.setattr(rig.desk._loop, "listen_once", lambda: done.append("listen"))
    monkeypatch.setattr(rig.desk.controller, "stop", lambda: done.append("stop"))
    rig.desk._on_gesture("thumbs_up")
    rig.host.show_widget()
    rig.desk._on_gesture("fist")
    assert done == ["listen", "stop"] and not rig.host.is_visible("widget")
    rig.host.hide("console")
    rig.desk._on_gesture("swipe_left")
    assert told(rig, "swipe") == []
    rig.host.show_console()
    rig.desk._on_gesture("swipe_left")
    rig.desk._on_gesture("swipe_right")
    assert told(rig, "swipe") == [{"to": "next"}, {"to": "last"}]


def test_no_gesture_answers_an_approval(
    rig: Rig, watching: FakeCamera, monkeypatch: pytest.MonkeyPatch
) -> None:
    done: list[str] = []
    decided: list[bool] = []
    assert rig.desk._loop is not None
    monkeypatch.setattr(rig.desk._loop, "listen_once", lambda: done.append("listen"))
    monkeypatch.setattr(PendingApproval, "decide", lambda self, allow: decided.append(allow))
    rig.host.show_console()
    rig.desk._on_state(HaloState.AWAITING_APPROVAL)
    for gesture in ("thumbs_up", "swipe_left", "swipe_right"):
        rig.desk._on_gesture(gesture)
    assert done == [] and told(rig, "swipe") == [] and True not in decided


def test_the_hand_files_are_downloaded_after_a_click(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, audit_rows: Rows
) -> None:
    fetched: list[str] = []
    monkeypatch.setattr(setup, "download", lambda file, *_: fetched.append(file.path))
    rig.start()
    assert fetched == []
    rig.ask("console", "setup_get", part="hands")
    assert len(fetched) == 2


def test_the_page_says_listening_only_if_halo_listens(rig: Rig, watching: FakeCamera) -> None:
    rig.host.show_console()
    rig.desk._change({"microphone": False})
    rig.desk._on_gesture("thumbs_up")
    assert told(rig, "gesture") == []


def test_the_first_start_leads_to_the_set_up(rig: Rig) -> None:
    rig.ready = set()
    rig.start()
    assert rig.host.is_visible("console")
    assert rig.ask("console", "snapshot")["lacks_parts"] is True


def test_a_hidden_start_opens_no_window(rig: Rig) -> None:
    rig.ready = set()
    rig.desk.start(hidden=True)
    pump()
    assert rig.host.visible == set()
    rig.desk.come_forward()
    assert rig.host.visible == {"console"}


def test_ollama_is_started_for_the_local_ai_and_ended_again(rig: Rig) -> None:
    rig.ollama.is_there = True
    rig.start()
    rig.wait(lambda: rig.ollama.steps == ["start"])
    rig.desk.shut_down()
    assert rig.ollama.steps == ["start", "close"]


def test_a_missing_ollama_is_not_a_problem(rig: Rig) -> None:
    rig.start()
    assert rig.ollama.steps == []
    with pytest.raises(RuntimeError, match="Is it installed"):
        rig.ask("console", "setup_ollama")
    rig.ask("console", "ollama_site")
    assert rig.opened_pages == ["https://ollama.com/download/windows"]


def test_a_downloaded_model_is_used_and_the_action_logged(rig: Rig, audit_rows: Rows) -> None:
    rig.ollama.is_there = True
    rig.start()
    reply = rig.ask("console", "setup_get", part="model", model="qwen3:4b")
    assert reply == {"message": "qwen3:4b is ready."}
    assert rig.desk.settings.ollama_model == "qwen3:4b"
    assert rig.events("console", "download")[0] == {
        "part": "model",
        "done": 3_000_000_000,
        "total": 5_000_000_000,
    }
    assert "download_model" in {row["tool"] for row in audit_rows()}
    assert rig.desk._loads == {}


def test_stop_leaves_a_download_alone_but_pause_ends_it(rig: Rig) -> None:
    def wait(cancelled: Callable[[], bool]) -> None:
        started.set()
        while not cancelled():
            time.sleep(0.01)
        raise RequestCancelled

    started = Event()
    rig.ollama.on_pull = wait
    rig.ollama.is_there = True
    rig.start()
    call = rig.send("console", "setup_get", part="model", model="qwen3:4b")
    rig.wait(started.is_set)
    with pytest.raises(RuntimeError, match="already"):
        rig.ask("console", "setup_get", part="model", model="qwen3:4b")
    rig.desk.stop_everything()
    pump()
    assert call not in rig.host.replies
    rig.ask("console", "setup_stop", part="model")
    rig.wait(lambda: call in rig.host.replies)
    assert rig.host.replies[call] == (False, "Paused. Press Download to go on.")
    assert rig.desk.settings.ollama_model == "qwen3:8b"


def test_only_the_console_can_change_the_set_up(rig: Rig) -> None:
    rig.start()
    for op in ("setup", "setup_get", "setup_repair", "setup_ollama", "autostart", "ollama_site"):
        with pytest.raises(RuntimeError, match="console"):
            rig.ask("widget", op, part="speech", on=True)


def test_autostart_goes_through_the_checks(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, audit_rows: Rows
) -> None:
    chosen: list[bool] = []
    monkeypatch.setattr(pc, "start_with_windows", chosen.append)
    rig.start()
    rig.ask("console", "autostart", on=True)
    rig.ask("console", "autostart", on=False)
    assert chosen == [True, False]
    assert "set_autostart" in {row["tool"] for row in audit_rows()}


def _hold(rig: Rig) -> tuple[Event, Event]:
    """Let a model download last until the second event is set."""
    started, go_on = Event(), Event()

    def wait(_: Callable[[], bool]) -> None:
        started.set()
        go_on.wait(10)

    rig.ollama.on_pull = wait
    rig.ollama.is_there = True
    rig.start()
    return started, go_on


def test_settings_can_change_during_a_download_and_are_kept(rig: Rig) -> None:
    started, go_on = _hold(rig)
    call = rig.send("console", "setup_get", part="model", model="qwen3:4b")
    rig.wait(started.is_set)
    rig.desk._expect_quiet()
    rig.desk._change({"ollama_model": "mine:7b"})
    go_on.set()
    rig.wait(lambda: call in rig.host.replies)
    assert rig.host.replies[call][0] and rig.desk.settings.ollama_model == "mine:7b"


def test_the_end_of_a_download_does_not_stop_a_request(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.start()
    state = "thinking"
    done: list[str] = []
    monkeypatch.setattr(rig.desk, "_page_state", lambda: state)
    rig.desk._when_idle(lambda: done.append("restarted"))
    rig.desk._do_postponed()
    assert done == []
    state = "idle"
    rig.desk._on_state(HaloState.IDLE.value)
    rig.wait(lambda: done)
    assert done == ["restarted"] and rig.desk._postponed == []


def test_a_model_that_cannot_be_saved_is_reported(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.ollama.is_there = True
    rig.start()

    def fixed(_: object) -> None:
        raise desk_module.Refused("Set in the environment or .env: ollama_model")

    monkeypatch.setattr(rig.desk, "_change", fixed)
    with pytest.raises(RuntimeError, match="Set in the environment"):
        rig.ask("console", "setup_get", part="model", model="qwen3:4b")


def test_the_model_that_sees_is_downloaded_without_replacing_the_chosen_one(rig: Rig) -> None:
    rig.ollama.is_there = True
    rig.start()
    assert rig.ask("console", "setup")["vision"] == {"ready": False, "size": pc.VISION.size}
    rig.ask("console", "setup_get", part="vision")
    assert rig.ollama.steps[-1] == "pull qwen3-vl:4b-instruct"
    assert rig.desk.settings.ollama_model == "qwen3:8b"
    assert rig.ask("console", "setup")["vision"]["ready"]


def test_what_waited_for_a_call_is_done_after_it(rig: Rig) -> None:
    rig.start()
    done: list[str] = []
    rig.desk._call = "a call"
    rig.desk._when_idle(lambda: done.append("restarted"))
    pump()
    assert done == []
    rig.desk._end_call("")
    rig.wait(lambda: done)


def test_a_model_chosen_after_the_download_is_kept(rig: Rig) -> None:
    rig.ollama.is_there = True
    rig.start()
    rig.desk._call = "a call"
    rig.ask("console", "setup_get", part="model", model="qwen3:4b")
    assert rig.desk.settings.ollama_model == "qwen3:8b"
    rig.desk._change({"ollama_model": "mine:7b"})
    rig.desk._call = ""
    rig.desk._do_postponed()
    assert rig.desk.settings.ollama_model == "mine:7b"


def test_downloads_leave_room_for_everything_else(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    go_on = Event()
    monkeypatch.setattr(rig.desk, "_use_tool", lambda *_, **__: go_on.wait(10))
    rig.start()
    for part in ("speech", "hands", "model", "vision"):
        rig.send("console", "setup_get", part=part, model="qwen3:4b")
    assert "vision" in rig.ask("console", "setup")
    for part in ("speech", "hands", "model", "vision"):
        rig.ask("console", "setup_stop", part=part)
    rig.desk._jobs.clear()
    go_on.set()
