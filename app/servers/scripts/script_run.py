"""
Copyright (c) 2026 綦恒智
Email: bmscriptsbox@163.com
SPDX-License-Identifier: MIT
SPDX-License-Identifier: LicenseRef-Commons-Clause
"""
import itertools
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from pathlib import Path
from typing import Dict, List, Tuple

from app.data import ScriptDatabase
from app.utils import BmError, BM_LOG, BmTools
from app.servers.packages import PackagesManager


class ScriptNotFoundError(BmError):
    """脚本不存在或已被卸载"""

    def __init__(self, script_id):
        super().__init__('script.not_found', script_id=script_id)
        self.script_id = script_id


class ScriptRunner:
    """处理脚本执行的核心逻辑"""

    # 类级进程注册表 — 跨实例追踪所有正在运行的脚本进程（按自增键，避免同 id 并发覆盖）
    # 值升级为 (Popen, WinJob|None)，WinJob 用于关盒时连带结束子孙进程
    _running_processes: Dict[int, Tuple[subprocess.Popen, object]] = {}
    _running_lock = threading.Lock()
    _proc_key_gen = itertools.count(1)

    # 运行时 CLI 解析缓存：避免无 venv 脚本每次运行都触发 install_cli
    _cli_cache: Dict[Tuple[str, str], str] = {}

    # 允许清理的临时参数文件名（本盒生成的 UUID.json / bms_*.json）
    _SAFE_TEMP_NAME = re.compile(r'^(bms_)?[0-9a-fA-F-]{8,}\.json$')

    @classmethod
    def track_process(cls, process: subprocess.Popen, key: int = None, job=None):
        with cls._running_lock:
            cls._running_processes[key if key is not None else next(cls._proc_key_gen)] = (process, job)

    @classmethod
    def untrack_process(cls, key: int):
        # 仅移除登记，不关闭作业：脚本自行游离的子孙进程在会话期间继续存活，
        # 统一在盒子关闭（terminate_all）时随全局作业一并结束。
        with cls._running_lock:
            cls._running_processes.pop(key, None)

    @classmethod
    def terminate_all(cls):
        """强制终止所有正在运行的脚本进程（含孙进程）"""
        with cls._running_lock:
            entries = list(cls._running_processes.values())
            cls._running_processes.clear()
        for process, job in entries:
            try:
                if job is None:
                    process.kill()
            except Exception:
                pass
        # 关闭会话级作业：连带结束其中残留的子孙进程
        try:
            from app.utils.win_job import close_global_job
            close_global_job()
        except Exception:
            pass

    @staticmethod
    def _make_job(process):
        """把进程加入会话级作业；失败返回 None（terminate 时回退 proc.kill）"""
        try:
            from app.utils.win_job import get_global_job
            job = get_global_job()
            if job.assign(process):
                return job
        except Exception:
            pass
        return None

    # HTML 应用模式默认窗口尺寸
    HTML_WINDOW_WIDTH = 1000
    HTML_WINDOW_HEIGHT = 800

    def __init__(self):
        self.db = None
        # 语言配置映射：(执行程序名/获取函数, 是否需要额外环境变量)
        self.configs = {
            'bat': {'ext': '.bat', 'cmd_gen': lambda p, v: [p]},
            'powershell': {'ext': '.ps1', 'cmd_gen': lambda p, v: ['pwsh', '-ExecutionPolicy', 'Bypass', '-File', p]},
            'python': {'ext': '.py', 'cmd_gen': self._get_python_cmd},
            'node.js': {'ext': '.js', 'cmd_gen': self._get_node_cmd},
            'autohotkey': {'ext': '.ahk', 'cmd_gen': self._get_ahk_cmd},
            'html': {'ext': '.html', 'cmd_gen': self._get_html_cmd},
            'exe': {'ext': '.exe', 'cmd_gen': lambda p, v: [p]},
        }
    def get_script_info(self, script_id: str) -> tuple:
        """
        获取脚本信息、并返回脚本启动文件路径和show_terminal
        """
        if not self.db:
            self.db = ScriptDatabase()
        results = self.db.get_script_by_id(script_id)
        if results is None:
            raise ScriptNotFoundError(script_id)
        return (results.entry,
                results.language,
                results.language_version,
                results.terminal)


    def run_script(self, script_id: str, param: str,
                   capture: bool = False, force_no_window: bool = False):
        # 1. 获取基础信息
        entry, lang, version, terminal = self.get_script_info(script_id)
        lang = lang.lower()

        if lang not in self.configs:
            raise BmError('script.language.unsupported', language=lang)

        # 2. 准备执行环境
        script_path = Path(entry)
        if not script_path.exists():
            raise BmError('script.entry.missing', entry=str(entry))

        # 3. 构造基础命令
        config = self.configs[lang]
        cmd = config['cmd_gen'](str(script_path), version)

        # 4. 参数处理 (支持 JSON 路径或普通字符串)
        # 契约规定唯一位置参数即 JSON 路径；按单参传递，避免含空格路径被拆散
        if param.strip() and lang != 'html':
            cmd.append(param)

        # 5. 执行并清理
        try:
            env = self._prepare_env(lang, cmd[0])
            return self._execute(script_id, cmd, terminal, param, env,
                                 capture=capture, force_no_window=force_no_window)
        finally:
            self._cleanup(param)

    def _prepare_env(self, lang: str, runtime_path: str) -> dict:
        """统一处理环境变量"""
        env = os.environ.copy()
        env.pop('PYTHONPATH', None)

        # 自动将运行时所在目录加入 PATH
        runtime_dir = str(Path(runtime_path).parent)
        # 前置盒子二进制 shim 目录（外部二进制/直连二进制按命令名解析，last-wins）
        shim_dir = str(BmTools.get_root_path() / 'BmPackages' / 'bin')
        env['PATH'] = f"{shim_dir}{os.pathsep}{runtime_dir}{os.pathsep}{env.get('PATH', '')}"

        if lang == 'python':
            env.update({'PYTHONIOENCODING': 'utf-8', 'PYTHONUTF8': '1'})
        # HtmlInvoke 共享窗口服务：私有端点 + 盒子 PID 看门狗注入所有脚本
        from app.utils import htmlinvoke
        env.update(htmlinvoke.build_env())
        return env

    def _cleanup(self, param: str):
        """统一清理逻辑：仅清理位于系统临时目录下、且由本盒命名的 JSON 临时文件"""
        try:
            path = Path(param)
            if not path.exists() or not path.is_file():
                return
            if not self._SAFE_TEMP_NAME.match(path.name):
                return
            resolved = path.resolve()
            temp_root = Path(tempfile.gettempdir()).resolve()
            try:
                resolved.relative_to(temp_root)  # 严格判断是否位于系统临时目录内（兼容 Python 3.8）
                in_temp = True
            except ValueError:
                in_temp = False
            if in_temp:
                path.unlink()
                BM_LOG.info(f"清理临时文件: {path}")
        except Exception:
            pass

    def _param_has_data(self, param) -> bool:
        """终端模式 auto/inverse 判定用：JSON 的 data 段是否非空；无法解析时回退看字符串非空"""
        if not param or not str(param).strip():
            return False
        try:
            data = json.loads(Path(param).read_text(encoding='utf-8')).get('data') or {}
            return bool(data)
        except Exception:
            return bool(str(param).strip())  # 兼容旧非 JSON 字符串参数

    def _execute(self, script_id: str, cmd: List[str], terminal_mode: str, params: str, env: dict,
                 capture: bool = False, force_no_window: bool = False):
        """
        统一的进程调度器
        terminal_mode: 'never' | 'always' | 'auto' | 'inverse'
        capture: 强制捕获 stdout/stderr 并返回（联动用）
        force_no_window: 强制不弹窗（联动用，覆盖 always/inverse）
        """
        is_windows = (sys.platform == 'win32')
        CREATE_NO_WINDOW = 0x08000000 if is_windows else 0
        CREATE_NEW_CONSOLE = 0x00000010 if is_windows else 0

        has_data = (terminal_mode in ('auto', 'inverse')
                    and self._param_has_data(params))

        # 1. 解析管道与创建标志（五模式 + 联动覆盖统一到一处）
        want_stream = False
        started_at = time.time()
        if force_no_window or capture:
            # 模式 S: 联动覆盖 — 强制不弹窗，capture 时捕获输出
            stdout = subprocess.PIPE if capture else subprocess.DEVNULL
            stderr = subprocess.PIPE if capture else subprocess.DEVNULL
            stdin = subprocess.DEVNULL
            flags = CREATE_NO_WINDOW
            want_capture = capture
        elif terminal_mode == 'never':
            # 模式 A: 绝不显示窗口 (静默执行)
            stdout = stderr = stdin = subprocess.DEVNULL
            flags = CREATE_NO_WINDOW
            want_capture = False
        elif terminal_mode == 'always':
            # 模式 B: 始终显示新窗口 (交互模式)
            stdout = stderr = stdin = None
            flags = CREATE_NEW_CONSOLE
            want_capture = False
        elif terminal_mode == 'auto':
            # 模式 C: 自动 (按 data 是否为空决定'静默捕获'还是'弹窗运行')
            if has_data:
                stdout = stderr = subprocess.PIPE
                stdin = None
                flags = CREATE_NO_WINDOW
                want_capture = True
            else:
                stdout = stderr = stdin = None
                flags = CREATE_NEW_CONSOLE
                want_capture = False
        elif terminal_mode == 'box':
            # 模式 E: 盒子内运行窗口。输出持续读走（避免写满管道卡死），
            # 但只保留尾部一小段，失败时用来显示错误摘要
            stdout = stderr = subprocess.PIPE
            stdin = subprocess.DEVNULL
            flags = CREATE_NO_WINDOW
            want_capture = False
            want_stream = True
        elif terminal_mode == 'inverse':
            # 模式 D: 与 auto 相反 -- 有数据弹窗，空数据静默
            if has_data:
                stdout = stderr = stdin = None
                flags = CREATE_NEW_CONSOLE
            else:
                stdout = stderr = stdin = subprocess.DEVNULL
                flags = CREATE_NO_WINDOW
            want_capture = False
        else:
            raise BmError('script.terminal.unsupported', mode=terminal_mode)

        # 2. 统一启动 → 跟踪 → 等待/捕获 → 收尾（所有分支都保证 untrack）
        key = next(self._proc_key_gen)
        try:
            process = subprocess.Popen(
                cmd, env=env,
                stdout=stdout, stderr=stderr, stdin=stdin,
                creationflags=flags,
            )
        except Exception as e:
            BM_LOG.error(f'子进程启动失败: {e}')
            raise BmError('script.launch.failed') from e

        job = self._make_job(process)
        ScriptRunner.track_process(process, key, job)
        try:
            if want_stream:
                return self._run_box(script_id, process, started_at)
            if want_capture:
                stdout_bytes, stderr_bytes = process.communicate()
                out = self._smart_decode(stdout_bytes)
                err = self._smart_decode(stderr_bytes)
                if process.returncode != 0:
                    raise BmError('script.launch.failed')
                return True, out, err
            process.wait()
            return True, None, None
        except (RuntimeError, BmError):
            raise
        except Exception as e:
            BM_LOG.error(f'子进程启动失败: {e}')
            raise BmError('script.launch.failed') from e
        finally:
            ScriptRunner.untrack_process(key)

    def _run_box(self, script_id: str, process, started_at: float):
        """盒子内运行：只关心开始/结束与退出码，不读取输出"""
        import uuid
        from .run_bridge import get_run_bridge

        run_id = uuid.uuid4().hex
        bridge = get_run_bridge()
        name = ''
        icon = ''
        try:
            db = self.db or ScriptDatabase()
            info = db.get_script_by_id(script_id)
            name = getattr(info, 'name', '') or ''
            icon = getattr(info, 'icon', '') or ''
        except Exception:
            name = ''

        tails = {"out": bytearray(), "err": bytearray()}
        readers = [threading.Thread(target=self._drain_tail,
                                    args=(process.stdout, tails["out"]), daemon=True),
                   threading.Thread(target=self._drain_tail,
                                    args=(process.stderr, tails["err"]), daemon=True)]
        for t in readers:
            t.start()

        bridge.register(run_id, process)
        bridge.run_started.emit(run_id, script_id, name, icon)
        try:
            code = process.wait()
        finally:
            for t in readers:
                t.join(timeout=1.0)
            cancelled = bridge.is_cancelled(run_id)
            bridge.unregister(run_id)
            detail = '' if (code == 0 or cancelled) else self._tail_detail(
                bytes(tails["err"]), bytes(tails["out"]))
            bridge.run_finished.emit(
                run_id, code == 0 and not cancelled, code,
                round(time.time() - started_at, 1), cancelled, detail)

        # 把真实退出码传回调用方：定时任务/热键/HTTP 才能正确记录失败；
        # 用户主动取消不算失败，避免取消后还弹"执行失败"
        if code != 0 and not cancelled:
            raise BmError('script.launch.failed')
        return True, None, None

    @staticmethod
    def _drain_tail(pipe, buf: bytearray, limit: int = 8192):
        """持续读走管道（防阻塞），只保留最后 limit 字节"""
        try:
            while True:
                chunk = pipe.read(4096)
                if not chunk:
                    break
                buf.extend(chunk)
                if len(buf) > limit * 2:
                    del buf[:len(buf) - limit]
        except Exception:
            pass

    def _tail_detail(self, err_bytes: bytes, out_bytes: bytes) -> str:
        """失败摘要：stderr 优先，空则 stdout；取最后 3 行有效内容"""
        for raw in (err_bytes, out_bytes):
            if not raw:
                continue
            text = self._smart_decode(raw)
            # 进度条常用回车覆盖同一行，先拆开再过滤，避免抓到半截进度
            lines = [ln.strip() for ln in text.replace('\r', '\n').splitlines()]
            lines = [ln for ln in lines if ln][-3:]
            if lines:
                return '\n'.join(ln[:120] for ln in lines)
        return ''

    def run_script_sync(self, script_id: str, param: str, timeout: float = None) -> dict:
        """
        联动同步执行：强制不弹窗 + 捕获输出。
        返回 {exit_code, success, timed_out, stdout, stderr, result}
        result 来自脚本写入 environment.output_json 的结果文件。
        """
        entry, lang, version, _terminal = self.get_script_info(script_id)
        lang = lang.lower()
        if lang not in self.configs:
            raise BmError('script.language.unsupported', language=lang)
        script_path = Path(entry)
        if not script_path.exists():
            raise BmError('script.entry.missing', entry=str(entry))

        config = self.configs[lang]
        cmd = config['cmd_gen'](str(script_path), version)
        if param.strip() and lang != 'html':
            cmd.append(param)
        try:
            env = self._prepare_env(lang, cmd[0])
            output_json = self._extract_output_json(param)
            return self._execute_sync(script_id, cmd, env, timeout, output_json)
        finally:
            self._cleanup(param)

    @staticmethod
    def _extract_output_json(param: str) -> str:
        """从参数 JSON 的 environment.output_json 读取结果文件路径"""
        try:
            data = json.loads(Path(param).read_text(encoding='utf-8'))
            return data.get('environment', {}).get('output_json')
        except Exception:
            return None

    @staticmethod
    def _normalize_result(raw, exit_code: int, timed_out: bool, stderr_tail: str) -> dict:
        """把 output_json 读到的结果规范成统一信封 {code, msg, ...业务键}。

        code: 0=成功；非0=业务失败；-1 启动失败 / -2 超时 / -3 格式错误 由盒子合成。
        合法信封（int code + str msg）原样返回；否则按进程状态合成错误信封。
        """
        if isinstance(raw, dict) and type(raw.get('code')) is int and isinstance(raw.get('msg'), str):
            return raw
        if timed_out:
            return {'code': -2, 'msg': '执行超时'}
        if exit_code != 0:
            tail = (stderr_tail or '').strip()
            msg = tail[:200] if tail else f'脚本退出码非 0: {exit_code}'
            return {'code': exit_code, 'msg': msg}
        return {'code': -3, 'msg': '返回结果缺少 code/msg 或格式非法'}

    def _execute_sync(self, script_id: str, cmd: List[str], env: dict,
                      timeout: float, output_json: str) -> dict:
        is_windows = (sys.platform == 'win32')
        CREATE_NO_WINDOW = 0x08000000 if is_windows else 0
        key = next(self._proc_key_gen)
        timed_out = False
        try:
            process = subprocess.Popen(
                cmd, env=env,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                stdin=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW,
            )
            job = self._make_job(process)
            ScriptRunner.track_process(process, key, job)
            try:
                try:
                    out_b, err_b = process.communicate(timeout=timeout)
                except subprocess.TimeoutExpired:
                    timed_out = True
                    process.kill()
                    out_b, err_b = process.communicate()
            finally:
                ScriptRunner.untrack_process(key)
        except Exception as e:
            BM_LOG.error(f'联动执行启动失败: {e}')
            return {'exit_code': -1, 'success': False, 'timed_out': False,
                    'stdout': '', 'stderr': f'启动失败: {e}',
                    'result': {'code': -1, 'msg': f'启动失败: {e}'}}

        raw = {}
        if output_json and Path(output_json).exists():
            try:
                raw = json.loads(Path(output_json).read_text(encoding='utf-8'))
            except Exception as e:
                BM_LOG.error(f'读取 output_json 失败: {e}')
        # 结果已被盒子取走，立即清掉结果文件，防止 %TEMP% 堆积 bms_*.out.json
        if output_json and Path(output_json).exists():
            try:
                Path(output_json).unlink()
            except Exception:
                pass
        stderr = self._smart_decode(err_b)
        result = self._normalize_result(raw, process.returncode, timed_out, stderr)
        return {
            'exit_code': process.returncode,
            'success': (not timed_out) and process.returncode == 0 and result.get('code') == 0,
            'timed_out': timed_out,
            'stdout': self._smart_decode(out_b),
            'stderr': stderr,
            'result': result,
        }

    def _smart_decode(self, data: bytes) -> str:
        """智能解码：优先 UTF-8，其次 GBK，最后忽略错误"""
        if not data: return ""
        for enc in ['utf-8', 'gbk', 'gb18030']:
            try:
                return data.decode(enc)
            except UnicodeDecodeError:
                continue
        return data.decode('utf-8', errors='ignore')



    # --- 具体的命令构造逻辑 ---
    def _resolve_cli(self, name: str, version: str) -> str:
        """解析运行时可执行文件路径，命中已存在的缓存直接复用（避免重复触发下载）"""
        cache_key = (name, version)
        cached = ScriptRunner._cli_cache.get(cache_key)
        if cached and Path(cached).exists():
            return cached
        exe = str(PackagesManager().install_cli(name, version))
        ScriptRunner._cli_cache[cache_key] = exe
        return exe

    @staticmethod
    def _resolve_html_icon(script, script_dir: Path) -> str:
        """解析脚本图标；HtmlInvoke --icon 仅支持本地 PNG/ICO，非法时回退语言图标"""
        from app.utils import htmlinvoke
        source = script.icon or BmTools.get_language_icon_path(script.language)
        candidate = Path(source)
        if not candidate.is_absolute():
            candidate = script_dir / candidate
        if candidate.is_file() and candidate.suffix.lower() in ('.png', '.ico'):
            return str(candidate)
        lang_icon = BmTools.get_language_icon_path(script.language)
        return lang_icon if Path(lang_icon).is_file() else htmlinvoke.get_logo()

    def _get_html_cmd(self, path: str, version: str) -> List[str]:
        """html 脚本优先用 htmlinvoke open（daemon 托管），缺失时回退 webview-cli"""
        from app.utils import htmlinvoke
        script_path = Path(path)
        script_id = script_path.parent.name
        if htmlinvoke.is_ready():
            title, icon = script_path.stem, htmlinvoke.get_logo()
            try:
                script = ScriptDatabase().get_script_by_id(script_id) if script_id else None
                if script:
                    title = script.name or title
                    icon = self._resolve_html_icon(script, script_path.parent)
            except Exception as exc:
                BM_LOG.warning(f"读取 html 脚本信息失败 {script_id}: {exc}")
            # 脚本目录名即 UUID，用作稳定窗口槽位：同脚本复用、不同脚本隔离
            return ['htmlinvoke', 'open', path,
                    '--title', title,
                    '--width', str(self.HTML_WINDOW_WIDTH),
                    '--height', str(self.HTML_WINDOW_HEIGHT),
                    '--window-id', script_id or 'primary',
                    '--watch-pid', str(os.getpid()),
                    '--wait', '--wait-timeout-ms', '0',
                    '--quiet',
                    '--icon', icon]
        return ["webview-cli", path, '--width', str(self.HTML_WINDOW_WIDTH),
                '--height', str(self.HTML_WINDOW_HEIGHT)]

    def _get_python_cmd(self, path: str, version: str) -> List[str]:
        venv_python = Path(path).parent / '.venv' / 'Scripts' / 'python.exe'
        exe = str(venv_python) if venv_python.exists() else self._resolve_cli('python', version)
        return [exe, path]

    def _get_node_cmd(self, path: str, version: str) -> List[str]:
        return [self._resolve_cli('node', version), path]

    def _get_ahk_cmd(self, path: str, version: str) -> List[str]:
        return [self._resolve_cli('autohotkey', version), path]




if __name__ == '__main__':
    pass
