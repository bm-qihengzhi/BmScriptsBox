"""
Copyright (c) 2026 綦恒智
Email: bmscriptsbox@163.com
SPDX-License-Identifier: MIT
SPDX-License-Identifier: LicenseRef-Commons-Clause
"""
import json
import sys
import webbrowser
import winreg
from pathlib import Path

from PySide6.QtCore import QSettings, QThread, Signal, QTimer

from xsideui import XLoadingMask, XMessageBox, XNotif, XI18N, theme_manager, tr

from app.data import ProjectGlobal
from app.utils import BmNotify, async_logger_manager, BmTools, BM_LOG, BmError
from app.utils.thread_utils import stop_qthread
from app.servers.monitor import (get_double_monitor, get_wake_hotkey_monitor,
                                 canonical_hotkey, is_valid_wake_hotkey)


class SettingPresenter:
    """软件设置"""

    def __init__(self, view):
        self.config_work = None
        self.view = view
        self.db = None
        self.get_config_work()

    def get_config_work(self):
        """
        获取软件配置
        """
        old = self.config_work
        if old is not None:
            stop_qthread(old)
        work = ReadConfigThread()
        work.config_loaded.connect(self.view.update_setting)
        work.finished.connect(lambda w=work: self._on_config_work_finished(w))
        self.config_work = work
        work.start()

    def _on_config_work_finished(self, worker):
        if self.config_work is worker:
            self.config_work = None
        try:
            worker.deleteLater()
        except RuntimeError:
            pass

    def shutdown(self):
        work = self.config_work
        self.config_work = None
        stop_qthread(work)

    def update_language(self, index):
        """设置软件语言"""
        if index == 0:
            XI18N.set_language('zh_CN')
        else:
            XI18N.set_language('en_US')

        language = XI18N.current_lang
        ProjectGlobal.LANGUAGE = language
        config_path = BmTools.get_resources_path() / 'configs.json'
        if not config_path.exists():
            BM_LOG.error('No configs.json found')
            BmNotify().show_error_notify('save language failed')
            return
        try:
            with open(str(config_path), 'r', encoding='utf-8') as json_file:
                json_data = json.load(json_file)
                json_data['LANGUAGE'] = language

                with open(str(config_path), 'w', encoding='utf-8') as json_file:
                    json.dump(json_data, json_file, indent=2, ensure_ascii=False)
            try:
                from app.utils import backup_manager
                backup_manager.request_auto_backup('settings')
            except Exception:
                pass

        except Exception as e:
            BmNotify().show_error_notify('save language failed')

    def update_theme(self, index):
        """明暗切换：只保存主题并重启生效，避免运行期全局 QSS 重算卡顿"""
        name = 'light' if index == 0 else 'dark'
        if name == theme_manager.theme_name:
            return
        try:
            with ProjectGlobal.RUNNING_SCRIPTS_LOCK:
                running = list(ProjectGlobal.RUNNING_SCRIPTS)
        except Exception:
            running = []
        parent = getattr(self.view, 'basic_page', None)
        prompt = (
            tr('Switching theme requires restarting the app and will stop '
               'running scripts. Continue?') if running
            else tr('Switching theme requires restarting the app. Continue?'))
        if not XMessageBox.ask(parent, tr('Theme Settings'), prompt):
            combo = getattr(parent, 'theme_combo', None)
            if combo is not None:
                combo.blockSignals(True)
                combo.setCurrentIndex(
                    0 if theme_manager.theme_name == 'light' else 1)
                combo.blockSignals(False)
            return
        try:
            settings = QSettings('XmSideUI', 'Theme')
            settings.setValue('theme_name', name)
            settings.sync()
        except Exception as exc:
            BM_LOG.warning(f"保存主题失败: {exc}")
            BmNotify().show_error_notify(
                tr('Failed to save theme setting'), in_window=True)
            return
        self.restart_app()

    def update_hotkey(self, index):
        from app.data import ConfigDatabase

        hotkey = self.view.hotkey_combo.currentText()
        ConfigDatabase.update_item('shortcut_key_rouse', [hotkey.lower()])
        get_double_monitor().update_configs(new_keys=[hotkey])
        try:
            from app.utils import backup_manager
            backup_manager.request_auto_backup('hotkey')
        except Exception:
            pass

    def update_http_port(self, port: int):
        """本地 HTTP 端口固定 9527（右键菜单 DLL 依赖），不允许修改"""
        return False, XI18N.x_tr('Local HTTP port is fixed at 9527 for the context menu'), False

    def restart_app(self):
        """请求应用壳重启软件（等待当前进程退出后再拉起）"""
        signal = getattr(self.view, 'restart_requested', None)
        if signal is not None:
            signal.emit()

    def update_wake_hotkey(self, hotkey_key: str):
        """设置面板呼出组合快捷键（空字符串 = 清除）；返回 (成功, 错误文案)"""
        from app.data import ConfigDatabase, ScriptDatabase
        key = canonical_hotkey(hotkey_key)
        try:
            if key:
                if not is_valid_wake_hotkey(key):
                    raise BmError('hotkey.invalid', key=str(hotkey_key or ''))
                from app.utils.hotkey_conflict import check_hotkey_conflicts
                result = check_hotkey_conflicts(
                    key, check_wake=False, probe_external=False)
                if result.get('errors'):
                    return False, '\n'.join(result['errors'])
                monitor = get_wake_hotkey_monitor()
                if not monitor.validate_hotkey(key):
                    raise BmError('hotkey.invalid', key=key)
            old_key = str(ConfigDatabase.get_all().get('shortcut_key_wake') or '')
            monitor = get_wake_hotkey_monitor()
            if not monitor.update_configs(new_hotkey=key):
                raise BmError('hotkey.invalid', key=key)
            try:
                ConfigDatabase.update_item('shortcut_key_wake', key)
                ProjectGlobal.CONFIG = ConfigDatabase.get_all()
            except Exception:
                monitor.update_configs(new_hotkey=old_key)
                raise
            try:
                from app.utils import backup_manager
                backup_manager.request_auto_backup('hotkey')
            except Exception:
                pass
            return True, ''
        except BmError as exc:
            return False, str(exc)
        except Exception as exc:
            BM_LOG.error(f"保存面板唤出快捷键失败: {exc}")
            return False, str(exc)

    def update_setting(self, state, name):
        from app.data import ConfigDatabase

        ConfigDatabase.update_item(name, state)
        ProjectGlobal.CONFIG = ConfigDatabase.get_all()
        if name == 'script_auto_update':
            try:
                shell = self.view.parent() if hasattr(self.view, 'parent') else None
                if shell is not None and hasattr(shell, 'on_script_auto_update_changed'):
                    shell.on_script_auto_update_changed(bool(state))
            except Exception as exc:
                BM_LOG.warning(f"通知脚本自动更新开关变化失败: {exc}")
        try:
            from app.utils import backup_manager
            backup_manager.request_auto_backup('settings')
        except Exception:
            pass

    def check_log(self):
        """
        查看日志
        """
        async_logger_manager.open_log_file()

    def open_session_log(self):
        """
        查看本次运行日志
        """
        try:
            async_logger_manager.open_session_log()
        except Exception as e:
            BM_LOG.error(f'打开本次日志失败:{e}')
            BmNotify().show_error_notify(
                tr('Failed to open session log'), in_window=True,
                position=XNotif.Pos.CENTER)

    def clear_log(self):
        """
        清空日志
        """
        try:
            async_logger_manager.clear_log_content()
            BmNotify().show_success_notify(tr('Logs cleared'), in_window=True, position=XNotif.Pos.CENTER)
        except Exception as e:
            BM_LOG.error(f'清理日志失败:{e}')
            BmNotify().show_error_notify(tr('Failed to clear logs'), in_window=True, position=XNotif.Pos.CENTER)

    def add_to_startup(self, state):
        """添加到启动项"""
        if state:
            self._add_to_startup_registry()
        else:
            self._remove_from_startup_registry()

    def _get_startup_exe(self) -> Path:
        """获取自启用 exe，优先使用无控制台版本（避免开机闪黑框）"""
        exe_path = Path(sys.executable)
        if not getattr(sys, 'frozen', False) and exe_path.name.lower() == 'bmscriptsbox.exe':
            win_exe = exe_path.with_name('BmScriptsBoxw.exe')
            if win_exe.exists():
                return win_exe
        return exe_path

    def _add_to_startup_registry(self):
        """通过注册表添加到启动项"""
        try:
            key = winreg.HKEY_CURRENT_USER
            subkey = r"Software\Microsoft\Windows\CurrentVersion\Run"

            with winreg.OpenKey(key, subkey, 0, winreg.KEY_SET_VALUE) as reg_key:
                exe_path = self._get_startup_exe()
                if getattr(sys, 'frozen', False):
                    cmd = f'"{exe_path}"'
                else:
                    main_py = BmTools.get_root_path() / 'main.py'
                    cmd = f'"{exe_path}" "{main_py}"'
                winreg.SetValueEx(reg_key, "BmScriptsBox", 0, winreg.REG_SZ, cmd)
            self.update_setting(True, 'follow_start')
            return True
        except Exception as e:
            BM_LOG.error(f"设置开机自启失败: {e}")
            return False

    def _remove_from_startup_registry(self):
        """从注册表移除启动项"""
        try:
            key = winreg.HKEY_CURRENT_USER
            subkey = r"Software\Microsoft\Windows\CurrentVersion\Run"

            with winreg.OpenKey(key, subkey, 0, winreg.KEY_SET_VALUE) as reg_key:
                winreg.DeleteValue(reg_key, "BmScriptsBox")
            self.update_setting(False, 'follow_start')
            return True
        except Exception as e:
            return False


