"""
Copyright (c) 2026 綦恒智
Email: bmscriptsbox@163.com
SPDX-License-Identifier: MIT
SPDX-License-Identifier: LicenseRef-Commons-Clause

模型下载公共工具：repo_id/相对路径安全校验、可断点续传的 HTTP 文件传输。
"""
import hashlib
import os
import re
import shutil
import time
from pathlib import Path, PurePosixPath

import requests

from app.utils import BM_LOG


class DownloadCancelled(Exception):
    """用户取消下载；保留 .part 供之后续传。"""


class DownloadError(Exception):
    """下载失败；kind 用于 HTTP/任务错误分类。"""

    def __init__(self, kind: str, message: str, retryable: bool = True):
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.retryable = bool(retryable)


REPO_ID_RE = re.compile(r'^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$')
DISK_SAFETY_MARGIN_BYTES = 5 * 1024 ** 3


def validate_repo_id(repo_id: str) -> bool:
    if not isinstance(repo_id, str):
        return False
    parts = repo_id.strip().split('/')
    if len(parts) != 2 or any(p in ('.', '..') for p in parts):
        return False
    return all(re.fullmatch(r'[A-Za-z0-9_.-]+', p) for p in parts)


def validate_file_pattern(pattern: str) -> bool:
    """校验 files 模式：仅允许相对路径 glob，拒绝绝对路径/盘符/上级目录。"""
    if not isinstance(pattern, str) or not pattern.strip():
        return False
    text = pattern.strip().replace('\\', '/')
    if text.startswith('/') or re.match(r'^[A-Za-z]:', text):
        return False
    path = PurePosixPath(text)
    if any(part == '..' for part in path.parts):
        return False
    return True


def validate_file_patterns(files) -> bool:
    if not isinstance(files, list) or not files:
        return False
    return all(validate_file_pattern(str(f)) for f in files)


def safe_join(base: Path, relative: str) -> Path:
    """把远端返回的相对文件路径安全拼到目标目录下，越界直接拒绝。"""
    text = str(relative or '').replace('\\', '/')
    if not text or text.startswith('/') or re.match(r'^[A-Za-z]:', text):
        raise DownloadError('invalid_params', f'非法的模型文件路径: {relative!r}',
                            retryable=False)
    rel = PurePosixPath(text)
    if any(part == '..' for part in rel.parts):
        raise DownloadError('invalid_params', f'非法的模型文件路径: {relative!r}',
                            retryable=False)
    base_res = Path(base).resolve()
    target = (base_res / Path(*rel.parts)).resolve()
    try:
        target.relative_to(base_res)
    except ValueError:
        raise DownloadError('invalid_params', f'模型文件路径越界: {relative!r}',
                            retryable=False)
    return target


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def part_path_for(dest: Path) -> Path:
    return dest.with_name(dest.name + '.part')


