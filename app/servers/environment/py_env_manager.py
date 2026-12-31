"""
Copyright (c) 2026 綦恒智
Email: bmscriptsbox@163.com
SPDX-License-Identifier: MIT
SPDX-License-Identifier: LicenseRef-Commons-Clause
"""
import os
import re
import time
import shutil
import subprocess
import threading
import tomllib
from pathlib import Path
from typing import Optional, Tuple, List

import requests
from PySide6.QtCore import QObject, Signal, QCoreApplication

from xsideui import XI18N

from app.utils import BmError, BM_LOG, BmTools
from app.servers.packages import PackagesManager, PYTORCH_VARIANTS

TORCH_DEP_PACKAGES = {'torch', 'torchvision', 'torchaudio', 'torchtext',
                       'torch-tensorrt', 'xformers'}
# PEP 508 直链依赖：`包名 @ https://.../xxx.whl`
DIRECT_URL_PATTERN = re.compile(r'^\s*([A-Za-z0-9_.-]+)\s*@\s*(https?://\S+)\s*$')

# 镜像源健康度缓存：{url: (探测时间, 是否可用)}
_INDEX_HEALTH_TTL = 600
_index_health_cache: dict = {}


def check_index_health(index_url: str) -> bool:
    """探测镜像源的 simple 索引是否可用（返回 200 且是包列表页）。

    部分镜像（如清华）对特定网段返回 403 风控页，uv 会把这种响应当成
    「索引里没有这个包」，从而误报“某包在注册表不存在”且不会换源。
    这里提前探测并跳过失效源，避免整轮解析白跑。
    """
    url = (index_url or '').strip().rstrip('/')
    if not url:
        return False
    now = time.time()
    cached = _index_health_cache.get(url)
    if cached and now - cached[0] < _INDEX_HEALTH_TTL:
        return cached[1]
    ok = False
    try:
        resp = requests.get(f'{url}/pip/', timeout=8,
                             headers={'User-Agent': 'uv/0.12.0'})
        ok = resp.status_code == 200 and 'pip-' in resp.text
    except Exception as exc:
        BM_LOG.warning(f"镜像源探测失败 {url}: {exc}")
        ok = False
    _index_health_cache[url] = (now, ok)
    if not ok:
        BM_LOG.warning(f"镜像源不可用，已跳过: {url}")
    return ok


def select_healthy_sources(chain, start: int = 0) -> Tuple[list, list]:
    """从回退链中挑出可用的镜像源，返回 (可用列表, 跳过列表)。

    可用列表元素为 (offset, label, url)，跳过列表元素为 (label, url)。
    """
    healthy, skipped = [], []
    for offset in range(start, len(chain)):
        label, url = chain[offset]
        if check_index_health(url):
            healthy.append((offset, label, url))
        else:
            skipped.append((label, url))
    return healthy, skipped


def collect_direct_url_dependencies(script_dir) -> list:
    """收集脚本 pyproject.toml 中形如 `name @ https://...` 的直链依赖。

    返回 [{'name': 包名, 'url': 直链地址}]；解析失败或没有直链依赖时返回空列表。
    """
    pyproject = Path(script_dir) / 'pyproject.toml'
    try:
        with open(pyproject, 'rb') as f:
            data = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError):
        return []
    project = data.get('project') or {}
    deps = project.get('dependencies') or []
    if not isinstance(deps, list):
        return []
    result = []
    for spec in deps:
        if not isinstance(spec, str):
            continue
        match = DIRECT_URL_PATTERN.match(spec)
        if match:
            result.append({'name': match.group(1), 'url': match.group(2)})
    return result


