"""
Copyright (c) 2026 綦恒智
Email: bmscriptsbox@163.com
SPDX-License-Identifier: MIT
SPDX-License-Identifier: LicenseRef-Commons-Clause

应用壳：共享服务、托盘、更新与两个独立窗口的协作。
"""
import ctypes
import importlib.util
import random
import time

from PySide6.QtCore import QEvent, QObject, QSize, Qt, QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QSystemTrayIcon

from xsideui import XIcon, XI18N, theme_manager, tr

import perf_trace
from app.utils import BM_LOG, BmNotify, BmTools
from app.utils.thread_utils import stop_qthread
from app.view.index_ui import custom_rc
from app.view.config_center.nav_spec import (
    ACTION_NAV_IDS, HAS_PUBLISH, HAS_SCRIPT_UPDATE, HAS_USER, HAS_WECHAT_PUSH,
    NavId,
)
from app.view.config_center.pages.scripts_page import ScriptsPage
from app.view.script_ui.script_pr import ScriptPresenter

from .config_window import ConfigWindow
from .launcher_window import LauncherWindow
from .main_presenter import MainPresenter
from .tray_menu import build_tray_menu

XIcon.add_resource_path(':/custom/')

# 启动首次生成 QSS 前预登记全部按钮样式组合：懒加载页面首次显示时不再触发全局样式重算
# （基本设置页首次显示曾因新按钮组合触发 setStyleSheet 重算，实测 ~0.9s）
_BUTTON_STYLE_COMBOS = tuple(
    (variant, color)
    for variant in ('solid', 'outlined', 'filled', 'text', 'link')
    for color in ('primary', 'success', 'warning', 'danger', 'tertiary', 'secondary')
)


def _register_button_styles():
    for variant, color in _BUTTON_STYLE_COMBOS:
        theme_manager.register_button_style(variant, color)
    # 若样式表已提前应用（generated=True 时会标 dirty），这里立即刷一次清除 dirty，
    # 避免首个懒加载页面首次显示再触发全局 QSS 重算
    flush = getattr(theme_manager, 'flush_button_style_combos', None)
    if callable(flush):
        flush()


# 重页（构造 / 首次显示百毫秒级以上）：只在配置窗口不可见时预热
_PREWARM_HEAVY_NAVS = frozenset({
    NavId.SCRIPTS_INSTALLED, NavId.SCRIPTS_MARKET,
    NavId.SCRIPTS_UPDATE, NavId.SYS_BASIC,
})

# find_spec 对「父包不存在」的子模块路径会抛 ModuleNotFoundError，而非返回 None；
# 打包版带 app.cloud，源码仓库没有，必须兜住才能从源码启动
try:
    HAS_MARKET = importlib.util.find_spec(
        'app.cloud.view.market_ui.market_win') is not None
    HAS_MARKET_CATALOG = importlib.util.find_spec(
        'app.cloud.market_catalog') is not None
except ModuleNotFoundError:
    HAS_MARKET = False
    HAS_MARKET_CATALOG = False
if HAS_MARKET_CATALOG:
    from app.cloud.market_catalog import MarketCatalogService


