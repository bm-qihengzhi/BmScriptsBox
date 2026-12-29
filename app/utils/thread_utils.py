"""
Copyright (c) 2026 綦恒智
Email: bmscriptsbox@163.com
SPDX-License-Identifier: MIT
SPDX-License-Identifier: LicenseRef-Commons-Clause

Qt 线程生命周期工具：停止并等待 QThread，避免运行中的 QThread 被销毁。
"""
from typing import Optional


def stop_qthread(thread: Optional[object],
                 wait_ms: int = 3000,
                 terminate_wait_ms: int = 1000) -> bool:
    """让 QThread 停止并等待结束，返回线程是否已结束。

    运行中的 QThread 一旦被 Python 回收（或父对象销毁）就会触发
    `QThread: Destroyed while thread is still running` 并中止进程，
    因此退出/替换前必须调用本函数，而不是只调 quit() 后丢掉引用。
    """
    if thread is None:
        return True
    try:
        if not thread.isRunning():
            return True
        thread.quit()
        if thread.wait(wait_ms):
            return True
        thread.terminate()
        return bool(thread.wait(terminate_wait_ms))
    except RuntimeError:
        # 底层 C++ 对象已被 deleteLater 释放
        return True
    except Exception:
        return False


def retire_qthread(thread: Optional[object], bucket: list) -> None:
    """线程仍在运行时放入 bucket 保活，结束后再安全移除并 deleteLater；
    已结束的线程直接 deleteLater。"""
    if thread is None:
        return
    try:
        if thread.isRunning():
            thread.quit()
            bucket.append(thread)

            def _cleanup(t=thread, b=bucket):
                try:
                    if t in b:
                        b.remove(t)
                except Exception:
                    pass
                try:
                    t.deleteLater()
                except RuntimeError:
                    pass

            thread.finished.connect(_cleanup)
            return
        thread.deleteLater()
    except RuntimeError:
        pass
    except Exception:
        pass