def detect_pytorch_variant(script_dir) -> Optional[str]:
    """从脚本 pyproject.toml 的 torch 系列依赖本地版本后缀解析 CUDA/CPU 变体。

    例：torch==2.9.1+cu126 -> "cu126"；torch==2.9.1+cpu -> "cpu"；
    普通 torch、未启用 extras、未知或冲突后缀均返回 None（退回普通 PyPI 回退链），
    不中断依赖安装。
    """
    pyproject = Path(script_dir) / 'pyproject.toml'
    try:
        with open(pyproject, 'rb') as f:
            data = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError):
        return None
    project = data.get('project') or {}
    deps = project.get('dependencies') or []
    if not isinstance(deps, list):
        return None
    variants = set()
    for spec in deps:
        if not isinstance(spec, str):
            continue
        text = spec.strip().split(';', 1)[0]
        match = re.match(r'^([A-Za-z0-9_.-]+)', text)
        if not match:
            continue
        name = match.group(1).lower().replace('_', '-')
        if name not in TORCH_DEP_PACKAGES:
            continue
        suffix = re.search(r'\+([A-Za-z0-9]+)', text)
        if not suffix:
            continue
        variant = suffix.group(1).lower()
        if variant not in PYTORCH_VARIANTS:
            return None
        variants.add(variant)
    if len(variants) > 1:
        return None
    return next(iter(variants)) if variants else None


