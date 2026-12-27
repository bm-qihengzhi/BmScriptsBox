"""
Copyright (c) 2026 綦恒智
Email: bmscriptsbox@163.com
SPDX-License-Identifier: MIT
SPDX-License-Identifier: LicenseRef-Commons-Clause
"""
import logging
import logging.handlers
import os
import queue
import sys
import webbrowser
from datetime import datetime
from pathlib import Path

# 「运行日志」据此定位本次启动的起点
SESSION_MARK = 'BM_SESSION_START'
_atexit_registered = False


class AsyncLoggerManager:
    def __init__(self, log_level=logging.WARNING):
        override = os.environ.get('BM_LOG_DIR')
        if override:
            # 测试隔离：将日志重定向到临时目录，避免污染真机 BmLogs
            _root = Path(override)
        elif getattr(sys, 'frozen', False):
            _root = Path(sys.executable).parent
        else:
            _root = Path(__file__).parents[2]
        self.log_file_path = _root / "BmLogs" / 'BmLogs.log'
        self.log_level = log_level
        self.logger = None
        self.queue_listener = None

        # 确保日志目录存在
        self.log_file_path.parent.mkdir(parents=True, exist_ok=True)
        # 确保日志文件存在
        self.log_file_path.touch(exist_ok=True)
        self._setup_async_logger()
        self.mark_session_start()

    def _setup_async_logger(self):
        """配置异步日志系统"""
        # 创建logger实例
        self.logger = logging.getLogger("BmScriptsBox")
        self.logger.setLevel(self.log_level)

        # 清除已有的handlers避免重复
        for handler in self.logger.handlers[:]:
            self.logger.removeHandler(handler)

        # 创建日志队列
        log_queue = queue.Queue(maxsize=10000)

        # 创建文件处理器（带轮转）
        file_handler = logging.handlers.RotatingFileHandler(
            self.log_file_path,
            maxBytes=5 * 1024 * 1024,  # 5MB
            backupCount=5,
            encoding='utf-8'
        )
        formatter = logging.Formatter(
            '%(asctime)s - %(name)s - %(levelname)s - [%(threadName)s] - %(filename)s:%(lineno)d - %(message)s'
        )
        file_handler.setFormatter(formatter)

        # 创建队列处理器
        queue_handler = logging.handlers.QueueHandler(log_queue)
        self.logger.addHandler(queue_handler)

        # 创建队列监听器
        self.queue_listener = logging.handlers.QueueListener(
            log_queue,
            file_handler,
            respect_handler_level=True
        )

        # 启动监听器
        self.queue_listener.start()

        # 确保程序退出时正确关闭（清空日志重建时只注册一次）
        global _atexit_registered
        if not _atexit_registered:
            import atexit
            atexit.register(self.shutdown)
            _atexit_registered = True

    def get_logger(self):
        """获取logger实例"""
        return self.logger

    def shutdown(self):
        """关闭异步日志系统"""
        if self.queue_listener:
            self.queue_listener.stop()

    def mark_session_start(self):
        """写入本次启动的会话标记；级别不低于当前阈值，确保任何模式下都落盘"""
        level = max(self.log_level, logging.INFO)
        self.logger.log(level, f"{SESSION_MARK}: {datetime.now():%Y-%m-%d %H:%M:%S}")

    def set_debug_mode(self, enabled: bool):
        """切换日志级别：开启记录 INFO 及以上，关闭只记录 WARNING 及以上"""
        self.log_level = logging.INFO if enabled else logging.WARNING
        self.logger.setLevel(self.log_level)

    def open_session_log(self):
        """截取本次启动以来的日志，写入唯一临时文件并用默认编辑器打开"""
        log_dir = self.log_file_path.parent
        rotated = sorted(
            (p for p in log_dir.glob(f'{self.log_file_path.name}.*')
             if p.suffix[1:].isdigit()),
            key=lambda p: int(p.suffix[1:]), reverse=True)
        ordered = list(reversed(rotated)) + [self.log_file_path]
        chunks = []
        for path in ordered:
            try:
                lines = path.read_text(
                    encoding='utf-8', errors='replace').splitlines(keepends=True)
            except OSError:
                continue
            indices = [i for i, line in enumerate(lines)
                       if SESSION_MARK in line]
            if indices:
                # 以最后一个会话标记为准，跨轮转文件时覆盖旧内容
                chunks = lines[indices[-1]:]
            elif chunks:
                chunks.extend(lines)

        out_dir = self.log_file_path.parent.parent / 'BmCache'
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime('%Y%m%d_%H%M%S_%f')
        out_path = out_dir / f'run_session_{stamp}.log'
        out_path.write_text(''.join(chunks), encoding='utf-8')
        self._cleanup_session_logs(out_dir)
        try:
            os.startfile(str(out_path))  # Windows 默认编辑器
        except Exception:
            webbrowser.open(out_path.as_uri())

    @staticmethod
    def _cleanup_session_logs(out_dir: Path, keep: int = 3):
        """只保留最近 keep 份本次日志临时文件，避免 BmCache 无限堆积"""
        try:
            files = sorted(out_dir.glob('run_session_*.log'),
                           key=lambda p: p.name, reverse=True)
            for old in files[keep:]:
                try:
                    old.unlink()
                except OSError:
                    pass
        except OSError:
            pass

    def open_log_file(self):
        """
        使用默认程序打开日志文件
        """
        if self.log_file_path.exists():
            webbrowser.open(f"file://{self.log_file_path.absolute()}")
        else:
            # 如果日志文件不存在，创建一个空文件
            self.log_file_path.parent.mkdir(parents=True, exist_ok=True)
            self.log_file_path.touch()
            webbrowser.open(f"file://{self.log_file_path.absolute()}")

    def clear_log_content(self):
        """
        清空日志文件内容，但保留文件
        """
        if self.log_file_path.exists():
            # 停止当前的队列监听器以避免写入冲突
            if self.queue_listener:
                self.queue_listener.stop()

            # 清空文件内容
            with open(self.log_file_path, 'w', encoding='utf-8') as f:
                f.write('')

            # 重新启动日志系统并补写会话标记
            self._setup_async_logger()
            self.mark_session_start()


# 创建全局异步日志管理器实例
async_logger_manager = AsyncLoggerManager()

# 获取logger实例供其他模块使用
BM_LOG = async_logger_manager.get_logger()




