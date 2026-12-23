"""What Windows UI Automation says about the control that would receive typed text."""

import re
from _ctypes import COMError
from functools import cache
from typing import Any

import comtypes.client
from pydantic import BaseModel

_EDIT, _COMBO_BOX, _DOCUMENT = 50004, 50003, 50030
_HAS_TEXT, _HAS_VALUE, _IS_READ_ONLY = 30040, 30043, 30046
_CLASS_NAME, _CHILDREN = 30012, 2
_TIMEOUT_MS = 1000


class FocusedField(BaseModel):
    editable: bool
    password: bool


@cache
def _automation() -> Any:
    module = comtypes.client.GetModule("UIAutomationCore.dll")
    client = comtypes.client.CreateObject(module.CUIAutomation8, interface=module.IUIAutomation2)
    # The defaults would let a hung app block Jarvis for 20 seconds.
    client.ConnectionTimeout = client.TransactionTimeout = _TIMEOUT_MS
    return client


def focused_field() -> FocusedField | None:
    """Describe the control with the keyboard focus, or return None if Windows cannot tell."""
    try:
        element = _automation().GetFocusedElement()
        kind = element.CurrentControlType
        if element.GetCurrentPropertyValue(_HAS_VALUE):
            writable = not element.GetCurrentPropertyValue(_IS_READ_ONLY)
        else:
            writable = bool(element.GetCurrentPropertyValue(_HAS_TEXT))
        return FocusedField(
            editable=writable
            and kind in (_EDIT, _COMBO_BOX, _DOCUMENT)
            # A terminal inside an editor such as VS Code.
            and not re.search(
                "xterm|terminal", f"{element.CurrentClassName} {element.CurrentName}", re.I
            ),
            password=bool(element.CurrentIsPassword),
        )
    except (COMError, OSError, ValueError):
        return None


def chromium_name(window: int) -> str | None:
    """Return the name that a Chromium window gives to screen readers.

    It can end in "(Private)" or "(Incognito)" when the title does not say so. None means that it
    could not be read.
    """
    try:
        client = _automation()
        is_root_view = client.CreatePropertyCondition(_CLASS_NAME, "RootView")
        root = client.ElementFromHandle(window).FindFirst(_CHILDREN, is_root_view)
        return str(root.CurrentName or "") if root else None
    except (COMError, OSError, ValueError):
        return None
