"""
Copyright (c) 2026 綦恒智
Email: bmscriptsbox@163.com
SPDX-License-Identifier: MIT
SPDX-License-Identifier: LicenseRef-Commons-Clause

脚本卡片搜索用的拼音索引：支持中文原名、全拼、首字母和拼音子串。

blob 结果落盘缓存（BmCache/pinyin_blobs.json）：命中后完全不加载 pypinyin，
避免其词典（约 45MB 常驻）拖累启动与内存。
"""
import json
import threading
import unicodedata
from typing import Dict

import perf_trace
from app.utils import BM_LOG, BmTools

lazy_pinyin = pinyin = Style = None
HAS_PYPINYIN = None  # None=未探测；True/False=已探测

# blob 生成规则变化时递增，使旧缓存整体失效
_CACHE_VERSION = 1


def _cache_path():
    try:
        return BmTools.get_root_path() / 'BmCache' / 'pinyin_blobs.json'
    except Exception:
        return None


def _ensure_pypinyin():
    """首次用到拼音转换才加载 pypinyin（惰性，导入耗时数百毫秒）"""
    global lazy_pinyin, pinyin, Style, HAS_PYPINYIN
    if HAS_PYPINYIN is not None:
        return HAS_PYPINYIN
    try:
        from pypinyin import lazy_pinyin as _lazy, pinyin as _pin, Style as _style
        lazy_pinyin, pinyin, Style = _lazy, _pin, _style
        HAS_PYPINYIN = True
        perf_trace.mark_once(
            'pinyin:pypinyin-loaded', '~45MB phrases dict now resident')
    except Exception as exc:
        HAS_PYPINYIN = False
        BM_LOG.warning(f"pypinyin 不可用，搜索仅支持原名匹配: {exc}")
    return HAS_PYPINYIN


def normalize(text) -> str:
    """统一大小写/全半角并去掉所有空白，便于拼音与原名混排匹配"""
    if not text:
        return ""
    text = unicodedata.normalize("NFKC", str(text)).lower()
    return "".join(text.split())


def _join(items) -> str:
    return "".join(item for item in items if item)


class _DiskStore:
    """name -> blob 的磁盘缓存；多线程读写，惰性加载，防抖落盘"""

    def __init__(self):
        self._lock = threading.Lock()
        self._data = None
        self._dirty = False
        self._save_timer = None

    def _load(self) -> Dict[str, str]:
        if self._data is not None:
            return self._data
        data: Dict[str, str] = {}
        path = _cache_path()
        if path is not None and path.is_file():
            try:
                raw = json.loads(path.read_text(encoding='utf-8'))
                if raw.get('v') == _CACHE_VERSION:
                    entries = raw.get('blobs')
                    if isinstance(entries, dict):
                        data = {str(k): str(v) for k, v in entries.items()}
            except Exception as exc:
                BM_LOG.warning(f"拼音缓存读取失败（将重建）: {exc}")
        self._data = data
        return data

    def get(self, name: str):
        with self._lock:
            return self._load().get(name)

    def put(self, name: str, blob: str):
        with self._lock:
            data = self._load()
            if name in data:
                return
            data[name] = blob
            self._dirty = True
            self._schedule_save()

    def _schedule_save(self):
        if self._save_timer is not None:
            self._save_timer.cancel()
        timer = threading.Timer(3.0, self._save)
        timer.daemon = True
        self._save_timer = timer
        timer.start()

    def _save(self):
        with self._lock:
            if not self._dirty or self._data is None:
                return
            path = _cache_path()
            if path is None:
                return
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_suffix('.tmp')
                tmp.write_text(
                    json.dumps({'v': _CACHE_VERSION, 'blobs': self._data},
                               ensure_ascii=False),
                    encoding='utf-8')
                tmp.replace(path)
                self._dirty = False
            except Exception as exc:
                BM_LOG.warning(f"拼音缓存写入失败: {exc}")


_DISK = _DiskStore()


class PinyinSearchIndex:
    """按脚本名缓存搜索文本，避免每次输入重复做拼音转换"""

    def __init__(self, max_cache: int = 4096):
        self._cache: Dict[str, str] = {}
        self._max_cache = max_cache

    def blob(self, name: str) -> str:
        name = str(name or "")
        cached = self._cache.get(name)
        if cached is not None:
            return cached
        blob = _DISK.get(name)
        if blob is None:
            blob = self._build_blob(name)
            # pypinyin 未加载时得到的是降级 blob（仅原名），不落盘以免污染缓存
            if HAS_PYPINYIN:
                _DISK.put(name, blob)
        if len(self._cache) >= self._max_cache:
            self._cache.clear()
        self._cache[name] = blob
        return blob

    def matches(self, name: str, query: str) -> bool:
        query = normalize(query)
        if not query:
            return True
        return query in self.blob(name)

    def clear(self):
        self._cache.clear()

    @staticmethod
    def _build_blob(name: str) -> str:
        parts = [normalize(name)]
        if not name or not _ensure_pypinyin():
            return parts[0]

        try:
            defaults = lazy_pinyin(name, errors="default")
            full_default = normalize(_join(defaults))
            initials_default = normalize(
                "".join(token[0] for token in defaults if token))

            # 多音字：把每个字的全部读音都放进搜索文本（best-effort）
            heteronyms = pinyin(
                name, style=Style.NORMAL, heteronym=True, errors="default")
            full_all = normalize(_join("".join(group) for group in heteronyms))
            initials_all = normalize(
                "".join("".join(token[0] for token in group if token)
                        for group in heteronyms))

            parts.extend([full_default, initials_default, full_all, initials_all])
        except Exception:
            pass

        # 去重并保持顺序，原名为空时 blobs 也为空
        seen = set()
        result = []
        for part in parts:
            if part and part not in seen:
                seen.add(part)
                result.append(part)
        return "\n".join(result)
