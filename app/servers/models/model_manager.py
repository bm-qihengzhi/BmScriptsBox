"""
Copyright (c) 2026 綦恒智
Email: bmscriptsbox@163.com
SPDX-License-Identifier: MIT
SPDX-License-Identifier: LicenseRef-Commons-Clause
"""
import json
import hashlib
import fnmatch
import os
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import List, Optional

from PySide6.QtCore import QObject, Signal

from app.utils import BmTools, BM_LOG
from .hf_downloader import HuggingFaceDownloader
from .http_transfer import (DownloadCancelled, DownloadError,
                            validate_file_patterns, validate_repo_id)
from .ms_downloader import ModelScopeDownloader


# 同一 repo 的下载锁：多个脚本/线程同时请求时串行执行，避免重复下载
_REPO_LOCKS = {}
_REPO_LOCKS_GUARD = threading.Lock()
# 全局 manifest 读改写锁：不同 repo 并发下载不会互相覆盖 owners/files
_MANIFEST_LOCK = threading.RLock()
# 全局下载并发上限：30GB 级模型同时只跑一个 repo，其余排队
_DOWNLOAD_SEMAPHORE = threading.BoundedSemaphore(1)
# 模型目录迁移锁与活动标记（迁移期间阻止资源清理/并发迁移）
_MIGRATION_LOCK = threading.Lock()
_migration_active = False


def is_model_migration_active() -> bool:
    return bool(_migration_active)


class _MigrationCancelled(Exception):
    pass
# 磁盘安全余量：5GB
DISK_SAFETY_MARGIN_BYTES = 5 * 1024 ** 3
DEFAULT_MS_REVISION = 'master'
DEFAULT_HF_REVISION = 'main'
# 盒子下载的模型目录标记：孤儿扫描只回收盒子创建过的目录，避免误删用户数据
MODEL_MARKER_NAME = '.bm_model_tag'


def _write_model_marker(dest: Path, repo_id: str, source: str, revision: str):
    try:
        text = json.dumps({'repo_id': repo_id, 'source': source,
                           'revision': revision}, ensure_ascii=False)
        (dest / MODEL_MARKER_NAME).write_text(text, encoding='utf-8')
    except OSError as exc:
        BM_LOG.warning(f"写入模型目录标记失败: {dest} ({exc})")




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


def _default_model_root() -> Path:
    return BmTools.get_root_path() / 'BmPackages' / 'BmModels'


def configured_model_root() -> Path:
    """读取「设置 -> 数据管理 -> 模型存储目录」；空值使用默认 BmPackages/BmModels。"""
    raw = ''
    try:
        from app.data import ProjectGlobal
        cfg = getattr(ProjectGlobal, 'CONFIG', None)
        if isinstance(cfg, dict):
            raw = str(cfg.get('model_storage_dir') or '').strip()
    except Exception:
        raw = ''
    if not raw:
        return _default_model_root()
    return Path(raw).expanduser()


class ModelDownloadJob:
    """一次模型下载任务的进度/状态（供 HTTP 同步流与异步查询共用）。"""

    def __init__(self, repo_id: str, source: str, files: list,
                 revision: str, owner: Optional[str] = None):
        self.job_id = uuid.uuid4().hex
        self.repo_id = repo_id
        self.source = source
        self.files = list(files)
        self.revision = revision
        self.owner = owner
        self.status = 'queued'
        self.progress = {}
        self.result = None
        self.error = None
        self.created_at = time.time()
        self.updated_at = self.created_at
        self.cancel_event = threading.Event()
        self._lock = threading.RLock()
        self._subscribers = set()
        self._last_progress_time = 0.0
        self._last_progress_bytes = 0
        self._speed = 0.0

    @property
    def cancelled(self) -> bool:
        return self.cancel_event.is_set()

    def subscribe(self):
        q = _job_queue()
        with self._lock:
            self._subscribers.add(q)
            if self.error is not None:
                q.put(dict(self.error))
            elif self.result is not None:
                q.put(dict(self.result))
        return q

    def unsubscribe(self, q):
        with self._lock:
            self._subscribers.discard(q)

    def _publish(self, event: dict):
        with self._lock:
            for q in list(self._subscribers):
                try:
                    q.put(dict(event))
                except Exception:
                    pass

    def update_progress(self, event: dict):
        now = time.time()
        data = dict(event)
        data['event'] = 'progress'
        data['job_id'] = self.job_id
        bytes_done = int(data.get('bytes_done') or 0)
        bytes_total = data.get('bytes_total')
        with self._lock:
            elapsed = now - self._last_progress_time if self._last_progress_time else 0.0
            if elapsed >= 0.2:
                delta = max(0, bytes_done - self._last_progress_bytes)
                if elapsed > 0:
                    self._speed = delta / elapsed
                self._last_progress_time = now
                self._last_progress_bytes = bytes_done
            if bytes_total:
                percent = round(bytes_done * 100.0 / bytes_total, 1)
            else:
                fd = data.get('files_done') or 0
                ft = data.get('files_total') or 0
                percent = round(fd * 100.0 / ft, 1) if ft else 0.0
            data['percent'] = percent
            data['speed'] = round(self._speed, 1)
            if bytes_total and self._speed > 0:
                data['eta'] = int(max(0, bytes_total - bytes_done) / self._speed)
            else:
                data['eta'] = None
            # 兼容旧字段：done/total 保留文件计数口径
            data['done'] = data.get('files_done', 0)
            data['total'] = data.get('files_total', 0)
            self.progress = data
            self.updated_at = now
        self._publish(data)

    def finish_done(self, result: dict):
        event = {'event': 'done', 'job_id': self.job_id, **result}
        with self._lock:
            self.status = 'done'
            self.result = dict(result)
            self.updated_at = time.time()
        self._publish(event)

    def finish_error(self, kind: str, message: str, retryable: bool):
        event = {
            'event': 'error', 'job_id': self.job_id, 'kind': kind,
            'code': 200, 'message': message, 'retryable': bool(retryable),
            'status': 'cancelled' if kind == 'cancelled' else 'failed',
        }
        with self._lock:
            self.status = 'cancelled' if kind == 'cancelled' else 'failed'
            self.error = event
            self.updated_at = time.time()
        self._publish(event)

    def snapshot(self) -> dict:
        with self._lock:
            return {
                'job_id': self.job_id,
                'status': self.status,
                'repo_id': self.repo_id,
                'source': self.source,
                'files': list(self.files),
                'revision': self.revision,
                'progress': dict(self.progress),
                'result': dict(self.result) if self.result else None,
                'error': dict(self.error) if self.error else None,
                'created_at': self.created_at,
                'updated_at': self.updated_at,
            }