class ApplicationShell(QObject):
    """应用级控制器：窗口、托盘与共享服务的唯一归属。"""

    def __init__(self, initial_args=None):
        super().__init__()
        _register_button_styles()
        self.args = initial_args
        self._last_user_input = 0.0
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)
        self._tray_started = False
        self._closed = False
        self._pending_update = None
        self._update_window = None
        self._update_check = None
        self._poll_notified_version = None
        self._scripts_cache = []
        self._auto_script_update_work = None
        self._last_script_update_remote = None
        self._scheduled_work = None
        self.scripts_page = None
        self.market_page = None
        self.scheduled_widget = None

        self.presenter = MainPresenter()
        self.market_catalog = (
            MarketCatalogService(self) if HAS_MARKET_CATALOG else None)
        self._script_presenter = ScriptPresenter()
        self._script_presenter.scripts_loaded.connect(self._on_scripts_loaded)
        self.settings_controller = None

        perf_trace.mark('boot:launcher-window-start')
        self.launcher = LauncherWindow(
            self._script_presenter, self, self._launcher_size(),
            market_catalog=self.market_catalog)
        perf_trace.mark('boot:launcher-window-done')
        perf_trace.mark('boot:config-window-start')
        self.config = ConfigWindow(
            self._page_factories(), self._handle_nav_action, self,
            self._config_size(), has_market=HAS_MARKET)
        perf_trace.mark('boot:config-window-done')
        self._last_window = self.launcher

        try:
            from app.cloud.works.script_update_badge import ScriptUpdateBadgeChecker
            self._update_badge = ScriptUpdateBadgeChecker(self)
            self._update_badge.updates_checked.connect(self._on_script_updates_checked)
        except Exception:
            self._update_badge = None
        self._script_update_timer = QTimer(self)
        self._script_update_timer.setInterval(6 * 60 * 60 * 1000)
        self._script_update_timer.timeout.connect(self._refresh_script_updates)
        self._script_update_timer.start()
        # 程序更新：常驻运行期间每 6 小时轮询一次（启动检查仍由 WorkerManager 负责）
        self._app_update_timer = QTimer(self)
        self._app_update_timer.setInterval(6 * 60 * 60 * 1000)
        self._app_update_timer.timeout.connect(self._poll_app_updates)
        self._app_update_timer.start()
        # 堆快照触发检查：仅性能追踪启用时起 5s 定时器（默认零开销）
        if perf_trace.is_enabled():
            self._heap_check_timer = QTimer(self)
            self._heap_check_timer.setInterval(5000)
            self._heap_check_timer.timeout.connect(perf_trace.maybe_dump_heap)
            self._heap_check_timer.start()
        self.launcher.navigate_requested.connect(self.navigate)
        self.launcher.switch_window_requested.connect(self._switch_to_config)
        self.config.launcher_requested.connect(self.show_launcher)
        self.config.navigate_requested.connect(self.navigate)
        self.config.switch_window_requested.connect(self._switch_to_launcher)

        perf_trace.mark('boot:tray-start')
        self._init_presenter_signals()
        self._init_script_run_window()
        self._create_system_tray()
        perf_trace.mark('boot:tray-done')
        BmNotify.initialize(self.launcher)
        # 在 Flask 启动前探测固定端口，避免把盒子自己误判为占用者
        if self._detect_http_port_conflict():
            QTimer.singleShot(1000, self._notify_http_port_conflict)
        self.presenter.start()
        QTimer.singleShot(0, self._start_scripts)
        QTimer.singleShot(1000, self._start_scheduled_work)
        QTimer.singleShot(1500, self._ensure_htmlinvoke)
        QTimer.singleShot(2000, self._prewarm_page_modules)
        QTimer.singleShot(3000, self._prewarm_page_widgets)
        QTimer.singleShot(20000, self._refresh_script_updates)
        QTimer.singleShot(8000, self._startup_backup_and_check)
        if self.market_catalog is not None:
            QTimer.singleShot(random.randint(3000, 30000),
                              self.market_catalog.sync_if_stale)

    # ---------- 启动 / 关闭 ----------

    @staticmethod
    def _detect_http_port_conflict() -> bool:
        """Flask 启动前探测固定端口是否被外部程序占用"""
        import socket
        from app.utils.parameter_generate import get_http_port
        port = get_http_port()
        probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            probe.bind(('127.0.0.1', port))
            return False
        except OSError:
            return True
        finally:
            probe.close()

    def _notify_http_port_conflict(self):
        from app.utils.parameter_generate import get_http_port
        port = get_http_port()
        msg = XI18N.x_tr(
            'Local HTTP port %1 is occupied. The Explorer context menu will not work. '
            'Close the program using port %1 and restart the app.'
        ).replace('%1', str(port))
        BM_LOG.error(msg)
        BmNotify().show_error_notify(
            msg, in_window=True, duration=8000, show_close=True)

    def launch(self):
        from app.data.database import ConfigDatabase
        config = ConfigDatabase().get_all()
        # 首屏显示后延迟构造设置控制器，避免其控件树阻塞首屏；用户操作中则继续让路
        QTimer.singleShot(500, self._prewarm_settings_controller)
        if config.get('start_to_tray', False):
            self._tray_started = True
            BmNotify().show_success_notify(
                tr('BmScriptsBox is running in the system tray'), duration=3000,
                show_close=False)
            return
        if config.get('default_panel') == 'config':
            self.show_config()
            return
        self.show_launcher()

    def _prewarm_settings_controller(self):
        """空闲时再构造设置控制器；用户 2 秒内有操作则延后，避免与交互抢主线程"""
        if self._closed or self.settings_controller is not None:
            return
        if time.monotonic() - self._last_user_input < 2.0:
            QTimer.singleShot(500, self._prewarm_settings_controller)
            return
        self._ensure_settings_controller()

    def _ensure_settings_controller(self):
        """首屏后或首次访问设置页时构造设置控制器并接入信号（幂等）"""
        if self.settings_controller is not None or self._closed:
            return self.settings_controller
        perf_trace.mark('boot:settings-controller-start')
        from app.view.setting_ui import SettingsController
        self.settings_controller = SettingsController(self)
        perf_trace.mark('boot:settings-controller-done')
        self.settings_controller.script_updates_changed.connect(
            self._on_script_updates)
        self.settings_controller.check_updates_requested.connect(
            self._on_manual_check_updates)
        self.settings_controller.script_update_page_check.connect(
            self._on_script_update_page_check)
        self.settings_controller.login_badge.connect(self.on_login_badge)
        self.settings_controller.language_changed.connect(self.config.retranslate)
        self.settings_controller.language_changed.connect(
            self._rebuild_tray_menu)
        self.settings_controller.install_finished.connect(
            self.on_install_finished)
        self.settings_controller.restart_requested.connect(self.restart_app)
        return self.settings_controller

    def _start_scripts(self):
        self._script_presenter.load_scripts()

    def _ensure_htmlinvoke(self):
        """后台确保 HtmlInvoke 共享窗口服务已安装并预热热窗口池（不阻塞界面）"""
        import threading
        from app.utils import htmlinvoke

        perf_trace.mark_once('boot:htmlinvoke-start')

        def _worker():
            if htmlinvoke.ensure_installed(
                    should_abort=lambda: self._closed) and not self._closed:
                htmlinvoke.start_daemon()
            perf_trace.mark_once('boot:htmlinvoke-done')

        threading.Thread(target=_worker, daemon=True,
                         name='htmlinvoke-init').start()

    @staticmethod
    def _prewarm_page_modules():
        """后台预热配置页模块导入，避免首次点击导航时阻塞 GUI 线程。"""
        import importlib
        import threading

        modules = [
            'app.view.hotkey_ui',
            'app.view.context_ui',
            'app.view.fast_text_ui',
            'app.view.scheduled_ui',
            'app.view.config_center.pages.scripts_page',
            'app.view.setting_ui.about_win',
        ]
        if HAS_MARKET:
            modules.append('app.view.config_center.pages.market_page')

        def _worker():
            for name in modules:
                try:
                    importlib.import_module(name)
                except Exception as exc:
                    BM_LOG.warning(f"预热页面模块失败 {name}: {exc}")

        threading.Thread(target=_worker, daemon=True,
                         name='page-modules-prewarm').start()

    def _prewarm_page_widgets(self):
        """启动空闲时分批构造高频配置页，消除首次点击的同步构造卡顿。"""
        if self._closed:
            return
        # 轻量页在前、重页在后：用户打开配置面板后仍可把剩余轻量页预热完
        self._prewarm_nav_queue = [
            NavId.AUTO_HOTKEY,
            NavId.AUTO_CONTEXT,
            NavId.AUTO_FAST_COPY,
            NavId.AUTO_SCHEDULER,
            NavId.SCRIPTS_INSTALLED,
        ]
        if HAS_MARKET:
            self._prewarm_nav_queue.append(NavId.SCRIPTS_MARKET)
        if HAS_SCRIPT_UPDATE:
            self._prewarm_nav_queue.append(NavId.SCRIPTS_UPDATE)
        self._prewarm_nav_queue.append(NavId.SYS_BASIC)
        self._prewarm_timer = QTimer(self)
        self._prewarm_timer.setInterval(300)
        self._prewarm_timer.timeout.connect(self._prewarm_next_page)
        self._prewarm_timer.start()

    def _prewarm_next_page(self):
        if self._closed or not self._prewarm_nav_queue:
            self._stop_prewarm_timer()
            return
        if self._prewarm_nav_queue[0] in _PREWARM_HEAVY_NAVS and self.config.isVisible():
            # 用户正在操作配置窗口：重页留到窗口关闭后再预热，不遮挡交互
            return
        if time.monotonic() - self._last_user_input < 2.0:
            # 用户最近有键鼠操作：让路，避免预热与交互抢主线程
            return
        nav_id = self._prewarm_nav_queue.pop(0)
        try:
            self.config.prewarm_page(nav_id)
        except Exception as exc:
            BM_LOG.warning(f"预热配置页失败 {nav_id}: {exc}")
        if not self._prewarm_nav_queue:
            self._stop_prewarm_timer()

    def eventFilter(self, obj, event):
        if event.type() in (QEvent.MouseButtonPress, QEvent.KeyPress):
            self._last_user_input = time.monotonic()
        return super().eventFilter(obj, event)

    def _stop_prewarm_timer(self):
        timer = getattr(self, '_prewarm_timer', None)
        if timer is not None:
            timer.stop()
            self._prewarm_timer = None

    def _on_scripts_loaded(self, scripts):
        self._scripts_cache = list(scripts or [])
        perf_trace.mark_once(
            'boot:scripts-loaded', f'{len(self._scripts_cache)} scripts')
        if self.scripts_page is not None:
            self.scripts_page.set_scripts(self._scripts_cache)
        update_page = (self.settings_controller._pages.get(NavId.SCRIPTS_UPDATE)
                       if self.settings_controller is not None else None)
        if update_page is not None and hasattr(update_page, 'refresh_local_versions'):
            try:
                update_page.refresh_local_versions(scripts=self._scripts_cache)
            except Exception as exc:
                BM_LOG.warning(f"刷新脚本更新页失败: {exc}")

    def close_app(self):
        if self._closed:
            return
        self._closed = True
        app_timer = getattr(self, '_app_update_timer', None)
        if app_timer is not None:
            app_timer.stop()
        script_timer = getattr(self, '_script_update_timer', None)
        if script_timer is not None:
            script_timer.stop()
        badge = getattr(self, '_update_badge', None)
        if badge is not None:
            try:
                badge.shutdown()
            except Exception as exc:
                BM_LOG.warning("脚本更新检查关闭失败: %s" % exc)
        self._stop_prewarm_timer()
        if self._update_check is not None:
            try:
                self._update_check.stop()
            except Exception:
                pass
            self._update_check = None
        auto_update = getattr(self, '_auto_script_update_work', None)
        self._auto_script_update_work = None
        if auto_update is not None:
            stop_qthread(auto_update)
        self.launcher.hide()
        self.config.hide()
        if self._update_window is not None:
            shutdown = getattr(self._update_window, 'shutdown', None)
            if callable(shutdown):
                try:
                    shutdown()
                except Exception:
                    pass
            self._update_window.close()
            self._update_window = None
        if hasattr(self, 'tray'):
            self.tray.hide()
        if self._scheduled_work is not None:
            try:
                self._scheduled_work.stop()
            except Exception as exc:
                BM_LOG.error("定时任务关闭失败: %s" % exc)
            self._scheduled_work = None
        self.config.shutdown()
        if self.settings_controller is not None:
            self.settings_controller.shutdown()
        self.launcher.shutdown()
        from app.servers.scripts import ScriptRunner
        ScriptRunner.terminate_all()
        self._script_presenter.shutdown()
        self.presenter.shutdown()
        if self.market_catalog is not None:
            self.market_catalog.shutdown()
        from app.utils import htmlinvoke
        htmlinvoke.stop_daemon()
        QApplication.quit()

    def restart_app(self):
        """重启软件：先拉起等待当前进程退出的辅助进程，再优雅退出当前进程"""
        import os
        import subprocess
        import sys
        try:
            from app.utils import backup_manager
            backup_manager.create_auto_backup('settings')
        except Exception as exc:
            BM_LOG.warning(f"重启前自动备份失败: {exc}")
        try:
            root = BmTools.get_root_path()
            exe = sys.executable
            args = '' if getattr(sys, 'frozen', False) else f'"{root / "main.py"}"'
            command = (
                "$p = Get-Process -Id $env:BM_RESTART_PID -ErrorAction SilentlyContinue; "
                "if ($p) { $p.WaitForExit(30000) | Out-Null }; "
                "Start-Process -FilePath $env:BM_RESTART_EXE "
                + ("-ArgumentList $env:BM_RESTART_ARGS " if args else "")
                + "-WorkingDirectory $env:BM_RESTART_CWD"
            )
            env = os.environ.copy()
            env.update({
                'BM_RESTART_PID': str(os.getpid()),
                'BM_RESTART_EXE': str(exe),
                'BM_RESTART_ARGS': args,
                'BM_RESTART_CWD': str(root),
            })
            creationflags = 0x08000000 if sys.platform == 'win32' else 0
            subprocess.Popen(
                ['powershell.exe', '-NoProfile', '-WindowStyle', 'Hidden',
                 '-Command', command],
                env=env, creationflags=creationflags,
            )
        except Exception as exc:
            BM_LOG.error("重启准备失败: %s" % exc)
            try:
                BmNotify().show_error_notify(tr('Restart failed'), in_window=True)
            except Exception:
                pass
            return
        self.close_app()

    # ---------- 窗口切换 ----------

    def show_launcher(self, query="", focus=True):
        self.config.hide()
        self._last_window = self.launcher

        self._tray_started = False
        BmNotify.initialize(self.launcher)
        self.launcher.present(query, focus=focus)
        self._sync_update_visibility(self.launcher)
        self._flush_pending_update()

    def _switch_to_config(self):
        if QApplication.activeModalWidget() is not None:
            return
        self.show_config()

    def _switch_to_launcher(self):
        if QApplication.activeModalWidget() is not None:
            return
        self.show_launcher()

    def show_config(self, nav_id=None):
        self._refresh_script_updates()
        self.launcher.hide()
        self._last_window = self.config
        self._tray_started = False
        self.config.show_page(nav_id)
        BmNotify.initialize(self.config)
        self.config.present()
        self._sync_update_visibility(self.config)
        self._flush_pending_update()

    def navigate(self, nav_id):
        if not nav_id or nav_id == NavId.CONFIG:
            self.show_config()
            return
        if nav_id == NavId.SCRIPTS_MARKET and not HAS_MARKET:
            self._handle_nav_action(nav_id)
            return
        if nav_id in ACTION_NAV_IDS:
            self._handle_nav_action(nav_id)
            return
        self.show_config(nav_id)

    def _handle_nav_action(self, nav_id):
        if nav_id == NavId.SYS_CHECK_UPDATE:
            self._check_updates()
        elif nav_id == NavId.SCRIPTS_MARKET and not HAS_MARKET:
            self._show_install_window()

    def _show_install_window(self):
        """无闭源模块时，通过导航「安装脚本」打开开源层安装窗口"""
        from app.view.script_ui.script_win_inst import InstallScriptWindow
        window = InstallScriptWindow(show_local=True, parent=self.config)
        window.success_signal.connect(self.on_install_finished)
        window.exec()

    def open_wechat_push_page(self):
        self.show_config(NavId.SYS_PUSH)

    # ---------- 页面工厂 ----------

    def _page_factories(self):
        factories = {
            NavId.SCRIPTS_INSTALLED: self._create_scripts_page,
            NavId.AUTO_CONTEXT: self._create_context_page,
            NavId.AUTO_HOTKEY: self._create_hotkey_page,
            NavId.AUTO_FAST_COPY: self._create_fast_copy_page,
            NavId.AUTO_SCHEDULER: self._create_scheduler_page,
        }
        setting_ids = [NavId.SYS_BASIC, NavId.SYS_ABOUT]
        if HAS_SCRIPT_UPDATE:
            setting_ids.append(NavId.SCRIPTS_UPDATE)
        if HAS_WECHAT_PUSH:
            setting_ids.append(NavId.SYS_PUSH)
        if HAS_USER:
            setting_ids.append(NavId.SYS_ACCOUNT)
        if HAS_PUBLISH:
            setting_ids.append(NavId.SCRIPTS_PUBLISH)
        for nav_id in setting_ids:
            factories[nav_id] = (
                lambda nid=nav_id: self._ensure_settings_controller().page(nid))
        if HAS_MARKET:
            factories[NavId.SCRIPTS_MARKET] = self._create_market_page
        return factories

    def _create_scripts_page(self):
        if self.scripts_page is None:
            self.scripts_page = ScriptsPage(self._script_presenter, self)
            self.scripts_page.set_scripts(self._scripts_cache)
        return self.scripts_page

    def _create_market_page(self):
        if self.market_page is None:
            from app.view.config_center.pages.market_page import MarketPage
            self.market_page = MarketPage(self.market_catalog)
            self.market_page.install_finished.connect(
                self.on_install_finished)
        return self.market_page

    @staticmethod
    def _create_context_page():
        from app.view.context_ui import ContextWidget
        return ContextWidget()

    @staticmethod
    def _create_hotkey_page():
        from app.view.hotkey_ui import HotkeyWidget
        return HotkeyWidget()

    @staticmethod
    def _create_fast_copy_page():
        from app.view.fast_text_ui import FastTextWidget
        return FastTextWidget()

    def _start_scheduled_work(self):
        """随应用启动定时任务调度器（与定时任务页生命周期解耦）"""
        if self._scheduled_work is not None:
            return self._scheduled_work
        perf_trace.mark_once('boot:scheduled-start')
        from app.works.work_scheduled import ScheduledWork
        self._scheduled_work = ScheduledWork()
        self._scheduled_work.ready.connect(self._on_scheduler_ready)
        self._scheduled_work.failed.connect(self._on_scheduler_failed)
        self._scheduled_work.start()
        perf_trace.mark_once('boot:scheduled-done')
        return self._scheduled_work

    def _on_scheduler_ready(self):
        if self.scheduled_widget is not None:
            try:
                self.scheduled_widget.presenter.get_tasks()
            except Exception as exc:
                BM_LOG.warning(f"调度器就绪后刷新任务列表失败: {exc}")

    def _on_scheduler_failed(self, message):
        """调度器启动失败时显式告知用户，避免静默失效"""
        BM_LOG.error(f"定时任务调度器启动失败: {message}")
        BmNotify().show_error_notify(
            XI18N.x_tr('Scheduled task scheduler failed to start: %1')
            .replace('%1', str(message)),
            in_window=True, duration=6000, show_close=True)

    def _create_scheduler_page(self):
        if self.scheduled_widget is None:
            from app.view.scheduled_ui import ScheduledWidget
            self.scheduled_widget = ScheduledWidget(
                scheduled_work=self._start_scheduled_work())
        return self.scheduled_widget

    def on_install_finished(self, data: dict):
        if data.get('state'):
            self._script_presenter.refresh_scripts()

    def _refresh_script_updates(self, force: bool = False):
        checker = getattr(self, '_update_badge', None)
        if checker is not None:
            checker.check(force=force)

    def _on_manual_check_updates(self):
        if not HAS_MARKET:
            return
        self._manual_script_check = True
        if getattr(self, '_visible_window', lambda: None)() is None:
            # 窗口隐藏时直接打开配置窗口的脚本更新页，检查过程与结果都在页面里可见
            self.show_config(NavId.SCRIPTS_UPDATE)
        self._refresh_script_updates(force=True)

    def on_script_auto_update_changed(self, enabled: bool):
        if not HAS_MARKET:
            return
        if enabled:
            self.config.set_script_updates(False)
        self._refresh_script_updates(force=True)

    def _on_script_update_page_check(self):
        """脚本更新页首次显示：优先复用最近一次检查结果，没有才发起检查。"""
        if getattr(self, '_last_script_update_remote', None) is None:
            self._refresh_script_updates()
        remote = getattr(self, '_last_script_update_remote', None)
        update_page = (self.settings_controller._pages.get(NavId.SCRIPTS_UPDATE)
                       if self.settings_controller is not None else None)
        if update_page is not None and remote:
            try:
                if list(getattr(update_page, '_all_remote', []) or []) != remote:
                    update_page.update_remote_version(remote, notify=False)
            except Exception as exc:
                BM_LOG.warning(f"复用脚本更新结果失败: {exc}")

    def _on_script_updates_checked(self, remote_data, count):
        from app.cloud.works.script_update_badge import is_script_auto_update_enabled
        manual = bool(getattr(self, '_manual_script_check', False))
        self._manual_script_check = False
        self._last_script_update_remote = list(remote_data or [])
        auto_enabled = is_script_auto_update_enabled()
        update_page = (self.settings_controller._pages.get(NavId.SCRIPTS_UPDATE)
                       if self.settings_controller is not None else None)
        if update_page is not None:
            update_page.update_remote_version(remote_data, notify=False)
            update_page.check_finished.emit(count)
        config = getattr(self, 'config', None)
        page_visible = bool(
            config is not None and config.isVisible() and not config.isMinimized()
            and update_page is not None)
        page_will_notify = page_visible and (count <= 0 or auto_enabled)
        if manual and not page_will_notify:
            if count > 0:
                BmNotify().show_warning_notify(
                    XI18N.x_tr('%1 scripts have updates').replace('%1', str(count)),
                    duration=3000, show_close=True, in_window=True)
            else:
                BmNotify().show_info_notify(
                    tr('Already up to date'), duration=2500,
                    show_close=False, in_window=True)
        if auto_enabled:
            self.config.set_script_updates(False)
            if count > 0:
                self._start_auto_script_update(remote_data)
            return
        if manual:
            self._on_script_updates(count, notify=False)
        else:
            self._on_script_updates(count)

    def _start_auto_script_update(self, remote_data):
        work = getattr(self, '_auto_script_update_work', None)
        if work is not None:
            try:
                if work.isRunning():
                    return
            except RuntimeError:
                pass
            self._auto_script_update_work = None
        from app.cloud.works.script_update_badge import select_updatable_scripts
        from app.cloud.works.update_work import UpdateScriptsWork
        from app.data import ProjectGlobal
        local_scripts = self._scripts_cache or ProjectGlobal.safe_get('SCRIPTS') or []
        try:
            with ProjectGlobal.RUNNING_SCRIPTS_LOCK:
                running = set(ProjectGlobal.RUNNING_SCRIPTS)
        except Exception:
            running = set()
        updatable = select_updatable_scripts(remote_data, local_scripts, running)
        if not updatable:
            return
        BM_LOG.info(f"自动更新脚本开始: {len(updatable)} 个")
        work = UpdateScriptsWork(updatable, parent=self)
        work.completed_signal.connect(self._on_auto_script_update_finished)
        work.finished.connect(
            lambda w=work: self._on_auto_script_update_worker_finished(w))
        self._auto_script_update_work = work
        work.start()

    def _on_auto_script_update_worker_finished(self, worker):
        if self._auto_script_update_work is worker:
            self._auto_script_update_work = None
        try:
            worker.deleteLater()
        except RuntimeError:
            pass

    def _on_auto_script_update_finished(self, data=None):
        if isinstance(data, dict):
            BM_LOG.info(f"自动更新脚本结束: {data.get('msg', '')}")
            for item in data.get('failed') or []:
                BM_LOG.warning(
                    f"自动更新失败 {item.get('script_id')}: {item.get('msg', '')}")
        scripts = None
        try:
            from app.data import ProjectGlobal, ScriptDatabase
            scripts = ScriptDatabase().get_all_scripts()
            ProjectGlobal.safe_set('SCRIPTS', scripts)
            self._on_scripts_loaded(scripts)
            self._script_presenter.refresh_scripts()
        except Exception as exc:
            BM_LOG.warning(f"自动更新后刷新脚本列表失败: {exc}")
        self.config.set_script_updates(False)

    def _on_script_updates(self, count, notify=True):
        from app.cloud.works.script_update_badge import is_script_auto_update_enabled
        if is_script_auto_update_enabled():
            self.config.set_script_updates(False)
            return
        self.config.set_script_updates(count > 0)
        # 后台检查在启动器/搜索面板可见时也要提示，而不只是配置中心导航圆点
        if notify and count > 0 and self.launcher.isVisible():
            BmNotify().show_warning_notify(
                XI18N.x_tr('%1 scripts have updates').replace('%1', str(count)),
                in_window=True, duration=3000, show_close=True)

    def on_login_badge(self, needs_login):
        status = 'danger' if needs_login else 'success'
        self.config.set_account_status(status)

    # ---------- 窗口尺寸 ----------

    @staticmethod
    def _available_geometry():
        screen = QApplication.primaryScreen()
        return screen.availableGeometry()

    @classmethod
    def _launcher_size(cls):
        avail = cls._available_geometry()
        width = min(max(int(avail.width() * 0.12), 820), 960)
        height = min(max(int(avail.height() * 0.5), 440), 520)
        width = min(width, max(320, avail.width() - 40))
        height = min(height, max(320, avail.height() - 20))
        return QSize(width, height)

    @classmethod
    def _config_size(cls):
        avail = cls._available_geometry()
        width = min(max(int(avail.width() * 0.40), 1000), 1120)
        height = min(max(int(avail.height() * 0.72), 680), 860)
        width = min(width, max(320, avail.width() - 40))
        height = min(height, max(320, avail.height() - 20))
        return QSize(width, height)

    # ---------- 前台唤起 ----------

    def bring_to_front(self, widget):
        if widget is None:
            return
        if widget.isMinimized():
            widget.showNormal()
        widget.show()
        widget.raise_()
        widget.activateWindow()
        try:
            hwnd = int(widget.winId())
            user32 = ctypes.windll.user32
            user32.keybd_event(0x12, 0, 0, 0)
            user32.SetForegroundWindow(hwnd)
            user32.keybd_event(0x12, 0, 2, 0)
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE，最小化窗口也能还原
            user32.SetActiveWindow(hwnd)
        except Exception:
            pass
        if (not getattr(widget, 'is_show_animating', lambda: False)()
                and widget.isVisible() and widget.windowOpacity() < 0.999):
            widget.setWindowOpacity(1.0)

    # ---------- Presenter 信号 ----------

    def _init_presenter_signals(self):
        self.presenter.show_window.connect(self._on_show_window)
        self.presenter.activate_search.connect(self._on_activate_search)
        self.presenter.hide_window.connect(self._hide_windows)
        self.presenter.request_notify.connect(self._on_request_notify)
        self.presenter.show_login.connect(self._on_show_login)
        self.presenter.stop_login.connect(self._on_stop_login)
        self.presenter.show_update.connect(self._on_show_update)
        self.presenter.login_window.connect(self._on_login_window)

    MAX_CASCADE_WINDOWS = 6     # 级联错位的窗口数，超过后叠在同一格
    CASCADE_STEP = 28

    def _init_script_run_window(self):
        """terminal="box" 的脚本运行窗口：一次运行一个窗口，互不影响"""
        from app.servers.scripts.run_bridge import get_run_bridge
        self._run_windows = {}
        bridge = get_run_bridge()
        bridge.run_started.connect(self._on_script_run_started)
        bridge.run_finished.connect(self._on_script_run_finished)

    def _on_script_run_started(self, run_id, script_id, name, icon=''):
        from app.view.script_ui.script_run_win import ScriptRunWindow
        window = ScriptRunWindow()
        window.setAttribute(Qt.WA_DeleteOnClose, True)
        window.destroyed.connect(lambda *_: self._run_windows.pop(run_id, None))
        self._run_windows[run_id] = window
        window.begin(run_id, script_id, name, icon)
        # XDialog 显示时会自己居中，所以定位必须放在 show 之后
        self._place_run_window(window, len(self._run_windows) - 1)

    def _place_run_window(self, window, index: int):
        """屏幕居中；多个窗口依次向右下错开，避免完全重叠"""
        screen = QApplication.primaryScreen()
        if screen is None:
            return
        avail = screen.availableGeometry()
        window.adjustSize()
        offset = (index % self.MAX_CASCADE_WINDOWS) * self.CASCADE_STEP
        x = avail.left() + (avail.width() - window.width()) // 2 + offset
        y = avail.top() + (avail.height() - window.height()) // 2 + offset
        x = min(x, avail.right() - window.width() - 10)
        y = min(y, avail.bottom() - window.height() - 10)
        x = max(avail.left() + 10, x)
        y = max(avail.top() + 10, y)
        window.move(int(x), int(y))

    def _on_script_run_finished(self, run_id, success, code, elapsed, cancelled, detail=''):
        window = self._run_windows.get(run_id)
        if window is not None:
            window.finish(run_id, success, code, elapsed, cancelled, detail)

    def _on_activate_search(self):
        modal = QApplication.activeModalWidget()
        if modal is not None and modal.isVisible():
            # 参数表单是"脚本等你填参数"的临时模态，可以被唤醒手势安全取消；
            # 否则它会把双击 Ctrl 永久吃掉（表单在后台/被遮住时表现为"唤不出来"）
            if self._dismiss_pick_modal(modal):
                self._show_default_panel()
                return
            self.bring_to_front(modal)
            return
        # 不可见的模态（父窗口已隐藏等）不再拦截唤醒
        # 最小化视为隐藏：直接恢复显示，不进入切换分支，避免重复触发时又隐藏
        if ((self.launcher.isVisible() and self.launcher.isMinimized())
                or (self.config.isVisible() and self.config.isMinimized())):
            self._show_default_panel()
            return
        shown = ((self.launcher.isVisible()
                  and not self.launcher.isMinimized())
                 or (self.config.isVisible()
                     and not self.config.isMinimized()))
        if not shown:
            self._show_default_panel()
            return
        # 可见但被其他程序窗口遮挡：置顶而不是隐藏
        if not self._is_panel_foreground():
            self.bring_to_front(self._visible_window() or self.launcher)
            return
        # 可见且在前台：再按一次隐藏
        self._hide_windows()

    def _is_panel_foreground(self) -> bool:
        """前台窗口是否为盒子的启动器或配置面板"""
        try:
            user32 = ctypes.windll.user32
            user32.GetForegroundWindow.restype = ctypes.c_void_p
            user32.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
            user32.GetAncestor.restype = ctypes.c_void_p
            fg = user32.GetForegroundWindow()
            root = user32.GetAncestor(fg, 2) if fg else None  # GA_ROOT
            hwnds = (int(self.launcher.winId()), int(self.config.winId()))
            return bool(root) and root in hwnds
        except Exception:
            active = QApplication.activeWindow()
            return active is self.launcher or active is self.config

    def _show_default_panel(self):
        from app.data.database import ConfigDatabase
        if ConfigDatabase().get_all().get('default_panel') == 'config':
            self.show_config()
        else:
            self.show_launcher()

    @staticmethod
    def _dismiss_pick_modal(modal) -> bool:
        """只取消参数表单这类可安全放弃的模态；其它（安装、确认）仍提到最前。"""
        try:
            from app.view.script_ui.params_prompt_dialog import ParamsPromptDialog
        except Exception:
            return False
        if not isinstance(modal, ParamsPromptDialog):
            return False
        try:
            modal.reject()
            return True
        except Exception as exc:
            BM_LOG.warning(f"取消参数表单失败: {exc}")
            return False

    def _on_show_window(self):
        if self.config.isVisible():
            BmNotify.initialize(self.config)
            self.config.present()
            self._sync_update_visibility(self.config)
            return
        if self.launcher.isVisible():
            BmNotify.initialize(self.launcher)
            self.launcher.bring_to_front()
            self._sync_update_visibility(self.launcher)
            return
        if self._last_window is self.config:
            self.show_config(self.config.current_nav_id())
        else:
            self.show_launcher()

    def _hide_windows(self):
        self.launcher.hide()
        self.config.hide()

    def _on_request_notify(self, data: tuple):
        try:
            notify_type, message, duration, show_close = data
            notify_map = {
                'success': BmNotify().show_success_notify,
                'error': BmNotify().show_error_notify,
                'warning': BmNotify().show_warning_notify,
                'info': BmNotify().show_info_notify,
            }
            notify_func = notify_map.get(
                notify_type, BmNotify().show_info_notify)
            notify_func(content=message, duration=duration,
                        show_close=show_close)
        except Exception:
            BmNotify().show_error_notify(content=tr("Notification Failed"))

    def _on_show_login(self):
        self.show_config(NavId.SYS_ACCOUNT)

    def _on_stop_login(self):
        pass

    def _on_login_window(self):
        self.show_config(NavId.SYS_ACCOUNT)

    # ---------- 更新 ----------

    def _check_updates(self):
        if not HAS_MARKET:
            return
        if self._update_check is not None and self._update_check.isRunning():
            return
        if getattr(self, '_visible_window', lambda: None)() is None:
            # 窗口隐藏时直接打开配置窗口，检查结果通过 XNotif 窗口外通知/更新窗口展示
            self.show_config()
        try:
            from app.cloud.works import CheckUpdateWork
            self._update_check = CheckUpdateWork(self)
            self._update_check.update_signal.connect(self._on_update_checked)
            self._update_check.finished.connect(
                lambda: setattr(self, '_update_check', None))
            self._update_check.start()
        except Exception as exc:
            self._update_check = None
            BM_LOG.error("检查更新失败: %s" % exc)
            BmNotify().show_error_notify(str(exc))

    def _poll_app_updates(self):
        """常驻期间每 6 小时轮询程序更新，发现新版本直接弹更新窗口。"""
        if self._closed:
            return
        if self._update_check is not None and self._update_check.isRunning():
            return
        try:
            from app.cloud.works import CheckUpdateWork
            self._update_check = CheckUpdateWork(self)
            self._update_check.update_signal.connect(self._on_update_polled)
            self._update_check.finished.connect(
                lambda: setattr(self, '_update_check', None))
            self._update_check.start()
        except Exception as exc:
            self._update_check = None
            BM_LOG.warning(f"轮询程序更新失败: {exc}")

    def _on_update_polled(self, data):
        if not data.get('has_updates'):
            return
        version = data.get('remote_version')
        # 同一版本只弹一次，避免常驻期间每 6 小时重复打扰
        if version and version == self._poll_notified_version:
            return
        self._poll_notified_version = version
        self._on_update_checked(data)

    def _on_update_checked(self, data):
        if data.get('has_updates'):
            self._poll_notified_version = data.get('remote_version')
            self._do_show_update(data)
        elif data.get('gate_reason'):
            # 跨运行时 / 版本跨度过大 / 清单过新：引导下载完整安装包
            BmNotify().show_warning_notify(
                data['gate_reason'], duration=6000, show_close=True,
                in_window=True)
        else:
            BmNotify().show_info_notify(
                tr('Already up to date'), duration=2500, show_close=False,
                in_window=True)

    def _on_show_update(self, data: dict):
        if data.get('has_updates'):
            self._poll_notified_version = data.get('remote_version')
        window = self._visible_window()
        if self._tray_started or window is None or window.isMinimized():
            self._pending_update = data
            return
        self._do_show_update(data, window)

    def _do_show_update(self, data: dict, parent=None):
        if not data.get("has_updates"):
            return
        if self._update_window is not None:
            self._sync_update_visibility(self._visible_window())
            return
        target = parent or self._visible_window() or self.launcher
        QTimer.singleShot(
            0, lambda d=data, p=target: self._present_update(d, p))

    def _present_update(self, data: dict, parent):
        if self._closed or not data.get("has_updates"):
            return
        if self._update_window is not None:
            self._sync_update_visibility(self._visible_window())
            return
        target = self._visible_window()
        if target is None:
            self._pending_update = data
            return
        from app.view.update_ui import UpdateWidget
        update_window = UpdateWidget(
            data.get("remote_version"),
            data.get("diff"),
            data.get("remote_details"),
            data.get("changelog"),
            data.get("local_version"),
            data.get("removed"),
            target,
        )
        self._update_window = update_window
        update_window.completed_single.connect(self._on_update_completed)
        update_window.finished.connect(
            lambda _=0, w=update_window: self._clear_update_window(w))
        update_window.destroyed.connect(
            lambda _=None, w=update_window: self._clear_update_window(w))
        update_window.show()
        update_window.raise_()
        update_window.activateWindow()

    def _clear_update_window(self, window):
        if self._update_window is window:
            self._update_window = None

    def _sync_update_visibility(self, target):
        window = self._update_window
        if window is None:
            return
        if target is not None and window.parent() is target:
            if not window.isVisible():
                window.show()
        elif window.isVisible():
            window.hide()

    def _startup_backup_and_check(self):
        """启动后台：数据库完整性自检 + 每日自动备份（失败不影响使用）"""
        perf_trace.mark_once('boot:backup-start')
        try:
            from app.utils import backup_manager
            ok, message = backup_manager.check_database_integrity()
            if not ok:
                BM_LOG.critical(f"数据库完整性检查失败: {message}")
                BmNotify().show_error_notify(
                    XI18N.x_tr('Database integrity check failed: %1').replace('%1', message))
            backup_manager.maybe_create_daily_backup()
        except Exception as exc:
            BM_LOG.warning(f"启动备份/数据库检查失败: {exc}")
        finally:
            perf_trace.mark_once('boot:backup-done')

    def _on_update_completed(self, save_dir: str):
        try:
            from app.utils import backup_manager
            backup_manager.create_auto_backup('before_update', force=True)
        except Exception as exc:
            BM_LOG.warning(f"更新前自动备份失败: {exc}")
        self.presenter.start_update(save_dir)

    def _visible_window(self):
        if self.config.isVisible():
            return self.config
        if self.launcher.isVisible():
            return self.launcher
        return None

    def _flush_pending_update(self):
        if not self._pending_update:
            return
        window = self._visible_window()
        if window is None or window.isMinimized():
            return
        data = self._pending_update
        self._pending_update = None
        QTimer.singleShot(500, lambda: self._do_show_update(data, window))

    # ---------- 托盘 ----------

    def _create_system_tray(self):
        self.tray = QSystemTrayIcon(self)
        self.tray.setIcon(QIcon(BmTools.get_logo_path()))
        self.tray.setToolTip(tr('BmScriptsBox'))
        self._tray_menu = self._make_tray_menu()
        self.tray.setContextMenu(self._tray_menu)
        self.tray.activated.connect(self.presenter.on_tray_activated)
        self.tray.show()

    def _make_tray_menu(self):
        return build_tray_menu(
            self.launcher, self._on_activate_search, self._on_config_menu,
            self._check_updates, self._on_manual_check_updates, self.close_app,
            has_market=HAS_MARKET)

    def _on_config_menu(self):
        self.show_config()

    def _rebuild_tray_menu(self):
        if not hasattr(self, 'tray'):
            return
        old_menu = getattr(self, '_tray_menu', None)
        self._tray_menu = self._make_tray_menu()
        self.tray.setContextMenu(self._tray_menu)
        if old_menu is not None:
            old_menu.deleteLater()