"""
Copyright (c) 2026 綦恒智
Email: bmscriptsbox@163.com
SPDX-License-Identifier: MIT
SPDX-License-Identifier: LicenseRef-Commons-Clause
"""
import fnmatch
from pathlib import Path
from urllib.parse import quote

import requests

from app.utils import BM_LOG
from .http_transfer import (DownloadError, download_file_list)


class ModelScopeDownloader:
    """ModelScope 模型下载器 — 保留 modelscope.cn 源，支持 Range 断点续传"""

    def __init__(self):
        self.api_base = "https://modelscope.cn"
        self.session = requests.Session()
        self.session.trust_env = True

    def download(self, model, dest_dir: Path,
                 progress_cb, cancel_check,
                 progress_emitter=None) -> dict:
        revision = (getattr(model, 'revision', '') or 'master').strip() or 'master'
        BM_LOG.info(f"[MS] 列出 {model.repo_id} 文件列表 (revision={revision}) ...")
        files = self._list_files(model.repo_id, revision)

        file_meta = {}
        if files:
            target_entries = self._filter_files(files, model.files)
            for entry in target_entries:
                fpath = entry.get('Path') or entry.get('path') or ''
                if not fpath:
                    continue
                size = entry.get('Size', entry.get('size'))
                sha = entry.get('Sha256', entry.get('sha256'))
                file_meta[fpath] = {
                    'size': int(size) if isinstance(size, (int, float)) else None,
                    'sha256': str(sha) if sha else None,
                }
            target_files = list(file_meta.keys())
        else:
            # 列表为空但用户指定了精确文件名 → 直接尝试下载
            BM_LOG.warning("[MS] 文件列表为空，尝试按文件名直接下载")
            exact = [f for f in model.files
                     if not set(f) & {'*', '?', '[', ']'}]
            target_files = [str(f) for f in exact] or []
            for path in target_files:
                file_meta[path] = {'size': None, 'sha256': None}

        if not target_files:
            raise DownloadError('not_found',
                                f'模型 {model.repo_id} 没有匹配的文件',
                                retryable=False)
        BM_LOG.info(f"[MS] 需要下载 {len(target_files)} 个文件")

        return download_file_list(
            source='modelscope', endpoint=self.api_base, repo_id=model.repo_id,
            revision=revision, target_files=target_files, file_meta=file_meta,
            dest_dir=Path(dest_dir), progress_cb=progress_cb,
            cancel_check=cancel_check,
            url_builder=lambda fpath: (
                f"{self.api_base}/models/{model.repo_id}/resolve/"
                f"{quote(revision, safe='')}/{quote(fpath, safe='/')}"),
        )

    def _list_files(self, repo_id: str, revision: str = 'master') -> list:
        """调用 ModelScope API 获取文件列表"""
        url = (f"{self.api_base}/api/v1/models/{repo_id}/repo/files"
               f"?Recursive=true&Revision={quote(revision, safe='')}")
        try:
            resp = self.session.get(url, timeout=15)
            resp.raise_for_status()
            data = resp.json()
            BM_LOG.debug(f"[MS] API 响应: {str(data)[:500]}")
            if data.get('Success'):
                files = data.get('Data', {}).get('Files', [])
                if isinstance(files, list):
                    return files
            return []
        except Exception as e:
            BM_LOG.error(f"[MS] 获取文件列表失败: {e}")
            raise DownloadError('network', f'获取 ModelScope 文件列表失败: {e}',
                                retryable=True) from e

    def _filter_files(self, files: list, patterns: list) -> list:
        if patterns == ["*"]:
            return [f for f in files if f.get('Type') == 'blob']
        result = []
        for f in files:
            if f.get('Type') != 'blob':
                continue
            fpath = f.get('Path', '')
            for p in patterns:
                if fnmatch.fnmatch(fpath, p):
                    result.append(f)
                    break
        return result
