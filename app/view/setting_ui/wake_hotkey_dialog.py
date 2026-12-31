"""
Copyright (c) 2026 綦恒智
Email: bmscriptsbox@163.com
SPDX-License-Identifier: MIT
SPDX-License-Identifier: LicenseRef-Commons-Clause

面板组合快捷键录制对话框：暂停后台全局监听，捕获用户按下的组合键。
"""
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout

from xsideui import (XDialog, XLabel, XPushButton, XButtonVariant, XColor, tr)

from app.utils import BM_LOG
from app.servers.monitor import (get_hotkey_manager, get_double_monitor,
                                 get_wake_hotkey_monitor)


_ALIASES = {
    'left ctrl': 'ctrl', 'right ctrl': 'ctrl',
    'ctrl left': 'ctrl', 'ctrl right': 'ctrl',
    'ctrl_l': 'ctrl', 'ctrl_r': 'ctrl',
    'left shift': 'shift', 'right shift': 'shift',
    'shift_l': 'shift', 'shift_r': 'shift',
    'left alt': 'alt', 'right alt': 'alt',
    'alt_l': 'alt', 'alt_r': 'alt',
}
_MODIFIERS = ('ctrl', 'alt', 'shift', 'windows')


class WakeHotkeyDialog(XDialog):
    hotkey_confirmed = Signal(str)
    _combo_detected = Signal(str)

    def __init__(self, current_key: str = '', parent=None):
        super().__init__(parent=parent)
        self.setModal(True)
        self.resize_content(360, 240)
        self._recorded_key = current_key or ''
        self._kb = None
        self._keyboard_hook = None
        self._monitors_paused = False
        self._combo_detected.connect(self._on_combo_received)
        # Esc/reject 只隐藏不触发 closeEvent，统一用 finished 兜底恢复全局热键
        self.finished.connect(self._on_dialog_finished)
        self._init_ui()
        self._pause_monitors()
        self._start_capture()

    def _init_ui(self):
        self.set_title(tr('Hotkey Wake-up (Combination)'))
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.addWidget(XLabel(tr('Press keys to set shortcut')))
        self.hotkey_label = XLabel(self._recorded_key or tr('Not set')).set_font_size(16)
        self.hotkey_label.setAlignment(Qt.AlignCenter)
        self.error_label = XLabel('').set_font_size(12).set_color(XColor.DANGER)
        self.error_label.setAlignment(Qt.AlignCenter)
        self.error_label.hide()
        self.save_btn = XPushButton(tr('Save'))
        self.save_btn.clicked.connect(self._save)
        self.cancel_btn = XPushButton(tr('Cancel'), color=XColor.TERTIARY,
                                      variant=XButtonVariant.OUTLINED)
        self.cancel_btn.clicked.connect(self.close)
        btn_layout = QHBoxLayout()
        btn_layout.addWidget(self.save_btn)
        btn_layout.addWidget(self.cancel_btn)
        layout.addStretch()
        layout.addWidget(self.hotkey_label, alignment=Qt.AlignCenter)
        layout.addWidget(self.error_label, alignment=Qt.AlignCenter)
        layout.addStretch()
        layout.addLayout(btn_layout)
        self.addWidget(content)

    def _start_capture(self):
        import keyboard as kb
        self._kb = kb
        self._keyboard_hook = kb.on_press(self._on_key_event)

    def _pause_monitors(self):
        if self._monitors_paused:
            return
        self._monitors_paused = True
        for getter in (get_hotkey_manager, get_double_monitor,
                       get_wake_hotkey_monitor):
            try:
                getter().stop()
            except Exception as exc:
                BM_LOG.warning(f"录制面板快捷键时暂停监听失败: {exc}")

    def _resume_monitors(self):
        if not self._monitors_paused:
            return
        self._monitors_paused = False
        for getter in (get_wake_hotkey_monitor, get_hotkey_manager,
                       get_double_monitor):
            try:
                getter().start()
            except Exception as exc:
                BM_LOG.warning(f"录制面板快捷键后恢复监听失败: {exc}")

    def _on_key_event(self, event):
        """键盘回调（背景线程）：只解析按键并 emit，不碰 Qt 控件"""
        try:
            name = (event.name or '').lower()
            name = _ALIASES.get(name, name)
            if not name or name in _MODIFIERS:
                return
            mods = [m for m in _MODIFIERS if self._kb.is_pressed(m)]
            if not mods and not (name.startswith('f') and name[1:].isdigit()):
                return
            if mods:
                combo = '+'.join(mods + [name])
            else:
                combo = name
            self._combo_detected.emit(combo)
        except Exception as exc:
            BM_LOG.error(f"处理按键事件出错: {exc}")

    def _show_validation(self, result: dict):
        errors = result.get('errors') or []
        warnings = result.get('warnings') or []
        messages = errors + warnings
        if not messages:
            self.error_label.hide()
            return
        self.error_label.set_color(XColor.DANGER if errors else XColor.WARNING)
        self.error_label.setText('\n'.join(messages))
        self.error_label.show()

    def _on_combo_received(self, combo: str):
        self._recorded_key = combo
        self.hotkey_label.setText(combo)
        from app.utils.hotkey_conflict import check_hotkey_conflicts
        self._show_validation(
            check_hotkey_conflicts(combo, check_wake=False))

    def _save(self):
        if not self._recorded_key:
            self.error_label.setText(tr('Press keys to set a shortcut first'))
            self.error_label.show()
            return
        from app.utils.hotkey_conflict import check_hotkey_conflicts
        result = check_hotkey_conflicts(self._recorded_key, check_wake=False)
        self._show_validation(result)
        if result.get('errors'):
            return
        self.hotkey_confirmed.emit(self._recorded_key)
        self.close()

    def _on_dialog_finished(self, *_args):
        self._cleanup_capture()

    def _cleanup_capture(self):
        """解除录制监听并恢复全局热键，幂等"""
        if self._keyboard_hook is not None and self._kb is not None:
            try:
                self._kb.unhook(self._keyboard_hook)
            except Exception:
                pass
            self._keyboard_hook = None
        self._resume_monitors()

    def closeEvent(self, event):
        self._cleanup_capture()
        super().closeEvent(event)
