"""
Copyright (c) 2026 綦恒智
Email: bmscriptsbox@163.com
SPDX-License-Identifier: MIT
SPDX-License-Identifier: LicenseRef-Commons-Clause
"""
from typing import Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QFrame

from app.utils import BM_LOG
from app.utils.tools import BmTools
from app.servers.monitor import (
    get_hotkey_manager, get_double_monitor, get_wake_hotkey_monitor,
)
from xsideui import XPushButton, XLabel, XButtonVariant, XDialog, tr, XColor


# keyboard 库对左右修饰键返回 left alt / right ctrl 这类原始名，需归一化为修饰键名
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


def parse_combo(name, is_pressed, is_keypad=False):
    """把 keyboard 按键事件解析为组合键，返回 '' 表示忽略。

    is_pressed: 查询某修饰键当前是否按下的回调。
    """
    name = (name or '').lower()
    name = _ALIASES.get(name, name)
    if not name or name in _MODIFIERS:
        return ''
    key_name = f'num_{name}' if (is_keypad and name.isdigit()) else name
    modifiers = [m for m in _MODIFIERS if is_pressed(m)]
    is_func_key = key_name.startswith('f') and key_name[1:].isdigit()
    if not modifiers and not is_func_key:
        return ''
    combo = '+'.join(modifiers + [key_name]) if modifiers else key_name
    return combo if len(combo) > 1 or is_func_key else ''


