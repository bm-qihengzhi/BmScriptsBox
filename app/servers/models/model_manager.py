"""
Copyright (c) 2026 綦恒智
Email: bmscriptsbox@163.com
SPDX-License-Identifier: MIT
SPDX-License-Identifier: LicenseRef-Commons-Clause
"""
import json
import fnmatch
import os
import shutil
import threading
import time
from pathlib import Path
from typing import List, Optional

from PySide6.QtCore import QObject, Signal

from app.utils import BmTools, BM_LOG
from .hf_downloader import HuggingFaceDownloader
from .ms_downloader import ModelScopeDownloader


# 同一 repo 的下载锁：多个脚本/线程同时请求时串行执行，避免重复下载
_REPO_LOCKS = {}
_REPO_LOCKS_GUARD = threading.Lock()


def _repo_lock(repo_id: str) -> threading.Lock:
    with _REPO_LOCKS_GUARD:
        lock = _REPO_LOCKS.get(repo_id)
        if lock is None:
            lock = threading.Lock()
            _REPO_LOCKS[repo_id] = lock
        return lock


def _dir_size(path: Path) -> int:
    total = 0
    try:
        for p in path.rglob('*'):
            if p.is_file():
                try:
                    total += p.stat().st_size
                except OSError:
                    pass
    except OSError:
        pass
    return total


