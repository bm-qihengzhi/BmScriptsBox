"""
Copyright (c) 2026 綦恒智
Email: bmscriptsbox@163.com
SPDX-License-Identifier: MIT
SPDX-License-Identifier: LicenseRef-Commons-Clause

恢复备份后台线程：避免同步市场脚本（网络安装/卸载）阻塞主界面。
"""
from PySide6.QtCore import QThread, Signal

from app.utils import BM_LOG


class RestoreBackupWork(QThread):
    progress_signal = Signal(dict)
    consent_signal = Signal(object)
    finished_signal = Signal(dict)

    def __init__(self, path: str, restore_script_data: bool = True,
                 sync_scripts: bool = True, parent=None):
        super().__init__(parent)
        self.path = path
        self.restore_script_data = restore_script_data
        self.sync_scripts = sync_scripts

    def _on_progress(self, action, script_id, detail=''):
        self.progress_signal.emit({
            'action': action, 'script_id': script_id, 'detail': detail,
        })

    def _consent_callback(self, payload):
        from app.works.script_work import _bridge_consent
        return _bridge_consent(self, payload)

    def run(self):
        try:
            from app.utils import backup_manager
            result = backup_manager.restore_backup(
                self.path,
                restore_script_data=self.restore_script_data,
                sync_scripts=self.sync_scripts,
                progress=self._on_progress,
                consent_callback=self._consent_callback,
            )
            self.finished_signal.emit({'state': True, 'result': result, 'message': ''})
        except Exception as exc:
            BM_LOG.error(f"恢复备份失败: {exc}", exc_info=True)
            self.finished_signal.emit(
                {'state': False, 'result': {}, 'message': str(exc)})
