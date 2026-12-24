"""Every tool that Jarvis has."""

from collections.abc import Callable
from typing import Any

from jarvis.actions.apps import AppList, list_apps_spec, open_app_spec
from jarvis.actions.browser import open_url_spec
from jarvis.actions.clipboard import read_clipboard_spec, write_clipboard_spec
from jarvis.actions.desktop import (
    close_app_spec,
    focus_window_spec,
    list_windows_spec,
    maximize_window_spec,
    minimize_window_spec,
    take_screenshot_spec,
    type_text_spec,
    without_limits,
)
from jarvis.actions.files import (
    create_file_spec,
    open_file_spec,
    rename_file_spec,
    search_files_spec,
)
from jarvis.actions.media import (
    get_volume_spec,
    press_media_key_spec,
    set_mute_spec,
    set_volume_spec,
)
from jarvis.actions.memory import recall_memory_spec, save_memory_spec
from jarvis.actions.plans import (
    briefing_spec,
    cancel_reminder_spec,
    change_todo_spec,
    get_plans_spec,
    set_reminder_spec,
)
from jarvis.actions.play import play_on_spotify_spec, play_video_spec
from jarvis.actions.registry import ToolSpec
from jarvis.actions.screen import Target, screen_specs
from jarvis.actions.sums import calculate_spec
from jarvis.actions.system import (
    get_system_status_spec,
    get_time_spec,
    lock_pc_spec,
    restart_pc_spec,
    shut_down_pc_spec,
    sleep_pc_spec,
)
from jarvis.actions.weather import describe, get_weather_in_spec, get_weather_spec
from jarvis.actions.windows import OSBackend
from jarvis.brain.provider import LLMError
from jarvis.config import PROJECT_ROOT, Settings
from jarvis.safety.sandbox import FileSandbox
from jarvis.services.weather import Weather
from jarvis.store import Store

# These depend on the settings, the saved keys or the window, so they may be missing.
OPTIONAL_TOOLS = frozenset(
    {
        "save_memory",
        "recall_memory",
        "set_reminder",
        "cancel_reminder",
        "change_todo",
        "get_plans",
        "get_briefing",
        "get_weather",
        "get_weather_in",
        "set_speaking_speed",
        "read_screen",
        "click_control",
        "fill_control",
        "scroll_window",
        "press_shortcut",
        "press_changing_shortcut",
        "press_key",
        "click",
        "research_web",
        "create_image",
        "propose_code",
        "save_export",
        "open_windows_settings",
    }
)


def daily_briefing(
    backend: OSBackend,
    settings: Settings,
    store: Store,
    cancelled: Callable[[], bool],
    weather: Weather | None = None,
) -> ToolSpec[Any]:
    source = weather or Weather()

    def say_weather() -> str:
        if not settings.uses_weather:
            return ""
        try:
            return describe(source.forecast(settings.weather_city, cancelled), "today")
        except LLMError as exc:
            return str(exc)

    return briefing_spec(backend, store, settings.display_name, say_weather)


def build_specs(
    backend: OSBackend,
    settings: Settings,
    cancelled: Callable[[], bool],
    *,
    apps: AppList | None = None,
    store: Store | None = None,
    on_target: Callable[[Target], None] = lambda _: None,
) -> list[ToolSpec[Any]]:
    full_control = settings.full_control and not settings.read_only
    if full_control:
        backend = without_limits(backend)
    apps = apps or AppList(backend, settings.allowed_apps)
    sandbox = FileSandbox(
        settings.workspace_dir, settings.file_roots, protected=[PROJECT_ROOT, settings.data_dir]
    )
    weather = Weather()
    memory = (
        [
            save_memory_spec(store),
            recall_memory_spec(store),
            set_reminder_spec(backend, store),
            cancel_reminder_spec(backend, store),
            change_todo_spec(backend, store),
            get_plans_spec(backend, store),
            daily_briefing(backend, settings, store, cancelled, weather),
        ]
        if store
        else []
    )
    outdoors = (
        [
            get_weather_spec(weather, settings.weather_city, cancelled),
            get_weather_in_spec(weather, cancelled),
        ]
        if settings.uses_weather
        else []
    )
    screen = (
        screen_specs(backend, cancelled, on_target, apps=apps if full_control else None)
        if settings.uses_screen
        else []
    )
    return [
        get_time_spec(backend),
        get_system_status_spec(backend),
        calculate_spec(),
        open_app_spec(backend, apps),
        list_apps_spec(apps),
        close_app_spec(backend, apps),
        get_volume_spec(backend),
        set_volume_spec(backend),
        set_mute_spec(backend),
        press_media_key_spec(backend),
        lock_pc_spec(backend),
        sleep_pc_spec(backend),
        restart_pc_spec(backend),
        shut_down_pc_spec(backend),
        take_screenshot_spec(backend, settings.screenshots_dir),
        list_windows_spec(backend),
        focus_window_spec(backend, apps),
        minimize_window_spec(backend, apps),
        maximize_window_spec(backend, apps),
        type_text_spec(backend, apps, cancelled),
        read_clipboard_spec(backend, model_is_local=settings.model_is_local),
        write_clipboard_spec(backend),
        open_file_spec(backend, sandbox),
        search_files_spec(sandbox, cancelled),
        create_file_spec(sandbox),
        rename_file_spec(sandbox),
        open_url_spec(backend),
        play_video_spec(backend, cancelled),
        play_on_spotify_spec(backend, cancelled),
        *memory,
        *outdoors,
        *screen,
    ]