class HotkeySettingWidget(XDialog):
    handle_signal = Signal(tuple)
    _combo_detected = Signal(str)

    def __init__(self, script_id: str, hotkey_key: str, script_name: str,
                 conflict_check_fn=None, parent: Optional[QWidget] = None):
        super().__init__(parent=parent)
        self.setModal(True)
        self.stop_requested = None
        self.script_id = script_id
        self.hotkey_key = hotkey_key or tr("Press keys in sequence to set a shortcut")
        self._key_set = bool(hotkey_key)
        self.script_name = script_name
        self._conflict_check_fn = conflict_check_fn
        self.resize_content(360, 260)
        self._keyboard_hook = None
        self._monitor_active = False
        self.add_ui()
        self._combo_detected.connect(self._on_combo_received)
        # Esc/reject 只隐藏不触发 closeEvent，统一用 finished 兜底恢复全局热键
        self.finished.connect(self._on_dialog_finished)
        self.start_monitor()


    def add_ui(self):
        self.addWidget(self._create_ui())
        self.hide_title_bar()
        self.set_logo(BmTools.get_logo_path())


    def _on_key_event(self, event):
        """键盘回调（背景线程），只解析按键，不碰 Qt/DB"""
        import keyboard as kb
        try:
            is_keypad = (event.event_type == kb.KEY_DOWN
                         and hasattr(event, 'is_keypad') and event.is_keypad)
            combo = parse_combo(event.name, kb.is_pressed, is_keypad)
            if combo:
                self._combo_detected.emit(combo)  # 安全跨线程发射
        except Exception as e:
            BM_LOG.error(f"处理按键事件出错: {e}")

    def _on_combo_received(self, combo):
        """主线程接收组合键"""
        self.on_key_pressed(combo)

    def _show_check_result(self, result: dict):
        errors = result.get('errors') or []
        warnings = result.get('warnings') or []
        messages = errors + warnings
        if not messages:
            self._conflict_label.hide()
            return
        self._conflict_label.set_color(
            XColor.DANGER if errors else XColor.WARNING)
        self._conflict_label.setText('\n'.join(messages))
        self._conflict_label.show()

    def on_key_pressed(self, key_name):
        """处理按键事件（始终在主线程执行）"""
        self._key_set = True
        self.hotkey_label.setText(f'{key_name}')
        from app.utils.hotkey_conflict import check_hotkey_conflicts
        result = check_hotkey_conflicts(
            key_name, exclude_script_id=self.script_id)
        self._show_check_result(result)

    def reset_hotkey(self):
        """重置快捷键"""
        self._key_set = False
        self.hotkey_label.setText(tr("Press keys in sequence to set a shortcut"))
        self._conflict_label.hide()

    def save(self):
        if not self._key_set:
            self._conflict_label.setText(tr('Press keys to set a shortcut first'))
            self._conflict_label.show()
            return
        key_name = self.hotkey_label.text()
        from app.utils.hotkey_conflict import check_hotkey_conflicts
        result = check_hotkey_conflicts(
            key_name, exclude_script_id=self.script_id)
        self._show_check_result(result)
        if result.get('errors'):
            return
        self.handle_signal.emit((self.script_id, key_name))
        self.close()

    def start_monitor(self):
        """启动键盘监听（暂停全局热键）"""
        if self._monitor_active:
            return
        import keyboard as kb
        self._kb = kb
        self.stop_requested = False
        # 先标记再暂停：即使后续 on_press 失败，关闭时也会尝试恢复监听
        self._monitor_active = True
        # 面板呼出热键也暂停：否则录制时命中该组合会触发面板、干扰按键捕获
        for getter in (get_hotkey_manager, get_double_monitor,
                       get_wake_hotkey_monitor):
            try:
                getter().stop()
            except Exception as exc:
                BM_LOG.warning(f"录制脚本快捷键时暂停监听失败: {exc}")
        try:
            self._keyboard_hook = self._kb.on_press(self._on_key_event)
        except Exception as exc:
            BM_LOG.warning(f"录制快捷键监听启动失败: {exc}")
            self._keyboard_hook = None

    def stop_monitor(self):
        """停止键盘监听（恢复全局热键），幂等"""
        if not self._monitor_active:
            return
        self._monitor_active = False
        self.stop_requested = True
        if self._keyboard_hook:
            try:
                self._kb.unhook(self._keyboard_hook)
            except Exception as exc:
                BM_LOG.warning(f"录制快捷键监听解除失败: {exc}")
            self._keyboard_hook = None
        for getter in (get_wake_hotkey_monitor, get_hotkey_manager,
                       get_double_monitor):
            try:
                getter().start()
            except Exception as exc:
                BM_LOG.warning(f"录制脚本快捷键后恢复监听失败: {exc}")

    def _on_dialog_finished(self, *_args):
        self.stop_monitor()

    def closeEvent(self, event):
        self.stop_monitor()
        super().closeEvent(event)

    def _create_ui(self):
        self.content = QFrame()
        self.layout = QVBoxLayout(self.content)
        self.layout.setContentsMargins(20,20,20,20)
        self.layout.addWidget(XLabel(tr('Configure Script Hotkeys'), style=XLabel.Style.H4).set_font_size(18))
        self.layout.addWidget(
            XLabel(tr('Press keys to set shortcut')).set_font_size(
                13).set_color(XColor.TERTIARY))
        self.hotkey_label = XLabel(self.hotkey_key).set_font_size(16)

        self.save_btn = XPushButton(tr('Save'))
        self.save_btn.clicked.connect(self.save)
        self.cancel_btn = XPushButton(tr('Cancel'), color=XColor.TERTIARY, variant=XButtonVariant.OUTLINED)
        self.cancel_btn.clicked.connect(self.window().close)
        self.reset_btn = XPushButton(tr('Reset'), color="success", variant=XButtonVariant.FILLED)
        self.reset_btn.clicked.connect(self.reset_hotkey)
        btn_layout = QHBoxLayout()

        btn_layout.addWidget(self.save_btn)
        btn_layout.addWidget(self.cancel_btn)


        self.layout.addStretch()
        self.layout.addWidget(self.hotkey_label, alignment=Qt.AlignCenter)
        self._conflict_label = XLabel('').set_font_size(12).set_color(XColor.DANGER)
        self._conflict_label.setAlignment(Qt.AlignCenter)
        self._conflict_label.hide()
        self.layout.addWidget(self._conflict_label)
        self.layout.addStretch()
        self.layout.addLayout(btn_layout)
        return self.content

