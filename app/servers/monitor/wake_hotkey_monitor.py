"""
Copyright (c) 2026 綦恒智
Email: bmscriptsbox@163.com
SPDX-License-Identifier: MIT
SPDX-License-Identifier: LicenseRef-Commons-Clause

组合快捷键唤醒：按配置的全局组合键（如 ctrl+space）呼出面板。
"""
from PySide6.QtCore import QObject, Signal

from app.utils import BM_LOG


MODIFIER_ORDER = ('ctrl', 'alt', 'shift', 'windows')


def canonical_hotkey(hotkey) -> str:
    """规范化组合键：小写、去空白、修饰键按固定顺序排列"""
    parts = [p.strip().lower() for p in str(hotkey or '').split('+') if p.strip()]
    if not parts:
        return ''
    # 统一键名别名：win == windows、del == delete，避免同一组合被当成两个不同热键
    parts = [{'win': 'windows', 'del': 'delete'}.get(p, p) for p in parts]
    mods = [m for m in MODIFIER_ORDER if m in parts]
    others = [p for p in parts if p not in MODIFIER_ORDER]
    return '+'.join(mods + others)


def is_valid_wake_hotkey(key: str) -> bool:
    """允许「至少一个修饰键 + 一个主键」或单独的 F 功能键，拒绝纯修饰键/裸键"""
    key = canonical_hotkey(key)
    if not key:
        return False
    parts = key.split('+')
    others = [p for p in parts if p not in MODIFIER_ORDER]
    if len(others) != 1:
        return False
    if len(parts) == 1:
        name = others[0]
        return name.startswith('f') and name[1:].isdigit()
    return True


def get_wake_hotkey() -> str:
    """读取当前配置的面板呼出组合快捷键（规范化后的字符串）"""
    try:
        from app.data import ConfigDatabase
        config = ConfigDatabase().get_all() or {}
        return canonical_hotkey(config.get('shortcut_key_wake'))
    except Exception:
        return ''


class WakeHotkeyMonitor(QObject):
    """全局组合快捷键唤醒监听器（单例）"""
    triggered = Signal()
    _instance = None

    def __new__(cls, *args, **kwargs):
        if not cls._instance:
            cls._instance = super(WakeHotkeyMonitor, cls).__new__(cls)
        return cls._instance

    def __init__(self):
        if not hasattr(self, '_initialized'):
            super().__init__()
            self._initialized = True
            self._kb = None
            self._hook = None
            self._hotkey = ''
            self._running = False

    @property
    def hotkey(self) -> str:
        return self._hotkey

    def start(self):
        """启动监听（幂等）"""
        if self._running:
            return
        import keyboard as kb
        self._kb = kb
        try:
            from app.data import ConfigDatabase
            config = ConfigDatabase().get_all() or {}
            self._hotkey = canonical_hotkey(config.get('shortcut_key_wake'))
        except Exception as e:
            BM_LOG.warning(f"读取组合快捷键唤醒配置失败: {e}")
            self._hotkey = ''
        self._running = True
        self._register()

    def _register(self):
        self._hook = None
        if not self._hotkey:
            return True
        try:
            self._hook = self._kb.add_hotkey(
                self._hotkey, self._on_triggered, suppress=False)
            return True
        except Exception as e:
            BM_LOG.warning(f"组合快捷键唤醒注册失败 {self._hotkey}: {e}")
            self._hook = None
            return False

    def _unregister(self):
        if self._kb and self._hook is not None:
            try:
                self._kb.remove_hotkey(self._hook)
            except Exception:
                pass
        self._hook = None

    def _on_triggered(self):
        self.triggered.emit()

    def validate_hotkey(self, hotkey) -> bool:
        """用真实 add_hotkey 预检组合键是否可注册（不落库）"""
        key = canonical_hotkey(hotkey)
        if not key:
            return True
        if not is_valid_wake_hotkey(key):
            return False
        if self._running and self._hook is not None and key == self._hotkey:
            return True
        import keyboard as kb
        hook = None
        try:
            hook = kb.add_hotkey(key, lambda: None, suppress=False)
            return True
        except Exception:
            return False
        finally:
            if hook is not None:
                try:
                    kb.remove_hotkey(hook)
                except Exception:
                    pass

    def update_configs(self, new_hotkey=None) -> bool:
        """运行时更新组合键；未启动时只记录，等 start() 统一读取"""
        if new_hotkey is None:
            return True
        target = canonical_hotkey(new_hotkey)
        if not self._running:
            self._hotkey = target
            return True
        old = self._hotkey
        self._unregister()
        self._hotkey = target
        if self._register():
            return True
        # 注册失败：回滚旧组合键
        self._hotkey = old
        self._register()
        return False

    def stop(self):
        self._running = False
        self._unregister()


def get_wake_hotkey_monitor() -> WakeHotkeyMonitor:
    return WakeHotkeyMonitor()