def _job_queue():
    import queue
    return queue.Queue()


class ModelDownloadService:
    """全局模型下载任务管理器（同步流/异步查询共用）。"""

    def __init__(self):
        self._jobs = {}
        self._lock = threading.Lock()

    def create_job(self, repo_id: str, source: str, files: list,
                   revision: str = '', owner: Optional[str] = None) -> ModelDownloadJob:
        job = ModelDownloadJob(repo_id, source, files, revision, owner)
        with self._lock:
            self._jobs[job.job_id] = job
            # 只保留最近 200 个任务对象
            if len(self._jobs) > 200:
                for jid in list(self._jobs.keys())[:len(self._jobs) - 200]:
                    old = self._jobs.pop(jid, None)
                    if old is not None and old.status in ('queued', 'downloading'):
                        self._jobs[jid] = old
        return job

    def start_job(self, job: ModelDownloadJob):
        """启动任务线程（不依赖 Flask 请求线程）。"""
        def _run():
            job.status = 'downloading'
            job.updated_at = time.time()
            try:
                result = ModelManager().ensure_model(
                    job.repo_id, source=job.source, files=job.files,
                    owner=job.owner, progress_cb=job.update_progress,
                    revision=job.revision,
                    cancel_check=job.cancel_event.is_set)
                job.finish_done(result)
            except DownloadCancelled:
                job.finish_error('cancelled', '下载已取消', True)
            except DownloadError as exc:
                job.finish_error(exc.kind, exc.message, exc.retryable)
            except Exception as exc:
                BM_LOG.error(f"模型下载任务异常 {job.repo_id}: {exc}")
                job.finish_error('network', str(exc), True)

        threading.Thread(target=_run, name=f'model-dl-{job.job_id[:8]}',
                         daemon=True).start()

    def submit(self, repo_id: str, source: str, files: list,
               revision: str = '', owner: Optional[str] = None) -> ModelDownloadJob:
        job = self.create_job(repo_id, source, files, revision, owner)
        self.start_job(job)
        return job

    def get(self, job_id: str) -> Optional[ModelDownloadJob]:
        with self._lock:
            return self._jobs.get(job_id)

    def cancel(self, job_id: str) -> bool:
        job = self.get(job_id)
        if job is None:
            return False
        if job.status in ('done', 'failed', 'cancelled'):
            return False
        job.cancel_event.set()
        job.updated_at = time.time()
        return True

    def has_active(self) -> bool:
        with self._lock:
            return any(job.status in ('queued', 'downloading')
                       for job in self._jobs.values())


_download_service = None


def get_download_service() -> ModelDownloadService:
    global _download_service
    if _download_service is None:
        _download_service = ModelDownloadService()
    return _download_service


