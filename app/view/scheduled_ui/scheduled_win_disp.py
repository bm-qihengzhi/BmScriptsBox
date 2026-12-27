"""
Copyright (c) 2026 綦恒智
Email: bmscriptsbox@163.com
SPDX-License-Identifier: MIT
SPDX-License-Identifier: LicenseRef-Commons-Clause
"""

import json
from typing import Any, Dict, Optional

from PySide6.QtCore import QTimer, Qt, QSize
from PySide6.QtGui import QIcon, QColor
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QTableWidgetItem, QDialog

from xsideui import XTableWidget, XPushButton, XLabel, XSwitch, XMenu, \
    XIcon, IconName, XButtonVariant, XColor, XSize, XDivider, tr, XI18N, XDialog, XCard, \
    theme_manager

from app.data import ProjectGlobal, ScriptDatabase
from app.utils import BM_LOG, BmNotify
from .scheduled_pr import ScheduledPresenter
from .scheduled_win_set import ScheduledSetWidget


# 兼容早期版本误存的中文 task_type，统一为英文码
_TASK_TYPE_CODE = {
    '固定间隔执行': 'fixed_interval', '随机间隔执行': 'random_interval',
    '倒计时执行': 'countdown', '每天执行': 'daily', '每周执行': 'weekly',
}




