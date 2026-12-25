"""
Copyright (c) 2026 綦恒智
Email: bmscriptsbox@163.com
SPDX-License-Identifier: MIT
SPDX-License-Identifier: LicenseRef-Commons-Clause
"""
from .hotkeyManager import get_hotkey_manager, HotkeyManager
from .double_monitor import get_double_monitor
from .mouse_monitor import get_mouse_monitor
from .clipboard_monitor import get_clipboard_monitor
from .wake_hotkey_monitor import (
    get_wake_hotkey_monitor, WakeHotkeyMonitor,
    canonical_hotkey, is_valid_wake_hotkey, get_wake_hotkey,
)

__all__ = [get_hotkey_manager, get_double_monitor, get_mouse_monitor, get_clipboard_monitor, HotkeyManager,
           get_wake_hotkey_monitor, WakeHotkeyMonitor, canonical_hotkey, is_valid_wake_hotkey, get_wake_hotkey]