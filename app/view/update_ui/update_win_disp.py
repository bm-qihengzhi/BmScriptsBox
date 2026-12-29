"""
Copyright (c) 2026 綦恒智
Email: bmscriptsbox@163.com
SPDX-License-Identifier: MIT
SPDX-License-Identifier: LicenseRef-Commons-Clause
"""


import webbrowser

from PySide6.QtCore import (QEasingCurve, QPoint, QPropertyAnimation, QRect,
                            QTimer, Qt, Signal)
from PySide6.QtGui import (QColor, QFont, QTextBlockFormat, QTextCharFormat,
                           QTextCursor, QTextOption)
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QApplication,
                               QFrame, QLabel, QTextBrowser, QSizePolicy)
from app.utils import BmTools
from app.utils.thread_utils import stop_qthread
from xsideui import (XLabel, XPushButton, XProgressBar, XButtonVariant, XSize,
                     tr, XI18N, XDialog, XColor, XCard, XIcon, IconName,
                     theme_manager)

try:
    from app.cloud.works import UpdateDownLoadTask
except ImportError:
    UpdateDownLoadTask = None


def _palette_hex(family: str, step: int, fallback: str) -> str:
    try:
        value = theme_manager.palette_color(family, step, fallback)
        if isinstance(value, QColor):
            return value.name()
        return str(value or fallback)
    except Exception:
        return fallback


def _position_dialog_bottom_right(dialog):
    """把可见内容区定位到父窗口右下角（支持多显示器、越界钳制）"""
    parent = dialog.parent()
    if not parent:
        return
    parent_rect = QRect(parent.mapToGlobal(QPoint(0, 0)), parent.size())
    visible = dialog.content_global_rect()
    target_x = parent_rect.right() - visible.width() - 10
    target_y = parent_rect.bottom() - visible.height() - 10
    screen = dialog.screen() or QApplication.primaryScreen()
    if screen is not None:
        avail = screen.availableGeometry()
        target_x = max(avail.left(), min(target_x, avail.right() - visible.width() + 1))
        target_y = max(avail.top(), min(target_y, avail.bottom() - visible.height() + 1))
    dialog.move(dialog.x() + target_x - visible.left(),
                dialog.y() + target_y - visible.top())


class _NotesView(QTextBrowser):
    """更新内容滚动视图：结构化排版、悬挂缩进、长单词自动断行"""

    BASE_PT = 10.0

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setReadOnly(True)
        self.setFrameShape(QFrame.NoFrame)
        self.setOpenExternalLinks(False)
        self.setTextInteractionFlags(Qt.TextBrowserInteraction)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.viewport().setAutoFillBackground(False)
        self.setStyleSheet("QTextBrowser { background: transparent; border: 0; }")
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        doc = self.document()
        doc.setDocumentMargin(0)
        option = doc.defaultTextOption()
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        doc.setDefaultTextOption(option)

    @staticmethod
    def _clean_text(text) -> str:
        return ' '.join(str(text).split())

    def _char_format(self, color: QColor, point_size: float = None,
                     bold: bool = False) -> QTextCharFormat:
        fmt = QTextCharFormat()
        fmt.setForeground(color)
        fmt.setFontPointSize(point_size or self.BASE_PT)
        if bold:
            fmt.setFontWeight(QFont.Weight.DemiBold)
        return fmt

    def set_content(self, summary, groups):
        doc = self.document()
        doc.clear()
        cursor = QTextCursor(doc)
        first = True

        def start_block(fmt: QTextBlockFormat):
            nonlocal first
            if not first:
                cursor.insertBlock()
            first = False
            cursor.setBlockFormat(fmt)

        text_color = theme_manager.semantic_qcolor("text.primary", "#484b4f")
        muted = theme_manager.semantic_qcolor("text.tertiary", "#909399")
        primary = QColor(theme_manager.palette_color("primary", 6, "#1677ff"))

        if summary:
            bf = QTextBlockFormat()
            bf.setLineHeight(
                145.0, QTextBlockFormat.LineHeightTypes.ProportionalHeight.value)
            bf.setBottomMargin(10)
            start_block(bf)
            cursor.insertText(self._clean_text(summary),
                              self._char_format(text_color, 10.5, True))

        for gi, (title, items) in enumerate(groups or []):
            if title:
                bf = QTextBlockFormat()
                bf.setTopMargin(0 if (gi == 0 and not summary) else 10)
                bf.setBottomMargin(4)
                bf.setLineHeight(
                    130.0, QTextBlockFormat.LineHeightTypes.ProportionalHeight.value)
                start_block(bf)
                cursor.insertText("▍ ",
                                  self._char_format(primary, self.BASE_PT, True))
                cursor.insertText(self._clean_text(title),
                                  self._char_format(primary, self.BASE_PT, True))
            for item in items:
                bf = QTextBlockFormat()
                bf.setLeftMargin(16)
                bf.setTextIndent(-11)
                bf.setTopMargin(0)
                bf.setBottomMargin(5)
                bf.setLineHeight(
                    140.0, QTextBlockFormat.LineHeightTypes.ProportionalHeight.value)
                start_block(bf)
                cursor.insertText("•  ", self._char_format(muted))
                cursor.insertText(self._clean_text(item), self._char_format(text_color))
        self.verticalScrollBar().setValue(0)

    def content_height(self, width: int) -> int:
        doc = self.document()
        doc.setTextWidth(float(max(120, width)))
        return int(doc.size().height() + 0.5)


