"""
Copyright (c) 2026 綦恒智
Email: bmscriptsbox@163.com
SPDX-License-Identifier: MIT
SPDX-License-Identifier: LicenseRef-Commons-Clause

模型存储目录切换/重置：迁移已有模型的模态确认与进度/结果窗口。
"""
import shutil
from pathlib import Path

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout

from xsideui import (XDialog, XLabel, XPushButton, XButtonVariant, XColor,
                     XProgressBar, XSize, tr, XI18N)

from app.utils import BM_LOG, BmTools
from app.utils.thread_utils import stop_qthread


def _fmt_size(value) -> str:
    try:
        size = float(value or 0)
    except (TypeError, ValueError):
        size = 0.0
    for unit in ('B', 'KB', 'MB', 'GB', 'TB'):
        if size < 1024 or unit == 'TB':
            return f'{size:.0f} {unit}' if unit == 'B' else f'{size:.1f} {unit}'
        size /= 1024
    return '0 B'


class ModelMigrationChoiceDialog(XDialog):
    """已有模型时询问如何处理：迁移并切换 / 仅影响后续下载 / 取消。"""

    def __init__(self, old_root, new_root, models: list,
                 free_bytes: int = 0, block_reason: str = '', parent=None):
        super().__init__(parent=parent)
        self.choice = None
        self._block_reason = block_reason
        self._models = list(models or [])
        self._total_bytes = sum(int(m.get('bytes') or 0) for m in self._models)
        self.setModal(True)
        self.setFixedWidth(500)
        self.set_title(tr('Migrate Models'))
        self.hide_title_bar()

        root = QWidget()
        layout = QVBoxLayout(root)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(10)
        layout.addWidget(XLabel(tr('Migrate Models'),
                                style=XLabel.Style.H3))
        layout.addWidget(XLabel(
            XI18N.x_tr('Old directory: %1').replace('%1', str(old_root)),
            word_wrap=True))
        layout.addWidget(XLabel(
            XI18N.x_tr('New directory: %1').replace('%1', str(new_root)),
            word_wrap=True))
        layout.addWidget(XLabel(
            XI18N.x_tr('Detected %1 models, total %2; target disk free %3')
            .replace('%1', str(len(self._models)))
            .replace('%2', _fmt_size(self._total_bytes))
            .replace('%3', _fmt_size(free_bytes))
            , word_wrap=True))
        layout.addWidget(XLabel(tr('Choose how to handle existing models:')))
        if self._block_reason:
            layout.addWidget(XLabel(self._block_reason, color=XColor.DANGER,
                                    word_wrap=True))

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.addStretch()
        self.btn_migrate = XPushButton(
            text=tr('Migrate and Switch'), variant=XButtonVariant.FILLED,
            size=XSize.SMALL, color=XColor.PRIMARY)
        self.btn_later = XPushButton(
            text=tr('Only Affect New Downloads'), variant=XButtonVariant.OUTLINED,
            size=XSize.SMALL, color=XColor.TERTIARY)
        self.btn_cancel = XPushButton(
            text=tr('Cancel'), variant=XButtonVariant.OUTLINED,
            size=XSize.SMALL, color=XColor.TERTIARY)
        self.btn_migrate.setEnabled(not self._block_reason)
        btn_row.addWidget(self.btn_migrate)
        btn_row.addWidget(self.btn_later)
        btn_row.addWidget(self.btn_cancel)
        layout.addLayout(btn_row)
        self.addWidget(root)

        self.btn_migrate.clicked.connect(lambda: self._choose('migrate'))
        self.btn_later.clicked.connect(lambda: self._choose('later'))
        self.btn_cancel.clicked.connect(lambda: self._choose('cancel'))

    def _choose(self, value: str):
        self.choice = value
        self.accept()


class ModelMigrationWork(QThread):
    progress = Signal(dict)
    completed_signal = Signal(dict)

    def __init__(self, source_root, target_root, repo_ids=None, parent=None):
        super().__init__(parent)
        self.source_root = Path(source_root)
        self.target_root = Path(target_root)
        self.repo_ids = list(repo_ids) if repo_ids is not None else None
        self._cancel = False

    def cancel(self):
        self._cancel = True

    def run(self):
        from app.servers.models.model_manager import ModelManager
        try:
            result = ModelManager().migrate_models_to_root(
                self.target_root, source_root=self.source_root,
                repo_ids=self.repo_ids,
                progress_cb=self.progress.emit,
                cancel_check=lambda: self._cancel)
        except Exception as exc:
            BM_LOG.error(f'模型目录迁移线程异常: {exc}')
            result = {
                'ok': False, 'moved': [], 'failed': [], 'conflicts': [],
                'skipped': [], 'cancelled': False, 'error': str(exc),
                'warnings': [], 'target_root': str(self.target_root),
            }
        self.completed_signal.emit(result)


