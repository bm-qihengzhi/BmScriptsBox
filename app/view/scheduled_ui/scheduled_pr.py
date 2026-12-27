"""
Copyright (c) 2026 綦恒智
Email: bmscriptsbox@163.com
SPDX-License-Identifier: MIT
SPDX-License-Identifier: LicenseRef-Commons-Clause
"""
import threading
import time

from PySide6.QtCore import QObject, QTimer, Signal

from app.data import ProjectGlobal
from app.data.database import TaskDatabase
from app.works.work_scheduled import ScheduledWork
from app.utils import BM_LOG


class ScheduledPresenter(QObject):
    """定时任务逻辑处理"""

    REFRESH_TTL = 30.0
    tasks_loaded = Signal(object)

    def __init__(self, view, scheduled_work=None):
        super().__init__()
        self.scheduled_work = scheduled_work
        self.view = view
        self.tasks_data = []
        self._last_refresh = 0.0
        self.tasks_loaded.connect(self._on_tasks_loaded)
        if self.scheduled_work is None:
            QTimer.singleShot(100, self._init_scheduled_work)

    def _init_scheduled_work(self):
        if not self.scheduled_work:
            self.scheduled_work = ScheduledWork()
        self.scheduled_work.start()

    def add_new_timing_work(self, task_data):
        """在调配线程中增加新的任务"""
        if not self.scheduled_work:
            return
        self.scheduled_work.add_task(task_data)

    def get_tasks(self, force=True):
        """后台读取所有任务并回到主线程展示；force=False 时 30 秒内不重复刷新"""
        now = time.time()
        if not force and (now - self._last_refresh) < self.REFRESH_TTL:
            return
        self._last_refresh = now

        def _worker():
            try:
                tasks = TaskDatabase.get_all_tasks()
            except Exception as exc:
                BM_LOG.error(f"读取定时任务失败：{exc}")
                return
            self.tasks_loaded.emit(tasks)

        threading.Thread(target=_worker, daemon=True,
                         name='scheduled-load').start()

    def _on_tasks_loaded(self, tasks):
        ProjectGlobal.Task = tasks
        self.view.update_tasks(tasks)

    def on_switch_clicked(self, task_id, state):
        """修改任务状态"""
        if task_id:
            TaskDatabase.update_task(task_id, {"is_active": state})
            if self.scheduled_work:
                if state:
                    self.scheduled_work.add_task(self.get_task(task_id))
                else:
                    self.scheduled_work.stop_task(task_id)
        self.get_tasks()

    def edit_task(self, task_data):
        """编辑任务"""
        if self.scheduled_work:
            self.scheduled_work.stop_task(task_data.get('task_id'))
            self.scheduled_work.add_task(task_data)
        self.get_tasks()

    def get_task(self, db_id: int):
        """根据任务名称获取任务信息"""
        return TaskDatabase().get_task(db_id)

    def get_task_runs(self, db_id: int):
        """获取某任务的历史执行记录（新→旧）"""
        return TaskDatabase().get_task_runs(db_id)

    def get_latest_task_run(self, db_id: int):
        """获取某任务最近一次执行记录"""
        return TaskDatabase().get_latest_task_run(db_id)

    def delete_task(self, db_id: int):
        """删除定时任务"""
        try:
            if not self.scheduled_work:
                return
            self.scheduled_work.remove_task(db_id)
            self.get_tasks()
        except Exception as e:
            BM_LOG.error(f"删除定时任务失败：{e}")