class ScanResourceThread(QThread):
    """扫描无用资源（二进制/模型/缓存），用于清理前的预览"""
    scanned = Signal(dict)

    def run(self):
        try:
            from app.servers.gc import ResourceCleaner
            report = ResourceCleaner().scan()
        except Exception as e:
            BM_LOG.error(f"资源扫描失败: {e}")
            report = {}
        self.scanned.emit(report)


class CleanResourceThread(QThread):
    """执行资源清理（删除无用二进制/模型 + prune 缓存）"""
    cleaned = Signal(dict)

    def run(self):
        try:
            from app.servers.gc import ResourceCleaner
            result = ResourceCleaner().clean()
        except Exception as e:
            BM_LOG.error(f"资源清理失败: {e}")
            result = {'error': str(e)}
        self.cleaned.emit(result)


class ReadConfigThread(QThread):
    """
    读取配置文件线程
    """
    config_loaded = Signal(dict)

    def __init__(self):
        super().__init__()
        self.db = None

    def run(self):
        if self.db is None:
            from app.data import ConfigDatabase
            self.db = ConfigDatabase()
        config = self.db.get_all()
        ProjectGlobal.CONFIG = config
        self.config_loaded.emit(config)


if __name__ == '__main__':
    from app.utils import BmTools

    log_path = BmTools.get_root_path() / 'BmLogs' / 'BmLogs.log'
    if log_path.exists():
        webbrowser.open(f"file://{log_path.absolute()}")