class PyEnvManager(QObject):
    """
    Python 脚本环境依赖管理类
    职责：负责虚拟环境创建、Tkinter 补丁、依赖安装及环境校验
    """
    py_runtime_install_progress = Signal(dict)

    # 路径常量配置
    VENV_NAME = ".venv"
    SCRIPTS_DIR = "Scripts" if os.name == 'nt' else "bin"
    PYTHON_EXE = "python.exe" if os.name == 'nt' else "python"

    def __init__(self):
        super().__init__()
        self.uv_path: Optional[str] = None
        self.python_path: Optional[str] = None
        self.package = PackagesManager()
        # 信号转发：将 PackagesManager 的进度直接透传
        self.package.packages_progress.connect(self.py_runtime_install_progress.emit)

    # --- 核心主流程 ---

    def create_venv(self, script_dir: str, spec_str: str = ">=3.8",
                    dependencies: list = None, timeout: int = 120,
                    python_dist: str = 'embed') -> bool:
        """
        为脚本创建虚拟环境（主控逻辑）

        python_dist: 'embed'（默认，官方 embeddable 精简版）| 'full'（完整 CPython）
        """
        venv_path = Path(script_dir) / self.VENV_NAME

        try:
            # 1. 前置验证
            self._validate_before_install(script_dir, venv_path)

            # 2. 准备基础工具路径
            self.uv_path = self._get_uv_path()
            self.python_path = self._get_python_path(spec_str, python_dist)

            if not dependencies:
                BM_LOG.info(f"脚本 {script_dir} 无第三方依赖，跳过环境创建")
                return True

            # 3. 创建/复用虚拟环境
            if venv_path.exists() and self._verify_venv(venv_path):
                self._emit_progress("检测到已存在的虚拟环境，直接同步依赖...")
            else:
                if venv_path.exists():
                    BM_LOG.warning(f"虚拟环境目录已存在但校验失败，重新创建: {venv_path}")
                self._emit_progress("正在创建 Python 虚拟环境...")
                self._exec_uv_venv(script_dir, venv_path, timeout)

            # 4. 验证并执行后续增强
            if self._verify_venv(venv_path):
                # 打 Tkinter 补丁
                self._apply_tkinter_patch(venv_path, spec_str)
                # 安装依赖
                self.install_dependencies(script_dir, 360)

                self._emit_progress("Python 环境配置已完成", True)
                return True
            else:
                raise BmError('env.python.venv_invalid')

        except Exception as e:
            error_msg = f"环境配置失败: {str(e)}"
            BM_LOG.error(error_msg)
            self._emit_progress(error_msg, False)
            raise RuntimeError(error_msg)

    def install_dependencies(self, script_dir: str, timeout: int = 300) -> bool:
        """
        同步脚本依赖 (uv sync)，流式输出进度
        """
        self._emit_progress("正在同步第三方依赖包...")

        script_path = Path(script_dir)
        venv_python = self._find_python_path(script_dir)

        if not venv_python:
            raise BmError('env.python.venv_invalid')

        # 清理过期构建缓存，防止 python38.dll 与 python310.dll 冲突
        self._clean_uv_build_cache(script_path)

        # 执行 uv sync（流式，逐行发射进度）；镜像被限流（403/429）时按回退链换源重试
        cmd_args = ['sync', '--python', str(venv_python)]
        chain = getattr(self.package, 'PIP_INDEX_CHAIN', ())
        start = self._index_start_offset(chain)
        last_error = None
        try:
            pytorch_variant = detect_pytorch_variant(script_path)
        except ValueError as exc:
            BM_LOG.error(f"解析 PyTorch 依赖版本失败: {exc}")
            self._emit_progress(str(exc), False)
            raise RuntimeError(str(exc)) from exc

        # 先探测镜像源健康度：失效源（风控页/限流）直接跳过，
        # 否则 uv 会把它当空索引，误报“某包在注册表不存在”
        candidates, skipped = select_healthy_sources(chain, start)
        if not candidates:
            # 上次成功的源已失效时，回退到整条链重新挑选
            candidates, skipped = select_healthy_sources(chain, 0)
        for label, url in skipped:
            self._emit_progress(f"镜像源不可用，已跳过：{label}")
        if not candidates:
            msg = '所有镜像源均不可用，请检查网络或稍后重试'
            self._emit_progress(msg, False)
            raise RuntimeError(msg)

        try:
            for index, (offset, label, url) in enumerate(candidates):
                if index > 0:
                    self._emit_progress(f"镜像源不可用，正在切换到 {label}...")
                self.package.set_uv_index(url, pytorch_variant=pytorch_variant)
                try:
                    self._run_uv_streaming(cmd_args, script_path,
                                           XI18N.x_tr("Sync dependencies"), timeout)
                except Exception as exc:
                    last_error = exc
                    mirror_bad = self._is_mirror_error()
                    if not mirror_bad and self._is_resolution_error():
                        # 解析失败可能是索引返回了非索引内容，再复核一次源健康度
                        mirror_bad = not check_index_health(url)
                    if index == len(candidates) - 1 or not mirror_bad:
                        raise
                    BM_LOG.warning(f"依赖同步失败（{label}），尝试下一个源: {exc}")
                    continue

                self._last_good_index = offset
                if offset != 0:
                    BM_LOG.info(f"已切换到可用源: {label} ({url})")
                self._emit_progress("依赖包安装完成")
                return True
        except Exception as exc:
            hint = self._direct_url_hint(script_path)
            if hint:
                BM_LOG.warning(f"依赖安装失败（直链依赖提示）: {hint}")
                raise RuntimeError(f"{exc}\n{hint}") from exc
            raise

        if last_error is not None:
            raise last_error
        return False

    @staticmethod
    def _direct_url_hint(script_path) -> str:
        """直链依赖失败时给出可操作提示（uv 直连下载，盒子代理不参与）"""
        direct = collect_direct_url_dependencies(script_path)
        if not direct:
            return ''
        names = ', '.join(sorted({item['name'] for item in direct}))
        return XI18N.x_tr(
            "Detected direct-URL dependency (%1): it is downloaded directly by uv, "
            "so the box proxy does not apply. If the download is too slow or fails, "
            "use a faster mirror URL or retry later.").replace('%1', names)

    _last_good_index = 0

    def _index_start_offset(self, chain) -> int:
        """上次成功的源优先，避免每次安装先撞一次被限流的镜像。

        跨进程也有效：配置里写着的就是上次成功切换到的源。
        """
        if not chain:
            return 0
        current = ''
        try:
            current = self.package.current_uv_index()
        except Exception:
            current = ''
        if current:
            for idx, (_label, url) in enumerate(chain):
                if url == current:
                    return idx
        return min(getattr(self, '_last_good_index', 0), len(chain) - 1)

    def _is_mirror_error(self) -> bool:
        """判断上次 uv 失败是否属于"镜像不可用"（限流/拒连/风控页），这类才值得换源"""
        text = (getattr(self, '_last_uv_error', '') or '').lower()
        if not text:
            return False
        markers = ('403', 'forbidden', '429', 'too many requests',
                   'access denied', 'denied access', 'access to this page',
                   'captcha', 'unusual traffic', 'security check',
                   'human verification', 'blocked',
                   'connection reset', 'connection aborted',
                   'eof occurred', 'sslerror')
        return any(m in text for m in markers)

    def _is_resolution_error(self) -> bool:
        """判断上次 uv 失败是否属于"解析不出依赖"。

        uv 遇到坏索引会报 “Because xxx was not found in the package registry”，
        与「包真的不存在」文本相同，需要结合镜像健康度区分。
        """
        text = (getattr(self, '_last_uv_error', '') or '').lower()
        if not text:
            return False
        markers = ('no solution found', 'not found in the package registry',
                   'was not found in the package registry')
        return any(m in text for m in markers)

    def _clean_uv_build_cache(self, cwd: Path):
        """清理 uv 构建缓存目录，避免跨 Python 版本的构建沙箱冲突"""
        try:
            cache_result = subprocess.run(
                [str(self.uv_path), 'cache', 'dir'],
                capture_output=True, text=True, cwd=cwd,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
            )
            cache_dir = cache_result.stdout.strip()
            builds_dir = Path(cache_dir) / 'builds-v0'
            if builds_dir.exists():
                BmTools.remove_dir(builds_dir)
                BM_LOG.info(f"已清理 uv 构建缓存: {builds_dir}")
        except Exception as e:
            BM_LOG.warning(f"清理 uv 构建缓存失败（不影响安装）: {e}")

    # --- 内部功能组件 ---

    def _exec_uv_venv(self, script_dir: str, venv_path: Path, timeout: int):
        """执行 uv venv 命令"""
        start_time = time.time()
        args = [
            'venv',
            '--clear',
            '--python', str(self.python_path),
            '--system-site-packages',
            str(venv_path)
        ]

        result = self._run_subprocess(args, Path(script_dir),
                                      XI18N.x_tr("Create virtual environment"), timeout)

        exec_time = time.time() - start_time
        BM_LOG.info(f"虚拟环境创建成功，耗时: {exec_time:.2f}s")
        if result.stdout:
            BM_LOG.debug(f"UV 输出: {result.stdout.strip()}")

    def _apply_tkinter_patch(self, venv_path: Path, spec_str: str):
        """为环境安装并覆盖 Tkinter 库"""
        self._emit_progress("正在配置 GUI 组件库...")
        venv_scripts = venv_path / self.SCRIPTS_DIR

        # 通过包管理器获取 tk 资源
        tk_dir = self.package.install_cli('tkinter', spec_str)

        source = Path(tk_dir)
        if not source.exists():
            raise BmError('env.python.tk_missing', path=str(tk_dir))

        try:
            for item in source.iterdir():
                if item.suffix in ('.pth', '._pth'):
                    continue  # 跳过嵌入式 Python 的 sys.path 控制文件
                dest = venv_scripts / item.name
                if item.is_dir():
                    shutil.copytree(item, dest, dirs_exist_ok=True)
                else:
                    shutil.copy2(item, dest)
        except Exception as e:
            raise BmError('env.python.tk_patch_failed') from e

    # --- 辅助与校验方法 ---

    def _run_subprocess(self, args: List[str], cwd: Path, task_name: str, timeout: int) -> subprocess.CompletedProcess:
        """通用子进程执行器"""
        if not self.uv_path:
            self.uv_path = self._get_uv_path()

        cmd = [str(self.uv_path)] + args
        CLEAN_ENV_KEYS = {'VIRTUAL_ENV', 'PYTHONPATH', 'PYTHONHOME', 'PYTHONSTARTUP'}
        env = {k: v for k, v in os.environ.items() if k not in CLEAN_ENV_KEYS}
        env['PYTHONUTF8'] = '1'

        try:
            result = subprocess.run(
                cmd, capture_output=True, text=True,
                encoding='utf-8', errors='ignore',
                timeout=timeout, cwd=cwd, env=env,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
            )

            if result.returncode != 0:
                BM_LOG.error(f"子进程失败 (exit={result.returncode}): {' '.join(cmd)}")
                if result.stdout.strip():
                    BM_LOG.error(f"stdout:\n{result.stdout.strip()}")
                if result.stderr.strip():
                    BM_LOG.error(f"stderr:\n{result.stderr.strip()}")
                error_msg = self._parse_error_details(result)
                raise BmError('env.task.failed', task=task_name)
            return result

        except subprocess.TimeoutExpired:
            raise BmError('env.task.timeout', task=task_name, seconds=timeout)
        except Exception as e:
            raise BmError('env.system.call_failed') from e

    def _validate_before_install(self, script_dir: str, venv_path: Path):
        """安装前的全量检查"""
        # 1. 目录检查
        if not Path(script_dir).exists():
            raise BmError('env.script.dir_missing', path=str(script_dir))

        # 2. 磁盘空间检查
        if not self._check_disk_space(script_dir, min_mb=500):
            raise BmError('env.disk.low_space')

        # 3. 如果环境已存在，仅记录日志，不阻断流程
        if venv_path.exists():
            BM_LOG.warning(f"虚拟环境目录已存在，将复用并重新同步依赖: {venv_path}")

    def _check_disk_space(self, target_path: str, min_mb: int) -> bool:
        """检查磁盘空间"""
        try:
            usage = shutil.disk_usage(target_path)
            free_mb = usage.free / (1024 * 1024)
            return free_mb >= min_mb
        except Exception:
            return True  # 读取失败则放行

    def _verify_venv(self, venv_path: Path) -> bool:
        """环境完整性校验"""
        checks = [
            venv_path / 'pyvenv.cfg',
            venv_path / self.SCRIPTS_DIR / self.PYTHON_EXE
        ]
        return all(p.exists() for p in checks)

    def _find_python_path(self, script_dir: str) -> Optional[str]:
        """寻找环境内的 Python 解释器"""
        path = Path(script_dir) / self.VENV_NAME / self.SCRIPTS_DIR / self.PYTHON_EXE
        return str(path) if path.exists() else None

    def _emit_progress(self, msg: str, status: bool = True):
        """统一发射进度信号"""
        self.py_runtime_install_progress.emit({'status': status, 'msg': msg})

    def _get_uv_path(self) -> str:
        return self.package.get_uv()

    def _get_python_path(self, spec_str: str, python_dist: str = 'embed') -> str:
        return self.package.get_python(version_requirement=spec_str,
                                        python_dist=python_dist)

    @staticmethod
    def _should_forward_uv_line(line: str) -> bool:
        """过滤无意义的进度行：warning、逐包明细、说明文本"""
        if not line:
            return False
        lower = line.lstrip().lower()
        if lower.startswith('warning:'):
            return False
        if lower.startswith('+ '):
            return False
        if lower.startswith('if '):
            return False
        return True

    def _run_uv_streaming(self, args: list, cwd: Path, task_name: str, timeout: int):
        """
        流式运行 uv 子进程，逐行读取 stderr 并发射进度信号
        """
        self._last_uv_error = ''
        if not self.uv_path:
            self.uv_path = self._get_uv_path()

        cmd = [str(self.uv_path)] + args

        CLEAN_ENV_KEYS = {'VIRTUAL_ENV', 'PYTHONPATH', 'PYTHONHOME', 'PYTHONSTARTUP'}
        env = {k: v for k, v in os.environ.items() if k not in CLEAN_ENV_KEYS}
        env['PYTHONUTF8'] = '1'

        process = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding='utf-8', errors='ignore',
            cwd=cwd, env=env,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
        )

        stdout_lines = []
        stderr_lines = []
        last_emit_time = time.time()
        last_heartbeat_time = time.time()

        def _read_stdout():
            try:
                for line in process.stdout:
                    stdout_lines.append(line)
            except:
                pass

        def _read_stderr():
            nonlocal last_emit_time
            try:
                for line in process.stderr:
                    line = line.rstrip('\n\r')
                    stderr_lines.append(line)
                    stripped = line.strip()
                    if not stripped:
                        continue
                    if self._should_forward_uv_line(stripped):
                        self._emit_progress(stripped)
                        last_emit_time = time.time()
            except:
                pass

        stdout_thread = threading.Thread(target=_read_stdout, daemon=True)
        stderr_thread = threading.Thread(target=_read_stderr, daemon=True)
        stdout_thread.start()
        stderr_thread.start()

        _wait_start = time.time()
        while True:
            QCoreApplication.processEvents()
            # 心跳：超过 10 秒没有进度信号时发占位信息
            now = time.time()
            if now - last_emit_time > 10 and now - last_heartbeat_time > 10:
                self._emit_progress("正在解析脚本依赖，请稍候...")
                last_heartbeat_time = now
            if process.poll() is not None:
                break
            if time.time() - _wait_start > timeout:
                process.kill()
                raise BmError('env.task.timeout', task=task_name, seconds=timeout)
            time.sleep(0.05)

        stdout_thread.join(timeout=5)
        stderr_thread.join(timeout=5)

        if process.returncode != 0:
            stderr_text = '\n'.join(stderr_lines)
            stdout_text = ''.join(stdout_lines)
            BM_LOG.error(f"子进程失败 (exit={process.returncode}): {' '.join(cmd)}")
            if stdout_text.strip():
                BM_LOG.error(f"stdout:\n{stdout_text.strip()}")
            if stderr_text.strip():
                BM_LOG.error(f"stderr:\n{stderr_text.strip()}")
            # 保留原始输出去判"镜像不可用"，供上层换源重试
            self._last_uv_error = stderr_text or stdout_text
            raise BmError('env.task.failed', task=task_name)

    def _parse_error_details(self, result: subprocess.CompletedProcess) -> str:
        """从结果中提取核心错误信息"""
        err = result.stderr.strip() or result.stdout.strip()
        if not err:
            return f"Code({result.returncode})"
        lines = err.split('\n')
        # 过滤掉 uv/pip 的通用帮助提示行，保留实际错误
        skip_keywords = ['help:', 'Build failures usually indicate']
        useful = [l for l in lines if not any(kw in l.lower() for kw in skip_keywords)]
        useful = [l for l in useful if l.strip()]
        if useful:
            tail = '\n'.join(useful[-5:])
        else:
            tail = '\n'.join(lines[-3:])
        return f"Code({result.returncode}): {tail}"

    def _parse_error_from_text(self, error_text: str) -> str:
        """从纯文本中提取核心错误信息（供流式子进程使用）"""
        if not error_text:
            return ""
        lines = error_text.split('\n')
        skip_keywords = ['help:', 'Build failures usually indicate']
        useful = [l for l in lines if not any(kw in l.lower() for kw in skip_keywords)]
        useful = [l for l in useful if l.strip()]
        if useful:
            return '\n'.join(useful[-5:])
        return '\n'.join(lines[-3:])

    def cleanup_venv(self, script_dir: str) -> Tuple[bool, str]:
        """清理环境"""
        venv_path = Path(script_dir) / self.VENV_NAME
        if not venv_path.exists():
            return True, "无需清理"
        if BmTools.remove_dir(venv_path):
            return True, "清理成功"
        return False, "清理失败: 文件被占用"