def download_file_resumable(session: requests.Session, url: str, dest: Path,
                            progress_cb=None, cancel_check=None,
                            expected_size: int = None,
                            expected_sha256: str = None,
                            max_retries: int = 3,
                            chunk_size: int = 256 * 1024) -> dict:
    """带 .part 断点续传（HTTP Range）+ 大小/哈希校验的文件下载。

    progress_cb(done_bytes, total_bytes_or_None) 按节流回调。
    cancel_check() 返回 True 时抛 DownloadCancelled，保留 .part。
    """
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = part_path_for(dest)
    base_headers = {
        'User-Agent': ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
                       'AppleWebKit/537.36 (KHTML, like Gecko) '
                       'Chrome/120.0.0.0 Safari/537.36'),
        'Accept-Encoding': 'identity',
    }

    last_error = None
    for attempt in range(max(1, max_retries)):
        if cancel_check and cancel_check():
            raise DownloadCancelled()
        offset = part.stat().st_size if part.is_file() else 0
        if expected_size and offset > expected_size:
            try:
                part.unlink()
            except OSError:
                pass
            offset = 0
        if expected_size and offset == expected_size and expected_size > 0:
            if expected_sha256 and _sha256_file(part).lower() != expected_sha256.lower():
                BM_LOG.warning(f'.part 哈希不匹配，删除后重新下载: {dest}')
                try:
                    part.unlink()
                except OSError:
                    pass
                offset = 0
            else:
                os.replace(part, dest)
                return {'path': str(dest), 'size': expected_size}

        headers = dict(base_headers)
        if offset > 0:
            headers['Range'] = f'bytes={offset}-'
        try:
            with session.get(url, headers=headers, stream=True, timeout=(15, 60)) as resp:
                if resp.status_code == 416 and offset > 0:
                    # 服务端认为范围已越界：.part 可能已完整但大小未知，重头校验
                    try:
                        part.unlink()
                    except OSError:
                        pass
                    offset = 0
                    raise DownloadError('network', '续传范围无效，将重新下载',
                                        retryable=True)
                if resp.status_code >= 400:
                    raise DownloadError(
                        'network',
                        f'HTTP {resp.status_code} 下载失败: {url}',
                        retryable=resp.status_code in (408, 429, 500, 502, 503, 504))
                if offset > 0 and resp.status_code != 206:
                    # 服务端不支持 Range 或忽略范围：只能从头下载
                    BM_LOG.warning(f'服务端不支持断点续传，从头下载: {url}')
                    offset = 0
                    mode = 'wb'
                else:
                    mode = 'ab' if offset > 0 else 'wb'

                total = expected_size
                content_range = resp.headers.get('Content-Range') or ''
                if '/' in content_range:
                    tail = content_range.rsplit('/', 1)[-1].strip()
                    if tail.isdigit():
                        total = int(tail)
                if total is None:
                    length = resp.headers.get('Content-Length')
                    if length and length.isdigit():
                        total = offset + int(length)

                last_emit = 0.0
                with open(part, mode) as f:
                    for chunk in resp.iter_content(chunk_size=chunk_size):
                        if cancel_check and cancel_check():
                            raise DownloadCancelled()
                        if not chunk:
                            continue
                        f.write(chunk)
                        offset += len(chunk)
                        now = time.time()
                        if progress_cb and (now - last_emit >= 0.3):
                            last_emit = now
                            try:
                                progress_cb(offset, total)
                            except Exception:
                                pass
                    f.flush()

                final_size = part.stat().st_size
                if total is not None and final_size != total:
                    raise DownloadError(
                        'verify_failed',
                        f'文件大小不一致: {dest.name} 期望 {total} 实际 {final_size}',
                        retryable=True)
                if expected_size is not None and final_size != expected_size:
                    raise DownloadError(
                        'verify_failed',
                        f'文件大小不一致: {dest.name} 期望 {expected_size} 实际 {final_size}',
                        retryable=True)
                if expected_sha256:
                    actual = _sha256_file(part)
                    if actual.lower() != str(expected_sha256).lower():
                        try:
                            part.unlink()
                        except OSError:
                            pass
                        raise DownloadError(
                            'verify_failed',
                            f'文件哈希校验失败: {dest.name}',
                            retryable=True)
                if progress_cb:
                    try:
                        progress_cb(final_size, total if total is not None else final_size)
                    except Exception:
                        pass
                os.replace(part, dest)
                return {'path': str(dest), 'size': final_size}
        except DownloadCancelled:
            raise
        except DownloadError as exc:
            last_error = exc
            if not exc.retryable:
                raise
            if attempt < max_retries - 1:
                time.sleep(min(2 * (attempt + 1), 5))
                continue
            raise
        except Exception as exc:
            last_error = DownloadError('network', f'下载失败: {exc}', retryable=True)
            if cancel_check and cancel_check():
                raise DownloadCancelled()
            if attempt < max_retries - 1:
                time.sleep(min(2 * (attempt + 1), 5))
                continue
            raise last_error
    raise last_error or DownloadError('network', '下载失败', retryable=True)

def make_session() -> requests.Session:
    session = requests.Session()
    session.trust_env = True   # 沿用系统代理设置
    return session


