"""
Copyright (c) 2026 綦恒智
Email: bmscriptsbox@163.com
SPDX-License-Identifier: MIT
SPDX-License-Identifier: LicenseRef-Commons-Clause
"""
import threading
from typing import List

from PySide6.QtCore import QObject, Signal

from xsideui import tr

from .hotkey_model import HotkeyModel
from ...data import ScriptEntity
from app.utils import BM_LOG


class HotkeyPresenter(QObject):
    """热键逻辑处理器 - 负责业务逻辑"""

    scripts_loaded = Signal(list)
    notification = Signal(str, bool)
    open_hotkey_window = Signal(str, str, str)
    _load_ready = Signal(object, object)

    def __init__(self):
        super().__init__()
        self.model = HotkeyModel()
        self._all_scripts: List[ScriptEntity] = []
        self._visible_scripts: List[ScriptEntity] = []
        self._last_keyword = ""
        self._loading = False
        self._load_ready.connect(self._on_load_ready)

    def load_scripts(self):
        """后台读取脚本并过滤，完成后回到主线程更新列表"""
        if self._loading:
            return
        self._loading = True
        keyword = self._last_keyword

        def _worker():
            try:
                scripts = self.model.load_scripts()
                filtered = self.model.search_scripts(keyword, scripts)
            except Exception as exc:
                BM_LOG.error(f"加载快捷键脚本失败：{exc}")
                self._load_ready.emit(None, None)
                return
            self._load_ready.emit(scripts, filtered)

        threading.Thread(target=_worker, daemon=True,
                         name='hotkey-load').start()

    def _on_load_ready(self, scripts, filtered):
        self._loading = False
        if scripts is None:
            return
        self._all_scripts = scripts
        self._visible_scripts = filtered
        if not filtered and self._last_keyword:
            self.notification.emit(tr("No scripts found"), False)
            self.scripts_loaded.emit([])
            return
        self.scripts_loaded.emit(filtered)

    def search_scripts(self, keyword: str):
        """搜索脚本（名称支持拼音，快捷键字段保持原匹配）"""
        try:
            self._last_keyword = (keyword or "").strip()
            self._apply_filter(self._last_keyword, notify=True)
        except Exception as e:
            self.notification.emit(tr("Search failed: %1").replace("%1", str(e)), False)

    def _apply_filter(self, keyword: str, notify: bool = True):
        """过滤后保存当前可见列表，供右键菜单按行取脚本"""
        filtered = self.model.search_scripts(keyword, self._all_scripts)
        self._visible_scripts = filtered
        if not filtered and keyword:
            if notify:
                self.notification.emit(tr("No scripts found"), False)
            self.scripts_loaded.emit([])
            return
        self.scripts_loaded.emit(filtered)

    def edit_hotkey(self, script_id: str):
        """请求编辑快捷键"""
        script = self.model.get_script_by_id(script_id)
        if script:
            self.open_hotkey_window.emit(script_id, script.hotkey or "", script.name)

    def remove_hotkey(self, script_id: str):
        """删除快捷键"""
        try:
            self.model.remove_hotkey(script_id)
            self.notification.emit(tr("Shortcuts cleared"), True)
            self.load_scripts()
        except Exception as e:
            self.notification.emit(tr("Failed to remove the shortcut: %1").replace("%1", str(e)), False)

    def toggle_status(self, script_id: str, status: bool):
        """切换状态"""
        try:
            self.model.toggle_status(script_id, status)
        except Exception as e:
            self.notification.emit(tr("Failed to toggle the shortcut: %1").replace("%1", str(e)), False)

    def save_hotkey(self, script_id: str, hotkey_key: str):
        """保存快捷键（与其它脚本冲突时禁止覆盖）"""
        try:
            self.model.save_hotkey(script_id, hotkey_key, overwrite=False)
            self.notification.emit(tr("Shortcut saved"), True)
            self.load_scripts()
        except Exception as e:
            self.notification.emit(str(e), False)

    def check_conflict(self, script_id: str, hotkey_key: str):
        """检查快捷键是否冲突，返回冲突脚本名称或 None"""
        conflict = self.model.find_conflict(script_id, hotkey_key)
        return conflict.name if conflict else None

    def get_script_by_row(self, row: int) -> ScriptEntity:
        """根据当前可见行号获取脚本（必须用过滤后的列表，不能用全量列表）"""
        if 0 <= row < len(self._visible_scripts):
            return self._visible_scripts[row]
        return None