class ModelMigrationDialog(XDialog):
    """模态迁移进度/结果窗口：运行中不可关闭，失败项会明确列出并可重试。"""

    def __init__(self, source_root, target_root, models: list, parent=None):
        super().__init__(parent=parent)
        self.source_root = Path(source_root)
        self.target_root = Path(target_root)
        self._models = list(models or [])
        self._total_bytes = sum(int(m.get('bytes') or 0) for m in self._models)
        self._worker = None
        self._done_bytes = 0
        self.should_switch = False
        self.result = None
        self._remaining_ids = [m.get('repo_id') for m in self._models]
        self.setModal(True)
        self.setFixedWidth(460)
        self.set_title(tr('Migrating models...'))
        self.hide_title_bar()

        root = QWidget()
        layout = QVBoxLayout(root)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(10)
        layout.addWidget(XLabel(tr('Migrating models...'),
                                style=XLabel.Style.H3))
        self.status_label = XLabel(tr('Preparing...'), word_wrap=True)
        layout.addWidget(self.status_label)
        self.progress_bar = XProgressBar(height=12, value=0, text_visible=False)
        layout.addWidget(self.progress_bar)
        self.percent_label = XLabel('0%', alignment=Qt.AlignRight | Qt.AlignVCenter)
        layout.addWidget(self.percent_label)
        self.detail_label = XLabel('', word_wrap=True)
        layout.addWidget(self.detail_label)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.addStretch()
        self.btn_stop = XPushButton(
            text=tr('Cancel'), variant=XButtonVariant.OUTLINED,
            size=XSize.SMALL, color=XColor.TERTIARY)
        self.btn_retry = XPushButton(
            text=tr('Retry Failed'), variant=XButtonVariant.OUTLINED,
            size=XSize.SMALL, color=XColor.PRIMARY)
        self.btn_continue = XPushButton(
            text=tr('Keep Old and Continue'), variant=XButtonVariant.FILLED,
            size=XSize.SMALL, color=XColor.PRIMARY)
        self.btn_close = XPushButton(
            text=tr('Close'), variant=XButtonVariant.OUTLINED,
            size=XSize.SMALL, color=XColor.TERTIARY)
        btn_row.addWidget(self.btn_retry)
        btn_row.addWidget(self.btn_continue)
        btn_row.addWidget(self.btn_stop)
        btn_row.addWidget(self.btn_close)
        layout.addLayout(btn_row)
        self.addWidget(root)

        self.btn_stop.clicked.connect(self._on_stop)
        self.btn_retry.clicked.connect(self._on_retry)
        self.btn_continue.clicked.connect(self._on_continue)
        self.btn_close.clicked.connect(self._on_close)
        self._set_running_ui()

    def _set_running_ui(self):
        self.btn_stop.setVisible(True)
        self.btn_stop.setEnabled(True)
        self.btn_retry.setVisible(False)
        self.btn_continue.setVisible(False)
        self.btn_close.setVisible(False)
        self.detail_label.setText('')

    def showEvent(self, event):
        super().showEvent(event)
        if self._worker is None and self.result is None:
            self._start_worker(self._remaining_ids)

    def _start_worker(self, repo_ids):
        old = self._worker
        if old is not None:
            try:
                if old.isRunning():
                    old.wait(1500)
            except RuntimeError:
                pass
            self._worker = None
        self._set_running_ui()
        self.status_label.setText(tr('Preparing...'))
        self.progress_bar.setValue(0)
        self.percent_label.setText('0%')
        self._done_bytes = 0
        worker = ModelMigrationWork(
            self.source_root, self.target_root, repo_ids=repo_ids, parent=self)
        worker.progress.connect(self._on_progress)
        worker.completed_signal.connect(self._on_result)
        worker.finished.connect(lambda w=worker: self._on_worker_finished(w))
        self._worker = worker
        worker.start()

    def _on_worker_finished(self, worker):
        if self._worker is worker:
            self._worker = None
        try:
            worker.deleteLater()
        except RuntimeError:
            pass

    def _on_progress(self, event: dict):
        try:
            total = int(event.get('bytes_total') or 0)
            done = int(event.get('bytes_done') or 0)
            self._done_bytes = done
            if total > 0:
                percent = max(0, min(100, int(done * 100 / total)))
            else:
                idx = int(event.get('index') or 0)
                cnt = int(event.get('total') or 0)
                percent = int(idx * 100 / cnt) if cnt else 0
            self.progress_bar.setValue(percent)
            self.percent_label.setText(f'{percent}%')
            self.status_label.setText(
                XI18N.x_tr('Migrating %1 (%2/%3)')
                .replace('%1', str(event.get('repo_id') or ''))
                .replace('%2', str(event.get('index') or ''))
                .replace('%3', str(event.get('total') or '')))
            if event.get('file'):
                self.detail_label.setText(str(event.get('file')))
        except Exception:
            pass

    def _on_result(self, result: dict):
        self.result = result or {}
        self.progress_bar.setValue(100)
        self.percent_label.setText('100%')
        moved = self.result.get('moved') or []
        failed = self.result.get('failed') or []
        conflicts = self.result.get('conflicts') or []
        skipped = self.result.get('skipped') or []
        error = str(self.result.get('error') or '')
        lines = []
        if error:
            lines.append(error)
        if moved:
            lines.append(XI18N.x_tr('Migration complete: %1 models moved')
                         .replace('%1', str(len(moved))))
        if conflicts:
            for item in conflicts:
                lines.append(XI18N.x_tr('Conflict: %1 - %2').replace(
                    '%1', str(item.get('repo_id') or ''))
                    .replace('%2', str(item.get('message') or '')))
        if failed:
            for item in failed:
                lines.append(XI18N.x_tr('Failed: %1 - %2 (old directory kept)')
                             .replace('%1', str(item.get('repo_id') or ''))
                             .replace('%2', str(item.get('error') or '')))
        if skipped:
            lines.append(XI18N.x_tr('Skipped models: %1')
                         .replace('%1', ', '.join(str(x) for x in skipped)))
        if self.result.get('cancelled'):
            lines.append(tr('Migration cancelled'))
        if self.result.get('warnings'):
            lines.extend(str(w) for w in self.result['warnings'])

        self.btn_stop.setVisible(False)
        if self.result.get('ok'):
            self.status_label.setText(tr('Migration complete'))
            self.detail_label.setText('\n'.join(lines))
            self.btn_close.setVisible(True)
            self.btn_close.setText(tr('Done'))
            self.should_switch = True
            return

        self.status_label.setText(tr('Migration finished with errors'))
        if not lines:
            lines.append(tr('Migration failed'))
        else:
            lines.append(tr('Old directory is kept for failed items; choose how to continue:'))
        self.detail_label.setText('\n'.join(lines))
        retry_ids = [x.get('repo_id') for x in failed if x.get('repo_id')]
        self._retry_ids = retry_ids
        self.btn_retry.setVisible(bool(retry_ids))
        self.btn_continue.setVisible(bool(moved) and not self.result.get('cancelled'))
        self.btn_close.setText(tr('Close'))
        self.btn_close.setVisible(True)
        self.should_switch = False

    def _on_stop(self):
        if self._worker is not None:
            self._worker.cancel()
            self.btn_stop.setEnabled(False)
            self.status_label.setText(tr('Migration cancelled'))

    def _on_retry(self):
        ids = list(getattr(self, '_retry_ids', []) or [])
        if not ids:
            return
        self.result = None
        self.should_switch = False
        self._start_worker(ids)

    def _on_continue(self):
        # 迁移了成功项，失败项保留旧目录和旧清单
        self.should_switch = True
        self.accept()

    def _on_close(self):
        if self.result and (self.result.get('ok') or self.result.get('moved')):
            self.should_switch = True
        self.accept()

    def stop_and_wait(self):
        """退出程序时中止迁移线程，避免运行中的 QThread 被销毁。"""
        worker = self._worker
        self._worker = None
        if worker is not None:
            worker.cancel()
            stop_qthread(worker)
        self._cancelled = True

    def closeEvent(self, event):
        if (self.result is None and self._worker is not None
                and self._worker.isRunning()):
            event.ignore()
            return
        super().closeEvent(event)

    def reject(self):
        # Esc 在运行中不接受；结束后等同 Close
        if (self.result is None and self._worker is not None
                and self._worker.isRunning()):
            return
        if self.result and (self.result.get('ok') or self.result.get('moved')):
            self.should_switch = True
        super().reject()