def download_file_list(source: str, endpoint: str, repo_id: str,
                       revision: str, target_files: list, file_meta: dict,
                       dest_dir: Path, progress_cb, cancel_check,
                       url_builder) -> dict:
    """公共文件循环：安全拼接路径、逐文件续传、累计字节进度。

    progress_cb 接收统一事件字典（file / file_done / file_total /
    files_done / files_total / bytes_done / bytes_total / source / endpoint）。
    """
    known_total = 0
    all_sizes_known = True
    for fname in target_files:
        size = (file_meta.get(fname) or {}).get('size')
        if isinstance(size, int) and size >= 0:
            known_total += size
        else:
            all_sizes_known = False
    total_files = len(target_files)
    completed_bytes = 0
    result_meta = {}
    session = make_session()

    # 磁盘预检：按待下增量估算（含已有 .part 占用），不足时直接拒绝
    try:
        existing_bytes = 0
        for fname in target_files:
            dest = safe_join(dest_dir, fname)
            part = part_path_for(dest)
            if dest.is_file():
                existing_bytes += dest.stat().st_size
            if part.is_file():
                existing_bytes += part.stat().st_size
        free_bytes = shutil.disk_usage(dest_dir).free
        if all_sizes_known and known_total > 0:
            increment = max(0, known_total - existing_bytes)
            required = int(increment * 1.1) + DISK_SAFETY_MARGIN_BYTES
        else:
            required = DISK_SAFETY_MARGIN_BYTES
        if free_bytes < required:
            raise DownloadError(
                'no_space',
                f'磁盘剩余空间不足：需要约 {required} 字节，可用 {free_bytes} 字节',
                retryable=False)
    except DownloadError:
        raise
    except OSError as exc:
        BM_LOG.warning(f"模型目录磁盘空间检查失败: {exc}")

    for index, fname in enumerate(target_files, 1):
        if cancel_check and cancel_check():
            raise DownloadCancelled()
        dest = safe_join(dest_dir, fname)
        meta = file_meta.get(fname) or {}
        expected_size = meta.get('size')
        expected_sha = meta.get('sha256')
        # 已完整落盘的文件直接跳过（补下其他文件/通配符扩展时避免重下 30GB 权重）
        if (dest.is_file() and isinstance(expected_size, int)
                and expected_size >= 0
                and dest.stat().st_size == expected_size):
            completed_bytes += expected_size
            result_meta[fname] = {'size': expected_size, 'sha256': expected_sha}
            if progress_cb:
                try:
                    progress_cb({
                        'file': fname, 'file_done': expected_size,
                        'file_total': expected_size,
                        'files_done': index, 'files_total': total_files,
                        'bytes_done': completed_bytes,
                        'bytes_total': known_total if all_sizes_known else None,
                        'source': source, 'endpoint': endpoint,
                    })
                except Exception:
                    pass
            continue

        def _on_file_progress(done, total, _fname=fname, _idx=index):
            if not progress_cb:
                return
            event = {
                'file': _fname,
                'file_done': int(done or 0),
                'file_total': int(total) if isinstance(total, (int, float)) else None,
                'files_done': _idx - 1,
                'files_total': total_files,
                'bytes_done': completed_bytes + int(done or 0),
                'bytes_total': known_total if all_sizes_known else None,
                'source': source,
                'endpoint': endpoint,
            }
            try:
                progress_cb(event)
            except Exception:
                pass

        try:
            info = download_file_resumable(
                session, url_builder(fname), dest,
                progress_cb=_on_file_progress, cancel_check=cancel_check,
                expected_size=expected_size if isinstance(expected_size, int) else None,
                expected_sha256=expected_sha,
            )
        except DownloadCancelled:
            raise
        except DownloadError as exc:
            if exc.kind == 'network':
                exc.message = f'{fname}: {exc.message}'
            raise
        except Exception as exc:
            raise DownloadError('network', f'{fname}: {exc}', retryable=True)

        completed_bytes += int(info.get('size') or 0)
        result_meta[fname] = {
            'size': int(info.get('size') or 0),
            'sha256': expected_sha,
        }
        if progress_cb:
            try:
                progress_cb({
                    'file': fname, 'file_done': int(info.get('size') or 0),
                    'file_total': int(info.get('size') or 0),
                    'files_done': index, 'files_total': total_files,
                    'bytes_done': completed_bytes,
                    'bytes_total': known_total if all_sizes_known else None,
                    'source': source, 'endpoint': endpoint,
                })
            except Exception:
                pass

    return {'files_meta': result_meta, 'file_count': total_files,
            'bytes': completed_bytes, 'source': source,
            'revision': revision, 'endpoint': endpoint}
