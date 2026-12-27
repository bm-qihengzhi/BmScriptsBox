"""
Copyright (c) 2026 綦恒智
Email: bmscriptsbox@163.com
SPDX-License-Identifier: MIT
SPDX-License-Identifier: LicenseRef-Commons-Clause

HtmlInvoke 共享窗口服务的盒子侧配置与生命周期（最小实现）。
"""
import os
import subprocess
import time
from pathlib import Path

from app.utils import BM_LOG
from app.utils.tools import BmTools

# Windows 命名管道私有端点，与用户自行运行的 HtmlInvoke 隔离
# 不设 --idle-exit-secs：daemon 常驻才能保住 WebView2 浏览器内核与热窗口池，
# 随盒子退出由 --watch-pid 与 stop_daemon() 保证清理
IPC_ENDPOINT = r'\\.\pipe\bm-scriptsbox-htmlinvoke'
POOL_SIZE = 2  # 预热隐藏热窗口；normalize_pool 自动维持容量
INSTALL_RETRY_DELAYS = (2, 5, 10, 20)  # 安装失败退避重试间隔（秒）


def get_shim() -> Path:
    """PATH 中的 shim 路径（命令名 htmlinvoke）"""
    return BmTools.get_root_path() / 'BmPackages' / 'bin' / 'htmlinvoke.exe'


def get_target() -> Path:
    """读 .target 指向的真实 exe 路径；无有效 target 时返回 None"""
    target_file = get_shim().with_suffix('.target')
    if not target_file.is_file():
        return None
    try:
        return Path(target_file.read_text(encoding='utf-8').strip())
    except (OSError, ValueError):
        return None


def get_bin() -> Path:
    """真实可执行文件；无有效 target 时回退 shim 路径"""
    target = get_target()
    if target is not None and target.is_file():
        return target
    return get_shim()


def is_ready() -> bool:
    """shim 与其指向的真实程序都可用才算已就绪"""
    shim = get_shim()
    if not shim.is_file():
        return False
    target = get_target()
    if target is not None:
        return target.is_file() and target.stat().st_size > 0
    return shim.stat().st_size > 0


def get_logo() -> str:
    """HtmlInvoke --icon 只支持 PNG/ICO，不能用 logo.svg"""
    return str(BmTools.get_resources_path() / 'imgs' / 'logo.png')


def build_env() -> dict:
    """注入给所有脚本的 OS 环境变量"""
    return {
        'HTMLINVOKE_IPC': IPC_ENDPOINT,
        'HTMLINVOKE_WATCH_PID': str(os.getpid()),
    }


def _upgrade_if_newer(should_abort=None):
    """已就绪时轻量探测云端版本并按需升级（仅 htmlinvoke；失败保留本地版本）"""
    if should_abort and should_abort():
        return
    before = get_bin()
    try:
        from app.servers.packages import PackagesManager
        PackagesManager().install_cli('htmlinvoke', check_cloud_update=True)
    except Exception as exc:
        BM_LOG.info(f"检查 htmlinvoke 更新失败（继续使用本地版本）: {exc}")
        return
    if get_bin() != before:
        # 升级了真实程序：停掉可能仍由旧版拉起的 daemon，随后由 start_daemon 用新版重启
        stop_daemon()


def ensure_installed(should_abort=None):
    """确保 htmlinvoke 已安装且真实程序可用；已就绪时检查云端更新，未就绪时退避重试安装"""
    if is_ready():
        _upgrade_if_newer(should_abort)
        return True
    from app.servers.packages import PackagesManager
    attempts = len(INSTALL_RETRY_DELAYS) + 1
    for attempt in range(1, attempts + 1):
        if should_abort and should_abort():
            return False
        try:
            PackagesManager().install_cli('htmlinvoke')
            if is_ready():
                return True
            BM_LOG.warning(f"htmlinvoke 第 {attempt}/{attempts} 次安装后程序仍不可用")
        except Exception as exc:
            BM_LOG.warning(f"htmlinvoke 第 {attempt}/{attempts} 次安装失败: {exc}")
        if attempt < attempts and not (should_abort and should_abort()):
            time.sleep(INSTALL_RETRY_DELAYS[attempt - 1])
    BM_LOG.error("htmlinvoke 多次重试后仍未安装成功")
    return False


def start_daemon():
    """盒子启动时预热 daemon 与热窗口池（后台，不阻塞）"""
    if not is_ready():
        return False
    env = os.environ.copy()
    env.update(build_env())
    try:
        subprocess.run(
            [str(get_bin()), 'serve', '--background',
             '--pool-size', str(POOL_SIZE),
             '--watch-pid', str(os.getpid()),
             '--on-owner-exit', 'recycle'],
            env=env, timeout=15,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        )
        return True
    except Exception as exc:
        BM_LOG.warning(f"启动 htmlinvoke daemon 失败（将按需自动拉起）: {exc}")
        return False


def stop_daemon():
    """盒子退出时清理 daemon（best-effort）"""
    if not is_ready():
        return
    exe = get_bin()
    env = os.environ.copy()
    env.update(build_env())
    try:
        subprocess.run(
            [str(exe), 'stop', '--quiet'], env=env, timeout=5,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    except Exception as exc:
        BM_LOG.warning(f"停止 htmlinvoke daemon 失败: {exc}")