class ModelManager(QObject):
    """模型管理器 — 统筹模型下载、本地追踪、路径查询"""
    model_progress = Signal(dict)
    model_error = Signal(str, str)  # repo_id, error_msg

    def __init__(self):
        super().__init__()
        self.base_path = BmTools.get_root_path() / 'BmPackages' / 'BmModels'
        self.base_path.mkdir(parents=True, exist_ok=True)
        self.json_path = BmTools.get_root_path() / 'BmData' / 'BmModels.json'
        self._cancelled = False

    # --- 公开接口 ---

    def batch_download(self, models: list, owner: Optional[str] = None) -> bool:
        if not models:
            return True

        # 检查磁盘剩余空间（BmModels 所在分区）
        free_gb = shutil.disk_usage(self.base_path).free / (1024 ** 3)
        if free_gb < 10:
            BM_LOG.error(f"[MS] 磁盘空间不足：剩余 {free_gb:.1f}GB，需要至少 10GB")
            return False

        all_ok = True
        for m in models:
            if self._cancelled:
                break
            try:
                self._download_single(m, owner=owner)
            except Exception as e:
                BM_LOG.error(f"模型 {m.repo_id} 下载失败: {e}")
                self.model_error.emit(m.repo_id, str(e))
                all_ok = False
        return all_ok

    def cancel(self):
        self._cancelled = True

    def get_model_path(self, repo_id: str) -> Optional[str]:
        manifest = self._read_manifest()
        info = manifest.get(repo_id)
        if info:
            p = Path(info['path'])
            if p.exists():
                return str(p)
        return None

    # --- 内部方法 ---

    def _download_single(self, model, owner: Optional[str] = None,
                         files: Optional[List[str]] = None,
                         progress_cb=None):
        repo_id = model.repo_id
        dest_dir = self.base_path / repo_id
        # 清单里已有的文件集与本次请求取并集，分次下载不会互相覆盖
        target_files = files or self._merge_files(
            self._manifest_files(repo_id), model.files)

        if self._is_downloaded(model, files=target_files):
            self._emit_progress(f"模型 {repo_id} 已存在，跳过")
            self._update_manifest(repo_id, str(dest_dir), model.source,
                                  files=target_files, owner=owner)
            return

        self._emit_progress(f"开始下载模型 {repo_id} ...")
        dest_dir.mkdir(parents=True, exist_ok=True)

        if model.source == "huggingface":
            dl = HuggingFaceDownloader()
        elif model.source == "modelscope":
            dl = ModelScopeDownloader()
        else:
            raise ValueError(f"不支持的模型来源: {model.source}")

        def _on_progress(done, total, fname):
            self._emit_progress(f"模型 {repo_id} {done}/{total} ({fname})")
            if progress_cb is not None:
                try:
                    progress_cb(done, total, fname)
                except Exception:
                    pass

        dl.download(
            model=model,
            dest_dir=dest_dir,
            progress_cb=_on_progress,
            cancel_check=lambda: self._cancelled,
            progress_emitter=self.model_progress.emit,
        )

        self._update_manifest(repo_id, str(dest_dir), model.source,
                              files=target_files, owner=owner)
        self._emit_progress(f"模型 {repo_id} 下载完成")

    def _is_downloaded(self, model, files: Optional[List[str]] = None) -> bool:
        repo_id = model.repo_id
        target = files if files is not None else (model.files or ["*"])
        dest_dir = self.base_path / repo_id
        manifest = self._read_manifest()
        info = manifest.get(repo_id)
        if not info:
            return False
        if not dest_dir.is_dir():
            return False

        # 递归扫描：带子目录的 pattern（如 onnx/model.onnx）只有相对路径才能匹配上，
        # 只取顶层文件名会永远匹配不到，导致每次安装都重下整个仓库。
        rel_paths, names = self._scan_files(dest_dir)
        if not rel_paths:
            return False

        # 如果声明了具体文件模式，逐一验证实际文件是否存在
        if target and target != ["*"]:
            for pattern in target:
                # 先按相对路径匹配（onnx/model.onnx），再退回文件名匹配（*.json）
                if fnmatch.filter(rel_paths, pattern) or fnmatch.filter(names, pattern):
                    continue
                BM_LOG.warning(f"模型 {repo_id} 文件不完整（缺少 {pattern}），重新下载")
                return False

        return True

    @staticmethod
    def _scan_files(root: Path):
        """递归扫描模型目录，返回 (相对路径列表, 文件名列表)。

        相对路径统一用 POSIX 正斜杠（onnx/model.onnx），与配置里 files 的写法一致。
        """
        rel_paths, names = [], []
        try:
            for p in root.rglob('*'):
                if not p.is_file():
                    continue
                rel_paths.append(p.relative_to(root).as_posix())
                names.append(p.name)
        except OSError as e:
            BM_LOG.warning(f"扫描模型目录失败: {root} ({e})")
        return rel_paths, names

    def _read_manifest(self) -> dict:
        if not self.json_path.exists():
            return {}
        try:
            with open(self.json_path, 'r', encoding='utf-8') as f:
                return json.load(f) or {}
        except Exception:
            return {}

    def _update_manifest(self, repo_id: str, path: str, source: str,
                         files: Optional[List[str]] = None,
                         owner: Optional[str] = None):
        data = self._read_manifest()
        entry = data.get(repo_id) or {}
        now = time.strftime("%Y-%m-%dT%H:%M:%S")
        entry.update({
            "source": source,
            "repo_id": repo_id,
            "path": path,
            "downloaded_at": now,
        })
        if files is not None:
            entry["files"] = self._merge_files(entry.get("files"), files)
        owners = entry.get("owners") or {}
        if owner:
            info = owners.get(owner) or {}
            owners[owner] = {
                "first_at": info.get("first_at") or now,
                "last_at": now,
            }
        if owners:
            entry["owners"] = owners
        data[repo_id] = entry
        self._write_manifest_atomic(data)

    @staticmethod
    def _merge_files(previous: Optional[List[str]],
                     incoming: Optional[List[str]]) -> List[str]:
        """文件集取并集；任一侧为 ["*"] 时整体视为全部"""
        prev = list(previous or [])
        new = list(incoming or [])
        if "*" in prev or "*" in new:
            return ["*"]
        merged: List[str] = []
        for item in prev + new:
            if item and item not in merged:
                merged.append(item)
        return merged or ["*"]

    def _manifest_files(self, repo_id: str) -> List[str]:
        info = self._read_manifest().get(repo_id) or {}
        return list(info.get("files") or [])

    # --- 按需下载（脚本通过本地 HTTP 接口触发） ---

    def ensure_model(self, repo_id: str, source: str = "modelscope",
                     files: Optional[List[str]] = None,
                     owner: Optional[str] = None,
                     progress_cb=None) -> dict:
        """确保模型已在本地；返回 {path, files, bytes, elapsed, cached}。

        与安装时的 batch_download 区别：允许下载未在脚本 TOML 里声明的模型，
        并把发起方（script_id）记进清单 owners，供清理时保留。
        """
        from app.data.toml_schemas import ScriptModel

        model = ScriptModel(source=source, repo_id=repo_id,
                            files=files or ["*"])
        started = time.time()
        with _repo_lock(repo_id):
            target_files = self._merge_files(
                self._manifest_files(repo_id), model.files)
            cached = self._is_downloaded(model, files=target_files)
            if cached:
                self._update_manifest(repo_id, str(self.base_path / repo_id),
                                      model.source, files=target_files,
                                      owner=owner)
            else:
                self._download_single(model, owner=owner,
                                      files=target_files,
                                      progress_cb=progress_cb)

        dest = self.base_path / repo_id
        return {
            "repo_id": repo_id,
            "path": str(dest),
            "files": target_files,
            "bytes": _dir_size(dest),
            "elapsed": round(time.time() - started, 1),
            "cached": cached,
        }

    def _write_manifest_atomic(self, data: dict):
        self.json_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.json_path.with_suffix('.json.tmp')
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        os.replace(tmp, self.json_path)

    def iter_installed(self) -> dict:
        return self._read_manifest()

    def remove_manifest_entry(self, repo_id: str) -> bool:
        data = self._read_manifest()
        if repo_id in data:
            del data[repo_id]
            self._write_manifest_atomic(data)
            return True
        return False

    def _emit_progress(self, msg: str):
        self.model_progress.emit({'status': True, 'msg': msg})
