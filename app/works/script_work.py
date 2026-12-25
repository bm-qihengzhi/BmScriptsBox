"""
Copyright (c) 2026 綦恒智
Email: bmscriptsbox@163.com
SPDX-License-Identifier: MIT
SPDX-License-Identifier: LicenseRef-Commons-Clause
"""
import time
from pathlib import Path
import pythoncom
from PySide6.QtCore import QThread, Signal
from app.data import ProjectGlobal
from app.data import ScriptDatabase
from app.data.database import TaskDatabase
from app.utils import BM_LOG, BmTools
from app.servers.context import ContextManager
from app.servers.scripts import InstallScript
from app.utils.parameter_generate import build_launch_env
from app.servers.monitor import HotkeyManager
from app.servers.explorer import COMManager, SelectedFilesInExplorer, SelectedFolderInExplorer, \
    SelectedFilesAndFolderInExplorer, FileExplorerManager


def _bridge_consent(owner, payload: dict) -> bool:
    """
    安装工作线程内的直连二进制确认桥接：
    向主线程发射确认信号并阻塞等待用户在弹窗中的选择（超时按拒绝处理）。
    选择"记住"时写入信任表。
    """
    import threading
    ev = threading.Event()
    payload = dict(payload or {})
    payload['_event'] = ev
    payload['_result'] = {'allow': False, 'remember': False}
    owner.consent_signal.emit(payload)
    if not ev.wait(timeout=600):
        BM_LOG.warning("外部二进制下载确认超时，按拒绝处理")
        return False
    result = payload.get('_result') or {}
    if result.get('allow') and result.get('remember'):
        try:
            from app.servers.packages.integrity import BinaryIntegrityStore
            BinaryIntegrityStore().trust(payload.get('script_id', ''), payload.get('url', ''))
        except Exception as e:
            BM_LOG.warning(f"写入二进制信任表失败: {e}")
    return bool(result.get('allow'))


class InstallCloudScriptWork(QThread):
    """
    安装云端脚本工作线程
    """

    progress_signal = Signal(dict)
    finished_signal = Signal(dict)
    # object 而非 dict：跨线程投递 dict 会被深拷贝，确认结果（payload['_result']）回写不到安装线程
    consent_signal = Signal(object)

    def __init__(self, script_id:str, script_git_url:str, branch:str='main'):
        super().__init__()
        self.script_git_url = script_git_url
        self.script_id = script_id
        self.branch = branch

    def run(self):
        install = InstallScript(consent_callback=lambda p: _bridge_consent(self, p))
        install.progress_signal.connect(self.progress_back)
        install.finished_signal.connect(self.finished_back)
        install.install_from_cloud(script_id=self.script_id, script_git_url=self.script_git_url, branch=self.branch)

    def progress_back(self, message):
        self.progress_signal.emit(message)

    def finished_back(self, message):
        self.finished_signal.emit(message)


class InstallLocalScriptWork(QThread):
    """
    安装本地脚本工作线程
    """

    progress_signal = Signal(dict)
    finished_signal = Signal(dict)
    # object 而非 dict：跨线程投递 dict 会被深拷贝，确认结果（payload['_result']）回写不到安装线程
    consent_signal = Signal(object)

    def __init__(self, script_path):
        super().__init__()
        self.script_path = script_path

    def run(self):
        install = InstallScript(consent_callback=lambda p: _bridge_consent(self, p))
        install.progress_signal.connect(self.progress_back)
        install.finished_signal.connect(self.finished_back)
        install.install_from_local(self.script_path)

    def progress_back(self, message):
        self.progress_signal.emit(message)

    def finished_back(self, message):
        self.finished_signal.emit(message)



class InstallGitScriptWork(QThread):
    """
    安装仓库脚本工作线程
    """

    progress_signal = Signal(dict)
    finished_signal = Signal(dict)
    # object 而非 dict：跨线程投递 dict 会被深拷贝，确认结果（payload['_result']）回写不到安装线程
    consent_signal = Signal(object)

    def __init__(self, git_url, branch):
        super().__init__()
        self.git_url = git_url
        self.branch = branch

    def run(self):
        install = InstallScript(consent_callback=lambda p: _bridge_consent(self, p))
        install.progress_signal.connect(self.progress_back)
        install.finished_signal.connect(self.finished_back)
        install.install_from_git(self.git_url, self.branch)

    def progress_back(self, message):
        self.progress_signal.emit(message)

    def finished_back(self, message):
        self.finished_signal.emit(message)


