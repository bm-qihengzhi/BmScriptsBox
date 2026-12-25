"""
Copyright (c) 2026 綦恒智
Email: bmscriptsbox@163.com
SPDX-License-Identifier: MIT
SPDX-License-Identifier: LicenseRef-Commons-Clause

脚本运行窗口：terminal = "box" 时替代 Windows 控制台，只展示进度与结果。
"""
import os
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout

from PySide6.QtGui import QTextOption
from xsideui import (XDialog, XLabel, XPushButton, XProgressBar, XButtonVariant,
                     XSize, XColor, XTextEdit, tr, XI18N)

from app.servers.scripts.run_bridge import get_run_bridge
from app.utils import BmTools


class ScriptRunWindow(XDialog):
    """脚本运行进度窗（单例，新任务直接复用）"""

    CREEP_INTERVAL = 200      # 假进度刷新间隔（ms）
    CREEP_MAX = 90            # 假进度上限，成功时才跳到 100
    MIN_VISIBLE_MS = 500      # 最短展示时间，避免脚本秒退时窗口一闪而过
    SUCCESS_HOLD_MS = 600     # 跑到 100% 后停留时间

    def __init__(self, parent=None):
        super().__init__(parent=parent)
        self._run_id = ''
        self._running = False
        self._start_ms = 0.0
        self._setup_ui()
        self._creep = QTimer(self)
        self._creep.setInterval(self.CREEP_INTERVAL)
        self._creep.timeout.connect(self._tick)

    # ---------- UI ----------

    def _setup_ui(self):
        self.set_title(tr('Script Running'))
        self.set_logo(BmTools.get_logo_path())
        self.hide_maximize_button()
        self.hide_minimize_button()
        self.hide_theme_button()
        self.setMinimumWidth(420)
        self.setMaximumWidth(520)
        self.setModal(False)

        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(14)

        self.progress_bar = XProgressBar(height=18, value=0, text_visible=False)
        layout.addWidget(self.progress_bar)

        self.status_label = XLabel(tr('Running...'), style=XLabel.Style.H4,
                                    word_wrap=True,
                                    alignment=Qt.AlignHCenter | Qt.AlignVCenter)
        layout.addWidget(self.status_label)

        # 失败时的错误摘要（最多 3 行，成功/取消不显示）
        self.detail_edit = XTextEdit(read_only=True, background="canvas")
        self.detail_edit.setFixedHeight(66)
        self.detail_edit.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.detail_edit.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        option = self.detail_edit.document().defaultTextOption()
        option.setAlignment(Qt.AlignHCenter)
        self.detail_edit.document().setDefaultTextOption(option)
        self.detail_edit.hide()
        layout.addWidget(self.detail_edit)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        self.stop_btn = XPushButton(tr('Stop'), variant=XButtonVariant.OUTLINED,
                                    size=XSize.SMALL, color=XColor.TERTIARY)
        self.stop_btn.clicked.connect(self._on_stop)
        self.close_btn = XPushButton(tr('Close'), variant=XButtonVariant.OUTLINED,
                                     size=XSize.SMALL, color=XColor.TERTIARY)
        self.close_btn.clicked.connect(self.close)
        self.close_btn.hide()
        btn_row.addWidget(self.stop_btn)
        btn_row.addWidget(self.close_btn)
        layout.addLayout(btn_row)

        self.addWidget(content)

    # ---------- 生命周期 ----------

    def begin(self, run_id: str, script_id: str, name: str = '', icon: str = ''):
        """新任务开始：复用窗口并重置状态"""
        self._run_id = run_id
        self._running = True
        self._start_ms = time.monotonic()
        title = name or tr('Script Running')
        self.set_title(title)
        self._apply_logo(icon)
        self.status_label.set_color(None)
        self.status_label.setText(
            XI18N.x_tr('Running %1').replace('%1', name) if name else tr('Running...'))
        self.progress_bar.setValue(0)
        self.stop_btn.setText(tr('Stop'))
        self.stop_btn.setEnabled(True)
        self.stop_btn.show()
        self.close_btn.hide()
        self.detail_edit.clear()
        self.detail_edit.hide()
        self._creep.start()
        self.show()
        self.raise_()
        self.activateWindow()

    def _apply_logo(self, icon: str):
        """优先用脚本自己的图标，取不到再退回盒子 logo"""
        path = (icon or '').strip()
        if path and os.path.isfile(path):
            self.set_logo(path)
        else:
            self.set_logo(BmTools.get_logo_path())

    def finish(self, run_id: str, success: bool, code: int,
               elapsed: float, cancelled: bool, detail: str = ''):
        if run_id != self._run_id or not self._running:
            return
        self._running = False
        self._creep.stop()
        self.stop_btn.hide()
        self.close_btn.show()
        self._show_detail('' if (success or cancelled) else detail)

        if success:
            self.progress_bar.setValue(100)
            self.status_label.setText(
                XI18N.x_tr('Finished in %1s').replace('%1', str(elapsed)))
            delay = max(0, self.MIN_VISIBLE_MS - self._elapsed_ms()) + self.SUCCESS_HOLD_MS
            QTimer.singleShot(int(delay), self._auto_close)
        elif cancelled:
            self.status_label.setText(tr('Cancelled'))
        else:
            self.status_label.set_color(XColor.DANGER)
            self.status_label.setText(
                XI18N.x_tr('Script failed (exit code %1)').replace('%1', str(code)))
            

    def _show_detail(self, detail: str):
        text = (detail or '').strip()
        if not text:
            self.detail_edit.clear()
            self.detail_edit.hide()
            return
        self.detail_edit.setPlainText(text)
        self.detail_edit.show()

    def _auto_close(self):
        if not self._running:
            self.close()

    # ---------- 交互 ----------

    def _elapsed_ms(self) -> int:
        return int((time.monotonic() - self._start_ms) * 1000)

    def _tick(self):
        if not self._running:
            return
        value = self.progress_bar.value()
        if value < self.CREEP_MAX:
            self.progress_bar.setValue(min(self.CREEP_MAX, value + 1))

    def _on_stop(self):
        if not self._running:
            return
        self.stop_btn.setEnabled(False)
        self.stop_btn.setText(tr('Stopping...'))
        get_run_bridge().request_stop(self._run_id)

    def closeEvent(self, event):
        # 运行中直接关窗 = 停止脚本
        if self._running:
            self._running = False
            self._creep.stop()
            get_run_bridge().request_stop(self._run_id)
        super().closeEvent(event)
