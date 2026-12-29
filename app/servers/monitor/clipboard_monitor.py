"""
Copyright (c) 2026 綦恒智
Email: bmscriptsbox@163.com
SPDX-License-Identifier: MIT
SPDX-License-Identifier: LicenseRef-Commons-Clause
"""
import time
from threading import Lock
from PySide6.QtCore import QObject, Signal, QTimer
from app.utils import BM_LOG


def _get_clipboard_sequence():
    """读取 Windows 剪贴板序号；不可用时返回 None（调用方按“不拦截”处理）"""
    try:
        import ctypes
        return int(ctypes.windll.user32.GetClipboardSequenceNumber())
    except Exception:
        return None


class ShortcutState:
    IDLE = 0
    CTRL_PRESSED = 1
    FIRST_C_PRESSED = 2
    WAITING_SECOND_C = 3
    SECOND_C_PRESSED = 4


class ClipboardMonitor(QObject):
    """
    双击 Ctrl+C 检测器：用于提取剪切板文本
    单例模式，基于 keyboard 钩子实现，无需手动开启 QThread
    """
    # 信号：成功提取文本时发射 (文本内容, 错误信息)
    triggered = Signal(str, str)
    # 内部信号：钩子线程检测到组合键后，转交 GUI 线程做延时读取
    # 携带第一次 Ctrl+C 之前的剪贴板序号，用于过滤没有实际复制的误触
    _combo_matched = Signal(object)

    _instance = None

    def __new__(cls, *args, **kwargs):
        if not cls._instance:
            cls._instance = super(ClipboardMonitor, cls).__new__(cls)
        return cls._instance

    def __init__(self, max_interval=0.3, parent=None):
        if not hasattr(self, '_initialized'):
            super().__init__(parent)
            self._initialized = True

            # 配置参数
            self.max_interval = max_interval  # 第一次 C 松开到第二次 C 按下的最大间隔
            self.cleanup_interval = 10.0  # 状态自动重置时间
            self.read_delay_ms = 150  # 延时读取剪贴板（等前台程序写完剪贴板）

            # 组合键检测发生在钩子线程，经此信号转到 GUI 线程再延时读取，避免阻塞全局钩子
            self._combo_matched.connect(self._on_shortcut_triggered)

            # 内部状态
            self.state = ShortcutState.IDLE
            self.last_event_time = 0
            self.last_cleanup_time = time.time()
            self.lock = Lock()
            self.hook_id = None
            self._kb = None
            # 第一次 C 按下前的剪贴板序号，触发时用来判断是否真的发生过复制
            self._clipboard_seq = None

            # 键名定义（适配不同操作系统的 keyboard 键名）
            self.ctrl_keys = {
                'ctrl', 'ctrl left', 'ctrl right', 'ctrl_l', 'ctrl_r',
                'left ctrl', 'right ctrl',
            }
            self.c_keys = {'c', 'C'}

    def start(self):
        """启动全局钩子监听"""
        import keyboard
        self._kb = keyboard
        self.hook_id = self._kb.hook(self.handle_key_event)
        if self.hook_id is None:
            try:
                self.hook_id = self._kb.hook(self.handle_key_event)
            except Exception as e:
                BM_LOG.error(f"启动剪切板监测失败: {e}")

    def stop(self):
        """停止监听并重置状态"""
        if self.hook_id is not None and self._kb:
            self._kb.unhook(self.hook_id)
            self.hook_id = None
            self.state = ShortcutState.IDLE
            BM_LOG.info("剪切板双击检测服务已停止")

    def _is_ctrl_pressed(self):
        try:
            return bool(self._kb and self._kb.is_pressed('ctrl'))
        except Exception:
            return False

    def _has_extra_modifier(self):
        """Shift / Alt / Windows 同时按下时不算单纯的 Ctrl+C（如 Ctrl+Shift+C）"""
        if not self._kb:
            return False
        for name in ('shift', 'alt', 'windows'):
            try:
                if self._kb.is_pressed(name):
                    return True
            except Exception:
                continue
        return False

    def handle_key_event(self, event):
        """键盘事件回调（状态机核心逻辑）

        触发条件严格限定为两次独立的 Ctrl+C：
        - 第一次 C 必须松开后才接受第二次 C 按下，长按产生的自动重复 down 被忽略；
        - 中间按下任意其他按键（含 Shift/Alt 等修饰键）、Ctrl 提前松开、超时都会复位；
        - 第二次 C 松开且 Ctrl 仍按下才发射信号。
        """
        try:
            self._cleanup_old_state()

            current_time = time.time()
            key_name = event.name.lower() if event.name else ""
            event_type = event.event_type  # 'down' 或 'up'
            is_ctrl = key_name in self.ctrl_keys
            is_c = key_name in self.c_keys
            is_down = event_type == 'down'
            is_up = event_type == 'up'

            with self.lock:
                # --- 状态机切换逻辑 ---
                if self.state == ShortcutState.IDLE:
                    if is_ctrl and is_down:
                        self.state = ShortcutState.CTRL_PRESSED
                        self.last_event_time = current_time

                elif self.state == ShortcutState.CTRL_PRESSED:
                    if is_c and is_down:
                        if self._has_extra_modifier() or not self._is_ctrl_pressed():
                            self.state = ShortcutState.IDLE
                        else:
                            self.state = ShortcutState.FIRST_C_PRESSED
                            self.last_event_time = current_time
                            self._clipboard_seq = _get_clipboard_sequence()
                    elif is_ctrl and is_up:
                        self.state = ShortcutState.IDLE
                    elif is_down and not is_ctrl:
                        # 其他按键中断本次序列
                        self.state = ShortcutState.IDLE

                elif self.state == ShortcutState.FIRST_C_PRESSED:
                    if is_c and is_up:
                        # 第一次 C 已松开，等待第二次按下
                        self.state = ShortcutState.WAITING_SECOND_C
                        self.last_event_time = current_time
                    elif is_ctrl and is_up:
                        self.state = ShortcutState.IDLE
                    elif is_down and not is_c and not is_ctrl:
                        self.state = ShortcutState.IDLE
                    # 其余情况：is_c and is_down 属于长按自动重复，忽略

                elif self.state == ShortcutState.WAITING_SECOND_C:
                    if is_c and is_down:
                        if (current_time - self.last_event_time <= self.max_interval
                                and not self._has_extra_modifier()):
                            self.state = ShortcutState.SECOND_C_PRESSED
                            self.last_event_time = current_time
                        else:
                            self.state = ShortcutState.IDLE
                    elif is_ctrl and is_up:
                        self.state = ShortcutState.IDLE
                    elif is_down and not is_c and not is_ctrl:
                        self.state = ShortcutState.IDLE
                    elif current_time - self.last_event_time > self.max_interval:
                        self.state = ShortcutState.IDLE

                elif self.state == ShortcutState.SECOND_C_PRESSED:
                    if is_c and is_up:
                        if self._is_ctrl_pressed():
                            self._combo_matched.emit(self._clipboard_seq)
                        self.state = ShortcutState.IDLE
                    elif is_ctrl and is_up:
                        # Ctrl 提前松开，复位
                        self.state = ShortcutState.IDLE
                    elif is_down and not is_c and not is_ctrl:
                        self.state = ShortcutState.IDLE
                    elif current_time - self.last_event_time > self.max_interval:
                        self.state = ShortcutState.IDLE

        except Exception:
            # 遇到异常强制重置，防止键盘死锁
            self.state = ShortcutState.IDLE

    def _clipboard_changed(self, baseline_seq):
        """剪贴板序号是否相对第一次 C 按下前发生变化"""
        if baseline_seq is None:
            return True
        current = _get_clipboard_sequence()
        if current is None:
            return True
        return current != baseline_seq

    def _on_shortcut_triggered(self, baseline_seq=None):
        """在 GUI 线程执行：确认剪贴板确实变化后，延时读取剪贴板"""
        if not self._clipboard_changed(baseline_seq):
            return
        QTimer.singleShot(self.read_delay_ms, self._read_clipboard)

    def _read_clipboard(self):
        """读取剪贴板文本（GUI 线程），使用 Qt 自带剪贴板，无额外依赖"""
        try:
            from PySide6.QtWidgets import QApplication
            text = QApplication.clipboard().text()
            if text and text.strip():
                self.triggered.emit(text.strip(), "")
        except Exception as e:
            self.triggered.emit("", f"读取剪切板出错: {str(e)}")

    def _cleanup_old_state(self):
        """定期检查并清理卡住的状态"""
        current_time = time.time()
        if current_time - self.last_cleanup_time > self.cleanup_interval:
            with self.lock:
                if self.state != ShortcutState.IDLE:
                    # 如果状态停留在某个环节超过 3 倍阈值时间，强制重置
                    if current_time - self.last_event_time > self.max_interval * 3:
                        self.state = ShortcutState.IDLE
            self.last_cleanup_time = current_time

    def __del__(self):
        self.stop()


_clipboard_monitor_instance = None


def get_clipboard_monitor():
    global _clipboard_monitor_instance
    if _clipboard_monitor_instance is None:
        _clipboard_monitor_instance = ClipboardMonitor()
    return _clipboard_monitor_instance
