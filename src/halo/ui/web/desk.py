"""Answers the web pages: what they ask for, what they are told, and which windows are shown."""

import base64
import json
import os
import re
import sqlite3
import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from threading import Event
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, get_args
from uuid import uuid4

from PySide6.QtCore import QStandardPaths, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QGuiApplication

from halo import __version__, credentials, preferences
from halo.actions.catalog import daily_briefing
from halo.actions.memory import edit_memory_spec, forget_memory_spec, save_memory_spec
from halo.actions.plans import (
    announce,
    change_todo_spec,
    remove_reminder_spec,
    remove_todo_spec,
    set_reminder_spec,
    tick_todo_spec,
)
from halo.actions.registry import ActionRegistry, ActionResult, ToolSpec
from halo.actions.screen import Target
from halo.actions.windows import OSBackend, WindowsBackend
from halo.audio.devices import AudioDeviceError, count_microphones, devices_in_use, list_devices
from halo.audio.interfaces import SpeechError
from halo.audio.levels import BANDS, Levels
from halo.audio.loop import VoiceLoop, is_stop_phrase
from halo.audio.mic_test import run_mic_test
from halo.brain.fast_path import Assistant
from halo.brain.provider import LLMError
from halo.config import Settings
from halo.controller import HaloState, Line, ToolCall
from halo.credentials import Service
from halo.safety.approval import CardApprovalProvider, PendingApproval
from halo.safety.audit import AuditLogger, AuditRecord, contains_secret, redact_words
from halo.safety.policy import RiskTier, SafetyPolicy
from halo.services.code import holds_key
from halo.services.models import list_models, open_provider, test_model
from halo.services.pc import Ollama
from halo.services.research import Format, Table, export_table
from halo.store import ChatTurn, Reminder, Store, timestamp
from halo.ui.app import Engine, RouterFactory
from halo.ui.approval_card import ApprovalCard, describe_arguments
from halo.ui.settings_dialog import device_names
from halo.ui.theme import title_of, visible
from halo.ui.web import panels, setup
from halo.ui.web.host import WebHost, to_logical
from halo.ui.web.placement import BAR_WIDTH, MAX_BAR, MIN_BAR, VIEWS, card_height
from halo.ui.web.prefs import (
    appearance,
    control_mode,
    executor_name,
    settings_id,
    to_changes,
    to_prefs,
    with_choice,
)
from halo.ui.web.shortcut import GlobalShortcut
from halo.vision.hands import missing_hand_files

if TYPE_CHECKING:
    from halo.ui.camera import HandCamera, Seen

SERVICES: tuple[Service, ...] = get_args(Service)
MAX_GOAL = 4096
TABLE_FORMATS: dict[str, Format] = {"csv": "csv", "tsv": "tsv", "json": "json", "ndjson": "ndjson"}
_MAX_TABLES = 5
_METER_MS = 33
_ACK_MS = 45_000
_MIC_CHECK_MS = 5000
_CLOCK_MS = 1000
# How often each kind is repeated until someone presses Stop, Esc or the talk key.
_RINGS = {"alarm": 8, "timer": 2}
# Between attempts to open a lost microphone again, unless one was plugged in.
_MIC_RETRY_S, _MAX_MIC_RETRY_S = 30.0, 900.0
_BUSY = "Finish the current task first"
_STALE = "Settings changed in another window. Refresh and review your changes."
_MODES = {
    "drive": {"read_only": False, "full_control": False},
    "full": {"read_only": False, "full_control": True},
    "background": {"read_only": True, "full_control": False},
}
_STATES = {
    HaloState.TRANSCRIBING: "running",
    HaloState.THINKING: "running",
    HaloState.ACTING: "running",
    HaloState.SPEAKING: "running",
    HaloState.AWAITING_APPROVAL: "review",
}
_VOICE_MODES = {
    HaloState.IDLE: "listening",
    HaloState.LISTENING: "listening",
    HaloState.SPEAKING: "speaking",
}
_PHASES = {"ok": "verified", "failed": "unverified", "interrupted": "stopped"}
# What the Voice page shows for a tool. Others get a plain "done".
_RECEIPTS = {
    "save_memory": "saved",
    "recall_memory": "searched",
    "read_screen": "inspected",
    "look_at_screen": "inspected",
    "research_web": "research",
    "create_image": "studio",
}
# Characters that surely fit on one line of the approval card.
_CARD_WIDTH = 54
_TIERS = {
    RiskTier.READ: "Only reads. You asked to confirm it.",
    RiskTier.LOW: "Low risk. Asked because of what came before, or by your settings.",
    RiskTier.SENSITIVE: "Changes something outside Halo. Asked every time.",
    RiskTier.FORBIDDEN: "Forbidden",
}
# These need new audio or a new talk key. Everything else only needs a new assistant.
_AUDIO = {
    *("microphone", "wake_word", "input_device", "output_device"),
    *("voice", "ptt_key", "stt_engine"),
}
_COSMETIC = {"theme", "display_name", "timezone", "onboarded", "start_muted", "gestures"}
_PLAN_TOOLS = {
    *("set_reminder", "cancel_reminder", "change_todo"),
    *("remove_reminder", "tick_todo", "remove_todo"),
}
_TABS = {"session", "voice", "research", "studio", "plans", "memory", "code", "connections"}
_IMAGE = re.compile(r"data:image/(?:png|jpeg|webp);base64,")
_CONFIRM_ONLY = {"card", "review"}
_WIDGET_ONLY = {
    "resize_widget",
    "move_widget",
    "widget_size",
    "focus_command",
    "voice_open",
    "voice_close",
    "voice_input",
    "voice_meter",
}
_SHARED = {
    "appearance",
    "snapshot",
    "conversation",
    "chat_index",
    "new_chat",
    "switch_chat",
    "clear_chat",
    "run",
    "stop",
    "mode",
    "select_model",
    "list_models",
    "enable_screen",
    "show",
    "hide",
    "permission",
    "open_chat_link",
    "open_asset",
    "ack",
    "dismiss_intro",
}


class Refused(ValueError):
    """The page shows the message to the user."""


class _Later:
    """The reply comes when the work is done."""


LATER = _Later()


class Data(dict[str, Any]):
    """What a page sent. Nothing in it is trusted."""

    def text(self, name: str, limit: int = MAX_GOAL) -> str:
        value = self.get(name)
        if not isinstance(value, str):
            raise Refused("Missing input")
        if len(value) > limit:
            raise Refused("That is too long")
        return value

    def number(self, name: str, low: float, high: float) -> float:
        value = self.get(name)
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise Refused("Missing input")
        if not low <= value <= high:
            raise Refused("That number is out of range")
        return value


class Caller(NamedTuple):
    surface: str
    call: int


@dataclass(eq=False, slots=True)
class _Job:
    caller: Caller | None
    done: Callable[[Any], object]
    stopped: Event = field(default_factory=Event)
    # Stop and Esc are for what Halo does, and not for a large download.
    lasts: bool = False


@dataclass(eq=False, slots=True)
class _Card:
    pending: PendingApproval
    nonce: str
    payload: dict[str, Any]
    height: int


@dataclass(eq=False, slots=True)
class _Request:
    goal: str = ""
    caller: Caller | None = None
    spoken: bool = False
    in_call: bool = False
    finished: bool = False