class ScheduledWidget(QWidget):
    """定时任务窗口"""

    def __init__(self, parent=None, scheduled_work=None):
        super().__init__(parent)
        self.setup_window = None

        self._setup_ui()
        self._connect_signals()
        theme_manager.theme_changed.connect(self._refresh_status_colors)
        QTimer.singleShot(100, self.lazy_load_ui)
        self.presenter = ScheduledPresenter(self, scheduled_work=scheduled_work)

    def _setup_ui(self):
        """设置界面"""
        layout = QVBoxLayout(self)
        layout.setSpacing(11)
        layout.setContentsMargins(11, 11, 11, 11)
        title_layout = QHBoxLayout()
        layout.addLayout(title_layout)

        self.add_btn = XPushButton(
            text=tr("New Task"),
            icon="time",
            variant=XButtonVariant.FILLED,
            size=XSize.SMALL,
        )
        title_layout.addWidget(XLabel(tr('Task Scheduler'), style=XLabel.Style.H3),1)
        title_layout.addWidget(self.add_btn,0)

        task_card = XCard()
        self.task_list = XTableWidget(style=XTableWidget.Style.DEFAULT, select_mode="row", hover_mode="row")
        self.task_list.setIconSize(QSize(24, 24))
        self.task_list.set_headers([tr("Name"), tr("Schedule Details"), tr("Status"), tr("Last Run")])
        self.task_list.set_column_widths([150, -1, 90, 130])

        # 启用右键菜单
        self.task_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.task_list.customContextMenuRequested.connect(self._show_context_menu)
        task_card.addWidget(self.task_list)
        layout.addWidget(task_card)

    def _connect_signals(self):
        """连接信号"""
        self.add_btn.clicked.connect(lambda: self._on_add_btn_clicked())

    def lazy_load_ui(self):
        self.setup_window = ScheduledSetWidget(parent=self.window())
        self.setup_window.add_finish.connect(lambda _: self.presenter.get_tasks())
        self.setup_window.add_finish.connect(self.presenter.add_new_timing_work)
        self.setup_window.edit_finish.connect(self.presenter.edit_task)

    def _on_add_btn_clicked(self, task_data: Optional[Dict] = None):
        """新增按钮点击事件"""
        try:
            if not self.setup_window:
                self.setup_window = ScheduledSetWidget()

            if task_data:
                self.setup_window.update_task_data(task_data)
            else:
                self.setup_window.update_task_name()
            self.setup_window.exec()
        except Exception as e:
            BM_LOG.error(e)
            BmNotify().show_error_notify(tr('Failed to open schedule configuration'), in_window=True)


    def update_tasks(self, task_list):
        # 更新表单
        if not task_list:
            self.task_list.setRowCount(0)
            return
        params_schemas = self._load_params_schemas(task_list)
        for row, data in enumerate(task_list):
            self.task_list.setRowCount(row + 1)
            item = QTableWidgetItem(data['task_name'])
            item.setData(Qt.UserRole, data['task_id'])
            icon = QIcon(data['icon'])
            item.setIcon(icon)
            self.task_list.setItem(row, 0, item)

            detail = self._task_detail_text(data, params_schemas.get(data.get('script_id'), []))
            item_2 = QTableWidgetItem(detail)
            item_2.setToolTip(detail)
            self.task_list.setItem(row, 1, item_2)
            self._setup_status_switch(row, data)
            self._setup_last_run_cell(row, data['task_id'])

    def _setup_last_run_cell(self, row, task_id):
        """第 4 列：最近一次执行状态 + 时间"""
        run = self.presenter.get_latest_task_run(task_id)
        if not run:
            item = QTableWidgetItem(XI18N.x_tr("Never"))
            self.task_list.setItem(row, 3, item)
            return
        from datetime import datetime
        time_str = ""
        try:
            time_str = datetime.fromisoformat(run['run_at']).strftime('%m-%d %H:%M')
        except Exception:
            pass
        label = ({
            'success': XI18N.x_tr("Success") + " " + time_str,
            'failed': XI18N.x_tr("Failed") + " " + time_str,
            'completed': XI18N.x_tr("Completed") + " " + time_str,
        }).get(run['status'], f"{run['status']} {time_str}")
        item = QTableWidgetItem(label)
        item.setData(Qt.UserRole, run['status'])
        self._apply_status_color(item, run['status'])
        self.task_list.setItem(row, 3, item)

    @staticmethod
    def _status_color(status):
        family = {'failed': 'error', 'success': 'success'}.get(status)
        if not family:
            return None
        return QColor(theme_manager.palette_color(family, 6, '#909399'))

    def _apply_status_color(self, item, status):
        color = self._status_color(status)
        if color is not None:
            item.setForeground(color)

    def _refresh_status_colors(self, *args):
        for row in range(self.task_list.rowCount()):
            item = self.task_list.item(row, 3)
            if item is not None:
                self._apply_status_color(item, item.data(Qt.UserRole))

    @staticmethod
    def _fmt_seconds(seconds) -> str:
        """秒数转可读时长：1800 -> 30分钟，95 -> 1分35秒，30 -> 30秒"""
        if not seconds:
            return '0'
        seconds = int(seconds)
        if seconds >= 60 and seconds % 60 == 0:
            return XI18N.x_tr("%1 min").replace("%1", str(seconds // 60))
        if seconds >= 60:
            return (XI18N.x_tr("%1 min %2 s").replace("%1", str(seconds // 60))
                    .replace("%2", str(seconds % 60)))
        return XI18N.x_tr("%1 s").replace("%1", str(seconds))

    def timing_description(self, task_type, data):
        description = tr("Unknown")
        # 兼容早期版本误存的中文 task_type
        task_type = _TASK_TYPE_CODE.get(task_type, task_type)
        if task_type == "fixed_interval":
            description = XI18N.x_tr("Every %1").replace(
                "%1", self._fmt_seconds(data.get("interval_seconds")))
            jitter = data.get('jitter_seconds') or 0
            if jitter:
                description += f" ± {self._fmt_seconds(jitter)}"
            if data.get('max_run_count'):
                description += XI18N.x_tr("(%1/%2 runs)").replace(
                    "%1", str(data.get("executed_count", 0))
                ).replace("%2", str(data["max_run_count"]))
        elif task_type == "random_interval":
            description = XI18N.x_tr("Random every %1-%2").replace(
                "%1", self._fmt_seconds(data.get("min_interval_seconds"))
            ).replace("%2", self._fmt_seconds(data.get("max_interval_seconds")))
            if data.get('max_run_count'):
                description += XI18N.x_tr("(%1/%2 runs)").replace(
                    "%1", str(data.get("executed_count", 0))
                ).replace("%2", str(data["max_run_count"]))
        elif task_type == "countdown":
            description = XI18N.x_tr("Countdown %1").replace(
                "%1", self._fmt_seconds(data.get("delay_seconds")))
        elif task_type == "daily":
            description = XI18N.x_tr("Daily %1").replace("%1", str(data["daily_time"]))
        elif task_type == "weekly":
            description = XI18N.x_tr("Every %1 %2").replace(
                "%1", weekday_label(data["weekly_weekday"])).replace("%2", str(data["weekly_time"]))
        elif task_type == "monthly":
            description = XI18N.x_tr("Monthly day %1, %2").replace(
                "%1", str(data.get("monthly_day"))
            ).replace("%2", str(data.get("monthly_time")))
        return description

    def _load_params_schemas(self, task_list) -> Dict[str, list]:
        """按 script_id 取 params_schema（优先内存脚本缓存，缺失时查库），用于展示参数名与选项显示名"""
        try:
            scripts = ProjectGlobal.safe_get('SCRIPTS') or []
        except Exception:
            scripts = []
        mem = {getattr(s, 'id', None): getattr(s, 'params_schema', None) or [] for s in scripts}
        result = {}
        for data in task_list:
            sid = data.get('script_id')
            if sid in result:
                continue
            if sid in mem:
                result[sid] = mem[sid]
                continue
            schema = []
            try:
                script = ScriptDatabase.get_script_by_id(sid)
                if script:
                    schema = script.params_schema or []
            except Exception:
                pass
            result[sid] = schema
        return result

    def _task_detail_text(self, data: Dict, params_schema: list) -> str:
        """任务详情：调度规则 + 数据输入 + 参数覆盖 + 微信推送标记"""
        parts = [self.timing_description(task_type=data['task_type'], data=data)]
        run_data = self._format_run_data(data)
        if run_data:
            parts.append(XI18N.x_tr("Run data: %1").replace("%1", run_data))
        params_text = self._format_params(data, params_schema)
        if params_text:
            parts.append(XI18N.x_tr("Script Params: %1").replace("%1", params_text))
        if data.get('wechat_push'):
            # 哪些任务跑完会推微信，在列表一眼可见
            parts.append(XI18N.x_tr('WeChat push'))
        return ' · '.join(parts)

    @staticmethod
    def _format_run_data(data: Dict) -> str:
        value = data.get('task_parameter')
        if not value:
            return ''
        if isinstance(value, (list, tuple)):
            return ', '.join(str(v) for v in value)
        return str(value)

    def _format_params(self, data: Dict, params_schema: list) -> str:
        overrides = data.get('task_params') or {}
        if not isinstance(overrides, dict) or not overrides:
            return ''
        schema_map = {p.get('name'): p for p in (params_schema or []) if p.get('name')}
        items = []
        for name, value in overrides.items():
            param = schema_map.get(name) or {}
            label = param.get('label') or name
            items.append(f"{label}={self._format_param_value(value, param)}")
        return ', '.join(items)

    def _format_param_value(self, value: Any, param: Dict) -> str:
        if param.get('secret'):
            return '******'
        ptype = str(param.get('type', 'str')).lower()
        if ptype == 'bool':
            return XI18N.x_tr('Yes') if value else XI18N.x_tr('No')
        labels = param.get('choice_labels') or {}
        if ptype == 'str' and param.get('choices'):
            return str(labels.get(value, labels.get(str(value), value)))
        if isinstance(value, list):
            return ', '.join(str(x) for x in value)
        if isinstance(value, dict):
            try:
                return json.dumps(value, ensure_ascii=False, separators=(',', ':'))
            except Exception:
                return str(value)
        return str(value)

    def _setup_status_switch(self, row, data):
        """设置状态开关"""
        is_active = data.get('is_active', False)
        switch = XSwitch(checked=is_active, text_on='', text_off='', size=XSize.SMALL)
        switch.clicked.connect(
            lambda checked, sid=data['task_id']: self.presenter.on_switch_clicked(sid, checked)
        )
        self.task_list.setCellWidget(row, 2, switch)

    def _show_context_menu(self, pos):
        """显示右键菜单"""
        menu = XMenu(parent=self)

        # 获取点击位置对应的行
        index = self.task_list.indexAt(pos)
        if not index.isValid():  # 点击在非有效区域
            return
        row = index.row()
        item = self.task_list.item(row, 0)  # 获取第0列的item
        db_id = item.data(Qt.UserRole)  # 从item中拿到数据ID

        task_data = self.presenter.get_task(db_id)

        # 添加菜单项
        menu.add_action(
            text=tr("Edit"),
            icon=XIcon.get(IconName.EDIT, color=XColor.PRIMARY).icon(),
            triggered=lambda: self._on_add_btn_clicked(task_data)

        )
        if task_data.get('is_active'):
            menu.add_action(
                text=tr('Disable'),
                icon=XIcon.get(IconName.MINUS_CIRCLE, color=XColor.TERTIARY).icon(),
                triggered=lambda: self.presenter.on_switch_clicked(task_data['task_id'], False)
            )
        else:
            menu.add_action(
                text=tr('Enable'),
                icon=XIcon.get(IconName.POWER, color=XColor.PRIMARY).icon(),
                triggered=lambda: self.presenter.on_switch_clicked(task_data['task_id'], True)
            )

        menu.add_action(
            text=tr('Run History'),
            icon=XIcon.get(IconName.HISTORY, color=XColor.PRIMARY).icon(),
            triggered=lambda: self._open_run_history(task_data['task_id'], task_data.get('task_name', ''))
        )

        menu.add_action(
            text=tr('Delete'),
            icon=XIcon.get(IconName.DELETE, color=XColor.DANGER).icon(),
            triggered=lambda: self.presenter.delete_task(task_data['task_id'])
        )

        # 显示菜单
        menu.exec(self.task_list.viewport().mapToGlobal(pos))

    def _open_run_history(self, task_id, task_name):
        """打开某任务的执行历史对话框"""
        try:
            from datetime import datetime
            runs = self.presenter.get_task_runs(task_id)
            dialog = XDialog(self.window())
            dialog.set_title(XI18N.x_tr("%1 - Run history").replace("%1", task_name))
            dialog.resize_content(560, 420)
            history_widget = QWidget()
            dialog.addWidget(history_widget)
            lay = QVBoxLayout(history_widget)
            table = XTableWidget(row_height=34)
            table.set_headers([tr("Time"), tr("Status"), tr("Message")])
            table.set_column_widths([180, 80,-1])
            if runs:
                for row, r in enumerate(runs):
                    table.setRowCount(row + 1)
                    try:
                        t = datetime.fromisoformat(r['run_at']).strftime('%Y-%m-%d %H:%M:%S')
                    except Exception:
                        t = r.get('run_at') or ''
                    table.setItem(row, 0, QTableWidgetItem(t))
                    status_text = {'success': XI18N.x_tr('Success'),
                                   'failed': XI18N.x_tr('Failed'),
                                   'completed': XI18N.x_tr('Completed')}.get(
                        r.get('status'), r.get('status'))
                    table.setItem(row, 1, QTableWidgetItem(status_text))
                    table.setItem(row, 2, QTableWidgetItem(str(r.get('msg') or '')))
            lay.addWidget(table)
            btn = XPushButton(text=tr('Close'))
            btn.clicked.connect(dialog.accept)
            lay.addWidget(btn, alignment=Qt.AlignRight)
            dialog.exec()
        except Exception as e:
            BM_LOG.error(f"打开执行历史失败: {e}")
            BmNotify().show_error_notify(tr('Failed to open run history'), in_window=True)

    def showEvent(self, event):
        super().showEvent(event)
        self.presenter.get_tasks(force=False)





