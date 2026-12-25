"""
Copyright (c) 2026 綦恒智
Email: bmscriptsbox@163.com
SPDX-License-Identifier: MIT
SPDX-License-Identifier: LicenseRef-Commons-Clause

脚本运行事件桥：脚本进程在后台线程里跑，UI 通过这里的信号感知开始/结束。
"""
import os
import subprocess
import threading
from typing import Optional, Tuple

from PySide6.QtCore import QObject, Signal

CREATE_NO_WINDOW = 0x08000000


class RunBridge(QObject):
    """脚本运行状态桥（box 终端模式使用）。

    run_started(run_id, script_id, script_name, script_icon)
    run_finished(run_id, success, exit_code, elapsed, cancelled, detail)
    """

    run_started = Signal(str, str, str, str)
    run_finished = Signal(str, bool, int, float, bool, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._lock = threading.RLock()
        self._running: dict = {}
        self._cancelled: set = set()

    # --- 生命周期 ---

    def register(self, run_id: str, process, job=None):
        with self._lock:
            self._cancelled.discard(run_id)
            self._running[run_id] = (process, job)

    def unregister(self, run_id: str):
        with self._lock:
            self._running.pop(run_id, None)

    def is_cancelled(self, run_id: str) -> bool:
        with self._lock:
            return run_id in self._cancelled

    def is_running(self, run_id: str) -> bool:
        with self._lock:
            return run_id in self._running

    # --- 取消 ---

    def request_stop(self, run_id: str) -> bool:
        """终止某个运行中的脚本（含子进程）。返回是否找到了进程。"""
        with self._lock:
            entry: Optional[Tuple] = self._running.get(run_id)
            if entry is None:
                return False
            self._cancelled.add(run_id)
        process = entry[0]
        try:
            # 进程可能已经自己退出，此时 PID 可能已被系统复用，不能再按 PID 杀
            if process.poll() is not None:
                return False
        except Exception:
            pass
        try:
            if os.name == 'nt':
                # 按 PID 杀进程树，避免影响同一个 WinJob 里的其它脚本
                subprocess.run(
                    ['taskkill', '/T', '/F', '/PID', str(process.pid)],
                    capture_output=True,
                    creationflags=CREATE_NO_WINDOW,
                )
            else:
                process.kill()
            return True
        except Exception:
            try:
                process.kill()
                return True
            except Exception:
                return False


_bridge = None


def get_run_bridge() -> RunBridge:
    global _bridge
    if _bridge is None:
        _bridge = RunBridge()
    return _bridge