class ModelManager(QObject):
    """模型管理器 — 统筹模型下载、本地追踪、路径查询"""
    model_progress = Signal(dict)
    model_error = Signal(str, str)  # repo_id, error_msg

    def __init__(self):
        super().__init__()
        self.json_path = BmTools.get_root_path() / 'BmData' / 'BmModels.json'
        self._cancelled = False

    @property
    def state_path(self) -> Path:
        return self.json_path.with_name('BmModelsState.json')

    def _read_state(self) -> dict:
        with _MANIFEST_LOCK:
            if not self.state_path.exists():
                return {'roots': [], 'orphans': []}
            try:
                data = json.loads(self.state_path.read_text(encoding='utf-8'))
                if not isinstance(data, dict):
                    raise ValueError('bad state')
                roots = [str(x) for x in (data.get('roots') or []) if str(x).strip()]
                orphans = [x for x in (data.get('orphans') or [])
                           if isinstance(x, dict) and x.get('path')]
                return {'roots': roots, 'orphans': orphans}
            except Exception:
                return {'roots': [], 'orphans': []}

    def _write_state_atomic(self, state: dict):
        with _MANIFEST_LOCK:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_path.with_suffix('.json.tmp')
            tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False),
                           encoding='utf-8')
            os.replace(tmp, self.state_path)

    @staticmethod
    def _norm_path(path) -> str:
        try:
            return os.path.normcase(str(Path(path).resolve()))
        except Exception:
            return os.path.normcase(str(path))

    def record_model_root(self, root):
        """记录使用过的模型根目录（用于清理历史目录中的遗留模型）。"""
        try:
            root_text = str(Path(root).resolve())
        except Exception:
            return
        with _MANIFEST_LOCK:
            state = self._read_state()
            if self._norm_path(root_text) not in {
                    self._norm_path(r) for r in state['roots']}:
                state['roots'].append(root_text)
                self._write_state_atomic(state)

    def list_known_model_roots(self) -> list:
        roots = []
        seen = set()

        def _add(p):
            try:
                res = Path(p).resolve()
            except OSError:
                return
            key = self._norm_path(res)
            if key in seen:
                return
            seen.add(key)
            roots.append(res)

        _add(_default_model_root())
        try:
            _add(configured_model_root())
        except Exception:
            pass
        for r in self._read_state().get('roots', []):
            _add(r)
        return roots

    def _add_orphan_locked(self, repo_id: str, path, root, state=None):
        """调用方需已持有 _MANIFEST_LOCK。"""
        if state is None:
            state = self._read_state()
        try:
            path_res = Path(path).resolve()
            root_res = Path(root).resolve()
            path_res.relative_to(root_res)
        except Exception:
            return
        if not validate_repo_id(repo_id):
            return
        path_text = str(path_res)
        key = self._norm_path(path_text)
        for item in state.get('orphans') or []:
            if self._norm_path(item.get('path')) == key:
                return
        state.setdefault('orphans', []).append({
            'repo_id': repo_id,
            'path': path_text,
            'root': str(root_res),
            'recorded_at': time.strftime('%Y-%m-%dT%H:%M:%S'),
        })
        self._write_state_atomic(state)

    def record_orphan_model(self, repo_id: str, path, root):
        with _MANIFEST_LOCK:
            self._add_orphan_locked(repo_id, path, root)

    def remove_orphan_path(self, path):
        key = self._norm_path(path)
        with _MANIFEST_LOCK:
            state = self._read_state()
            changed = False
            kept = []
            for item in state.get('orphans', []):
                if self._norm_path(item.get('path')) == key:
                    changed = True
                    continue
                kept.append(item)
            if changed:
                state['orphans'] = kept
                self._write_state_atomic(state)

    def list_orphan_models(self) -> list:
        """返回可清理的孤儿模型目录（旧清单覆盖遗留 + 历史根目录扫描）。"""
        manifest = self._read_manifest()
        active_paths = set()
        for info in manifest.values():
            p = str((info or {}).get('path') or '')
            if p:
                active_paths.add(self._norm_path(p))
        known_roots = self.list_known_model_roots()
        found = {}

        def _add(repo_id, path_res, root_res, source):
            if not validate_repo_id(repo_id):
                return
            if not path_res.is_dir():
                return
            key = self._norm_path(path_res)
            if key in active_paths or key in found:
                return
            # 确认路径位于某个已知/记录根目录内
            valid = False
            for r in list(known_roots) + [root_res]:
                try:
                    Path(root_res).resolve()
                    path_res.relative_to(r)
                    valid = True
                    break
                except Exception:
                    continue
            if not valid:
                return
            found[key] = {
                'repo_id': repo_id,
                'path': str(path_res),
                'root': str(root_res),
                'bytes': _dir_size(path_res),
                'source': source,
            }

        # 1. 显式记录的孤儿路径
        for item in self._read_state().get('orphans', []):
            try:
                p = Path(item.get('path')).resolve()
                root_text = str(item.get('root') or '')
                root = Path(root_text).resolve() if root_text else None
                if root is None:
                    continue
                p.relative_to(root)
                repo_id = str(item.get('repo_id') or '')
                _add(repo_id, p, root, 'orphan')
            except Exception:
                continue

        # 2. 历史根目录下符合 org/name 两级结构的目录
        for root in known_roots:
            if not root.is_dir():
                continue
            try:
                org_dirs = list(root.iterdir())
            except OSError:
                continue
            for org_dir in org_dirs:
                if not org_dir.is_dir() or org_dir.name.startswith('.'):
                    continue
                if '.migrating-' in org_dir.name:
                    continue
                try:
                    model_dirs = list(org_dir.iterdir())
                except OSError:
                    continue
                for model_dir in model_dirs:
                    if not model_dir.is_dir():
                        continue
                    if '.migrating-' in model_dir.name:
                        continue
                    repo_id = f'{org_dir.name}/{model_dir.name}'
                    if not validate_repo_id(repo_id):
                        continue
                    # 只回收盒子创建过的目录，避免把用户放在模型目录里的自定义数据当孤儿删掉
                    if not (model_dir / MODEL_MARKER_NAME).is_file():
                        continue
                    try:
                        _add(repo_id, model_dir.resolve(), root, 'scan')
                    except OSError:
                        continue
        return sorted(found.values(), key=lambda x: (x['repo_id'], x['path']))

    @property
    def base_path(self) -> Path:
        """模型存储根目录：跟随设置动态解析，默认 BmPackages/BmModels。"""
        override = getattr(self, '_base_path_override', None)
        root = Path(override) if override is not None else configured_model_root()
        root.mkdir(parents=True, exist_ok=True)
        return root

    @base_path.setter
    def base_path(self, value):
        # 兼容旧调用方赋值（测试/迁移）：仅记录，不作为持久配置
        self._base_path_override = Path(value)

    # --- 公开接口 ---

    def batch_download(self, models: list, owner: Optional[str] = None) -> bool:
        if not models:
            return True

        try:
            free_gb = shutil.disk_usage(self.base_path).free / (1024 ** 3)
        except OSError:
            free_gb = 0
        if free_gb < 1:
            BM_LOG.error(f"[MS] 磁盘空间不足：剩余 {free_gb:.1f}GB")
            return False

        all_ok = True
        for m in models:
            if self._cancelled:
                break
            try:
                repo_id = str(getattr(m, 'repo_id', '') or '')
                source = str(getattr(m, 'source', 'modelscope') or 'modelscope')
                files = list(getattr(m, 'files', None) or ['*'])
                revision = str(getattr(m, 'revision', '') or '')
                self._ensure_model_impl(
                    repo_id, source=source, files=files, owner=owner,
                    revision=revision, progress_cb=None,
                    cancel_check=lambda: self._cancelled)
            except DownloadCancelled:
                break
            except Exception as e:
                BM_LOG.error(f"模型 {getattr(m, 'repo_id', '?')} 下载失败: {e}")
                self.model_error.emit(str(getattr(m, 'repo_id', '')), str(e))
                all_ok = False
        return all_ok

    def cancel(self):
        self._cancelled = True

    def get_model_path(self, repo_id: str) -> Optional[str]:
        if not validate_repo_id(repo_id):
            return None
        manifest = self._read_manifest()
        info = manifest.get(repo_id)
        if not info:
            return None
        path_text = str(info.get('path') or '')
        if not path_text:
            return None
        p = Path(path_text)
        if not p.exists() or not p.is_dir():
            return None
        if not self._entry_complete(info, p):
            return None
        return str(p)

    def cleanup_path(self, repo_id: str) -> Optional[Path]:
        """返回可安全删除的模型路径：必须位于该条目记录的模型根目录内。"""
        info = self._read_manifest().get(repo_id) or {}
        path_text = str(info.get('path') or '')
        if not path_text or not validate_repo_id(repo_id):
            return None
        root_text = str(info.get('root') or '')
        if root_text:
            root = Path(root_text)
        else:
            # 旧清单没有 root 字段：仅允许默认目录下的 repo 路径
            root = _default_model_root()
        try:
            root_res = root.resolve()
            target = Path(path_text).resolve()
            target.relative_to(root_res)
        except Exception:
            return None
        if target == root_res:
            return None
        return target

    # --- 内部方法 ---

    def _model_dir(self, repo_id: str) -> Path:
        if not validate_repo_id(repo_id):
            raise DownloadError('invalid_params', f'repo_id 非法: {repo_id!r}',
                                retryable=False)
        base = self.base_path
        target = (base / repo_id).resolve()
        try:
            target.relative_to(base.resolve())
        except ValueError:
            raise DownloadError('invalid_params', f'repo_id 路径越界: {repo_id!r}',
                                retryable=False)
        return target

    @staticmethod
    def _normalize_revision(source: str, revision: str) -> str:
        rev = str(revision or '').strip()
        if rev:
            return rev
        return DEFAULT_HF_REVISION if source == 'huggingface' else DEFAULT_MS_REVISION

    def _ensure_model_impl(self, repo_id: str, source: str = 'modelscope',
                           files: Optional[List[str]] = None,
                           owner: Optional[str] = None,
                           progress_cb=None,
                           revision: str = '',
                           cancel_check=None) -> dict:
        if not validate_repo_id(repo_id):
            raise DownloadError('invalid_params',
                                'repo_id 非法（应形如 org/name）', retryable=False)
        source = str(source or 'modelscope').strip().lower()
        if source not in ('modelscope', 'huggingface'):
            raise DownloadError('invalid_params', 'source 只支持 modelscope / huggingface',
                                retryable=False)
        files = [str(f).strip() for f in (files or ['*']) if str(f).strip()] or ['*']
        if not validate_file_patterns(files):
            raise DownloadError('invalid_params', 'files 包含非法路径模式',
                                retryable=False)
        revision = self._normalize_revision(source, revision)

        from app.data.toml_schemas import ScriptModel
        model = ScriptModel(source=source, repo_id=repo_id,
                            files=files, revision=revision)
        started = time.time()
        with _repo_lock(repo_id), _DOWNLOAD_SEMAPHORE:
            if is_model_migration_active():
                raise DownloadError('network', '模型目录迁移进行中，请稍后重试',
                                    retryable=True)
            if cancel_check and cancel_check():
                raise DownloadCancelled()
            target_files = self._merge_files(
                self._manifest_files(repo_id), model.files)
            dest = self._model_dir(repo_id)
            cached = self._is_downloaded(model, files=target_files)
            if cached:
                self._emit_progress(f"模型 {repo_id} 已存在，跳过")
                self._update_manifest(
                    repo_id, str(dest), model.source, files=target_files,
                    owner=owner, revision=revision, root=str(self.base_path),
                    complete=True)
                return {
                    'repo_id': repo_id, 'path': str(dest), 'files': target_files,
                    'revision': revision, 'source': source,
                    'bytes': _dir_size(dest),
                    'elapsed': round(time.time() - started, 1), 'cached': True,
                }

            dest.mkdir(parents=True, exist_ok=True)
            _write_model_marker(dest, repo_id, model.source, revision)
            # 任务开始即登记 owner 并标记未完成，避免下载过程中被资源清理误删，
            # 也避免中断后把半截目录误判为完整缓存
            self._update_manifest(
                repo_id, str(dest), model.source, files=target_files,
                owner=owner, revision=revision, root=str(self.base_path),
                complete=False)
            if cancel_check and cancel_check():
                raise DownloadCancelled()

            try:
                self.record_model_root(self.base_path)
            except Exception:
                pass
            self._emit_progress(f"开始下载模型 {repo_id} ...")
            if source == 'huggingface':
                dl = HuggingFaceDownloader()
            else:
                dl = ModelScopeDownloader()

            def _on_progress(event: dict):
                event = dict(event)
                event.setdefault('repo_id', repo_id)
                event.setdefault('source', source)
                event.setdefault('revision', revision)
                if progress_cb is not None:
                    try:
                        progress_cb(event)
                    except Exception:
                        pass
                elif event.get('file'):
                    self._emit_progress(
                        f"模型 {repo_id} {event.get('files_done', 0)}/"
                        f"{event.get('files_total', 0)} ({event.get('file')})")

            try:
                meta = dl.download(
                    model=model, dest_dir=dest, progress_cb=_on_progress,
                    cancel_check=cancel_check or (lambda: self._cancelled),
                )
            except BaseException:
                self._update_manifest(
                    repo_id, str(dest), model.source, files=target_files,
                    owner=owner, revision=revision, root=str(self.base_path),
                    complete=False)
                raise
            self._update_manifest(
                repo_id, str(dest), model.source, files=target_files,
                owner=owner, revision=revision, root=str(self.base_path),
                files_meta=meta.get('files_meta'),
                total_bytes=meta.get('bytes'), complete=True)
            self._emit_progress(f"模型 {repo_id} 下载完成")
            return {
                'repo_id': repo_id,
                'path': str(dest),
                'files': target_files,
                'revision': revision,
                'source': source,
                'bytes': _dir_size(dest),
                'elapsed': round(time.time() - started, 1),
                'cached': False,
            }

    def ensure_model(self, repo_id: str, source: str = "modelscope",
                     files: Optional[List[str]] = None,
                     owner: Optional[str] = None,
                     progress_cb=None, revision: str = '',
                     cancel_check=None) -> dict:
        """确保模型已在本地；返回 {path, files, bytes, elapsed, cached}。"""
        return self._ensure_model_impl(
            repo_id, source=source, files=files, owner=owner,
            progress_cb=progress_cb, revision=revision,
            cancel_check=cancel_check)

    def _is_downloaded(self, model, files: Optional[List[str]] = None) -> bool:
        repo_id = model.repo_id
        target = files if files is not None else (model.files or ["*"])
        try:
            dest_dir = self._model_dir(repo_id)
        except DownloadError:
            return False
        manifest = self._read_manifest()
        info = manifest.get(repo_id)
        if not info:
            return False
        if str(info.get('source') or '') != str(model.source or ''):
            return False
        rev = str(getattr(model, 'revision', '') or '')
        if rev and str(info.get('revision') or '') and str(info.get('revision')) != rev:
            return False
        path_text = str(info.get('path') or '')
        if path_text and Path(path_text).resolve() != dest_dir.resolve():
            return False
        if not dest_dir.is_dir():
            return False
        if not self._entry_complete(info, dest_dir):
            return False

        rel_paths, names = self._scan_files(dest_dir)
        if not rel_paths:
            return False

        recorded_files = list(info.get('files') or [])
        if target == ["*"] and recorded_files and recorded_files != ["*"]:
            # 先按部分文件下载过，本次扩展为全部文件时必须重新补全
            return False

        if target and target != ["*"]:
            for pattern in target:
                if fnmatch.filter(rel_paths, pattern) or fnmatch.filter(names, pattern):
                    continue
                BM_LOG.warning(f"模型 {repo_id} 文件不完整（缺少 {pattern}），重新下载")
                return False
        return True

    def _entry_complete(self, info: dict, dest_dir: Path) -> bool:
        """基于 manifest files/files_meta 校验文件存在与大小/哈希。"""
        if info.get('complete') is False:
            return False
        rel_paths, names = self._scan_files(dest_dir)
        if not rel_paths:
            return False
        patterns = info.get('files') or ['*']
        if patterns != ['*']:
            for pattern in patterns:
                if not (fnmatch.filter(rel_paths, pattern) or
                        fnmatch.filter(names, pattern)):
                    return False
        files_meta = info.get('files_meta') or {}
        if isinstance(files_meta, dict):
            for rel, meta in files_meta.items():
                try:
                    text = str(rel).replace('\\', '/')
                    if text.startswith('/') or '..' in text.split('/'):
                        return False
                    target = dest_dir / Path(*text.split('/'))
                    if not target.is_file():
                        return False
                    expected_size = (meta or {}).get('size')
                    if isinstance(expected_size, int) and expected_size >= 0:
                        if target.stat().st_size != expected_size:
                            return False
                except (OSError, ValueError):
                    return False
        return True

    @staticmethod
    def _scan_files(root: Path):
        rel_paths, names = [], []
        try:
            for p in root.rglob('*'):
                if not p.is_file():
                    continue
                rel = p.relative_to(root).as_posix()
                if rel.endswith('.part') or p.name == MODEL_MARKER_NAME:
                    continue
                rel_paths.append(rel)
                names.append(p.name)
        except OSError as e:
            BM_LOG.warning(f"扫描模型目录失败: {root} ({e})")
        return rel_paths, names

    def _read_manifest(self) -> dict:
        with _MANIFEST_LOCK:
            if not self.json_path.exists():
                return {}
            try:
                with open(self.json_path, 'r', encoding='utf-8') as f:
                    return json.load(f) or {}
            except Exception:
                return {}

    def _update_manifest(self, repo_id: str, path: str, source: str,
                         files: Optional[List[str]] = None,
                         owner: Optional[str] = None,
                         revision: str = '',
                         root: str = '',
                         files_meta: Optional[dict] = None,
                         total_bytes: Optional[int] = None,
                         complete: Optional[bool] = None):
        with _MANIFEST_LOCK:
            data = self._read_manifest()
            entry = data.get(repo_id) or {}
            now = time.strftime("%Y-%m-%dT%H:%M:%S")
            # 覆盖到不同路径前，把仍存在的旧副本记为孤儿，供资源清理回收
            old_path_text = str(entry.get('path') or '')
            if old_path_text and self._norm_path(old_path_text) != self._norm_path(path):
                try:
                    old_p = Path(old_path_text)
                    old_root = (Path(str(entry.get('root')))
                                if entry.get('root') else _default_model_root())
                    if old_p.is_dir():
                        old_p.resolve().relative_to(old_root.resolve())
                        self._add_orphan_locked(repo_id, old_p, old_root)
                except Exception:
                    pass
            old_source = str(entry.get("source") or "")
            old_rev = str(entry.get("revision") or "")
            if old_source and (old_source != source or
                               (revision and old_rev and old_rev != revision)):
                # 来源/版本变化后旧文件清单失效，重新从本次下载开始登记
                entry.pop("files", None)
                entry.pop("files_meta", None)
            entry.update({
                "source": source,
                "repo_id": repo_id,
                "path": path,
                "downloaded_at": now,
            })
            if revision:
                entry["revision"] = revision
            if root:
                entry["root"] = root
            if files is not None:
                entry["files"] = self._merge_files(entry.get("files"), files)
            if files_meta:
                merged_meta = dict(entry.get("files_meta") or {})
                merged_meta.update(files_meta)
                entry["files_meta"] = merged_meta
            if isinstance(total_bytes, int):
                entry["bytes"] = total_bytes
            if complete is False:
                # 进行中/中断的半成品：清掉旧元数据，保留 owners 供 GC 保护 .part 续传
                entry["complete"] = False
                entry.pop("files_meta", None)
                entry.pop("bytes", None)
            elif complete is True:
                entry["complete"] = True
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
            try:
                if root:
                    self.record_model_root(root)
            except Exception:
                pass

    @staticmethod
    def _merge_files(previous: Optional[List[str]],
                     incoming: Optional[List[str]]) -> List[str]:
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

    def _write_manifest_atomic(self, data: dict):
        with _MANIFEST_LOCK:
            self.json_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.json_path.with_suffix('.json.tmp')
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
            os.replace(tmp, self.json_path)

    def iter_installed(self) -> dict:
        return self._read_manifest()

    def remove_manifest_entry(self, repo_id: str) -> bool:
        with _MANIFEST_LOCK:
            data = self._read_manifest()
            if repo_id in data:
                del data[repo_id]
                self._write_manifest_atomic(data)
                return True
            return False

    # --- 模型目录迁移 ---

    @staticmethod
    def _is_under_root(path: Path, root: Path) -> bool:
        try:
            Path(path).resolve().relative_to(Path(root).resolve())
            return True
        except Exception:
            return False

    @staticmethod
    def _same_volume(a: Path, b: Path) -> bool:
        try:
            if os.stat(a).st_dev == os.stat(b).st_dev:
                return True
        except OSError:
            pass
        try:
            da = os.path.splitdrive(str(Path(a).resolve()))[0].lower()
            db = os.path.splitdrive(str(Path(b).resolve()))[0].lower()
            return bool(da) and da == db
        except Exception:
            return False

    def list_managed_models(self, root: Optional[Path] = None) -> list:
        """列出清单中实际位于指定模型根目录内的已登记模型。"""
        root_path = Path(root) if root is not None else self.base_path
        try:
            root_res = root_path.resolve()
        except OSError:
            return []
        result = []
        for rid, info in self._read_manifest().items():
            if not validate_repo_id(rid):
                continue
            path_text = str((info or {}).get('path') or '')
            if not path_text:
                continue
            p = Path(path_text)
            try:
                p_res = p.resolve()
                p_res.relative_to(root_res)
            except Exception:
                continue
            if not p_res.is_dir():
                continue
            files = [f for f in p_res.rglob('*') if f.is_file()]
            result.append({
                'repo_id': rid,
                'path': str(p_res),
                'bytes': _dir_size(p_res),
                'files_count': len(files),
            })
        return sorted(result, key=lambda x: x['repo_id'])

    def _update_model_entry_root(self, repo_id: str, new_path: str,
                                 new_root: str) -> bool:
        with _MANIFEST_LOCK:
            data = self._read_manifest()
            entry = data.get(repo_id)
            if not entry:
                return False
            entry['path'] = new_path
            entry['root'] = new_root
            data[repo_id] = entry
            self._write_manifest_atomic(data)
            return True

    @staticmethod
    def _sha256_file(path: Path) -> str:
        h = hashlib.sha256()
        with open(path, 'rb') as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b''):
                h.update(chunk)
        return h.hexdigest()

    def _copy_tree_progress(self, src: Path, dst: Path, repo_id: str,
                            index: int, total_models: int,
                            done_before: int, overall_total: int,
                            progress_cb, cancel_check) -> int:
        copied = 0
        last_emit = 0.0
        files = [f for f in src.rglob('*') if f.is_file()]
        for f in files:
            if cancel_check and cancel_check():
                raise _MigrationCancelled()
            rel = f.relative_to(src)
            out = dst / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            with open(f, 'rb') as fin, open(out, 'wb') as fout:
                while True:
                    if cancel_check and cancel_check():
                        raise _MigrationCancelled()
                    chunk = fin.read(1024 * 1024)
                    if not chunk:
                        break
                    fout.write(chunk)
                    copied += len(chunk)
                    now = time.time()
                    if progress_cb and now - last_emit >= 0.15:
                        last_emit = now
                        try:
                            progress_cb({
                                'repo_id': repo_id, 'index': index,
                                'total': total_models,
                                'bytes_done': done_before + copied,
                                'bytes_total': overall_total,
                                'file': rel.as_posix(),
                            })
                        except Exception:
                            pass
            try:
                shutil.copystat(f, out)
            except OSError:
                pass
        return copied

    def _verify_migration_copy(self, src: Path, dst: Path, entry: dict):
        src_files = {p.relative_to(src).as_posix(): p
                     for p in src.rglob('*') if p.is_file()}
        dst_files = {p.relative_to(dst).as_posix(): p
                     for p in dst.rglob('*') if p.is_file()}
        if set(src_files) != set(dst_files):
            raise OSError('复制后文件列表不一致')
        for rel, p in src_files.items():
            if p.stat().st_size != dst_files[rel].stat().st_size:
                raise OSError(f'复制后文件大小不一致: {rel}')
        files_meta = (entry or {}).get('files_meta') or {}
        if isinstance(files_meta, dict):
            for rel, meta in files_meta.items():
                sha = (meta or {}).get('sha256')
                if not sha:
                    continue
                target = dst / Path(*str(rel).replace('\\', '/').split('/'))
                if not target.is_file():
                    raise OSError(f'复制后缺少文件: {rel}')
                if self._sha256_file(target).lower() != str(sha).lower():
                    raise OSError(f'复制后文件哈希校验失败: {rel}')

    @staticmethod
    def _prune_empty_model_dir(path: Path, root: Path):
        try:
            parent = path.parent
            if parent != root and parent.exists() and not any(parent.iterdir()):
                parent.rmdir()
        except Exception:
            pass

    def migrate_models_to_root(self, target_root: Path,
                               source_root: Optional[Path] = None,
                               repo_ids: Optional[list] = None,
                               progress_cb=None,
                               cancel_check=None) -> dict:
        """把 source_root 下清单登记的模型迁移到 target_root。

        返回 {ok, moved, failed, conflicts, skipped, cancelled, error, warnings}。
        整个过程需在界面模态进度窗口中调用（内部在工作线程执行）。
        """
        global _migration_active
        result = {
            'ok': False, 'moved': [], 'failed': [], 'conflicts': [],
            'skipped': [], 'cancelled': False, 'error': '', 'warnings': [],
            'target_root': str(target_root),
        }
        # 先抢迁移锁再判定下载活动，并持有下载信号量，避免确认窗口期间新下载与迁移并发写同一目录
        if not _MIGRATION_LOCK.acquire(blocking=False):
            result['error'] = '已有模型迁移任务正在进行中'
            return result
        acquired_download_slot = False
        try:
            if (get_download_service().has_active()
                    or not _DOWNLOAD_SEMAPHORE.acquire(blocking=False)):
                result['error'] = '有模型下载任务进行中，请先等待完成或取消后再切换目录'
                return result
            acquired_download_slot = True
            _migration_active = True
            src_root = Path(source_root) if source_root is not None else configured_model_root()
            dst_root = Path(target_root)
            try:
                src_root_res = src_root.resolve()
                dst_root_res = dst_root.resolve()
            except OSError as exc:
                result['error'] = f'目录路径无效: {exc}'
                return result
            if src_root_res == dst_root_res:
                result['ok'] = True
                return result
            self.record_model_root(src_root_res)
            self.record_model_root(dst_root_res)
            try:
                dst_root_res.mkdir(parents=True, exist_ok=True)
                probe = dst_root_res / '.bm_write_test'
                probe.write_text('ok', encoding='utf-8')
                probe.unlink()
            except Exception as exc:
                result['error'] = f'目标目录不可写: {exc}'
                return result

            items = self.list_managed_models(src_root_res)
            if repo_ids is not None:
                wanted = {str(x) for x in repo_ids}
                items = [item for item in items if item['repo_id'] in wanted]
            if not items:
                result['ok'] = True
                return result

            # 跨盘模型需要目标盘能容纳完整副本；同盘重命名不需要双倍空间
            cross_bytes = 0
            cross_flags = {}
            for item in items:
                same = self._same_volume(Path(item['path']), dst_root_res)
                cross_flags[item['repo_id']] = same
                if not same:
                    cross_bytes += int(item.get('bytes') or 0)
            if cross_bytes > 0:
                try:
                    free = shutil.disk_usage(dst_root_res).free
                except OSError as exc:
                    result['error'] = f'无法读取目标磁盘空间: {exc}'
                    return result
                if free < cross_bytes:
                    result['error'] = (
                        f'目标磁盘空间不足：迁移需要 {cross_bytes} 字节，'
                        f'可用 {free} 字节')
                    return result

            overall_total = sum(int(i.get('bytes') or 0) for i in items)
            done_bytes = 0
            total_models = len(items)
            for idx, item in enumerate(items, 1):
                rid = item['repo_id']
                src = Path(item['path'])
                dest = dst_root_res / rid
                if cancel_check and cancel_check():
                    result['cancelled'] = True
                    for rest in items[idx - 1:]:
                        result['skipped'].append(rest['repo_id'])
                    break
                if dest.exists():
                    result['conflicts'].append({
                        'repo_id': rid, 'source': str(src),
                        'target': str(dest),
                        'message': '目标目录已存在同名模型，未覆盖',
                    })
                    done_bytes += int(item.get('bytes') or 0)
                    continue
                try:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    entry = self._read_manifest().get(rid) or {}
                    if cross_flags.get(rid, True):
                        src.rename(dest)
                        moved_bytes = int(item.get('bytes') or 0)
                    else:
                        tmp_dest = dest.with_name(
                            dest.name + f'.migrating-{uuid.uuid4().hex[:8]}')
                        try:
                            moved_bytes = self._copy_tree_progress(
                                src, tmp_dest, rid, idx, total_models,
                                done_bytes, overall_total, progress_cb, cancel_check)
                            if cancel_check and cancel_check():
                                raise _MigrationCancelled()
                            self._verify_migration_copy(src, tmp_dest, entry)
                            os.replace(tmp_dest, dest)
                        except Exception:
                            if tmp_dest.exists():
                                shutil.rmtree(tmp_dest, ignore_errors=True)
                            raise
                    self._update_model_entry_root(rid, str(dest), str(dst_root_res))
                    if src.exists():
                        try:
                            shutil.rmtree(src)
                        except Exception as exc:
                            result['warnings'].append(
                                f'旧目录清理失败 {src}: {exc}')
                            try:
                                self.record_orphan_model(rid, src, src_root_res)
                            except Exception:
                                pass
                    self._prune_empty_model_dir(src, src_root_res)
                    done_bytes += moved_bytes
                    result['moved'].append({
                        'repo_id': rid, 'source': str(src),
                        'target': str(dest), 'bytes': moved_bytes,
                    })
                    if progress_cb:
                        try:
                            progress_cb({
                                'repo_id': rid, 'index': idx,
                                'total': total_models,
                                'bytes_done': done_bytes,
                                'bytes_total': overall_total,
                                'file': '',
                            })
                        except Exception:
                            pass
                except _MigrationCancelled:
                    result['cancelled'] = True
                    for rest in items[idx - 1:]:
                        result['skipped'].append(rest['repo_id'])
                    break
                except Exception as exc:
                    result['failed'].append({
                        'repo_id': rid, 'source': str(src),
                        'target': str(dest), 'error': str(exc),
                    })
                    done_bytes += int(item.get('bytes') or 0)
                    if progress_cb:
                        try:
                            progress_cb({
                                'repo_id': rid, 'index': idx,
                                'total': total_models,
                                'bytes_done': done_bytes,
                                'bytes_total': overall_total,
                                'file': '',
                            })
                        except Exception:
                            pass
            result['ok'] = (not result['failed'] and not result['conflicts']
                            and not result['cancelled'])
            return result
        finally:
            if acquired_download_slot:
                _DOWNLOAD_SEMAPHORE.release()
            _migration_active = False
            _MIGRATION_LOCK.release()

    def _emit_progress(self, msg: str):
        self.model_progress.emit({'status': True, 'msg': msg})