class UpdateWidget(XDialog):
    """软件更新提示弹窗（只负责展示更新内容与版本信息）"""
    completed_single = Signal(str)

    NOTES_WIDTH = 480       # 有更新内容时的固定窗口宽度
    NOTES_MIN_HEIGHT = 120  # 内容区最小高度
    NOTES_MAX_HEIGHT = 340  # 内容区最大高度（超出后改为滚动）

    def __init__(self, version: str, diff: list, remote_details: dict = None,
                 changelog=None, local_version: str = None, removed: list = None,
                 parent=None):
        super().__init__(parent=parent)
        self.version = version
        self.diff = diff
        self.remote_details = remote_details
        self._local_version = local_version
        self._removed = list(removed or [])
        self._summary, self._groups = self._normalize_changelog(changelog)
        self._notes_url = ""
        self._progress_dialog = None
        if isinstance(changelog, dict):
            url = changelog.get("url")
            if isinstance(url, str) and url.strip():
                self._notes_url = url.strip()
        self._setup_ui()

    @staticmethod
    def _normalize_changelog(changelog):
        """把云端 changelog 归一成 (summary, [(title, [items])])。

        支持对象（summary + groups）与纯字符串（按行拆分）两种写法；
        任何脏数据都降级为空，保证弹窗不会因为字段异常打不开。
        """
        if not changelog:
            return None, []

        if isinstance(changelog, str):
            items = [line.strip() for line in changelog.splitlines() if line.strip()]
            return None, [(None, items)] if items else []

        if not isinstance(changelog, dict):
            return None, []

        summary = changelog.get("summary")
        if not isinstance(summary, str) or not summary.strip():
            summary = None

        groups = []
        raw_groups = changelog.get("groups")
        if isinstance(raw_groups, list):
            for group in raw_groups:
                if not isinstance(group, dict):
                    continue
                items = [str(item).strip() for item in (group.get("items") or [])
                         if str(item).strip()]
                if not items:
                    continue
                title = group.get("title")
                title = title.strip() if isinstance(title, str) and title.strip() else None
                groups.append((title, items))

        return summary, groups

    @property
    def _has_notes(self) -> bool:
        return bool(self._groups or self._summary)

    def _setup_ui(self):
        if self._has_notes:
            self.setFixedWidth(self.NOTES_WIDTH)
        else:
            self.setFixedWidth(380)
        self.hide_title_bar()
        self.hide_maximize_button()
        self.hide_minimize_button()
        self.hide_theme_button()
        self.set_logo(str(BmTools.get_resources_path() / 'imgs' / 'update.svg'))
        self._version_title = XI18N.x_tr('New version available: v%1').replace(
            '%1', str(self.version))
        self.set_title(self._version_title)

        content_widget = QWidget()
        layout = QVBoxLayout(content_widget)
        layout.setSpacing(12)
        layout.setContentsMargins(12, 18, 12, 14)

        if self._has_notes:
            self._build_notes_section(layout)
        else:
            layout.addWidget(XLabel(
                XI18N.x_tr('New version available: v%1. Please install the latest version')
                .replace('%1', str(self.version))))

        btn_layout = QHBoxLayout()
        self.btn_ignore = XPushButton(
            text=tr('Later'),
            variant=XButtonVariant.OUTLINED,
            size=XSize.SMALL,
            color=XColor.TERTIARY,
        )
        self.btn_update = XPushButton(
            variant=XButtonVariant.FILLED,
            text=tr('Update Now'),
            size=XSize.SMALL,
        )
        layout.addSpacing(2)
        btn_layout.addStretch()
        btn_layout.addWidget(self.btn_ignore)
        btn_layout.addWidget(self.btn_update)
        layout.addLayout(btn_layout)

        self.addWidget(content_widget)
        self.btn_ignore.clicked.connect(self.close)
        self.btn_update.clicked.connect(self.execute_update)

        self.setModal(False)
        self.setWindowModality(Qt.NonModal)

    def showEvent(self, event):
        super().showEvent(event)
        self._fit_notes_height()
        QTimer.singleShot(0, self._after_notes_layout)
        if self.parent() and not hasattr(self, '_positioned'):
            self._positioned = True
            _position_dialog_bottom_right(self)

    def _after_notes_layout(self):
        self._fit_notes_height()
        view = getattr(self, '_notes_view', None)
        if view is not None:
            view.verticalScrollBar().setValue(0)

    def _build_notes_section(self, layout: QVBoxLayout):
        """标题（带版本号） + 分组条目 + 完整说明链接"""
        header = QWidget()
        header_layout = QVBoxLayout(header)
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(4)
        header_layout.addWidget(XLabel(self._version_title, style=XLabel.Style.H3))
        if self._local_version:
            subtitle = XI18N.x_tr('Current version v%1 → v%2').replace(
                '%1', str(self._local_version)).replace('%2', str(self.version))
            header_layout.addWidget(XLabel(
                subtitle, style=XLabel.Style.CAPTION, color=XColor.TERTIARY))
        layout.addWidget(header)

        if self._groups or self._summary:
            layout.addWidget(self._build_groups_area())

        if self._notes_url:
            link = XPushButton(
                text=tr('View full release notes'),
                variant=XButtonVariant.TEXT,
                size=XSize.SMALL,
                color=XColor.PRIMARY,
            )
            link.clicked.connect(lambda: webbrowser.open_new_tab(self._notes_url))
            layout.addWidget(link)

    def _build_groups_area(self) -> QWidget:
        """摘要 + 分组条目放在自适应高度（夹紧到上下限）的滚动卡片里"""
        view = _NotesView()
        view.set_content(self._summary, self._groups)
        self._notes_view = view
        self._fit_notes_height()

        card = XCard(padding=(12, 10, 12, 10), spacing=0)
        card.addWidget(view)
        return card

    def _notes_max_height(self) -> int:
        screen = self.screen() or QApplication.primaryScreen()
        avail = screen.availableGeometry().height() if screen is not None else 900
        return max(self.NOTES_MIN_HEIGHT,
                   min(self.NOTES_MAX_HEIGHT, int(avail * 0.45)))

    def _fit_notes_height(self):
        view = getattr(self, '_notes_view', None)
        if view is None:
            return
        width = int(view.viewport().width())
        if width < 80:
            width = (self.NOTES_WIDTH - self.SHADOW_MARGIN * 2 - 24
                     - 24 - 6)
        height = view.content_height(width)
        target = max(self.NOTES_MIN_HEIGHT,
                     min(height, self._notes_max_height()))
        if view.height() != target:
            view.setFixedHeight(target)

    def execute_update(self):
        """点击立即更新：提示弹窗淡出，平滑衔接到独立下载进度弹窗"""
        if self._progress_dialog is not None:
            return
        dialog = UpdateProgressDialog(
            self.version, self.diff, self.remote_details,
            self._local_version, self._removed, parent=self.parent())
        dialog.completed_single.connect(self.completed_single.emit)
        dialog.finished.connect(
            lambda _=0, d=dialog: self._on_progress_finished(d))
        self._progress_dialog = dialog
        dialog.start()
        if not self.isVisible():
            self.hide()
            self._show_progress_dialog(dialog)
            return
        anim = QPropertyAnimation(self, b"windowOpacity", self)
        anim.setDuration(130)
        anim.setStartValue(self.windowOpacity())
        anim.setEndValue(0.0)
        anim.setEasingCurve(QEasingCurve.OutCubic)
        anim.finished.connect(self._finish_prompt_fade_out)
        self._prompt_fade_anim = anim
        anim.start()
        QTimer.singleShot(50, lambda d=dialog: self._show_progress_dialog(d))

    def _finish_prompt_fade_out(self):
        self.hide()
        self.setWindowOpacity(1.0)

    def _show_progress_dialog(self, dialog):
        if self._progress_dialog is not dialog:
            return
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def _on_progress_finished(self, dialog):
        if self._progress_dialog is dialog:
            self._progress_dialog = None
        self.close()

    def shutdown(self):
        """退出前停止下载线程，避免运行中的 QThread 被销毁"""
        dialog = getattr(self, '_progress_dialog', None)
        self._progress_dialog = None
        if dialog is not None:
            try:
                dialog.shutdown()
                dialog.close()
            except RuntimeError:
                pass


