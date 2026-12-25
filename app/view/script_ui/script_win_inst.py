"""
Copyright (c) 2026 綦恒智
Email: bmscriptsbox@163.com
SPDX-License-Identifier: MIT
SPDX-License-Identifier: LicenseRef-Commons-Clause
"""
from pathlib import Path



from xsideui import XPushButton, XLineEdit, XTextEdit, IconName, XButtonVariant, XColor, XDialog, \
    tr, XCard, XLabel, XTabWidget, XI18N
from PySide6.QtCore import Qt, Signal, QTimer, QPropertyAnimation, QEasingCurve
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QFileDialog, QApplication, QFormLayout, QGridLayout
from PySide6.QtGui import QTextCursor

from app.utils import BmTools
from app.works.script_work import InstallLocalScriptWork, InstallCloudScriptWork


class InstallScriptWindow(XDialog):
    """
    安装脚本窗口
    """
    success_signal = Signal(dict)

    # 定义不同类型的日志颜色
    LOG_COLORS = {
        "STAGE": "#BB86FC",  # 紫色：核心阶段
        "SUCCESS": "#62BB46",  # 绿色：成功完成
        "ERROR": "#F44336",  # 红色：错误
        "DOWNLOADING": "#00A3E0",  # 蓝色：下载进度
        "INFO": "#d4d4d4"  # 浅灰：普通信息
    }

    def __init__(self, show_local: bool = False, parent=None):
        super().__init__(parent)
        self.git_install_work = None
        self.could_install_work = None
        self.install_work = None
        self.loading = None
        self.install_git = None
        self.btn_local = None
        self.show_local = show_local
        self.setAcceptDrops(True)
        self._setup_ui()
        self.setModal(True)
        self.setWindowOpacity(0.0)

    def showEvent(self, event):
        super().showEvent(event)
        anim = QPropertyAnimation(self, b"windowOpacity")
        anim.setDuration(200)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QEasingCurve.OutCubic)
        anim.start()
        self._fade_anim = anim

    def closeEvent(self, event):
        """安装线程运行中禁止关闭，避免信号发往已销毁的窗口"""
        for work in (self.install_work, self.git_install_work, self.could_install_work):
            if work is None:
                continue
            try:
                running = work.isRunning()
            except RuntimeError:  # 底层对象已被 deleteLater 释放
                running = False
            if running:
                self.append_styled_log(XI18N.x_tr('Installing, please wait before closing...'), 'ERROR')
                event.ignore()
                return
        super().closeEvent(event)

    def dragEnterEvent(self, event):
        """拖拽进入：仅本地安装面板接受 .zip 文件"""
        if not self.show_local or not hasattr(self, 'script_path_input'):
            return
        if not event.mimeData().hasUrls():
            return
        for url in event.mimeData().urls():
            if url.isLocalFile() and Path(url.toLocalFile()).suffix.lower() == '.zip':
                event.acceptProposedAction()
                return

    def dropEvent(self, event):
        """松开拖拽：填入本地脚本路径，用户确认后安装"""
        if not self.show_local or not hasattr(self, 'script_path_input'):
            return
        if not event.mimeData().hasUrls():
            return
        for url in event.mimeData().urls():
            if not url.isLocalFile():
                continue
            path = Path(url.toLocalFile())
            if path.suffix.lower() == '.zip':
                self.script_path_input.setText(str(path))
                if hasattr(self, 'tab'):
                    self.tab.setCurrentIndex(0)
                event.acceptProposedAction()
                return
        self.append_styled_log(XI18N.x_tr('Error: only .zip archives can be dropped here'), 'ERROR')

    def _setup_ui(self):
        self.setMinimumWidth(420)
        self.set_title(tr('Install Script Log'))
        self.set_logo(BmTools.get_logo_path())
        self.hide_maximize_button()

        content_layout = QVBoxLayout()
        content_layout.setContentsMargins(11, 11, 11, 11)
        content_layout.setSpacing(11)

        # 本地安装模块
        if self.show_local:
            content_layout.addWidget(self._create_local_pane())

        # 终端/进度区
        self.terminal = XTextEdit(read_only=True, parent=self)
        self.terminal.setAcceptRichText(True)
        self.terminal.setUndoRedoEnabled(False)
        self.terminal.setPlaceholderText(tr('Waiting for task to start...'))
        self.terminal.setStyleSheet("background-color: #1e1e1e; color: #d4d4d4;")
        self.terminal.setMinimumHeight(260)
        self.terminal.setAcceptDrops(False)

        content_layout.addWidget(XLabel(tr('Install Log'), parent=self))
        content_layout.addWidget(self.terminal, 1)

        self.addLayout(content_layout)

    def _create_local_pane(self):
        """本地安装面板"""

        self.tab = XTabWidget()

        # 本地安装
        self.local_pane = QWidget()
        lay = QGridLayout(self.local_pane)
        lay.setContentsMargins(0, 11, 0, 11)
        lay.setSpacing(11)

        self.script_path_input = XLineEdit(placeholder=tr("Quick install via .zip file"))
        self.script_path_input.setAcceptDrops(False)
        self.btn_browse = XPushButton(icon=IconName.FOLDER, variant=XButtonVariant.FILLED, color=XColor.TERTIARY)
        self.btn_local = XPushButton(tr('Install'))
        self.btn_browse.clicked.connect(self._browse_file)
        self.btn_local.clicked.connect(self.install_local_script)
        lay.addWidget(self.script_path_input,0,0)
        lay.addWidget(self.btn_browse,0,1)
        lay.addWidget(self.btn_local,1,0,1,2)


        # 仓库安装
        self.git_pane = QWidget()
        lay_git = QGridLayout(self.git_pane)
        lay_git.setContentsMargins(0, 11, 0, 11)
        lay_git.setSpacing(11)
        lay_git.addWidget(XLabel(tr('Repo URL:'), parent=self), 0,0)
        self.git_input = XLineEdit(placeholder=tr("GitHub repo URL only (HTTPS)"))
        self.git_input.setAcceptDrops(False)
        lay_git.addWidget(self.git_input, 0 , 1, 1, 2)
        lay_git.addWidget(XLabel(tr('Repo branch:'), parent=self), 1, 0)
        self.branch_input = XLineEdit(placeholder=tr("defaults to main"))
        self.branch_input.setAcceptDrops(False)
        lay_git.addWidget(self.branch_input, 1, 1)
        self.install_git = XPushButton(tr('Install'), variant=XButtonVariant.FILLED)
        self.install_git.clicked.connect(self.install_git_script)
        lay_git.addWidget(self.install_git, 1, 2)

        self.tab.addTab(self.local_pane, XI18N.x_tr('Local Install'))
        self.tab.addTab(self.git_pane, XI18N.x_tr('From Repository'))
        return self.tab

    def _browse_file(self):
        """浏览选择脚本文件"""
        dialog = QFileDialog(self)
        dialog.setFileMode(QFileDialog.ExistingFile)
        dialog.setNameFilter("Python Files (*.zip)")
        dialog.setWindowModality(Qt.WindowModal)

        if dialog.exec():
            self.script_path_input.setText(dialog.selectedFiles()[0])

    def install_git_script(self):
        """从仓库安装脚本"""
        from app.works.script_work import InstallGitScriptWork
        git_url = self.git_input.text().strip()
        branch = self.branch_input.text().strip() or "main"
        if not git_url:
            self.terminal.append(XI18N.x_tr('Error: repository URL is required'))
            return
        if not git_url.startswith("https"):
            self.terminal.append(XI18N.x_tr('Error: repository URL must start with https'))
            return
        if not 'github.com' in git_url:
            self.terminal.append(XI18N.x_tr('Error: only GitHub repositories are supported'))
            return

        self.install_git.set_loading(True)
        self.terminal.clear()
        self.append_styled_log(XI18N.x_tr("Preparing to install from repository..."), "STAGE")
        self.git_install_work = InstallGitScriptWork(git_url=git_url,branch=branch)
        self.git_install_work.finished_signal.connect(self._install_complete)
        self.git_install_work.progress_signal.connect(self._install_progress)
        self.git_install_work.consent_signal.connect(self._handle_consent)
        self.git_install_work.finished.connect(self.git_install_work.deleteLater)
        self.git_install_work.start()

        self.terminal.append(XI18N.x_tr("Installing script..."))
        self.terminal.append(XI18N.x_tr("Please keep this window open..."))

    def install_cloud_script(self, script_id: str, script_git_url: str, branch: str = 'main'):
        """安装云端脚本"""
        self.terminal.clear()
        self.append_styled_log(XI18N.x_tr("Preparing to install from the script library..."), "STAGE")
        self.could_install_work = InstallCloudScriptWork(script_id=script_id, script_git_url=script_git_url,
                                                         branch=branch)
        self.could_install_work.finished_signal.connect(self._install_complete)
        self.could_install_work.progress_signal.connect(self._install_progress)
        self.could_install_work.consent_signal.connect(self._handle_consent)
        self.could_install_work.finished.connect(self.could_install_work.deleteLater)
        self.could_install_work.start()

        self.terminal.append(XI18N.x_tr("Installing script..."))
        self.terminal.append(XI18N.x_tr("Please keep this window open..."))

    def install_local_script(self):
        """安装本地脚本"""
        script_path = self.script_path_input.text().strip()
        if not script_path:
            self.terminal.append(XI18N.x_tr('Error: select a local script file'))
            return

        if not Path(script_path).exists():
            self.terminal.append(XI18N.x_tr('Error: script file does not exist'))
            return

        if not script_path.endswith(".zip"):
            self.terminal.append(XI18N.x_tr('Error: only .zip archives are supported'))
            return
        self.btn_local.set_loading(True)
        self.terminal.clear()
        self.append_styled_log(XI18N.x_tr("Preparing to install local script..."), "STAGE")

        self.install_work = InstallLocalScriptWork(script_path)
        self.install_work.progress_signal.connect(self._install_progress)
        self.install_work.finished_signal.connect(self._install_complete)
        self.install_work.consent_signal.connect(self._handle_consent)
        self.install_work.finished.connect(self.install_work.deleteLater)
        self.install_work.start()

        self.terminal.append(XI18N.x_tr("Installing script..."))
        self.terminal.append(XI18N.x_tr("Please keep this window open..."))

    def _install_progress(self, progress: dict):
        """
        安装进度回调
        期待格式: {'status': True, 'msg': '...', 'level': 'STAGE'}
        """
        # 进度文案由安装器以英文 source 发出，这里统一查表后再判定级别，
        # 中英文界面都能落到同样的 SUCCESS / STAGE / ERROR
        msg = XI18N.x_tr(progress.get('msg', ''))
        lowered = msg.lower()

        level = "INFO"
        if any(k in msg for k in ("完成", "成功")) or any(
                k in lowered for k in ("completed", "success", "installed",
                                       "extracted", "cleaned up")):
            level = "SUCCESS"
        elif any(k in msg for k in ("开始", "正在")) or any(
                k in lowered for k in ("starting", "syncing", "registering",
                                       "normalizing")):
            level = "STAGE"
        elif "进度:" in msg or any(
                k in lowered for k in ("downloading", "progress", "%")):
            level = "DOWNLOADING"
        elif "失败" in msg or any(k in lowered for k in ("failed", "error")):
            level = "ERROR"

        self.append_styled_log(msg, level)

    def _handle_consent(self, payload: dict):
        """外部二进制下载确认：弹窗询问用户，回填结果并唤醒安装线程"""
        from app.view.script_ui.binary_consent_dialog import BinaryConsentDialog
        try:
            dialog = BinaryConsentDialog(payload, parent=self)
            dialog.exec()
            allow, remember = dialog.get_result()
        except Exception as e:
            self.append_styled_log(XI18N.x_tr("Binary consent dialog error: %1").replace("%1", str(e)), "ERROR")
            allow, remember = False, False
        payload['_result'] = {'allow': allow, 'remember': remember}
        ev = payload.get('_event')
        if ev is not None:
            ev.set()

    def _install_complete(self, callback_data: dict):
        """安装完成回调"""
        if self.install_git:
            self.install_git.set_loading(False)
        if self.btn_local:
            self.btn_local.set_loading(False)
        if callback_data["status"]:
            msg = callback_data.get("msg", tr("Installation Successful"))
            self.append_styled_log(msg, "SUCCESS")
            self.append_styled_log(XI18N.x_tr("This window will close in 3 seconds..."), "INFO")

            self.success_signal.emit({"state": True, "message": "OK"})
            QTimer.singleShot(3000, self.close)
        else:
            error_msg = callback_data.get("msg", tr("Unknown Error"))
            self.append_styled_log(
                XI18N.x_tr("Installation failed: %1").replace("%1", error_msg), "ERROR")
            self.success_signal.emit({"state": False, "message": "Failed"})

    def append_styled_log(self, text: str, color_key: str = "INFO"):
        """带 HTML 样式的日志追加（支持同行刷新）"""
        color = self.LOG_COLORS.get(color_key, "#d4d4d4")

        # 根据内容判定图标
        icon = ""
        if color_key == "STAGE":
            icon = "🚀 "
        elif color_key == "SUCCESS":
            icon = "✅ "
        elif color_key == "ERROR":
            icon = "❌ "
        elif color_key == "DOWNLOADING":
            icon = "📥 "

        html = f'<div style="color: {color}; margin-bottom: 2px;">{icon}{text}</div>'

        # 获取当前光标
        cursor = self.terminal.textCursor()

        # 检查是否是下载进度
        if "进度:" in text:
            # 移到文档末尾
            cursor.movePosition(QTextCursor.MoveOperation.End)
            cursor.movePosition(QTextCursor.MoveOperation.StartOfBlock)
            cursor.movePosition(QTextCursor.MoveOperation.EndOfBlock,
                                QTextCursor.MoveMode.KeepAnchor)

            # 检查最后一行是否包含“进度:”
            if "进度:" in cursor.selectedText():
                cursor.insertHtml(html)
            else:
                self.terminal.append(html)
        else:
            self.terminal.append(html)

        # self.terminal.moveCursor(self.terminal.textCursor().End)
        self.terminal.moveCursor(QTextCursor.MoveOperation.End)
