"""
Copyright (c) 2026 綦恒智
Email: bmscriptsbox@163.com
SPDX-License-Identifier: MIT
SPDX-License-Identifier: LicenseRef-Commons-Clause

脚本运行条件确认对话框：脚本在 TOML 的 [bmscriptsbox.compat].notes 中声明了
运行条件时，安装前把作者写的条件展示给用户，由用户决定是否继续安装。
- 取消 → 安装中止并回滚；
- 继续 → 放行本次安装。
"""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout, QWidget

from xsideui import (XPushButton, XButtonVariant, XColor, tr, XDialog, XLabel)


class ScriptRequirementDialog(XDialog):
    """脚本运行条件确认弹窗"""

    def __init__(self, payload: dict, parent=None):
        super().__init__(parent)
        self._payload = payload or {}
        self._confirmed = False
        self._setup_ui()

    def _setup_ui(self):
        notes = str(self._payload.get('notes') or '').strip()

        self.set_title(tr('Script Requirements'))
        self.setMinimumWidth(480)

        body = QWidget()
        self.addWidget(body)
        lay = QVBoxLayout(body)
        lay.setContentsMargins(20, 20, 20, 12)
        lay.setSpacing(10)

        lay.addWidget(XLabel(tr('The script author declared the following requirements:'))
                     .set_font_size(13))
        lay.addWidget(XLabel(notes, word_wrap=True).set_font_size(12))
        lay.addWidget(XLabel(tr('Please make sure your device meets them before installing.'))
                     .set_font_size(12).set_color(XColor.TERTIARY))

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        cancel_btn = XPushButton(text=tr('Cancel'), variant=XButtonVariant.OUTLINED,
                                 color=XColor.TERTIARY)
        cancel_btn.clicked.connect(self._on_cancel)
        btn_row.addWidget(cancel_btn)

        confirm_btn = XPushButton(text=tr('Continue Installing'))
        confirm_btn.clicked.connect(self._on_confirm)
        btn_row.addWidget(confirm_btn)

        lay.addLayout(btn_row)

        self.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        self.raise_()

    def _on_cancel(self):
        self._confirmed = False
        self.reject()

    def _on_confirm(self):
        self._confirmed = True
        self.accept()

    def get_result(self):
        """返回用户是否确认继续安装"""
        return self._confirmed
