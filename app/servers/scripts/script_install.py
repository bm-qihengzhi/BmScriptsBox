"""
Copyright (c) 2026 綦恒智
Email: bmscriptsbox@163.com
SPDX-License-Identifier: MIT
SPDX-License-Identifier: LicenseRef-Commons-Clause
"""
import json
import shutil
import sys
import tempfile
import time
import traceback
import zipfile
from pathlib import Path

from PySide6.QtCore import Signal, QObject, QCoreApplication

from app.data import ScriptDatabase
from xsideui import XI18N, tr

from app.utils import BmError, BmTools, BM_LOG
from app.utils.app_version import format_version, get_app_version, version_matches
from app.utils.badge import LOCAL_BADGE
try:
    from app.cloud.api import UserApi
except ImportError:
    UserApi = None  # 源码仓库无闭源模块，依赖解析不可用
from app.servers.context import ContextManager
from app.servers.packages import PackagesManager
from app.servers.environment import TomlManager, GitManager, PyEnvManager, NodeEnvManager, AhkEnvManager


class InstallSignal(QObject):
    progress_signal = Signal(dict)
    """
    格式约定：{'status':True,'msg':"xxx完成"}
    """



class InstallScript(QObject):
    """
    负责协调解压、环境部署、数据库持久化及菜单注册的完整流程
    """
    MAX_DEPTH = 5  # 脚本依赖链最大深度
    progress_signal = Signal(dict)  # 过程进度反馈
    finished_signal = Signal(dict)  # 最终结果通知

    INSTALL_MARKER = '.bm-installed.json'  # 安装成功标记（残留判定与旧版本识别用）

    def __init__(self, consent_callback=None, sync_hotkeys=True):
        super().__init__()
        self._sync_hotkeys = sync_hotkeys
        # 预初始化管理器，信号只在构造时连接一次（避免每次部署重复连接/重复发射）
        self.py_deploy = PyEnvManager()
        self.node_deploy = NodeEnvManager()
        self.ahk_deploy = AhkEnvManager()
        self.py_deploy.py_runtime_install_progress.connect(self.progress_signal.emit)
        self.node_deploy.node_runtime_install_progress.connect(self.progress_signal.emit)
        self.ahk_deploy.ahk_runtime_progress.connect(self.progress_signal.emit)
        # 依赖安装栈：记录正在安装的脚本 id，用于循环检测 + 深度限制
        self._installing_deps: set = set()
        # 直连二进制下载确认回调（透传给 PackagesManager）；缺省=None 表示无确认界面
        self._consent_callback = consent_callback

    # --- 主入口 ---

    def install_from_cloud(self, script_id: str, script_git_url: str, branch:str='main',
                           notify: bool = True):
        """
        从云仓库安装脚本。
        notify=False 表示作为依赖被递归安装：不发射完成信号，失败时向父级抛异常。
        """
        start_time = time.time()
        installed_resources = {
            "target_dir": False,  # 物理目录
            "db_entry": False,  # 数据库记录
            "context_menu": False,  # 右键菜单
            "pre_existing": False,  # 是否覆盖既有安装（决定回滚是否保留旧版本）
            "old_db": None,  # 覆盖前的旧数据库行（用于回滚还原）
            "new_deps": [],  # 本次新装且需在失败时回滚的依赖
        }
        try:
            # 依赖循环检测
            if script_id in self._installing_deps:
                raise BmError('install.dependency.cycle', script_id=script_id)
            self._installing_deps.add(script_id)

            # 0：记录是否覆盖既有安装（失败回滚时据此保留旧版本）
            base_target = BmTools.get_root_path() / 'BmScripts' / script_id
            installed_resources["pre_existing"] = self._is_existing_install(base_target)
            if installed_resources["pre_existing"]:
                installed_resources["old_db"] = ScriptDatabase().get_raw_row(script_id)

            # 1:创建目录
            install_target_dir = self._prepare_directory(script_id)
            installed_resources["target_dir"] = install_target_dir

            # 2：克隆前记录旧依赖状态
            old_deps = self._snapshot_deps(install_target_dir)

            # 3：克隆仓库（失败即止，不用坏目录继续）
            if not self._download_from_git(script_git_url, install_target_dir, branch):
                raise BmError('install.repo.download_failed')

            # 4. 配置加载
            config = self._load_config(install_target_dir)

            # 4.5. 兼容性校验（盒子版本门槛 + 运行条件确认）
            self._check_box_compat(config)
            self._confirm_requirements(config)

            # 5. 比对依赖变化，无变动则跳过部署
            need_deploy = self._needs_runtime_deploy(old_deps, install_target_dir, config)
            BM_LOG.debug(f"[安装流程] 脚本 {script_id} 部署判定结果: need_deploy={need_deploy}")
            if need_deploy:
                self._deploy_runtime(install_target_dir, config, script_id)
            else:
                BM_LOG.info(f"脚本 {script_id} 依赖无变化，跳过环境部署")

            # 6. 系统集成 (DB与右键菜单)
            self._register_system(config, resources=installed_resources)

            # 7. 写入安装标记 + 先装本体，再装依赖
            self._mark_installed(install_target_dir)
            self._install_script_dependencies(config, installed_resources["new_deps"])

            # 8. 完成通知
            if notify:
                cost = time.time() - start_time
                self._notify_finished(True, XI18N.x_tr("Installed successfully in %1s").replace("%1", f"{cost:.1f}"))
        except Exception as e:
            BM_LOG.error(f"安装失败，启动回滚程序... 错误详情: {traceback.format_exc()} | {e!r}")
            self._perform_rollback(installed_resources, script_id if 'script_id' in locals() else None)
            if notify:
                self._notify_finished(False, self._format_friendly_error(e))
            else:
                raise  # 依赖安装失败，向父级传播以便父级回滚自身
        finally:
            self._installing_deps.discard(script_id)


    def install_from_git(self, script_git_url: str, branch: str = 'main'):
        start_time = time.time()
        installed_resources = {
            "target_dir": False, "db_entry": False, "context_menu": False,
            "pre_existing": False, "old_db": None, "new_deps": [],
        }
        script_id = None
        temp_dir = None
        try:
            # 1. 克隆到临时目录
            temp_dir = Path(tempfile.mkdtemp(prefix='bms_'))
            installed_resources["target_dir"] = temp_dir
            if not self._download_from_git(script_git_url, temp_dir, branch):
                raise BmError('install.repo.download_failed')

            # 2. 读取 config 获得 script_id
            config = self._load_config(temp_dir)
            script_id = str(config.info.id)

            # 2.5. 兼容性校验（放在合并到正式目录之前，避免污染已有安装）
            self._check_box_compat(config)
            self._confirm_requirements(config)

            # 3. 合并到最终目录（保留既有环境与用户文件；失败不破坏旧版本）
            final_dir = BmTools.get_root_path() / 'BmScripts' / script_id
            installed_resources["pre_existing"] = self._is_existing_install(final_dir)
            if installed_resources["pre_existing"]:
                installed_resources["old_db"] = ScriptDatabase().get_raw_row(script_id)

            # 覆盖前记录旧依赖状态（用于增量判定）
            old_deps = self._snapshot_deps(final_dir)

            # 目标改为最终目录：全新安装若中途失败，回滚需清理该目录
            installed_resources["target_dir"] = final_dir
            final_dir.mkdir(parents=True, exist_ok=True)
            GitManager._sync_dir(Path(temp_dir), final_dir)

            # 清理临时目录
            for _ in range(5):
                try:
                    shutil.rmtree(temp_dir)
                    break
                except PermissionError:
                    time.sleep(1)
            temp_dir = None

            # 4~7. 部署 + 注册 + 依赖 + 标记
            config = self._load_config(final_dir)
            if self._needs_runtime_deploy(old_deps, final_dir, config):
                self._deploy_runtime(final_dir, config, script_id)
            else:
                BM_LOG.info(f"脚本 {script_id} 依赖无变化，跳过环境部署")

            self._register_system(config, LOCAL_BADGE, resources=installed_resources)
            self._mark_installed(final_dir)
            self._install_script_dependencies(config, installed_resources["new_deps"])

            cost = time.time() - start_time
            self._notify_finished(True, XI18N.x_tr("Installed successfully in %1s").replace("%1", f"{cost:.1f}"))

        except Exception as e:
            BM_LOG.error(f"安装失败，启动回滚程序... 错误详情: {traceback.format_exc()} | {e!r}")
            self._perform_rollback(installed_resources, script_id)
            self._notify_finished(False, self._format_friendly_error(e))

        finally:
            if temp_dir and Path(temp_dir).exists():
                BmTools.remove_dir(temp_dir)
                BM_LOG.info(f"已清理临时目录: {temp_dir}")

    def install_from_local(self, script_zip_path: str):
        """本地 Zip 安装主流程（带回滚机制）"""
        start_time = time.time()
        installed_resources = {
            "target_dir": False,  # 物理目录
            "db_entry": False,  # 数据库记录
            "context_menu": False,  # 右键菜单
            "pre_existing": False,
            "old_db": None,
            "new_deps": [],
        }
        try:
            script_id = TomlManager().read_toml_id_from_zip(script_zip_path)
            base_target = BmTools.get_root_path() / 'BmScripts' / script_id
            installed_resources["pre_existing"] = self._is_existing_install(base_target)
            if installed_resources["pre_existing"]:
                installed_resources["old_db"] = ScriptDatabase().get_raw_row(script_id)

            install_target_dir = self._prepare_directory(script_id)
            installed_resources["target_dir"] = install_target_dir  # 标记目录已创建

            # 覆盖前记录旧依赖状态（用于增量判定）
            old_deps = self._snapshot_deps(install_target_dir)

            # 2. 物理部署（解压）
            actual_script_dir = self._extract_package(script_zip_path, install_target_dir)

            # 3. 配置加载
            config = self._load_config(actual_script_dir)

            # 3.5. 兼容性校验（盒子版本门槛 + 运行条件确认）
            self._check_box_compat(config)
            self._confirm_requirements(config)

            # 4. 环境与依赖部署 (耗时操作)
            if self._needs_runtime_deploy(old_deps, actual_script_dir, config):
                self._deploy_runtime(actual_script_dir, config, script_id)
            else:
                BM_LOG.info(f"脚本 {script_id} 依赖无变化，跳过环境部署")

            # 5. 系统集成 (DB与右键菜单)
            self._register_system(config, LOCAL_BADGE, resources=installed_resources)

            # 6. 安装标记 + 先装本体，再装依赖
            self._mark_installed(install_target_dir)
            self._install_script_dependencies(config, installed_resources["new_deps"])

            # 7. 完成通知
            cost = time.time() - start_time
            self._notify_finished(True, XI18N.x_tr("Installed successfully in %1s").replace("%1", f"{cost:.1f}"))

        except Exception as e:
            BM_LOG.error(f"安装失败，启动回滚程序... 错误详情: {traceback.format_exc()} | {e!r}")
            self._perform_rollback(installed_resources, script_id if 'script_id' in locals() else None)
            self._notify_finished(False, self._format_friendly_error(e))

    # --- 脚本依赖 ---
    def _install_script_dependencies(self, config, new_dep_sink: list = None):
        """先装本体再装依赖：逐个检查依赖脚本，缺失则解析来源并递归安装。
        新装成功的依赖 id 会记入 new_dep_sink，供父级失败时回滚。"""
        for dep in config.dependencies or []:
            installed = self._install_single_dependency(config, dep.id)
            if installed and new_dep_sink is not None:
                new_dep_sink.append(dep.id)

    def _install_single_dependency(self, config, did: str) -> bool:
        """返回 True 表示本次新装（此前不存在），False 表示已存在/跳过"""
        if len(self._installing_deps) >= self.MAX_DEPTH:
            raise BmError('install.dependency.too_deep', limit=self.MAX_DEPTH)
        if ScriptDatabase.get_script_by_id(did):
            self._emit_progress(XI18N.x_tr("Dependency %1 already installed, skipped").replace("%1", did))
            return False
        who = config.info.name or str(config.info.id)
        self._emit_progress(XI18N.x_tr("%1 requires dependency %2, installing ...").replace("%1", who).replace("%2", did))
        url, branch = self._resolve_dep_source(did)  # 未发布/解析失败 → raise
        self.install_from_cloud(did, url, branch, notify=False)  # 递归；依赖自身依赖继续展开
        self._emit_progress(XI18N.x_tr("Dependency %1 installed").replace("%1", did))
        return True

    def _resolve_dep_source(self, did: str) -> tuple:
        """通过社区批量接口解析依赖脚本的仓库地址；未发布则抛错"""
        if UserApi is None:
            raise BmError('install.dependency.missing', script_id=did)
        resp = UserApi().get_scripts_version(script_ids=[did])
        remote = ((resp or {}).get('data') or {}).get('data') or []
        info = {}
        if isinstance(remote, list):
            # 批量接口返回列表，每项含 script_id / repository_url / default_branch
            for item in remote:
                if isinstance(item, dict) and item.get('script_id') == did:
                    info = item
                    break
        elif isinstance(remote, dict):
            info = remote.get(did) or {}
        if not resp.get('success') or not info.get('repository_url'):
            raise BmError('install.dependency.missing', script_id=did)
        return info['repository_url'], info.get('default_branch') or 'main'

    # --- 私有步骤拆解 ---
    
    def _download_from_git(self, script_git_url: str, script_dir: Path, branch:str='main') -> bool:
        """从Git仓库下载"""
        self._emit_progress(tr("Downloading script..."))
        success = GitManager().download_script_from_git(
            script_git_url, str(script_dir), branch, progress=self._emit_progress)
        if success:
            self._emit_progress(tr("Script downloaded"))
            BM_LOG.info("Git仓库克隆成功")
        return success

    def _snapshot_deps(self, script_dir: Path) -> dict:
        """git pull 前记录旧依赖/二进制状态，首次安装时返回空 dict"""
        snapshot = {}
        if not script_dir.exists():
            BM_LOG.debug(f"[快照] 目录不存在，判定为首次安装: {script_dir}")
            return snapshot

        files = [p.name for p in script_dir.iterdir()]
        BM_LOG.debug(f"[快照] 目录文件列表 ({len(files)} 项): {files[:20]}")

        # Python 依赖快照
        pyproject_file = script_dir / 'pyproject.toml'
        if pyproject_file.exists():
            try:
                data = TomlManager().read_pyproject_toml_from_dir(str(script_dir))
                project = data.get('project', {})
                snapshot['python_deps'] = project.get('dependencies', [])
                snapshot['python_requires'] = project.get('requires-python', '')
                BM_LOG.debug(f"[快照] Python 旧依赖: {snapshot['python_deps']}, requires: {snapshot['python_requires']}")
            except Exception as e:
                BM_LOG.debug(f"[快照] 读取旧 pyproject.toml 失败: {e}")
        else:
            BM_LOG.debug("[快照] 旧 pyproject.toml 不存在")

        # Node 依赖快照
        pkg_file = script_dir / 'package.json'
        if pkg_file.exists():
            try:
                with open(pkg_file, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                snapshot['node_deps'] = data.get('dependencies', {})
                snapshot['node_dev_deps'] = data.get('devDependencies', {})
                deps_count = len(snapshot['node_deps'])
                dev_count = len(snapshot['node_dev_deps'])
                BM_LOG.debug(f"[快照] Node 旧依赖: {deps_count} 个, devDeps: {dev_count} 个")
            except Exception as e:
                BM_LOG.debug(f"[快照] 读取旧 package.json 失败: {e}")
        else:
            BM_LOG.debug("[快照] 旧 package.json 不存在")

        # Binaries 列表快照
        result = TomlManager().read_toml_from_dir(str(script_dir))
        if result.success and result.config:
            snapshot['binaries'] = [b.model_dump() for b in (result.config.runtime.binaries or [])]
            BM_LOG.debug(f"[快照] 旧 binaries 列表: {snapshot['binaries']}")
        else:
            BM_LOG.debug("[快照] 旧配置文件不存在或解析失败")

        return snapshot

    def _needs_runtime_deploy(self, old: dict, script_dir: Path, config) -> bool:
        """比对旧快照与新配置，判断是否需要重新部署"""
        # 首次安装 → 必须部署
        if not old:
            BM_LOG.debug("[部署判定] 首次安装或旧状态为空，需要部署")
            return True

        BM_LOG.debug(f"[部署判定] 旧快照内容: {old}")
        lang = config.runtime.language.lower()

        # Python 环境：比对 pyproject.toml 的依赖 + requires-python
        if lang == 'python':
            pyproject_file = script_dir / 'pyproject.toml'
            new_deps = []
            new_requires = ''
            if pyproject_file.exists():
                try:
                    new_data = TomlManager().read_pyproject_toml_from_dir(str(script_dir))
                    new_project = new_data.get('project', {})
                    new_deps = new_project.get('dependencies', [])
                    new_requires = new_project.get('requires-python', '')
                except Exception as e:
                    BM_LOG.debug(f"[部署判定] 读取新 pyproject.toml 异常: {e}，保守部署")
                    return True
            old_deps = old.get('python_deps', [])
            old_requires = old.get('python_requires', '')

            # 无依赖脚本不建 venv（设计决策）：新旧均无第三方依赖时不视为需要部署
            if not new_deps and not old_deps:
                BM_LOG.debug("[部署判定] Python 无第三方依赖，无需部署（继续比对 binaries）")
            else:
                if not (script_dir / '.venv').exists():
                    BM_LOG.debug("[部署判定] .venv 目录不存在，需要部署")
                    return True
                if 'python_deps' not in old:
                    BM_LOG.debug("[部署判定] 旧快照无 Python 依赖信息，需要部署")
                    return True
                if not pyproject_file.exists():
                    BM_LOG.debug("[部署判定] pyproject.toml 不存在，需要部署")
                    return True
                if old_deps != new_deps or old_requires != new_requires:
                    BM_LOG.debug(f"[部署判定] Python 依赖变更: 旧={old_deps}, 新={new_deps}")
                    return True

        # Node 环境：比对 package.json 的 dependencies + devDependencies
        elif lang == 'node.js':
            if not (script_dir / 'node_modules').exists():
                BM_LOG.debug("[部署判定] node_modules 目录不存在，需要部署")
                return True
            if 'node_deps' not in old:
                BM_LOG.debug("[部署判定] 旧快照无 Node 依赖信息，需要部署")
                return True
            pkg_file = script_dir / 'package.json'
            if not pkg_file.exists():
                BM_LOG.debug("[部署判定] package.json 不存在，需要部署")
                return True
            try:
                with open(pkg_file, 'r', encoding='utf-8') as f:
                    new_data = json.load(f)
                new_deps = new_data.get('dependencies', {})
                new_dev_deps = new_data.get('devDependencies', {})
                if old['node_deps'] != new_deps or old['node_dev_deps'] != new_dev_deps:
                    BM_LOG.debug(f"[部署判定] Node 依赖变更: 旧 {len(old['node_deps'])} 个, 新 {len(new_deps)} 个")
                    return True
                BM_LOG.debug("[部署判定] Node 依赖无变化")
            except Exception as e:
                BM_LOG.debug(f"[部署判定] 读取新 package.json 异常: {e}，保守部署")
                return True

        # 其他语言（AHK、bat 等）→ 无依赖可跳过，始终返回 True（由 deploy 自己短路）
        else:
            BM_LOG.debug(f"[部署判定] 语言 '{lang}' 无依赖管理，始终部署")
            return True

        # Binaries 比对
        new_binaries = [b.model_dump() for b in (config.runtime.binaries or [])]
        old_binaries = old.get('binaries')
        if old_binaries != new_binaries:
            BM_LOG.debug(f"[部署判定] binaries 变更: 旧={old_binaries}, 新={new_binaries}")
            return True
        # 无版本约束的二进制声明（官方清单 / 直连滚动）需要进部署检查是否有新版；
        # 真正下不下载由 install_cli / install_binary 的轻量版本探测决定
        if any(not (b.get('version') or '').strip() for b in new_binaries):
            BM_LOG.debug("[部署判定] 存在无版本约束的二进制声明，进入部署检查")
            return True
        BM_LOG.debug("[部署判定] binaries 无变化")

        BM_LOG.debug("[部署判定] 所有维度均无变化，跳过部署")
        return False

    def _perform_rollback(self, resources: dict, script_id: str):
        """执行回滚清理。若为“覆盖既有安装”，保留物理目录并还原旧数据库行，避免毁档。"""
        self._emit_progress(tr("Installation interrupted, cleaning up leftovers..."))

        try:
            # 1. 清理右键菜单（覆盖安装时旧菜单也可能被改动，一并清理后还原）
            if resources.get("context_menu") or resources.get("pre_existing"):
                try:
                    ContextManager().remove_script_menu(script_id=script_id)
                except Exception as e:
                    BM_LOG.warning(f"回滚清理右键菜单失败: {e}")

            # 2. 数据库：覆盖安装 → 还原旧记录；全新安装 → 删除
            if resources.get("db_entry"):
                if resources.get("pre_existing") and resources.get("old_db"):
                    try:
                        ScriptDatabase().restore_row(resources["old_db"])
                        self._re_add_menu(resources["old_db"], script_id)
                        from app.servers.monitor import get_hotkey_manager
                        get_hotkey_manager().reload_hotkeys()
                    except Exception as e:
                        BM_LOG.warning(f"回滚还原旧脚本记录失败: {e}")
                else:
                    ScriptDatabase().delete_script(script_id)

            # 3. 物理文件：仅删除“本次新建”的目录；覆盖安装保留旧目录
            target = resources.get("target_dir")
            if target and Path(target).exists():
                if resources.get("pre_existing"):
                    BM_LOG.warning(f"更新失败，保留原有目录不回滚: {target}")
                else:
                    import gc
                    gc.collect()
                    if BmTools.remove_dir(target):
                        BM_LOG.info(f"已清理残留目录: {target}")
                    else:
                        BM_LOG.warning(f"残留目录无法立即删除（已进启动清理队列）: {target}")

            # 4. 清理本次新装、但因父级失败而应回滚的依赖
            for did in resources.get("new_deps") or []:
                self._rollback_dependency(did)

            self._emit_progress(tr("Leftover resources cleaned up"))

        except Exception as rollback_err:
            BM_LOG.critical(f"回滚过程中发生二次错误: {rollback_err}")

    def _rollback_dependency(self, dep_id: str):
        """回滚一个本次新装的依赖（DB + 菜单 + 目录 + 快捷键）"""
        try:
            ContextManager().remove_script_menu(script_id=dep_id)
        except Exception as e:
            BM_LOG.warning(f"回滚依赖菜单失败 {dep_id}: {e}")
        try:
            ScriptDatabase().delete_script(dep_id)
        except Exception as e:
            BM_LOG.warning(f"回滚依赖记录失败 {dep_id}: {e}")
        try:
            dep_dir = BmTools.get_root_path() / 'BmScripts' / dep_id
            if dep_dir.exists() and not BmTools.remove_dir(dep_dir):
                BmTools.add_pending_deletion(dep_dir)
        except Exception as e:
            BM_LOG.warning(f"回滚依赖目录失败 {dep_id}: {e}")
        try:
            from app.servers.monitor import get_hotkey_manager
            get_hotkey_manager().reload_hotkeys()
        except Exception:
            pass

    def _re_add_menu(self, old_row: dict, script_id: str):
        """回滚还原旧数据库行后，按旧配置重新注册右键菜单"""
        try:
            triggers = json.loads(old_row.get('triggers_schema') or '{}')
        except Exception:
            return
        cm = triggers.get('context_menu') or {}
        if not cm.get('enabled'):
            return
        try:
            from app.data.toml_schemas import ContextMenuConfig
            ContextManager().add_script_menu(
                script_id=str(old_row.get('id') or script_id),
                name=old_row.get('name', ''),
                icon=old_row.get('icon', ''),
                language=old_row.get('language', ''),
                context_data=ContextMenuConfig(**cm),
            )
        except Exception as e:
            BM_LOG.warning(f"回滚还原右键菜单失败: {e}")

    def _prepare_directory(self, script_id: str) -> Path:
        """创建安装目标目录（自动清理上此残余）"""
        try:
            base_dir = BmTools.get_root_path() / 'BmScripts'
            script_dir = base_dir / script_id
            script_dir.mkdir(parents=True, exist_ok=True)

            # 目录有文件但既无配置文件、也无安装标记 → 上此残余，清理后重新安装
            if any(script_dir.iterdir()) \
                    and not (script_dir / 'bm-scripts-box-rc.toml').exists() \
                    and not (script_dir / self.INSTALL_MARKER).exists():
                BM_LOG.info(f"检测到残余目录，清理后重新安装: {script_dir}")
                self._emit_progress(tr("Leftover data detected, cleaning up..."))
                BmTools.remove_dir(script_dir)
                # 后台可能还在删（如卸载线程），等几秒重试
                if script_dir.exists():
                    for wait in [1, 2]:
                        time.sleep(wait)
                        BmTools.remove_dir(script_dir)
                        if not script_dir.exists():
                            break
                script_dir.mkdir(parents=True, exist_ok=True)

            self._emit_progress(tr("Script directory initialized"))
            return script_dir
        except Exception as e:
            raise BmError('install.fs.init_failed', path=script_id) from e

    def _is_existing_install(self, script_dir: Path) -> bool:
        """判断目标目录是否是一个有效的既有安装（用于回滚时保留旧版本）"""
        try:
            if not script_dir.exists() or not any(script_dir.iterdir()):
                return False
            if (script_dir / self.INSTALL_MARKER).exists():
                return True
            return TomlManager().read_toml_from_dir(str(script_dir)).success
        except Exception:
            return False

    def _mark_installed(self, script_dir: Path):
        """写入安装成功标记（残留判定与旧版本识别用）"""
        try:
            Path(script_dir).mkdir(parents=True, exist_ok=True)
            (Path(script_dir) / self.INSTALL_MARKER).write_text(
                json.dumps({'installed_at': time.strftime("%Y-%m-%dT%H:%M:%S")},
                           ensure_ascii=False),
                encoding='utf-8')
        except Exception as e:
            BM_LOG.debug(f"写入安装标记失败: {e}")

    def _extract_package(self, zip_path: str, target_dir: Path) -> Path:
        """解压并定位配置文件目录"""
        try:
            with zipfile.ZipFile(zip_path, 'r') as z:
                z.extractall(target_dir)

            # 寻找配置文件（与 TomlManager 使用同一套定位规则）
            toml_file = TomlManager().find_toml_file(target_dir)

            self._emit_progress(tr("Archive extracted"))
            return toml_file.parent
        except Exception as e:
            raise BmError('install.extract.failed') from e

    def _load_config(self, script_dir: Path):
        """
        解析并校验 TOML 配置
        对接 TomlManager().read_toml_from_dir 的 ScriptLoadResult 结构
        """
        # 显式转换 Path 为 str，因为你的函数签名要求 str
        result = TomlManager().read_toml_from_dir(str(script_dir))
        # 检查 ScriptLoadResult 的 success 标志
        if not result.success:
            # 聚合所有错误信息并抛出，由 install_from_local 的 try-except 统一捕获
            error_details = " | ".join(result.error_messages) or tr("unknown error")
            raise BmError('install.config.read_failed', detail=error_details)

        # 返回序列化后的 config 对象
        return result.config

    def _check_box_compat(self, config):
        """校验脚本声明的最低盒子版本；当前版本不满足时直接阻断安装。"""
        compat = getattr(config, 'compat', None)
        required = str(getattr(compat, 'box_version', '') or '').strip()
        if not required:
            return
        current = get_app_version()
        if version_matches(current, required):
            return
        BM_LOG.warning(f"盒子版本不满足脚本要求: 需要 {required}，当前 {current}")
        raise BmError('install.box.version.unsupported',
                      required=required, current=format_version(current))

    def _confirm_requirements(self, config):
        """脚本声明了运行条件时，安装前弹窗让用户确认；未确认则中止安装。"""
        compat = getattr(config, 'compat', None)
        notes = str(getattr(compat, 'notes', '') or '').strip()
        if not notes:
            return
        if not self._consent_callback:
            raise BmError('install.script.requirements_unavailable')
        payload = {
            'kind': 'requirements',
            'notes': notes,
            'script_id': str(getattr(getattr(config, 'info', None), 'id', '') or ''),
        }
        try:
            allowed = bool(self._consent_callback(payload))
        except Exception as exc:
            BM_LOG.error(f"运行条件确认失败: {exc}")
            allowed = False
        if not allowed:
            raise BmError('install.script.requirements_declined')

    def _deploy_runtime(self, script_dir: Path, config, script_id: str = ''):
        """部署运行环境（支持多语言扩展）"""
        lang = config.runtime.language.lower()

        if lang == 'python':
            # 获取依赖项
            pyproject = TomlManager().read_pyproject_toml_from_dir(str(script_dir))
            deps = pyproject.get('project', {}).get('dependencies', [])

            # 版本声明一致性：语义兼容即可，不再因写法差异（如 >=3.10 vs >=3.10.0）直接失败
            py_requires = (pyproject.get('project', {}).get('requires-python') or '').strip()
            toml_ver = (config.runtime.language_version or '').strip()
            if toml_ver and py_requires and not self._python_specs_compatible(toml_ver, py_requires):
                BM_LOG.warning(
                    f"环境定义可能冲突：bm-scripts-box-rc.toml 的 Python 版本 '{toml_ver}' "
                    f"与 pyproject.toml 的 requires-python '{py_requires}' 不一致，请核对")

            self.py_deploy.create_venv(
                script_dir=str(script_dir),
                spec_str=config.runtime.language_version,
                dependencies=deps,
                python_dist=getattr(config.runtime, 'python_dist', 'embed')
            )

        if lang == 'node.js':
            self.node_deploy.prepare_env(script_dir=str(script_dir), node_spec=config.runtime.language_version)

        if lang == 'autohotkey':
            self.ahk_deploy.prepare_env(spec_str=config.runtime.language_version)

        if lang == "html":
            # 优先 htmlinvoke（单文件、内置 logo），失败回退 webview-cli
            self._emit_progress(tr("Syncing webview..."))
            p = PackagesManager()
            p.packages_progress.connect(self.progress_signal.emit)
            try:
                p.install_cli('htmlinvoke')
            except Exception as exc:
                BM_LOG.warning(f"htmlinvoke 安装失败，回退 webview-cli: {exc}")
                p.install_cli('webview-cli')

        if lang == "bat":
            # 转换CRLF
            self._emit_progress(tr("Normalizing line endings to CRLF..."))
            self._convert_bat_to_crlf(script_dir)

        if lang == "powershell":
            # 安装powershell v7
            self._emit_progress(tr("Syncing pwsh..."))
            p = PackagesManager()
            p.packages_progress.connect(self.progress_signal.emit)
            p.install_cli('pwsh')

        # 处理二进制资源下载（官方清单模式 + 作者直连模式）
        if config.runtime.binaries:
            self._emit_progress(tr("Syncing external binaries..."))
            pm = PackagesManager(consent_callback=self._consent_callback)
            pm.packages_progress.connect(self.progress_signal.emit)
            pm.batch_install_cli(config.runtime.binaries, script_id)

        # 处理 AI 模型下载（失败则终止安装）
        if config.models:
            self._emit_progress(tr("Syncing AI model resources..."))
            self._emit_progress(tr("Model download may take about 60 seconds..."))
            from app.servers.models import ModelManager
            mm = ModelManager()
            mm.model_progress.connect(lambda d: self.progress_signal.emit(d))
            if not mm.batch_download(config.models, owner=script_id):
                raise BmError('install.model.download_failed')

    def _register_system(self, config, badge:str='', resources: dict = None):
        """执行数据库持久化和系统菜单注册（逐步回填 resources 标记，供失败回滚精确清理）"""
        def _mark(key):
            if resources is not None:
                resources[key] = True

        self._emit_progress(tr("Registering system components..."))

        # 1. 入库
        ScriptDatabase().from_config_model(config, badge)
        _mark("db_entry")

        # 1.5 同步全局快捷键（安装/重装后刷新，失败不中断安装）
        if getattr(self, '_sync_hotkeys', True):
            try:
                from app.servers.monitor import get_hotkey_manager
                get_hotkey_manager().reload_hotkeys()
            except Exception as e:
                BM_LOG.warning(f"安装后同步快捷键失败: {e}")

        # 2. 右键菜单
        if config.triggers and config.triggers.context_menu.enabled:
            ContextManager().add_script_menu(
                script_id=str(config.info.id),
                name=config.info.name,
                icon=config.info.icon,
                language=config.runtime.language,
                context_data=config.triggers.context_menu
            )
            _mark("context_menu")

    # --- 辅助工具 ---
    def _emit_progress(self, msg: str):
        """发射进度条信号"""
        self.progress_signal.emit({'status': True, 'msg': msg})

    def _notify_finished(self, success: bool, msg: str):
        """发射完成信号"""
        if success:
            try:
                from app.utils import backup_manager
                backup_manager.request_auto_backup('script_install')
            except Exception:
                pass
        self.finished_signal.emit({'status': success, 'msg': msg})

    def _format_friendly_error(self, error: Exception) -> str:
        if isinstance(error, BmError):
            return str(error)
        err_str = str(error).strip()
        if "ProxyError" in err_str: return tr("Network proxy error, check the system proxy settings")
        if "timeout" in err_str.lower(): return tr("Request timed out, please try again later")

        first_line = err_str.split('\n')[0]
        if len(first_line) > 120:
            first_line = first_line[:117] + "..."

        return XI18N.x_tr("Installation interrupted unexpectedly: %1").replace("%1", first_line)

    @staticmethod
    def _python_specs_compatible(a: str, b: str) -> bool:
        """判断两份 Python 版本声明是否语义兼容（存在共同可满足的版本即视为兼容）"""
        if (a or '').strip() == (b or '').strip():
            return True
        try:
            from packaging.specifiers import SpecifierSet
            sa, sb = SpecifierSet(a), SpecifierSet(b)
            candidates = ["3.8", "3.9", "3.10", "3.11", "3.12", "3.13", "3.14", "3.15"]
            return any(c in sa and c in sb for c in candidates)
        except Exception:
            return (a or '').strip() == (b or '').strip()

    def _convert_bat_to_crlf(self, directory: Path):
        """
        将指定目录下所有 .bat 和 .cmd 文件转换为 CRLF 换行符

        Args:
            directory: 要处理的目录路径 (Path 对象)
        """
        # 遍历所有 .bat 和 .cmd 文件
        for ext in ('.bat', '.cmd'):
            for script_file in directory.rglob(f'*{ext}'):
                # 跳过 .git 目录下的文件
                if '.git' in script_file.parts:
                    continue

                try:
                    content = script_file.read_bytes()

                    # 检查是否已经是 CRLF
                    if b'\r\n' in content:
                        temp = content.replace(b'\r\n', b'')
                        if b'\n' not in temp:
                            continue

                    # 转换为 CRLF
                    content = content.replace(b'\r\n', b'\n')
                    content = content.replace(b'\n', b'\r\n')

                    script_file.write_bytes(content)

                except Exception:
                    BM_LOG.error(f'CRLF转换失败: {script_file}')