class UninstallScriptWork(QThread):
    """
    卸载异步线程
    先删数据库/菜单/快捷键，立即刷新 UI，后台再重试删目录
    """
    progress_signal = Signal(dict)
    finished_signal = Signal(dict)

    def __init__(self, script_id: str, parent=None):
        super().__init__(parent)
        self.script_id = script_id

    def _emit_progress(self, step: int, message: str):
        self.progress_signal.emit({'step': step, 'message': message, 'script_id': self.script_id})

    def run(self):
        script_id = self.script_id
        script_dir_path = BmTools.get_script_dir_path(script_id)
        results = {'database': False, 'context': False, 'tasks': False, 'hotkeys': False}

        try:
            # === 快速路径：数据库 + 菜单 + 任务 + 快捷键 ===
            results['database'] = ScriptDatabase.delete_script(script_id)

            self._emit_progress(1, '正在清理菜单...')
            ContextManager().remove_script_menu(script_id)
            results['context'] = True

            self._emit_progress(2, '正在清理关联任务...')
            TaskDatabase().delete_task_by_script_id(script_id)
            results['tasks'] = True

            self._emit_progress(3, '正在重载快捷键...')
            HotkeyManager().reload_hotkeys()
            results['hotkeys'] = True

            # 通知 UI 刷新（脚本从列表消失）
            try:
                from app.utils import backup_manager
                backup_manager.request_auto_backup('script_uninstall')
            except Exception:
                pass
            self.finished_signal.emit({'state': True, 'message': '卸载成功', 'script_id': script_id})

            # === 慢速路径：删目录（静默重试）===
            if script_dir_path.exists():
                for attempt in range(4):
                    if BmTools.remove_dir(script_dir_path):
                        BM_LOG.info(f"后台清理目录成功: {script_dir_path}")
                        return
                    if attempt < 3:
                        time.sleep(2)  # 等文件锁释放
                # 兜底：标记重启删除（非管理员则进待删队列，下次启动重试）
                if not BmTools.mark_reboot_delete(script_dir_path):
                    BmTools.add_pending_deletion(script_dir_path)
                BM_LOG.warning(f"目录被占用，无法立即删除，已加入重启/启动清理: {script_dir_path}")

        except Exception as e:
            BM_LOG.error(f"卸载异常: {e}", exc_info=True)
            self.finished_signal.emit({'state': False, 'message': f"卸载出错: {str(e)}", 'script_id': script_id})


class ExecuteScriptWork(QThread):
    """
    执行脚本工作线程（携带 ScriptLaunchService 构造好的 LaunchContext）
    """
    execute_signal = Signal(bool)

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx

    def run(self):
        from app.servers.scripts import ScriptLaunchService
        try:
            self.execute_signal.emit(True)
            ScriptLaunchService.run(self.ctx)
        except Exception as e:
            BM_LOG.error(f"执行脚本失败 {self.ctx.script_id}: {e}", exc_info=True)
            self.execute_signal.emit(False)
        finally:
            ScriptLaunchService.cleanup(self.ctx)



class ExecuteScriptFromHotkeyWork(QThread):
    """
    从快捷键执行脚本工作线程
    """
    execute_script_signal = Signal(dict)
    """
    约定格式{'status':bool,'message':str}
    """

    def __init__(self, script_id):
        super().__init__()
        self.script_id = script_id

    def run(self):
        from app.servers.scripts import ScriptLaunchService, ScriptBusyError
        pythoncom.CoInitialize()
        ctx = None
        try:
            self.execute_script_signal.emit({'status': True, 'message': '正在准备参数...'})
            # 原子占用由 prepare 内部完成：占用所有权随 ctx 转移，cleanup 统一释放
            try:
                ctx = self._prepare_context()
            except ScriptBusyError:
                self.execute_script_signal.emit(
                    {'status': False, 'message': '脚本正在运行中，请等待完成'})
                return
            if ctx is None:  # 参数表单被取消（prepare 已释放占用）
                return
            ScriptLaunchService.run(ctx)
        except Exception as e:
            BM_LOG.error(f"执行失败: {e}")
            self.execute_script_signal.emit({'status': False, 'message': f"执行出错: {e}"})
        finally:
            if ctx is not None:
                ScriptLaunchService.cleanup(ctx)
            pythoncom.CoUninitialize()

    def _prepare_context(self):
        """获取资源路径并构造 LaunchContext（参数表单在 prepare 内处理）"""
        from app.servers.scripts import ScriptLaunchService, ScriptNotFoundError
        from app.utils.parameter_generate import build_launch_env
        script_data = ScriptDatabase().get_script_by_id(self.script_id)
        if script_data is None:
            raise ScriptNotFoundError(f"脚本不存在或已被卸载: {self.script_id}")

        shortcut_config = script_data.triggers_schema.get('shortcut', {})
        input_type = shortcut_config.get('input_type') or ''
        filters = shortcut_config.get('filters') or []

        # 获取路径列表
        paths = self._get_resource_paths(input_type, filters)

        # 构造参数 JSON（注入 environment，使本脚本可作为联动发起方）
        return ScriptLaunchService.prepare(
            self.script_id, data=paths,
            invoke_mode='manual', allow_params_form=True,
            reserve_first=True,
            env_extra=build_launch_env(self.script_id),
        )

    def _get_resource_paths(self, input_type: str, filters: list) -> list:
        """根据类型获取 Explorer 中的路径"""
        # 获取 COM Shell 实例
        shell = COMManager.get_shell()
        mapping = {
            'files': lambda: SelectedFilesInExplorer(shell).get_selected_files(),
            'folders': lambda: SelectedFolderInExplorer(shell).get_selected_folder(),
            'active': lambda: FileExplorerManager(shell).get_active_tab_path(),
            'items': lambda: SelectedFilesAndFolderInExplorer(shell).get_selected_folder_and_files()
        }

        get_func = mapping.get(input_type)
        if not get_func:
            return []

        paths = get_func()

        # 统一处理过滤逻辑
        if filters and input_type == 'files':
            suffix_set = set(filters)
            paths = [p for p in paths if Path(p).suffix in suffix_set]
            if not paths:
                raise ValueError(f"类型不匹配：仅支持 {', '.join(filters)}")

        return paths if isinstance(paths, list) else [paths]


class ReadScriptsThread(QThread):
    """
    读取数据库脚本信息线程
    """
    get_scripts_signal = Signal(list)

    def __init__(self):
        super().__init__()
        self.db = None

    def run(self):
        if self.db is None:
            self.db = ScriptDatabase()
        scripts_data = self.db.get_all_scripts()
        ProjectGlobal.safe_set('SCRIPTS', scripts_data)  # 全局变量（加锁写入）
        self.get_scripts_signal.emit(scripts_data)



