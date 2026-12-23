"""Every tool that Jarvis has."""

from collections.abc import Callable
from typing import Any

from jarvis.actions.apps import open_app_spec
from jarvis.actions.browser import open_url_spec
from jarvis.actions.clipboard import read_clipboard_spec, write_clipboard_spec
from jarvis.actions.desktop import (
    close_app_spec,
    focus_window_spec,
    list_windows_spec,
    minimize_window_spec,
    take_screenshot_spec,
    type_text_spec,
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
from jarvis.actions.registry import ToolSpec
from jarvis.actions.system import (
    get_system_status_spec,
    get_time_spec,
    lock_pc_spec,
    restart_pc_spec,
    shut_down_pc_spec,
    sleep_pc_spec,
)
from jarvis.actions.windows import OSBackend
from jarvis.config import PROJECT_ROOT, Settings
from jarvis.safety.sandbox import FileSandbox


def build_specs(
    backend: OSBackend, settings: Settings, cancelled: Callable[[], bool]
) -> list[ToolSpec[Any]]:
    apps = settings.allowed_apps
    sandbox = FileSandbox(
        settings.workspace_dir, settings.file_roots, protected=[PROJECT_ROOT, settings.data_dir]
    )
    return [
        get_time_spec(backend),
        get_system_status_spec(backend),
        open_app_spec(backend, apps),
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
        type_text_spec(backend, apps, cancelled),
        read_clipboard_spec(backend, model_is_local=settings.model_is_local),
        write_clipboard_spec(backend),
        open_file_spec(backend, sandbox),
        search_files_spec(sandbox, cancelled),
        create_file_spec(sandbox),
        rename_file_spec(sandbox),
        open_url_spec(backend),
    ]
