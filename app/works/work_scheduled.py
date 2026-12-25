"""
Copyright (c) 2026 綦恒智
Email: bmscriptsbox@163.com
SPDX-License-Identifier: MIT
SPDX-License-Identifier: LicenseRef-Commons-Clause
"""
from PySide6.QtCore import QThread, Signal

from app.utils import BM_LOG
from app.servers.scheduled_core import DatabaseTaskScheduler


class ScheduledWork(QThread):
    """定时工作线程"""
    ready = Signal()
    failed = Signal(str)

    def __init__(self):
        super().__init__()
        self.schedule = None

    def run(self):
        try:
            self.schedule = DatabaseTaskScheduler()
            self.schedule.run(on_started=self.ready.emit)
        except Exception as e:
            BM_LOG.error(f"定时任务执行异常: {e}")
            self.failed.emit(str(e))

    def add_task(self, task_data):
        """更新任务（未就绪时跳过，调度器启动后会从数据库同步）"""
        if self.schedule is None:
            BM_LOG.warning("定时任务调度器尚未就绪，跳过动态添加")
            return
        self.schedule.add_dynamic_task(task_data)

    def remove_task(self, task_id):
        """删除任务"""
        if self.schedule is None:
            BM_LOG.warning("定时任务调度器尚未就绪，跳过移除")
            return
        self.schedule.remove_task(task_id)

    def stop_task(self, task_id):
        """停止任务"""
        if self.schedule is None:
            BM_LOG.warning("定时任务调度器尚未就绪，跳过停止")
            return
        self.schedule.stop_task(task_id)

    def stop(self):
        """优雅停止调度器"""
        if self.schedule:
            self.schedule.stop()   # 触发 run() 内的 _stop_event，由其正规 shutdown
        self.quit()
        if not self.wait(5000):  # 等待调度线程自行完成 shutdown
            self.terminate()
            self.wait()
        BM_LOG.info("定时任务已停止")