class UpdateProgressDialog(XDialog):
    """软件更新下载进度弹窗（独立窗口，常规长进度条）"""
    completed_single = Signal(str)

    PROGRESS_WIDTH = 420
    PROGRESS_HEIGHT = 12

    def __init__(self, version: str, diff: list, remote_details: dict = None,
                 local_version: str = None, removed: list = None, parent=None):
        super().__init__(parent=parent)
        self.version = version
        self.diff = diff
        self.remote_details = remote_details
        self._local_version = local_version
        self._removed = list(removed or [])
        self._downloading = False
        self._cancelled = False
        self.update_task = None
        self._setup_ui()

    def _setup_ui(self):
        self.setFixedWidth(self.PROGRESS_WIDTH)
        self.hide_title_bar()
        self.hide_maximize_button()
        self.hide_minimize_button()
        self.hide_theme_button()
        self.set_logo(str(BmTools.get_resources_path() / 'imgs' / 'update.svg'))
        self._download_title = XI18N.x_tr('Downloading v%1').replace(
            '%1', str(self.version))
        self.set_title(self._download_title)

        root = QWidget()
        layout = QVBoxLayout(root)
        layout.setContentsMargins(24, 22, 24, 20)
        layout.setSpacing(10)

        header = QHBoxLayout()
        header.setSpacing(10)
        self.progress_title = XLabel(
            self._download_title, style=XLabel.Style.H3,
            alignment=Qt.AlignLeft | Qt.AlignVCenter)
        self.progress_percent = XLabel(
            "0%", style=XLabel.Style.H3,
            alignment=Qt.AlignRight | Qt.AlignVCenter)
        self.progress_percent.set_font_size(18)
        self.progress_percent.set_color(XColor.PRIMARY)
        header.addWidget(self.progress_title, 1)
        header.addWidget(self.progress_percent, 0)
        layout.addLayout(header)

        self.progress_bar = XProgressBar(
            height=self.PROGRESS_HEIGHT, value=0, text_visible=False)
        layout.addWidget(self.progress_bar)

        self._running_caption_text = tr('Restarts automatically when done')
        self.progress_caption = XLabel(
            self._running_caption_text, style=XLabel.Style.CAPTION,
            alignment=Qt.AlignLeft | Qt.AlignVCenter, color=XColor.TERTIARY)
        layout.addWidget(self.progress_caption)

        self._progress_actions = QWidget()
        actions = QHBoxLayout(self._progress_actions)
        actions.setContentsMargins(0, 4, 0, 0)
        actions.setSpacing(8)
        actions.addStretch()
        self.progress_retry = XPushButton(
            text=tr('Retry'), variant=XButtonVariant.FILLED, size=XSize.SMALL,
            color=XColor.PRIMARY)
        self.progress_retry.clicked.connect(self._retry_download)
        self.progress_close = XPushButton(
            tr('Close'), variant=XButtonVariant.OUTLINED, size=XSize.SMALL,
            color=XColor.TERTIARY)
        self.progress_close.clicked.connect(self.close)
        actions.addWidget(self.progress_retry)
        actions.addWidget(self.progress_close)
        actions.addStretch()
        self._progress_actions.setVisible(False)
        layout.addWidget(self._progress_actions)

        self.addWidget(root)
        self._reset_progress_ui()
        self.setModal(False)
        self.setWindowModality(Qt.NonModal)

    def showEvent(self, event):
        super().showEvent(event)
        if self.parent() and not hasattr(self, '_positioned'):
            self._positioned = True
            _position_dialog_bottom_right(self)
        if not getattr(self, '_enter_animated', False):
            self._enter_animated = True
            end_pos = self.pos()
            self.setWindowOpacity(0.0)
            self.move(end_pos + QPoint(0, 10))
            fade = QPropertyAnimation(self, b"windowOpacity", self)
            fade.setDuration(180)
            fade.setStartValue(0.0)
            fade.setEndValue(1.0)
            fade.setEasingCurve(QEasingCurve.OutCubic)
            slide = QPropertyAnimation(self, b"pos", self)
            slide.setDuration(180)
            slide.setStartValue(end_pos + QPoint(0, 10))
            slide.setEndValue(end_pos)
            slide.setEasingCurve(QEasingCurve.OutCubic)
            self._enter_anims = (fade, slide)
            fade.start()
            slide.start()

    def _reset_progress_ui(self):
        self.progress_title.setText(self._download_title)
        self.progress_percent.setText("0%")
        self.progress_percent.show()
        self.progress_bar.setValue(0)
        self.progress_bar.set_color(XColor.PRIMARY)
        self.progress_bar.show()
        self.progress_caption.setText(self._running_caption_text)
        self.progress_caption.set_color(XColor.TERTIARY)
        self.progress_caption.show()
        self._progress_actions.setVisible(False)
        QTimer.singleShot(0, self.adjustSize)

    def start(self):
        """开始下载"""
        self._downloading = True
        self._reset_progress_ui()
        self._start_download()

    def _start_download(self):
        if UpdateDownLoadTask is None:
            self._downloading = False
            self._show_failed_state()
            return
        self.update_task = UpdateDownLoadTask(
            self.diff, self.remote_details, self._removed)
        self.update_task.progressed.connect(self.update_details)
        self.update_task.completed.connect(self.download_complete)
        self.update_task.start()

    def _retry_download(self):
        old = self.update_task
        self.update_task = None
        stop_qthread(old)
        self._downloading = True
        self._reset_progress_ui()
        self._start_download()

    def update_details(self, value):
        """更新下载进度"""
        try:
            percent = max(0, min(100, int(value)))
        except (TypeError, ValueError):
            return
        self.progress_bar.setValue(percent)
        self.progress_percent.setText("%d%%" % percent)

    def download_complete(self, paras: dict):
        """下载完成"""
        if self._cancelled:
            return
        success = paras.get('success', False)
        save_dir = paras.get('save_dir', '')
        if success:
            # 成功态停留期间禁止关闭，确保 completed_single 一定发出
            self._downloading = True
            self._show_success_state()
            QTimer.singleShot(650, lambda: self._finish_success(save_dir))
            return
        self._downloading = False
        self._show_failed_state()

    def _finish_success(self, save_dir: str):
        if self._cancelled:
            return
        self._downloading = False
        self.completed_single.emit(save_dir)
        QTimer.singleShot(100, self.close)

    def _show_success_state(self):
        """成功态：进度条走满变绿，稍作停留再触发重启"""
        self.progress_title.setText(tr('Update complete, restarting...'))
        self.progress_percent.setText("100%")
        self.progress_bar.setValue(100)
        self.progress_bar.set_color(XColor.SUCCESS)
        self.progress_caption.hide()
        self._progress_actions.setVisible(False)
        QTimer.singleShot(0, self.adjustSize)

    def _show_failed_state(self):
        """失败态：隐藏进度条，显示简短说明与重试/关闭按钮"""
        self.progress_title.setText(tr('Update failed'))
        self.progress_percent.hide()
        self.progress_bar.hide()
        self.progress_caption.setText(tr('Check your network and try again'))
        self.progress_caption.set_color(XColor.TERTIARY)
        self.progress_caption.show()
        self._progress_actions.setVisible(True)
        QTimer.singleShot(0, self.adjustSize)

    def shutdown(self):
        """退出前停止下载线程，避免运行中的 QThread 被销毁"""
        self._cancelled = True
        task = self.update_task
        self._downloading = False
        self.update_task = None
        stop_qthread(task)

    def closeEvent(self, event):
        """下载过程中不允许关闭，避免留下半截下载"""
        if self._downloading:
            event.ignore()
            return
        task = self.update_task
        if task is not None and task.isRunning():
            stop_qthread(task)
        super().closeEvent(event)


if __name__ == '__main__':
    app = QApplication([])
    win = UpdateWidget('1.1', [])
    win.show()
    app.exec()