class Desk(Engine):
    """Halo with the web windows. Runs on the thread that owns them, except where noted."""

    has_console = True
    _job_done = Signal(object, bool, object)
    _chat_opened = Signal()
    _step_made = Signal(object)
    _tool_started = Signal(object)
    _table_ready = Signal(object, str)
    _image_ready = Signal(str, str)
    _mic_level = Signal(object)
    # The part, and how many bytes of how many. As floats, because an int of Qt ends at 2 GB.
    _download_moved = Signal(str, float, float)

    def __init__(
        self,
        build_router: RouterFactory,
        settings: Settings,
        store: Store,
        host: WebHost,
        *,
        open_page: Callable[[str], None] = os.startfile,
        downloads: Path | None = None,
        backend: OSBackend | None = None,
        open_camera: "Callable[[Path], HandCamera] | None" = None,
        ollama: Ollama | None = None,
    ) -> None:
        super().__init__(build_router, settings, store)
        self.store = store
        self.host = host
        self.settings = settings
        # Used when the web card cannot be shown.
        self.fallback_card = ApprovalCard()
        self._open_page = open_page
        self._backend = backend or WindowsBackend()
        self._downloads = downloads or Path(
            QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DownloadLocation)
        )
        # Four downloads can run for hours, and everything else needs room beside them.
        self._pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="desk")
        self._jobs: list[_Job] = []
        self._mic_test: _Job | None = None
        self._keys: dict[str, bool] = {}
        self._secrets: list[str] = []
        self._microphones: list[str] = []
        self._requests: dict[str, _Request] = {}
        self._tables: deque[dict[str, Any]] = deque(maxlen=_MAX_TABLES)
        self._table_serial = 0
        self._cards: list[_Card] = []
        self._shown: _Card | None = None
        self._confirm_works = False
        self._state = HaloState.IDLE
        self._problem = ""
        self._call = ""
        self._call_muted = False
        self._acks: dict[str, tuple[Caller, str]] = {}
        self._view = "compose"
        self._voice_page = False
        self._widget_was_visible = False
        self._sequence = 0
        self._last_event = time.perf_counter()
        self._quitting = False
        self._meter = QTimer(self)
        self._meter.setInterval(_METER_MS)
        self._meter.timeout.connect(self._send_levels)
        self._mic_check = QTimer(self)
        self._mic_check.setInterval(_MIC_CHECK_MS)
        self._mic_check.timeout.connect(self._recover_microphone)
        self._clock = QTimer(self)
        self._clock.setInterval(_CLOCK_MS)
        self._clock.timeout.connect(self._ring_due)
        self._open_camera = open_camera or _camera_of_pc
        self._camera: HandCamera | None = None
        self._camera_state = {"state": "off", "message": ""}
        self._watches_hand = False
        self._ollama = ollama or Ollama()
        self._downloads_running: dict[str, _Job] = {}
        # How far each download is, and its size, in bytes.
        self._loads: dict[str, list[int]] = {}
        # Waits until no request is running.
        self._postponed: list[Callable[[], None]] = []
        self._mic_count = 0
        self._mic_retry_at = 0.0
        self._mic_delay = _MIC_RETRY_S
        place = store.place()
        pin, width = place.get("pin"), place.get("width")
        self._pin: tuple[float, float] | None = (float(pin[0]), float(pin[1])) if pin else None
        self._bar = max(MIN_BAR, min(MAX_BAR, int(width or BAR_WIDTH)))
        self.shortcut = ""

        queued = Qt.ConnectionType.QueuedConnection
        for signal, slot in (
            (self._bridge.state, self._on_state),
            (self._bridge.state, self.tray.set_state),
            (self._bridge.message, self._on_problem),
            (self._bridge.ask, self._ask),
            (self._bridge.answered, self._answered),
            (self._bridge.line, self._on_event),
            (self._bridge.target, self._show_target),
            (self._bridge.ready, self._on_ready),
            (self._job_done, self._finish_job),
            (self._chat_opened, self._on_chat_opened),
            (self._step_made, self._on_step),
            (self._tool_started, self._on_tool_started),
            (self._table_ready, self._add_table),
            (self._image_ready, self._open_image),
            (self._mic_level, self._on_mic_level),
            (self._download_moved, self._on_download),
        ):
            signal.connect(slot, queued)
        host.called.connect(self._on_call)
        host.close_requested.connect(self._on_close)
        host.focus_changed.connect(self._on_focus)
        host.died.connect(self._on_died)
        self.tray.console_requested.connect(self.host.show_console)
        self.tray.toggle_requested.connect(self.toggle_tile)
        self.tray.stop_requested.connect(self.stop_everything)
        self.tray.settings_requested.connect(self.show_settings)
        QGuiApplication.styleHints().colorSchemeChanged.connect(self._follow_theme)

    def start(self, *, hidden: bool = False) -> None:
        self._mic_check.start()
        self._clock.start()
        self._read_keys()
        self._run_job(None, _microphone_names, self._set_microphones)
        self._follow_theme()
        self.host.load()
        self.tray.icon.show()
        if not hidden:
            self.reveal()
            if self._lacks_parts:
                self.host.show_console()
        if self.settings.llm_provider == "ollama" and self._ollama.program() is not None:
            self._run_job(None, self._start_ollama, lambda _: None)
        self.controller.start()
        self._follow_camera()

    def come_forward(self) -> None:
        self.host.show_console()

    def close_windows(self) -> None:
        self._deny_card()
        self.host.close()

    def shut_down(self) -> None:
        self._quitting = True
        if self._camera is not None:
            self._camera.stop()
        self._stop_jobs()
        self._meter.stop()
        self._clock.stop()
        self.controller.shut_down()
        self._ollama.close()
        for request in self._requests.values():
            self._refuse_caller(request, "Halo is closing.")
        self.fallback_card.hide()
        self.host.close()
        self.tray.icon.hide()
        self._pool.shutdown(wait=False, cancel_futures=True)

    # Calls from the pages

    @Slot(str, int, str, str)
    def _on_call(self, surface: str, call: int, op: str, body: str) -> None:
        caller = Caller(surface, call)
        try:
            data = json.loads(body)
            if not isinstance(data, dict):
                raise Refused("Missing input")
            value = self.handle(caller, op, Data(data))
        except (ValueError, LLMError) as exc:
            self.host.reply(surface, call, False, preferences.summarize(exc))
        except Exception as exc:
            self.host.reply(surface, call, False, f"Something went wrong ({type(exc).__name__}).")
        else:
            if value is not LATER:
                self.host.reply(surface, call, True, {"ok": True} if value is None else value)

    def handle(self, caller: Caller, op: str, data: Data) -> object:
        """Return the reply, None for a plain "ok", or LATER."""
        surface = caller.surface
        if op == "appearance":
            return appearance(self.settings.theme)
        if surface == "confirm" and op not in _CONFIRM_ONLY:
            raise Refused("Review window only")
        if surface == "overlay":
            raise Refused("This surface has no controls")
        if surface != "confirm" and op in _CONFIRM_ONLY:
            raise Refused("Only the review window can answer")
        if surface == "widget" and op not in _SHARED | _WIDGET_ONLY:
            raise Refused("Open the console for this control")
        if surface == "console" and op in _WIDGET_ONLY:
            raise Refused("Only the command bar can do this")
        handler = getattr(self, f"_op_{op}", None) if op.isidentifier() else None
        if handler is None:
            raise Refused("Halo does not have this feature")
        result: object = handler(caller, data)
        return result

    def _tell(self, kind: str, payload: object = None, *surfaces: str) -> None:
        for surface in surfaces or ("console", "widget"):
            self.host.emit(surface, kind, {} if payload is None else payload)

    def notify(self, message: str, *, error: bool = True) -> None:
        self._tell("notice", {"message": message, "error": error})

    # Settings

    def _base(self) -> dict[str, Any]:
        prefs = to_prefs(self.settings)
        return {
            "prefs": prefs,
            "settings_id": settings_id(prefs),
            "settings_recovery": False,
            "executor": executor_name(prefs),
            "mode": prefs["control_mode"],
            "state": self._page_state(),
            "needs": self._needs(),
            "keys": dict(self._keys),
            "sources": {name: "vault" for name, saved in self._keys.items() if saved},
            "router_key": False,
            "local_key_tested": False,
            "local_key_url": self.settings.local_server_url,
            "claude_token": False,
            "permissions": {
                "capture": False,
                "accessibility": True,
                "monitor": True,
                "monitor_allowed": True,
                "microphone": self.settings.microphone and not self._microphone_problem,
            },
            "cost": [0, 0, 0],
            "appearance": appearance(self.settings.theme),
            "microphones": self._microphones,
            "lacks_parts": self._lacks_parts,
            "camera": self._camera_state | {"ready": self._can_see_hands()},
        }

    def _needs(self) -> str:
        provider = self.settings.llm_provider
        names = {"anthropic": "Anthropic", "openai": "OpenAI", "compatible": "provider"}
        if provider in names and not self._keys.get(provider):
            name = names[provider]
            return f"Add your {name} key in Connections, or choose the free model on this PC."
        if provider == "local_server" and not self.settings.local_server_model:
            return "Enter the model of your local server in Connections."
        return self._problem

    def _page_state(self) -> str:
        if self._call and self._state is HaloState.SPEAKING:
            return "idle"
        return _STATES.get(self._state, "idle")

    def _send_settings(self) -> None:
        self._tell("settings", self._base())

    def _read_keys(self) -> None:
        self._secrets = []
        if self._environment_key is not None:
            self._secrets.append(self._environment_key.get_secret_value())
        for service in SERVICES:
            try:
                key = credentials.load_key(service)
                self._keys[service] = key is not None
                if key:
                    self._secrets.append(key)
            except credentials.CredentialError as exc:
                self._keys[service] = False
                self.notify(str(exc))
        if self._environment_key is not None:
            self._keys["anthropic"] = True

    def _expect_current(self, data: Data) -> None:
        if data.get("expected") != settings_id(to_prefs(self.settings)):
            raise Refused(_STALE)

    def _expect_quiet(self) -> None:
        busy = self._page_state() != "idle" or any(
            job.caller and not job.lasts for job in self._jobs
        )
        if busy or self._call:
            raise Refused("Finish the current task or voice call before switching connections")

    def _change(self, changes: Mapping[str, Any]) -> None:
        """Save and use new settings. Raises ValueError if they are not valid."""
        if not changes:
            return
        if locked := changes.keys() & preferences.fixed_by_environment():
            raise Refused(f"Set in the environment or .env: {', '.join(sorted(locked))}")
        preferences.save(dict(changes))
        if changes.keys() & {"compatible_url", "local_server_url"}:
            # Their keys belong to one address.
            self._read_keys()
        self._use(Settings(), changes.keys())

    def _use(self, settings: Settings, changed: "set[str] | Any") -> None:
        goes_online = self.settings.model_is_local and not settings.model_is_local
        self.settings = self._with_key(settings)
        names = set(changed)
        if goes_online and any(turn.local for turn in self.store.conversation()):
            self.notify(
                "What you said to the AI on this PC in this chat is not sent to the online model.",
                error=False,
            )
        if names & _AUDIO or self._relay is None:
            if names - _COSMETIC:
                self._end_call("Settings changed")
                self.controller.restart()
        elif names - _COSMETIC:
            self._relay.refresh()
        if "theme" in names:
            self._follow_theme()
        self._follow_camera()
        self._send_settings()

    @Slot()
    def _settings_saved(self) -> None:
        """The native settings window saved something."""
        try:
            settings = Settings()
        except ValueError as exc:
            self.notify(preferences.explain(exc))
            return
        self._read_keys()
        self._use(settings, {"microphone"})

    @Slot()
    def _follow_theme(self) -> None:
        self.host.set_theme(self.settings.theme)
        self._tell("theme", appearance(self.settings.theme), "overlay", "confirm")

    def _op_snapshot(self, caller: Caller, data: Data) -> object:
        return {
            **self._base(),
            "app_version": __version__,
            "shortcut": self.shortcut,
            "widget_width": self._bar,
            "native_glass": False,
            "wayland": False,
            "supports": {
                "platform": "windows",
                "desktop_control": True,
                "takeover_monitor": True,
                "screen_capture": False,
                "tab_batches": False,
                "displays": False,
                "window_actions": False,
                "system_commands": False,
                "grok_composer": False,
                "credential_store": True,
                "global_shortcut": bool(self.shortcut),
                "content_protection": True,
            },
            "isolated_profile": False,
            "smoke": False,
            "voice_active": bool(self._call),
        }

    def _op_prefs(self, caller: Caller, data: Data) -> object:
        self._expect_current(data)
        changes = to_changes(data.get("draft"), self.settings)
        if changes.keys() - _COSMETIC:
            self._expect_quiet()
        if any(isinstance(value, str) and contains_secret(value) for value in changes.values()):
            raise Refused("Keep credentials out of preferences")
        self._change(changes)
        return None

    def _op_select_model(self, caller: Caller, data: Data) -> object:
        self._expect_current(data)
        self._expect_quiet()
        draft = with_choice(self.settings, data.get("field"), data.get("choice"))
        self._change(to_changes(draft, self.settings))
        return None

    def _op_mode(self, caller: Caller, data: Data) -> object:
        mode = data.text("mode", 20)
        if mode not in _MODES:
            raise Refused("Halo has three modes: Safety, Full control and Read only")
        if self._page_state() != "idle":
            raise Refused("Stop the active run before changing mode")
        changes: dict[str, Any] = dict(_MODES[mode])
        if data.get("setup") is True:
            changes["onboarded"] = True
        self._change({k: v for k, v in changes.items() if v != getattr(self.settings, k)})
        return None

    def _op_enable_screen(self, caller: Caller, data: Data) -> object:
        wanted = data.get("screen", True) is True
        if data.get("pixels") is True:
            raise Refused("Halo does not send pictures of windows to a model")
        if wanted != self.settings.read_screen:
            self._expect_quiet()
            self._change({"read_screen": wanted})
        return None

    def _op_dismiss_intro(self, caller: Caller, data: Data) -> object:
        if not self.settings.onboarded:
            self._change({"onboarded": True})
        return None

    def _op_open_settings(self, caller: Caller, data: Data) -> object:
        self.show_settings()
        return None

    def _op_auth_status(self, caller: Caller, data: Data) -> object:
        missing = {"state": "missing", "plan": None}
        return {
            "profiles": {"codex": [], "claude": []},
            "gws": False,
            "drafts": False,
            "login": None,
            "accounts": {"codex": missing, "claude": missing},
            "workspace_signed_in": False,
        }

    def _op_key(self, caller: Caller, data: Data) -> object:
        self._expect_current(data)
        self._expect_quiet()
        name = data.text("name", 20)
        if name not in SERVICES:
            raise Refused("Unknown service")
        self._save_key(name, data.text("value").strip())
        return None

    def _save_key(self, service: Service, value: str) -> None:
        if value:
            credentials.save_key(service, value)
        else:
            credentials.delete_key(service)
        self._read_keys()
        if self._relay is not None:
            self._relay.refresh()
        else:
            self.controller.restart()
        self._send_settings()

    def _op_local_key(self, caller: Caller, data: Data) -> object:
        self._expect_current(data)
        self._expect_quiet()
        value = str(data.get("value") or "").strip()
        if data.get("action") == "forget":
            self._save_key("local", "")
            return None
        if not self.settings.local_server_model:
            raise Refused("Enter the model of your local server in Connections first")
        if value:
            self._save_key("local", value)
        settings = self.settings.model_copy(update={"llm_provider": "local_server"})
        return self._run_job(
            caller, lambda stop: test_model(settings, cancelled=stop), lambda _: None
        )

    def _op_reload_keys(self, caller: Caller, data: Data) -> object:
        self._expect_current(data)
        self._read_keys()
        self._run_job(None, _microphone_names, self._set_microphones)
        self._send_settings()
        return None

    def _drafted(self, data: Data) -> Settings:
        if "draft" not in data:
            self._expect_current(data)
            return self.settings
        return self._with_key(preferences.candidate(to_changes(data["draft"], self.settings)))

    def _op_list_models(self, caller: Caller, data: Data) -> object:
        if caller.surface == "widget" and "draft" in data:
            raise Refused("Open the console for this control")
        settings = self._drafted(data)
        vessel = to_prefs(settings)["vessel"]
        return self._run_job(
            caller,
            lambda stop: list_models(settings, cancelled=stop),
            lambda models: {"models": models, "provider": vessel},
        )

    def _op_test_provider(self, caller: Caller, data: Data) -> object:
        settings = self._drafted(data)
        vessel = to_prefs(settings)["vessel"]
        return self._run_job(
            caller,
            lambda stop: test_model(settings, cancelled=stop),
            lambda ms: {"ok": True, "provider": vessel, "ms": ms},
        )

    def _op_check_hover(self, caller: Caller, data: Data) -> object:
        self._expect_current(data)
        if data.get("test") != "text":
            raise Refused("Halo does not send pictures to a model")
        settings = self.settings
        return self._run_job(
            caller,
            lambda stop: test_model(settings, cancelled=stop),
            lambda _: {"status": "passed"},
        )

    def _op_permission(self, caller: Caller, data: Data) -> object:
        spec = panels.windows_settings_spec(self._open_page)
        args: dict[str, object] = {"page": data.text("kind", 20)}
        return self._run_job(
            caller, lambda stop: self._use_tool(spec, args, "Open settings", stop), lambda _: None
        )

    def _op_quit(self, caller: Caller, data: Data) -> object:
        QTimer.singleShot(0, self.tray.quit_requested.emit)
        return None

    # Requests

    def _op_run(self, caller: Caller, data: Data) -> object:
        identity, goal = data.text("id", 100), data.text("goal").strip()
        if not identity or not goal:
            raise Refused("Missing input")
        return self._submit(caller, identity, goal)

    def _submit(
        self, caller: Caller, identity: str, goal: str, call: ToolCall | None = None
    ) -> object:
        if identity in self._requests:
            raise Refused("This request was already sent")
        if is_stop_phrase(goal):
            self._stop()
            raise Refused("Stopped")
        if not self.controller.submit(goal, identity, call):
            if self.controller.state is HaloState.ERROR and not self.controller.opening:
                self.controller.restart()
                raise Refused("Halo is trying again. Send it once more in a moment.")
            if self._loop is None:
                raise Refused("Halo is still starting. Try again in a moment.")
            raise Refused("Finish or stop the current task first.")
        self._requests[identity] = _Request(goal, caller)
        return LATER

    def _op_open_chat_link(self, caller: Caller, data: Data) -> object:
        url = data.text("url", 2048)
        return self._submit(caller, uuid4().hex, f"Open {url}", ("open_url", {"url": url}))

    def _op_stop(self, caller: Caller, data: Data) -> object:
        self._stop()
        return None

    def _stop(self, *, end_call: bool = False) -> None:
        self.controller.stop()
        self._stop_jobs()
        if end_call:
            self._end_call("Call ended")
        self._tell("halt", {"end_voice": end_call})

    @Slot()
    def stop_everything(self) -> None:
        self._stop(end_call=True)

    def _op_resume(self, caller: Caller, data: Data) -> object:
        raise Refused("There is no paused run")

    def _op_conversation(self, caller: Caller, data: Data) -> object:
        return [turn.model_dump() | {"trace": None} for turn in self.store.conversation()]

    def _op_chat_index(self, caller: Caller, data: Data) -> object:
        return self.store.chat_index()

    def _op_new_chat(self, caller: Caller, data: Data) -> object:
        self._change_chat("new_chat", self.store.new_chat)
        return None

    def _op_switch_chat(self, caller: Caller, data: Data) -> object:
        chat = int(data.number("id", 1, 2**62))
        self._change_chat("switch_chat", lambda: self.store.switch_chat(chat))
        return None

    def _op_clear_chat(self, caller: Caller, data: Data) -> object:
        self._change_chat("clear_chat", self.store.clear_chat)
        return None

    def _change_chat(self, action: str, change: Callable[[], None]) -> None:
        if self._page_state() != "idle" or any(not r.finished for r in self._requests.values()):
            raise Refused(_BUSY)
        self._end_call("Call ended")
        change()
        if self._relay is not None:
            self._relay.open_chat(self._remembered())
        self._tell("chat_changed", {**self.store.chat_index(), "action": action})

    def _remembered(self) -> list[tuple[str, str]]:
        """What the chosen model may be told of the open chat."""
        online = not self.settings.model_is_local
        return [
            (turn.goal, turn.text)
            for turn in self.store.conversation()
            if not turn.error and not (online and turn.local)
        ]

    @Slot()
    def _on_chat_opened(self) -> None:
        self._tell("chat_changed", {**self.store.chat_index(), "action": "new_chat"})

    @Slot(object)
    def _on_event(self, line: Line) -> None:
        """Pass on what happens to a request."""
        request = self._requests.setdefault(line.request, _Request())
        if line.kind == "request":
            request.goal, request.spoken = line.text, line.spoken
            request.in_call = bool(self._call) and line.spoken
            if request.in_call:
                self._say("user", line.text)
            else:
                from_widget = request.caller is None or request.caller.surface == "widget"
                if from_widget:
                    self._resize("expanded")
                    self.host.show_widget()
                self._tell(
                    "request",
                    {
                        "req_id": line.request,
                        "goal": line.text,
                        "desktop": False,
                        "widget": from_widget,
                    },
                )
        elif line.kind == "answer":
            self._answer(line, request)
        elif line.kind == "error":
            self._fail(line, request)
        elif line.kind == "notice":
            self.notify(line.text, error=False)
        elif line.kind == "call_ended":
            self._end_call(line.text)
        else:
            self._requests.pop(line.request, None)
            if request.goal and not request.finished:
                self._refuse(line.request, request, "Stopped")
            if request.goal:
                self._tell("settled", {"req_id": line.request})

    def _answer(self, line: Line, request: _Request) -> None:
        request.finished = True
        result = {"req_id": line.request, "answer": line.text, "via": line.via}
        if request.in_call:
            self._say("agent", line.text)
            self._tell("voice", {"id": self._call, "type": "turn"})
        else:
            for surface in ("console", "widget"):
                if request.caller is not None and request.caller.surface == surface:
                    self.host.reply(surface, request.caller.call, True, result)
                else:
                    self._tell("result", result, surface)
        self._save_turn(line, request, error=False)

    def _fail(self, line: Line, request: _Request) -> None:
        if request.in_call or not request.goal:
            self.notify(line.text)
            request.finished = True
        else:
            self._refuse(line.request, request, line.text)
        if request.goal:
            self._save_turn(line, request, error=True)

    def _refuse(self, identity: str, request: _Request, message: str) -> None:
        for surface in ("console", "widget"):
            if request.caller is None or request.caller.surface != surface:
                self._tell("run_error", {"req_id": identity, "message": message}, surface)
        self._refuse_caller(request, message)

    def _refuse_caller(self, request: _Request, message: str) -> None:
        if request.caller is not None and not request.finished:
            self.host.reply(request.caller.surface, request.caller.call, False, message)
        request.finished = True

    def _save_turn(self, line: Line, request: _Request, *, error: bool) -> None:
        turn = ChatTurn(
            id=line.request,
            at=timestamp(),
            goal=redact_words(request.goal, self._secrets),
            text=redact_words(line.text, self._secrets)[:6000],
            via=line.via,
            error=error,
            local=self.settings.model_is_local,
        )
        try:
            self.store.save_turn(turn)
        except sqlite3.Error:
            self.notify("This answer could not be saved to the chat.")
        else:
            self._tell("turn_saved", {"id": line.request})

    @Slot(str)
    def _on_state(self, state: str) -> None:
        self._state = HaloState(state)
        self._tell("state", {"state": self._page_state()})
        if self._postponed and self._page_state() == "idle":
            # Later, because this one may be in the middle of ending a request.
            QTimer.singleShot(0, self, self._do_postponed)
        if self._call:
            mode = _VOICE_MODES.get(self._state, "thinking")
            self._tell("voice", {"id": self._call, "type": "mode", "mode": mode})

    def _when_idle(self, act: Callable[[], None]) -> None:
        """Do what would end a request once none is running. Raises ValueError if done now."""
        if self._page_state() == "idle" and not self._call:
            act()
        else:
            self._postponed.append(act)

    def _do_postponed(self) -> None:
        if self._page_state() != "idle" or self._call:
            return
        acts, self._postponed = self._postponed, []
        for act in acts:
            try:
                act()
            except (ValueError, OSError) as exc:
                self.notify(str(exc))

    @Slot(str)
    def _on_problem(self, text: str) -> None:
        if self.controller.state is HaloState.ERROR:
            self._problem = text
            self._end_call(text)
            for identity, request in list(self._requests.items()):
                if not request.finished:
                    self._refuse(identity, request, text)
            self._requests.clear()
            self._send_settings()
        self.notify(text)

    @Slot()
    def _on_ready(self) -> None:
        self._problem = ""
        # The old session took its call with it.
        self._end_call("Settings changed")
        if self._loop is not None:
            self._loop.speaks_typed = False
        self._send_settings()

    # These run on the worker thread.

    def _show(self, text: str) -> None:
        """The pages get events instead of lines."""

    def _on_write(self, record: AuditRecord) -> None:
        super()._on_write(record)
        now = time.perf_counter()
        elapsed = (now - self._last_event) * 1000
        self._last_event = now
        if record.event != "intent":
            self._step_made.emit((record, self._thinking, elapsed, self._current_request()))
            self._thinking = 0.0
        else:
            self._thinking = elapsed
            self._tool_started.emit((record, self._current_request()))

    _thinking = 0.0

    def _on_line(self, line: Line) -> None:
        if line.kind == "request":
            self._last_event = time.perf_counter()
            self._thinking = 0.0
        elif line.kind == "answer" and self._relay is not None and self._relay.asked_model:
            line = line.model_copy(update={"via": executor_name(to_prefs(self.settings))})
        super()._on_line(line)

    def _current_request(self) -> str:
        return self._loop.request if self._loop is not None else ""

    def _opened(self, loop: VoiceLoop, assistant: Assistant) -> None:
        assistant.open_chat(self._remembered())
        assistant.on_new_chat = self._open_new_chat

    def _open_new_chat(self) -> None:
        self.store.new_chat()
        self._chat_opened.emit()

    def _extra_tools(
        self, settings: Settings, cancelled: Callable[[], bool]
    ) -> tuple[Sequence[ToolSpec[Any]], Sequence[str]]:
        keys = {
            name: key
            for name in ("firecrawl", "google")
            if not settings.local_only and (key := credentials.load_key(name))
        }
        tools = panels.model_tools(
            keys,
            lambda table: self._table_ready.emit(table, "voice"),
            lambda image, params: self._image_ready.emit(image, params.prompt),
            cancelled,
        )
        return tools, list(keys.values())

    # Activity

    @Slot(object)
    def _on_step(self, made: tuple[AuditRecord, float, float, str]) -> None:
        record, thinking, elapsed, request = made
        self._sequence += 1
        ran = record.event in _PHASES
        step = {
            "req_id": request or record.call_id,
            "sequence": self._sequence,
            "step": 0,
            "at": timestamp(),
            "mode": control_mode(self.settings),
            "phase": _PHASES.get(record.event, "blocked"),
            "message": _step_name(record)[:220],
            "reason": visible(record.detail or "")[:200],
            "elapsed_ms": elapsed if ran else 0,
            "clocks": {
                "capture": 0,
                "ax_scan": 0,
                "decision": thinking if record.approval in {None, "not_required"} else 0,
                "safety": 0,
                "dispatch": elapsed if ran else 0,
                "feedback": 0,
            },
            "pick": None,
            "rect": None,
            "source": "Halo",
        }
        self._tell("step", step)
        if record.tool in _PLAN_TOOLS:
            self._tell("plans", None, "console")
        if self._is_in_call(request):
            tool = self._tool_event("tool", record)
            self._tell("voice", {**tool, "ok": record.event == "ok"})
        try:
            self.store.log_step(step)
        except sqlite3.Error:
            self.notify("The activity list could not be saved. The audit log is not affected.")

    def _is_in_call(self, request: str) -> bool:
        known = self._requests.get(request)
        return bool(self._call) and known is not None and known.in_call

    def _tool_event(self, kind: str, record: AuditRecord) -> dict[str, Any]:
        return {
            "id": self._call,
            "type": kind,
            "callId": record.call_id,
            "name": record.tool,
            "receipt": _RECEIPTS.get(record.tool, ""),
        }

    @Slot(object)
    def _on_tool_started(self, made: tuple[AuditRecord, str]) -> None:
        record, request = made
        if self._is_in_call(request):
            self._tell("voice", self._tool_event("tool_started", record))

    def _op_history(self, caller: Caller, data: Data) -> object:
        return self.store.steps(120)[::-1]

    def _op_clear(self, caller: Caller, data: Data) -> object:
        self.store.clear_steps()
        return None

    # Approval

    @Slot(object)
    def _ask(self, pending: PendingApproval) -> None:
        request = pending.request
        rows = describe_arguments(request.args_json)
        # What it is about comes first, and each value apart, so that none can pass for another.
        details = [{"label": label, "value": value} for label, value in rows]
        details.append({"label": "", "value": request.description})
        texts = [f"{row['label']} {row['value']}" for row in details]
        lines = sum(1 + len(line) // _CARD_WIDTH for text in texts for line in text.split("\n"))
        nonce = uuid4().hex
        payload = {
            "nonce": nonce,
            "req_id": self._current_request(),
            "label": title_of(request.tool),
            "context": " · ".join(value for _, value in rows)[:300] or request.description,
            "reason": request.irreversible or _TIERS[request.tier],
            "details": details,
            "probability": None,
            "rect": {"x": 0, "y": 0, "w": 0, "h": 0},
            "expires": int((time.time() + pending.seconds_left) * 1000),
        }
        self._cards.append(_Card(pending, nonce, payload, card_height(lines)))
        self._show_card()

    def _show_card(self) -> None:
        if self._shown is not None or not self._cards:
            return
        self._shown = card = self._cards[0]
        if not self._confirm_works:
            self.fallback_card.ask(card.pending)
            return
        self._tell("review", card.payload, "confirm")
        self.host.show_card(card.height)

    @Slot(object)
    def _answered(self, pending: PendingApproval) -> None:
        self.fallback_card.answered(pending)
        self._cards = [card for card in self._cards if card.pending is not pending]
        if self._shown is not None and self._shown.pending is pending:
            self._shown = None
            self.host.hide("confirm")
        self._show_card()

    def _deny_card(self) -> None:
        if self._shown is not None:
            self._shown.pending.decide(False)

    def _op_card(self, caller: Caller, data: Data) -> object:
        self._confirm_works = True
        return self._shown.payload if self._shown is not None else None

    def _op_review(self, caller: Caller, data: Data) -> object:
        card, allow = self._shown, data.get("allow")
        if card is None:
            raise Refused("No pending action")
        if data.get("nonce") != card.nonce or not card.pending.seconds_left:
            raise Refused("Approval expired or incorrect")
        if not isinstance(allow, bool):
            raise Refused("Missing input")
        if allow and not (self.host.is_visible("confirm") and self.host.card_is_armed()):
            raise Refused("Wait a moment, then approve")
        card.pending.decide(allow)
        self.host.hide("confirm")
        return {"acked": True}

    # Windows

    def _resize(
        self,
        view: str,
        *,
        width: float | None = None,
        height: float | None = None,
        anchor: bool = False,
    ) -> None:
        self._view = view
        self.host.resize_widget(
            view, bar=self._bar, width=width, height=height, pin=self._pin, anchor=anchor
        )

    @Slot()
    def reveal(self) -> None:
        if self._page_state() != "idle" or self._call:
            view = "compact"
        else:
            view = "compose" if self.settings.onboarded else "welcome"
        self._resize(view, anchor=True)
        self.host.show_widget(focus=True)
        self._tell("focus", {"view": view}, "widget")

    def _is_idle(self) -> bool:
        return self._page_state() == "idle" and not self._call

    @Slot()
    def toggle(self) -> None:
        """The keyboard shortcut."""
        focused = self.host.is_visible("widget") and self.host.widget_has_focus()
        if focused and self._is_idle() and self._view != "compact":
            self._hide_widget()
        else:
            self.reveal()

    @Slot()
    def toggle_tile(self) -> None:
        """A click on the tray icon."""
        folded = self._view in {"compact", "pebble"}
        if self.host.is_visible("widget") and self._is_idle() and not folded:
            self._hide_widget()
        else:
            self.reveal()

    def _hide_widget(self) -> None:
        self._end_call("Call ended")
        if self._page_state() != "idle":
            self._stop()
        self.host.hide("widget")

    @Slot(str)
    def _on_close(self, surface: str) -> None:
        if surface == "confirm":
            self._deny_card()
        elif surface == "widget":
            self._hide_widget()
        elif surface == "console":
            self._hide_console()

    def _hide_console(self) -> None:
        self.host.hide("console")
        if self._voice_page and self._call:
            # Never a call without a window that can end it.
            self._voice_page = False
            self.host.show_widget()
            self._tell("voice_workspace_closed", {}, "console")

    @Slot(bool)
    def _on_focus(self, focused: bool) -> None:
        self._tell("widget_key" if focused else "widget_blur", {}, "widget")

    @Slot(str)
    def _on_died(self, surface: str) -> None:
        if surface == "confirm":
            self._confirm_works = False
            self._deny_card()
        elif surface == "widget":
            self._end_call("The window of the call closed")
        for request in self._requests.values():
            if request.caller is not None and request.caller.surface == surface:
                request.caller = None

    def _op_show(self, caller: Caller, data: Data) -> object:
        surface = data.text("surface", 20)
        if surface == "widget":
            self.reveal()
        elif surface == "console":
            self.host.show_console()
            if isinstance(tab := data.get("tab"), str):
                if tab not in _TABS:
                    raise Refused("Unknown page")
                self._tell("navigate", {"tab": tab, "panel": data.get("panel")}, "console")
        else:
            raise Refused("Invalid surface")
        return None

    def _op_hide(self, caller: Caller, data: Data) -> object:
        if caller.surface == "widget":
            self._hide_widget()
        else:
            self._on_close("console")
        return None

    def _op_resize_widget(self, caller: Caller, data: Data) -> object:
        view = data.text("view", 20)
        if view not in VIEWS:
            raise Refused("Unknown widget size")
        sizes = {
            name: data.number(name, 0, 10_000) if data.get(name) is not None else None
            for name in ("width", "height")
        }
        if sizes["height"] is None or self._page_state() == "idle":
            self._resize(view, width=sizes["width"], height=sizes["height"])
        return None

    def _op_move_widget(self, caller: Caller, data: Data) -> object:
        self._pin = self.host.move_widget(data.number("x", 0, 800), data.number("y", 0, 600))
        if data.get("done") is True:
            self._save_place()
        return None

    def _op_widget_size(self, caller: Caller, data: Data) -> object:
        if data.get("reset") is True:
            self._pin, self._bar = None, BAR_WIDTH
        else:
            self._bar = max(MIN_BAR, min(MAX_BAR, int(data.number("width", 0, 10_000))))
        self._save_place()
        self._resize("controls", anchor=data.get("reset") is True)
        return None

    def _save_place(self) -> None:
        self.store.save_place({"pin": self._pin, "width": self._bar})

    def _op_focus_command(self, caller: Caller, data: Data) -> object:
        self.host.show_widget(focus=True)
        return None

    def _op_voice_minimize(self, caller: Caller, data: Data) -> object:
        self.host.minimize_console()
        return None

    @Slot(object)
    def _show_target(self, target: Target) -> None:
        box = to_logical(target.x, target.y, target.width, target.height)
        self._hide_console()
        self._tell("focus_target", {"phase": "target", "step": 1}, "overlay")
        self.host.show_target(box, 0.85)

    # Hand gestures

    def _can_see_hands(self) -> bool:
        return not missing_hand_files(self.settings.models_dir)

    def _follow_camera(self) -> None:
        if not (self.settings.gestures and self._can_see_hands()):
            if self._camera is not None:
                self._camera.stop()
            return
        if self._camera is None:
            try:
                self._camera = self._open_camera(self.settings.models_dir)
            except (ImportError, OSError) as exc:
                self._on_camera("error", f"The camera cannot be used ({type(exc).__name__}).")
                return
            self._camera.changed.connect(self._on_camera)
            self._camera.seen.connect(self._on_seen)
            self._camera.gesture.connect(self._on_gesture)
        self._camera.start()

    @Slot(str, str)
    def _on_camera(self, state: str, message: str) -> None:
        self._camera_state = {"state": state, "message": message}
        self._tell("camera", self._camera_state | {"ready": self._can_see_hands()}, "console")

    @Slot(object)
    def _on_seen(self, seen: "Seen") -> None:
        if self._watches_hand and self.host.is_visible("console"):
            self._tell("hand", {"points": seen.points, "pose": seen.pose}, "console")

    def _op_watch_hand(self, caller: Caller, data: Data) -> object:
        self._watches_hand = data.get("on") is True
        return None

    # Set-up

    @property
    def _lacks_parts(self) -> bool:
        return not setup.is_ready(self.settings, "speech")

    def _op_setup(self, caller: Caller, data: Data) -> object:
        settings, ollama = self.settings, self._ollama
        return self._run_job(
            caller, lambda _: setup.status(settings, ollama), lambda s: s | {"busy": self._loads}
        )

    def _op_setup_get(self, caller: Caller, data: Data) -> object:
        part, settings = data.get("part"), self.settings
        if part not in ("speech", "hands", "model", "vision"):
            raise Refused("Choose what to download")
        if part in self._downloads_running:
            raise Refused("This is already being downloaded")
        model = data.text("model", 180) if part == "model" else settings.vision_model

        def tell(done: int, total: int) -> None:
            self._download_moved.emit(part, done, total)

        def work(stop: Callable[[], bool]) -> ActionResult:
            if part in ("model", "vision"):
                spec: ToolSpec[Any] = setup.model_spec(self._ollama, tell, stop)
                return self._use_tool(spec, {"model": model}, "Set-up page", stop)
            return self._use_tool(
                setup.files_spec(settings, tell, stop), {"part": part}, "Set-up page", stop
            )

        def use_model() -> None:
            # The user may have chosen another one in the meantime.
            if model != self.settings.ollama_model == settings.ollama_model:
                self._change({"ollama_model": model})

        def done(result: ActionResult) -> object:
            if part == "speech":
                self._when_idle(self.controller.restart)
            elif part == "model":
                self._when_idle(use_model)
            self._follow_camera()
            self._send_settings()
            return {"message": result.message}

        self._loads[part] = [0, 0]
        self._downloads_running[part] = self._start_job(caller, work, done, lasts=True)
        return LATER

    def _op_setup_stop(self, caller: Caller, data: Data) -> object:
        if job := self._downloads_running.get(str(data.get("part"))):
            job.stopped.set()
        return None

    @Slot(str, float, float)
    def _on_download(self, part: str, done: float, total: float) -> None:
        if part in self._loads:
            self._loads[part] = [int(done), int(total)]
            self._tell("download", {"part": part, "done": done, "total": total}, "console")

    def _forget_download(self, job: _Job) -> None:
        for part, running in list(self._downloads_running.items()):
            if running is job:
                del self._downloads_running[part], self._loads[part]

    def _op_setup_ollama(self, caller: Caller, data: Data) -> object:
        return self._run_job(caller, self._start_ollama, lambda _: None)

    def _start_ollama(self, stop: Callable[[], bool]) -> ActionResult:
        return self._use_tool(setup.start_spec(self._ollama, stop), {}, "Set-up", stop)

    def _op_ollama_site(self, caller: Caller, data: Data) -> object:
        self._open_page("https://ollama.com/download/windows")
        return None

    def _op_setup_repair(self, caller: Caller, data: Data) -> object:
        if self._downloads_running:
            raise Refused("Wait for the download first")
        settings = self.settings
        return self._run_job(
            caller,
            lambda stop: self._use_tool(setup.repair_spec(settings, stop), {}, "Set-up page", stop),
            lambda result: {"message": result.message},
        )

    def _op_autostart(self, caller: Caller, data: Data) -> object:
        on = data.get("on") is True
        return self._run_job(
            caller,
            lambda stop: self._use_tool(setup.autostart_spec(), {"on": on}, "Set-up page", stop),
            lambda _: None,
        )

    @Slot(str)
    def _on_gesture(self, gesture: str) -> None:
        """A gesture can start listening, stop or turn a page. It never answers an approval."""
        if gesture == "fist":
            self.stop_everything()
            self.host.hide("widget")
        elif self._cards or self._state is HaloState.AWAITING_APPROVAL:
            return
        elif gesture == "thumbs_up":
            if not self._listen_once():
                return
        elif self.host.is_visible("console"):
            self._tell("swipe", {"to": "next" if gesture == "swipe_left" else "last"}, "console")
        self._tell("gesture", {"name": gesture}, "console")

    def _listen_once(self) -> bool:
        if self._call or self._mic_test is not None:
            return False
        if not self.settings.microphone or self._microphone_problem:
            self.notify(self._microphone_problem or "The microphone is off in Connections.")
        elif self._loop is not None and self._state in {HaloState.IDLE, HaloState.SPEAKING}:
            self._loop.listen_once()
            return True
        return False

    # Voice

    def _op_voice_open(self, caller: Caller, data: Data) -> object:
        identity = data.text("id", 100)
        if data.get("service") != "halo" or not self.settings.microphone:
            raise Refused("Voice settings changed. Try again.")
        if self._call:
            raise Refused("A call is already active")
        if self._loop is None:
            raise Refused("Halo is still starting. Try again in a moment.")
        if self._mic_test is not None:
            raise Refused("Finish the microphone test first")
        if self._microphone_problem:
            if self._page_state() != "idle" or self.controller.opening:
                raise Refused(self._microphone_problem)
            # The cause may be gone by now, for example after plugging in a headset.
            self.controller.restart()
            raise Refused(f"{self._microphone_problem} Trying again. Press it again in a moment.")
        if not identity:
            raise Refused("Missing input")
        self._call, self._call_muted = identity, data.get("muted") is True
        self._loop.start_call(muted=self._call_muted)
        self._meter.start()
        self._tell("voice_state", {"active": True, "id": identity})
        return {"id": identity}

    def _op_voice_close(self, caller: Caller, data: Data) -> object:
        if data.get("id") == self._call:
            self._end_call("Call ended")
        return None

    def _end_call(self, message: str) -> None:
        if not self._call:
            return
        identity, self._call = self._call, ""
        self._meter.stop()
        if self._loop is not None:
            self._loop.end_call()
        self._tell("voice", {"id": identity, "type": "ended", "message": message})
        self._tell("voice_state", {"active": False, "id": identity})
        if self._postponed:
            QTimer.singleShot(0, self, self._do_postponed)

    def _op_voice_input(self, caller: Caller, data: Data) -> object:
        if not self._call or data.get("id") != self._call or self._loop is None:
            raise Refused("Voice session closed")
        kind = data.get("kind")
        if kind == "mute":
            self._call_muted = data.get("value") == "1"
            self._loop.mute(self._call_muted)
        elif kind == "interrupt":
            self._loop.cancel()
        else:
            raise Refused("Invalid voice input")
        return None

    @Slot()
    def _send_levels(self) -> None:
        levels = self._loop.levels() if self._loop is not None else Levels()
        heard = Levels().microphone if self._call_muted else levels.microphone
        payload = {
            "id": self._call,
            "input": heard.volume,
            "output": levels.voice.volume,
            "mic_bands": heard.bands,
            "reply_bands": levels.voice.bands,
        }
        self._tell("voice_meter_tick", payload, "widget")

    def _op_voice_meter(self, caller: Caller, data: Data) -> object:
        """The widget draws the wave, and the console shows the same one."""
        if self._call and data.get("id") == self._call and self.host.is_visible("console"):
            meter = {
                "id": self._call,
                "input": data.number("input", 0, 1),
                "output": data.number("output", 0, 1),
                "status": data.text("status", 48),
                "muted": data.get("muted") is True,
                "mic_bands": _bands(data.get("mic_bands")),
                "reply_bands": _bands(data.get("reply_bands")),
            }
            self._tell("voice_meter", meter, "console")
        return None

    def _say(self, role: Literal["user", "agent"], text: str) -> None:
        payload = {"id": self._call, "type": "text", "role": role, "text": text, "final": True}
        self._tell("voice", payload)

    def _op_voice_toggle(self, caller: Caller, data: Data) -> object:
        want = data.get("want")
        if want not in {"start", "end"}:
            raise Refused("Missing input")
        identity = uuid4().hex
        self._acks[identity] = (caller, "widget")
        if not self._voice_page:
            self.host.show_widget()
        self._tell("voice_toggle", {"want": want, "reqId": identity}, "widget")
        QTimer.singleShot(_ACK_MS, self, lambda: self._forget_ack(identity))
        return LATER

    def _forget_ack(self, identity: str) -> None:
        if ack := self._acks.pop(identity, None):
            self.host.reply(*ack[0], False, "The controls did not answer in time. Try again.")

    def _op_ack(self, caller: Caller, data: Data) -> object:
        identity = data.text("reqId", 100)
        ack = self._acks.get(identity)
        if ack is None or ack[1] != caller.surface:
            raise Refused("No matching UI request")
        del self._acks[identity]
        if data.get("acked") is True:
            self.host.reply(*ack[0], True, {"acked": True, "reqId": identity})
        else:
            self.host.reply(*ack[0], False, str(data.get("error") or "Voice did not start"))
        return None

    def _op_ui_ack(self, caller: Caller, data: Data) -> object:
        return None

    def _op_voice_mute(self, caller: Caller, data: Data) -> object:
        self._tell("voice_mute", {}, "widget")
        return None

    def _op_voice_interrupt(self, caller: Caller, data: Data) -> object:
        self._tell("voice", {"type": "requested_stop"}, "widget")
        return None

    def _op_voice_workspace(self, caller: Caller, data: Data) -> object:
        active = data.get("active") is True
        if active and not self._voice_page:
            self._widget_was_visible = self.host.is_visible("widget")
            self.host.hide("widget")
        elif not active and self._voice_page and self._widget_was_visible:
            self.host.show_widget()
        self._voice_page = active
        return None

    def _op_mic_test(self, caller: Caller, data: Data) -> object:
        if data.get("action") == "stop":
            if self._mic_test is not None:
                self._mic_test.stopped.set()
            return None
        if self._call or self._mic_test is not None:
            raise Refused("Finish the voice call or the test first")
        settings = self.settings

        def run(cancelled: Callable[[], bool]) -> str:
            def report(level: int, message: str) -> None:
                self._mic_level.emit({"active": True, "level": level / 100, "message": message})

            report(0, "Loading speech recognition...")
            result = run_mic_test(
                settings,
                on_ready=lambda: report(0, "Say something, then pause."),
                on_level=lambda level: report(level, "Say something, then pause."),
                cancelled=cancelled,
            )
            return str(result)

        if self._loop is not None:
            self._loop.rest(True)
        self._mic_test = self._start_job(None, run, self._end_mic_test)
        return None

    @Slot()
    def _recover_microphone(self) -> None:
        """Nobody presses anything to say "Hey Halo", so a lost microphone is looked for again."""
        if not (self.settings.microphone and self.settings.wake_word):
            return
        count, now = count_microphones(), time.monotonic()
        is_lost = self._loop is not None and self._loop.microphone_lost
        if not (is_lost or self._microphone_problem):
            self._mic_count = count
            if now > self._mic_retry_at + _MIC_RETRY_S:
                self._mic_delay = _MIC_RETRY_S
            return
        if self._page_state() != "idle" or self._mic_test is not None or self.controller.opening:
            return
        is_new = count != self._mic_count
        self._mic_count = count
        if count and (is_new or now >= self._mic_retry_at):
            self._mic_retry_at = now + self._mic_delay
            self._mic_delay = min(2 * self._mic_delay, _MAX_MIC_RETRY_S)
            self.controller.restart()

    def _end_mic_test(self, result: object) -> None:
        self._mic_test = None
        if self._loop is not None:
            self._loop.rest(False)
        self._on_mic_level({"active": False, "level": 0, "message": str(result)})

    @Slot(object)
    def _on_mic_level(self, payload: object) -> None:
        self._tell("mic_test", payload, "console")

    def _set_microphones(self, names: list[str]) -> None:
        self._microphones = names
        self._send_settings()

    # Work that takes a while

    def _start_job(
        self,
        caller: Caller | None,
        work: Callable[[Callable[[], bool]], Any],
        done: Callable[[Any], object],
        *,
        lasts: bool = False,
    ) -> _Job:
        job = _Job(caller, done, lasts=lasts)
        self._jobs.append(job)

        def run() -> None:
            try:
                result, ok = work(job.stopped.is_set), True
            except (ValueError, LLMError, AudioDeviceError, SpeechError) as exc:
                result, ok = preferences.summarize(exc), False
            except Exception as exc:
                result, ok = f"Something went wrong ({type(exc).__name__}).", False
            if not self._quitting:
                self._job_done.emit(job, ok, result)

        self._pool.submit(run)
        return job

    def _run_job(
        self,
        caller: Caller | None,
        work: Callable[[Callable[[], bool]], Any],
        done: Callable[[Any], object],
    ) -> object:
        """Reply to `caller` with what `done` makes of the result."""
        self._start_job(caller, work, done)
        return LATER

    @Slot(object, bool, object)
    def _finish_job(self, job: _Job, ok: bool, result: object) -> None:
        if job not in self._jobs:
            return
        self._jobs.remove(job)
        self._forget_download(job)
        if job.caller is None:
            if ok or job is self._mic_test:
                job.done(result)
            return
        if ok:
            try:
                value = job.done(result)
            except (ValueError, OSError) as exc:
                self.host.reply(*job.caller, False, str(exc))
                return
            self.host.reply(*job.caller, True, {"ok": True} if value is None else value)
        else:
            self.host.reply(*job.caller, False, result)

    def _stop_jobs(self) -> None:
        for job in list(self._jobs):
            if job.lasts and not self._quitting:
                continue
            job.stopped.set()
            if job.caller is not None:
                self._jobs.remove(job)
                self.host.reply(*job.caller, False, "Stopped")

    def _use_tool(
        self,
        spec: ToolSpec[Any],
        args: Mapping[str, object],
        why: str,
        cancelled: Callable[[], bool] = lambda: False,
        secrets: Sequence[str] = (),
    ) -> ActionResult:
        """Run what the user pressed through the same checks as everything else.

        Only for jobs, because it waits while the user is asked.
        """
        settings = self.settings
        overrides = {k: v for k, v in settings.policy_overrides().items() if k == spec.name}
        registry = ActionRegistry(
            [spec],
            SafetyPolicy(
                overrides, read_only=settings.read_only, full_control=settings.full_control
            ),
            CardApprovalProvider(self._bridge.ask.emit, self._bridge.answered.emit, cancelled),
            AuditLogger(settings.audit_path, secrets, self._log_step),
            cancelled,
        )
        result = registry.execute(spec.name, args, transcript=why, from_model=False)
        if not result.ok:
            raise Refused(result.message)
        return result

    def _log_step(self, record: AuditRecord) -> None:
        if record.event != "intent":
            self._step_made.emit((record, 0.0, 0.0, record.call_id))

    def _key(self, service: Service, name: str) -> str:
        if self.settings.local_only:
            raise Refused("Device only is on. Turn it off in Providers to contact a cloud service.")
        key = credentials.load_key(service)
        if key is None:
            raise Refused(f"Add your {name} key in Connections first")
        return key

    # Research

    def _op_research(self, caller: Caller, data: Data) -> object:
        key = self._key("firecrawl", "Firecrawl")
        args = {name: data[name] for name in ("query", "mode", "limit", "columns") if name in data}
        tables: list[Table] = []

        def work(cancelled: Callable[[], bool]) -> Table:
            spec = panels.research_spec(key, tables.append, cancelled, RiskTier.LOW)
            self._use_tool(spec, args, "Research page", cancelled, [key])
            return tables[0]

        return self._run_job(caller, work, lambda table: self._add_table(table, "local"))

    @Slot(object, str)
    def _add_table(self, table: Table, origin: str) -> dict[str, Any]:
        self._table_serial += 1
        dataset = {
            **table.model_dump(mode="json"),
            "id": uuid4().hex,
            "serial": self._table_serial,
            "origin": origin,
        }
        self._tables.appendleft(dataset)
        if origin != "local":
            self.host.show_console(focus=False)
        self._tell("dataset", dataset, "console")
        self._tell("dataset", {"origin": origin}, "widget")
        return dataset

    def _op_datasets(self, caller: Caller, data: Data) -> object:
        return list(self._tables)

    def _op_forget_datasets(self, caller: Caller, data: Data) -> object:
        self._tables.clear()
        return {"through": self._table_serial}

    # Studio

    def _op_studio(self, caller: Caller, data: Data) -> object:
        key = self._key("google", "Google")
        args = {name: data[name] for name in ("prompt", "ratio", "size") if name in data}
        reference = data.get("reference")
        if reference is not None and not (
            isinstance(reference, str) and _IMAGE.match(reference) and len(reference) < 50_000_000
        ):
            raise Refused("Choose a PNG, JPEG or WebP image")
        images: list[str] = []

        def work(cancelled: Callable[[], bool]) -> str:
            spec = panels.image_spec(
                key, lambda image, _: images.append(image), cancelled, RiskTier.LOW, reference
            )
            self._use_tool(spec, args, "Studio page", cancelled, [key])
            return images[0]

        return self._run_job(caller, work, lambda url: {"url": url, "size": args.get("size")})

    @Slot(str, str)
    def _open_image(self, image: str, prompt: str) -> None:
        self.host.show_console()
        self._tell("navigate", {"tab": "studio"}, "console")
        control = {"action": "load_image", "url": image, "prompt": prompt}
        self._tell("ui_request", {"reqId": uuid4().hex, "control": control}, "console")

    def _op_open_asset(self, caller: Caller, data: Data) -> object:
        image = data.text("image", 50_000_000)
        if not _IMAGE.match(image):
            raise Refused("Choose an image from the conversation")
        self._open_image(image, "")
        return None

    # Memory

    def _op_memory(self, caller: Caller, data: Data) -> object:
        query = data.text("query")
        if data.get("save") is not True:
            return {"matches": self.store.find_notes(query)}
        spec, args = save_memory_spec(self.store), {"text": query}
        return self._run_job(
            caller,
            lambda stop: self._use_tool(spec, args, "Memory page", stop),
            lambda _: {"saved": True},
        )

    def _op_forget(self, caller: Caller, data: Data) -> object:
        spec, args = forget_memory_spec(self.store), {"note": int(data.number("id", 1, 2**62))}
        return self._run_job(
            caller, lambda stop: self._use_tool(spec, args, "Memory page", stop), lambda _: None
        )

    def _op_edit_note(self, caller: Caller, data: Data) -> object:
        note = int(data.number("id", 1, 2**62))
        return self._change_item(
            caller, edit_memory_spec(self.store), {"note": note, "text": data.text("text")}
        )

    def _change_item(
        self, caller: Caller, spec: ToolSpec[Any], args: Mapping[str, object]
    ) -> object:
        """Change a note or plan. The reply is what the tool says."""

        def work(stop: Callable[[], bool]) -> str:
            result = self._use_tool(spec, args, "Page", stop)
            return f"{result.message} {result.private}".strip()

        return self._run_job(caller, work, lambda message: {"message": message})

    # Plans

    def _op_plans(self, caller: Caller, data: Data) -> object:
        return {
            "reminders": [item.model_dump() for item in self.store.reminders()],
            "todos": [item.model_dump() for item in self.store.todos()],
        }

    def _op_add_plan(self, caller: Caller, data: Data) -> object:
        args = {name: data.text(name, 300) for name in ("kind", "when", "about")}
        return self._change_item(caller, set_reminder_spec(self._backend, self.store), args)

    def _op_remove_plan(self, caller: Caller, data: Data) -> object:
        args = {"id": int(data.number("id", 1, 2**62))}
        return self._change_item(caller, remove_reminder_spec(self.store), args)

    def _op_add_todo(self, caller: Caller, data: Data) -> object:
        args = {"action": "add", "item": data.text("item", 300)}
        return self._change_item(caller, change_todo_spec(self._backend, self.store), args)

    def _op_tick_todo(self, caller: Caller, data: Data) -> object:
        args = {"id": int(data.number("id", 1, 2**62)), "done": data.get("done") is True}
        return self._change_item(caller, tick_todo_spec(self.store, time.time), args)

    def _op_remove_todo(self, caller: Caller, data: Data) -> object:
        args = {"id": int(data.number("id", 1, 2**62))}
        return self._change_item(caller, remove_todo_spec(self.store), args)

    @Slot()
    def _ring_due(self) -> None:
        """Say what is due, once Halo can speak."""
        if self.controller.opening:
            return
        try:
            due = self.store.take_due(self._backend.now().timestamp())
        except sqlite3.Error:
            return
        for item in due:
            if item.kind == "briefing":
                self._brief()
            else:
                self._ring(item)

    def _ring(self, item: Reminder) -> None:
        text = announce(item, self._backend.now().replace(tzinfo=None)).strip()
        self._speak_up(text, rings=_RINGS.get(item.kind, 1))

    def _brief(self) -> None:
        settings = self._read_settings()

        def work(cancelled: Callable[[], bool]) -> str:
            spec = daily_briefing(self._backend, settings, self.store, cancelled)
            result = self._use_tool(spec, {}, "Daily briefing", cancelled)
            return f"{result.message} {result.private}".strip()

        self._run_job(None, work, self._speak_up)

    def _speak_up(self, text: str, *, rings: int = 1) -> None:
        """Say something without a request, and show it wherever the user may be looking."""
        if self._loop is not None:
            self._loop.announce(text, rings=rings)
        self.tray.show_message(text)
        opens = self._is_idle()
        if opens:
            self._resize("expanded")
            self.host.show_widget()
        self._tell("alert", {"text": text, "opens": opens})
        self._tell("plans", None, "console")

    def _op_workflows(self, caller: Caller, data: Data) -> object:
        return []

    # Code

    def _op_propose_code(self, caller: Caller, data: Data) -> object:
        vessel = to_prefs(self.settings)["vessel"]
        if data.get("provider") != vessel:
            raise Refused("The execution model changed. Review again.")
        args = {
            "source": data.text("source", panels.MAX_SOURCE),
            "request": data.text("request"),
        }
        settings = self._read_settings()
        answers: list[str] = []

        def work(cancelled: Callable[[], bool]) -> str:
            provider = open_provider(settings, cancelled)
            self._use_tool(
                panels.code_spec(provider, answers.append), dict(args), "Code page", cancelled
            )
            return answers[0]

        return self._run_job(caller, work, lambda code: {"code": code, "vessel": vessel})

    # Files

    def _op_export(self, caller: Caller, data: Data) -> object:
        kind = data.text("format", 10)
        if kind == "jsonl":
            steps = self.store.steps(500)[::-1]
            if not steps:
                raise Refused("No actions to export yet")
            content = "".join(json.dumps(step) + "\n" for step in steps).encode()
            name = "actions"
        elif kind == "md":
            notes = self.store.all_notes()
            if not notes:
                raise Refused("No notes to export yet")
            content = "".join(f"- {n['at'][:10]}: {n['body']}\n" for n in notes).encode()
            name = "notes"
        elif kind == "png":
            prefix, _, encoded = data.text("data", 50_000_000).partition(",")
            if prefix != "data:image/png;base64":
                raise Refused("Invalid image")
            content, name = base64.b64decode(encoded, validate=True), "studio"
            if not content.startswith(b"\x89PNG\r\n\x1a\n"):
                raise Refused("Invalid PNG")
        elif kind in {"patch", "txt"}:
            text = data.text("data", 150_000)
            if not text.strip() or holds_key(text):
                raise Refused("Check your proposed change for secrets")
            content, name = text.encode(), "proposal"
        elif kind in TABLE_FORMATS:
            table = next((t for t in self._tables if t["id"] == data.get("id")), None)
            if table is None:
                raise Refused("That table expired. Choose one of the five most recent results.")
            fields = {name: table[name] for name in Table.model_fields if name in table}
            content, name = (
                export_table(Table(**fields), TABLE_FORMATS[kind]).encode("utf-8"),
                "research",
            )
        else:
            raise Refused("Choose a supported export format")
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        path = self._downloads / f"halo-{name}-{stamp}-{uuid4().hex[:4]}.{kind}"
        return self._run_job(
            caller,
            lambda cancelled: self._use_tool(
                panels.export_spec(content),
                {"path": str(path), "size": len(content)},
                "Export button",
                cancelled,
            ),
            lambda _: {"file": str(path)},
        )


PAGE = Path(__file__).with_name("page")


def open_desk(build_router: RouterFactory, settings: Settings) -> Desk:
    """Raises OSError if the built pages are missing."""
    if not (PAGE / "index.html").is_file():
        raise FileNotFoundError("the web pages are not built")
    desk = Desk(build_router, settings, Store(settings.data_dir / "halo.db"), WebHost(PAGE))
    shortcut = GlobalShortcut(desk)
    desk.shortcut = shortcut.register()
    shortcut.pressed.connect(desk.toggle)
    return desk


def _camera_of_pc(models_dir: Path) -> "HandCamera":
    # Loaded only for those who turn gestures on.
    from halo.ui.camera import Camera

    return Camera(models_dir)


def _bands(value: object) -> list[int] | None:
    if value is None:
        return None
    if not isinstance(value, list) or len(value) != BANDS:
        raise Refused("Invalid levels")
    if not all(type(band) is int and 0 <= band <= 255 for band in value):
        raise Refused("Invalid levels")
    return value


def _microphone_names(_: Callable[[], bool]) -> list[str]:
    with devices_in_use():
        devices = list_devices()
    return sorted(set(device_names(devices, "input_channels")))


def _step_name(record: AuditRecord) -> str:
    """Name the action and what it was about, as far as the audit log may hold it."""
    args = record.args if isinstance(record.args, dict) else {}
    for name in ("name", "url", "query", "percent", "path", "control", "window", "key"):
        value = args.get(name)
        if isinstance(value, dict):
            value = value.get("title")
        if isinstance(value, str | int) and not isinstance(value, bool):
            return visible(f"{title_of(record.tool)} · {value}")
    return title_of(record.tool)
