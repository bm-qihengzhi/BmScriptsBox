"""
Copyright (c) 2026 綦恒智
Email: bmscriptsbox@163.com
SPDX-License-Identifier: MIT
SPDX-License-Identifier: LicenseRef-Commons-Clause
"""
import fnmatch
import os
from pathlib import Path
from urllib.parse import quote

from app.utils import BM_LOG
from .http_transfer import (DownloadError, download_file_list)


class HuggingFaceDownloader:
    """HuggingFace 模型下载器 — 保留镜像端点，支持 Range 断点续传与字节进度"""

    def download(self, model, dest_dir: Path,
                 progress_cb, cancel_check, progress_emitter=None) -> dict:
        # 保留国内镜像链路：显式使用 HF_ENDPOINT / hf-mirror.com，不裸连 huggingface.co
        endpoint = (os.environ.get('HF_ENDPOINT') or
                    'https://hf-mirror.com').rstrip('/')
        revision = (getattr(model, 'revision', '') or 'main').strip() or 'main'

        from huggingface_hub import HfApi

        api = HfApi(endpoint=endpoint)
        BM_LOG.info(
            f"[HF] 列出 {model.repo_id} 文件列表 "
            f"(endpoint={endpoint}, revision={revision}) ...")
        file_meta = {}
        try:
            info = api.model_info(model.repo_id, revision=revision,
                                  files_metadata=True)
            for sibling in (getattr(info, 'siblings', None) or []):
                rfilename = getattr(sibling, 'rfilename', None)
                if not rfilename:
                    continue
                size = getattr(sibling, 'size', None)
                lfs = getattr(sibling, 'lfs', None)
                sha = None
                if lfs is not None:
                    if isinstance(lfs, dict):
                        sha = lfs.get('sha256')
                        if size is None:
                            size = lfs.get('size')
                    else:
                        sha = getattr(lfs, 'sha256', None)
                        if size is None:
                            size = getattr(lfs, 'size', None)
                # 仅使用 LFS 的 sha256 做校验，blob_id 是 git sha1 不能当 sha256
                file_meta[rfilename] = {
                    'size': int(size) if isinstance(size, (int, float)) else None,
                    'sha256': str(sha) if sha else None,
                }
        except Exception as exc:
            BM_LOG.warning(f"[HF] 获取模型元数据失败，退回文件列表: {exc}")
            for name in api.list_repo_files(model.repo_id, revision=revision):
                file_meta[name] = {'size': None, 'sha256': None}

        target_files = self._filter_files(list(file_meta.keys()), model.files)
        if not target_files:
            raise DownloadError('not_found',
                                f'模型 {model.repo_id} 没有匹配的文件',
                                retryable=False)
        BM_LOG.info(f"[HF] 需要下载 {len(target_files)} 个文件 (镜像: {endpoint})")

        return download_file_list(
            source='huggingface', endpoint=endpoint, repo_id=model.repo_id,
            revision=revision, target_files=target_files, file_meta=file_meta,
            dest_dir=Path(dest_dir), progress_cb=progress_cb,
            cancel_check=cancel_check,
            url_builder=lambda fname: (
                f"{endpoint}/{model.repo_id}/resolve/{quote(revision, safe='')}/"
                f"{quote(fname, safe='/')}"),
        )

    def _filter_files(self, files: list, patterns: list) -> list:
        if patterns == ["*"]:
            return files
        result = []
        for f in files:
            for p in patterns:
                if fnmatch.fnmatch(f, p):
                    result.append(f)
                    break
        return result
