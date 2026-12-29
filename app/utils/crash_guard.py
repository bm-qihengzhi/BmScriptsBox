"""
Copyright (c) 2026 綦恒智
Email: bmscriptsbox@163.com
SPDX-License-Identifier: MIT
SPDX-License-Identifier: LicenseRef-Commons-Clause

崩溃诊断：捕获未处理异常与 Qt 消息，同步写入 BmLogs/crash.log。
"""
import os
import sys
import threading
import traceback
from datetime import datetime
from pathlib import Path


_installed = False
_qt_handler_ref = None


def _root() -> Path:
    if getattr(sys, 'frozen', False):
        return Path(sys.executable).parent
    return Path(__file__).parents[2]


def crash_log_path() -> Path:
    return _root() / 'BmLogs' / 'crash.log'


def append_crash_log(text: str):
    """同步追加到 crash.log；异常处理路径不依赖异步日志队列"""
    try:
        path = crash_log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, 'a', encoding='utf-8', errors='replace') as f:
            f.write(str(text).rstrip('\n') + '\n')
            f.flush()
    except Exception:
        pass


def write_lifecycle_marker(text: str):
    append_crash_log(f'[{datetime.now():%Y-%m-%d %H:%M:%S}] {text}')


def _main_log_path() -> Path:
    override = os.environ.get('BM_LOG_DIR')
    if override:
        root = Path(override)
    elif getattr(sys, 'frozen', False):
        root = Path(sys.executable).parent
    else:
        root = _root()
    return root / 'BmLogs' / 'BmLogs.log'


def append_main_log_sync(level: str, message: str):
    """同步追加一行到主日志 BmLogs.log。

    Qt FATAL 会立刻 abort 进程，异步日志队列来不及落盘（“本次日志”看不到），
    因此致命消息必须直接同步写文件。
    """
    try:
        path = _main_log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S,%f')[:-3]
        thread_name = threading.current_thread().name
        with open(path, 'a', encoding='utf-8', errors='replace') as f:
            for line in str(message).splitlines() or ['']:
                f.write(f"{stamp} - BmScriptsBox - {level} - [{thread_name}] "
                        f"- crash_guard.py:0 - {line}\n")
            f.flush()
    except Exception:
        pass


def _write_exception(prefix: str, exc_type, exc_value, exc_tb):
    if exc_type is not None and issubclass(exc_type, SystemExit):
        return
    try:
        tb_text = ''.join(traceback.format_exception(exc_type, exc_value, exc_tb))
    except Exception:
        tb_text = f'{exc_type}: {exc_value}\n'
    entry = f'[{datetime.now():%Y-%m-%d %H:%M:%S}] {prefix}\n{tb_text}'
    append_crash_log(entry)
    try:
        from app.utils import BM_LOG
        BM_LOG.critical(f'{prefix}\n{tb_text}')
    except Exception:
        pass


def install_python_hooks():
    """安装 sys/threading/unraisable 异常钩子（幂等）"""
    global _installed
    if _installed:
        return
    _installed = True

    def excepthook(exc_type, exc_value, exc_tb):
        _write_exception('未捕获异常（主线程）', exc_type, exc_value, exc_tb)

    def threading_excepthook(args):
        thread = getattr(args, 'thread', None)
        name = getattr(thread, 'name', 'unknown') if thread else 'unknown'
        ident = getattr(thread, 'ident', None) if thread else None
        _write_exception(f'未捕获异常（线程 {name} ident={ident}）',
                         args.exc_type, args.exc_value, args.exc_traceback)

    def unraisablehook(unraisable):
        msg = getattr(unraisable, 'err_msg', '') or ''
        _write_exception(f'unraisable 异常 ({msg})',
                         unraisable.exc_type, unraisable.exc_value, unraisable.exc_traceback)

    sys.excepthook = excepthook
    threading.excepthook = threading_excepthook
    sys.unraisablehook = unraisablehook


def install_qt_message_handler():
    """把 Qt warning/critical/fatal 消息写入日志，避免 windowed 运行时静默丢弃"""
    global _qt_handler_ref
    try:
        from PySide6.QtCore import qInstallMessageHandler, QtMsgType
        from app.utils import BM_LOG
    except Exception:
        return

    def handler(mode, context, message):
        try:
            text = str(message)
            if context is not None:
                fname = getattr(context, 'file', '') or ''
                line = getattr(context, 'line', 0) or 0
                func = getattr(context, 'function', '') or ''
                if fname:
                    loc = f'{Path(fname).name}:{line}' if line else Path(fname).name
                    if func:
                        loc += f' ({func})'
                    text = f'{text} [{loc}]'
            if mode in (QtMsgType.QtCriticalMsg, QtMsgType.QtFatalMsg):
                level = 'FATAL' if mode == QtMsgType.QtFatalMsg else 'CRITICAL'
                append_crash_log(f'[{datetime.now():%Y-%m-%d %H:%M:%S}] [Qt {level}] {text}')
                if mode == QtMsgType.QtFatalMsg:
                    append_main_log_sync('CRITICAL', f'[Qt FATAL] {text}')
                else:
                    BM_LOG.critical(f'[Qt {level}] {text}')
            elif mode == QtMsgType.QtWarningMsg:
                BM_LOG.warning(f'[Qt WARNING] {text}')
            # QtDebugMsg / QtInfoMsg 不落盘，避免刷屏
        except Exception:
            pass

    _qt_handler_ref = handler
    try:
        qInstallMessageHandler(handler)
    except Exception:
        pass
