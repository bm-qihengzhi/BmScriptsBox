"""
Copyright (c) 2026 綦恒智
Email: bmscriptsbox@163.com
SPDX-License-Identifier: MIT
SPDX-License-Identifier: LicenseRef-Commons-Clause

快捷键冲突检查：脚本热键、面板组合快捷键、Windows 保留组合与其他程序占用探测。
"""
import ctypes
import sys

from xsideui import XI18N

from app.servers.monitor.wake_hotkey_monitor import (
    canonical_hotkey, get_wake_hotkey,
)


MODIFIER_ORDER = ('ctrl', 'alt', 'shift', 'windows')

# Windows 系统级保留组合（系统自身占用，注册通常直接失败）
SYSTEM_RESERVED = {
    'windows+l', 'windows+d', 'windows+e', 'windows+r', 'windows+i',
    'windows+x', 'windows+a', 'windows+s', 'windows+v', 'windows+tab',
    'windows+space', 'windows+shift+s', 'windows+ctrl+d',
    'windows+ctrl+left', 'windows+ctrl+right',
    'alt+tab', 'alt+shift+tab', 'alt+f4', 'alt+esc',
    'ctrl+alt+delete', 'ctrl+shift+esc', 'ctrl+esc',
}

# 日常高频编辑/应用快捷键：RegisterHotKey 虽能注册成功，但与复制/保存等操作
# 全面冲突，作为全局脚本热键会严重干扰正常使用，因此一律阻止保存。
COMMON_SHORTCUTS = {
    'ctrl+c', 'ctrl+v', 'ctrl+x', 'ctrl+z', 'ctrl+y', 'ctrl+a',
    'ctrl+s', 'ctrl+p', 'ctrl+o', 'ctrl+n', 'ctrl+w',
    'ctrl+f', 'ctrl+h', 'ctrl+r', 'ctrl+t', 'ctrl+k',
    'ctrl+b', 'ctrl+i', 'ctrl+u', 'ctrl+l',
    'ctrl+shift+v', 'ctrl+shift+z', 'ctrl+shift+n', 'ctrl+shift+s',
    'f5', 'f11',
}

_MOD_ALT = 0x0001
_MOD_CONTROL = 0x0002
_MOD_SHIFT = 0x0004
_MOD_WIN = 0x0008
_MOD_NOREPEAT = 0x4000

_SPECIAL_VK = {
    'space': 0x20, 'tab': 0x09, 'enter': 0x0D, 'return': 0x0D,
    'esc': 0x1B, 'escape': 0x1B, 'backspace': 0x08, 'delete': 0x2E,
    'insert': 0x2D, 'home': 0x24, 'end': 0x23,
    'page up': 0x21, 'page down': 0x22,
    'up': 0x26, 'down': 0x28, 'left': 0x25, 'right': 0x27,
    'printscreen': 0x2C, 'print screen': 0x2C, 'pause': 0x13,
    'capslock': 0x14, 'num lock': 0x90, 'scroll lock': 0x91,
    'add': 0x6B, 'subtract': 0x6D, 'multiply': 0x6A, 'divide': 0x6F,
    'decimal': 0x6E, 'plus': 0xBB, 'minus': 0xBD,
    'comma': 0xBC, 'period': 0xBE, 'slash': 0xBF,
}


def _tr(text: str) -> str:
    try:
        return XI18N.x_tr(text)
    except Exception:
        return text


def _vk_for(name: str):
    name = (name or '').strip().lower()
    if not name:
        return None
    if name.startswith('f') and name[1:].isdigit():
        num = int(name[1:])
        if 1 <= num <= 24:
            return 0x70 + num - 1
    if len(name) == 1:
        ch = name.upper()
        if 'A' <= ch <= 'Z' or '0' <= ch <= '9':
            return ord(ch)
        if sys.platform == 'win32':
            try:
                res = ctypes.windll.user32.VkKeyScanW(ord(name))
                if res != -1:
                    return res & 0xFF
            except Exception:
                return None
        return None
    if name in _SPECIAL_VK:
        return _SPECIAL_VK[name]
    if name.startswith('num_') and name[4:].isdigit():
        return ord(name[4])
    return None


def probe_external_hotkey(key: str):
    """用 Win32 RegisterHotKey 探测组合键是否已被其他程序注册。

    返回 None(空闲/无法判断)、'occupied'(ERROR_HOTKEY_ALREADY_REGISTERED)。
    注意：只能覆盖使用 RegisterHotKey 注册的程序，低级钩子程序无法探测。
    """
    if sys.platform != 'win32':
        return None
    canonical = canonical_hotkey(key)
    if not canonical or canonical in SYSTEM_RESERVED:
        return None
    parts = canonical.split('+')
    if len(parts) < 2:
        return None
    main = parts[-1]
    mods = parts[:-1]
    vk = _vk_for(main)
    if not vk:
        return None
    modifier_mask = 0
    for mod in mods:
        if mod == 'ctrl':
            modifier_mask |= _MOD_CONTROL
        elif mod == 'alt':
            modifier_mask |= _MOD_ALT
        elif mod == 'shift':
            modifier_mask |= _MOD_SHIFT
        elif mod in ('windows', 'win'):
            modifier_mask |= _MOD_WIN
        else:
            return None
    try:
        user32 = ctypes.WinDLL('user32', use_last_error=True)
        hk_id = 0x4242
        ok = user32.RegisterHotKey(None, hk_id, modifier_mask | _MOD_NOREPEAT, vk)
        if ok:
            user32.UnregisterHotKey(None, hk_id)
            return None
        err = ctypes.get_last_error()
        if err == 1409:  # ERROR_HOTKEY_ALREADY_REGISTERED
            return 'occupied'
        return None
    except Exception:
        return None


def check_hotkey_conflicts(key: str, *, exclude_script_id: str = None,
                           check_scripts: bool = True,
                           check_wake: bool = True,
                           check_system: bool = True,
                           probe_external: bool = True) -> dict:
    """检查快捷键冲突。

    返回 dict:
      key: 规范化后的组合键
      errors: 阻止保存的错误列表（本地化文案）
      warnings: 仅提示、允许保存的警告列表（本地化文案）
      script_conflict: 冲突脚本名称或空串
    """
    canonical = canonical_hotkey(key)
    result = {
        'key': canonical,
        'errors': [],
        'warnings': [],
        'script_conflict': '',
    }
    if not canonical:
        return result

    if check_scripts:
        try:
            from app.data import ScriptDatabase
            for script in ScriptDatabase.get_all_scripts():
                if not script.hotkey:
                    continue
                if exclude_script_id and str(script.id) == str(exclude_script_id):
                    continue
                if canonical_hotkey(script.hotkey) == canonical:
                    result['script_conflict'] = script.name or str(script.id)
                    result['errors'].append(
                        _tr('Shortcut conflicts with script "%1"').replace(
                            '%1', result['script_conflict']))
                    break
        except Exception:
            pass

    if check_wake:
        wake = get_wake_hotkey()
        if wake and canonical_hotkey(wake) == canonical:
            result['errors'].append(_tr('Shortcut conflicts with the wake-up shortcut'))

    if check_system and canonical in SYSTEM_RESERVED:
        result['errors'].append(_tr('This shortcut is reserved by Windows'))
    elif check_system and canonical in COMMON_SHORTCUTS:
        result['errors'].append(
            _tr('This is a common Windows shortcut and would conflict with daily use'))
    elif probe_external and not result['errors']:
        try:
            if probe_external_hotkey(canonical) == 'occupied':
                result['warnings'].append(
                    _tr('Shortcut may already be used by another program'))
        except Exception:
            pass
    return result
