"""
Copyright (c) 2026 綦恒智
Email: bmscriptsbox@163.com
SPDX-License-Identifier: MIT
SPDX-License-Identifier: LicenseRef-Commons-Clause
"""
import concurrent.futures
import time
from typing import Dict, List

from app.data import ProjectGlobal

CACHE_TTL = 120  # 2 分钟
DEAD_TTL = 600   # 预检失败源短时拉黑 10 分钟
_sorted_prefixes: List[str] = None
_cache_time: float = 0
_dead_sources: Dict[str, float] = {}   # host -> 拉黑到期时间戳


def _host_of(url: str) -> str:
    from urllib.parse import urlparse
    return (urlparse(str(url or '')).netloc or '').lower()


def clear_dead_sources():
    """清空坏源拉黑表（测试或用户主动重试时使用）"""
    _dead_sources.clear()


def _mark_dead(url: str):
    host = _host_of(url)
    if host:
        _dead_sources[host] = time.time() + DEAD_TTL


def _is_dead(url: str) -> bool:
    return _host_of(url) in _dead_sources


def get_sorted_proxies(target_url: str) -> List[str]:
    """
    对 GitHub 代理 URL 并行测速，按速度降序返回，2 分钟缓存

    缓存的是代理前缀的排序顺序，不依赖 target_url，
    因此不同 URL 可复用同一份测速结果。

    Args:
        target_url: 需要下载的原始 GitHub URL

    Returns:
        按速度降序排列的代理 URL 列表
    """
    global _sorted_prefixes, _cache_time

    now = time.time()
    if _sorted_prefixes and now - _cache_time < CACHE_TTL:
        return [_build_proxy_url(p, target_url) for p in _sorted_prefixes]

    prefixes = ProjectGlobal.PROXIES
    if len(prefixes) <= 1:
        _sorted_prefixes = list(prefixes)
        _cache_time = now
        return [_build_proxy_url(p, target_url) for p in prefixes]

    # 构建 (代理前缀 → 完整测速 URL) 映射
    proxy_map: Dict[str, str] = {p: _build_proxy_url(p, target_url) for p in prefixes}
    sorted_urls = _probe_urls(list(proxy_map.values()))

    # 从测速结果反推代理前缀的排序
    url_to_prefix: Dict[str, str] = {v: k for k, v in proxy_map.items()}
    _sorted_prefixes = []
    seen = set()
    for url in sorted_urls:
        prefix = url_to_prefix.get(url)
        if prefix and prefix not in seen:
            _sorted_prefixes.append(prefix)
            seen.add(prefix)
    # 未测到的放末尾
    for p in prefixes:
        if p not in seen:
            _sorted_prefixes.append(p)

    _cache_time = now
    return [_build_proxy_url(p, target_url) for p in _sorted_prefixes]


def _build_proxy_url(prefix: str, target_url: str) -> str:
    return f"{prefix.rstrip('/')}/{target_url}"


def _probe_urls(urls: List[str]) -> List[str]:
    """并行测速多个 URL，按速度降序排列"""
    PROBE_BYTES = 256 * 1024
    FAST_ENOUGH = 100 * 1024
    PROBE_TIMEOUT = 6

    probe_headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36',
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
        'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
        'Accept-Encoding': 'identity',
    }

    import requests

    def _probe_one(url):
        try:
            start = time.time()
            downloaded = 0
            with requests.get(url, headers=probe_headers, stream=True, timeout=(3, 5)) as r:
                r.raise_for_status()
                for chunk in r.iter_content(128 * 1024):
                    if chunk:
                        downloaded += len(chunk)
                    if downloaded >= PROBE_BYTES:
                        break
            elapsed = time.time() - start
            if elapsed <= 0 or downloaded <= 0:
                return None
            return (downloaded / elapsed, url)
        except Exception:
            return None

    pool = concurrent.futures.ThreadPoolExecutor(max_workers=len(urls))
    futures = {pool.submit(_probe_one, u): u for u in urls}
    results = []
    try:
        for f in concurrent.futures.as_completed(futures, timeout=PROBE_TIMEOUT):
            r = f.result()
            if r:
                results.append(r)
                speed_bps, url = r
                if speed_bps >= FAST_ENOUGH:
                    for ff in futures:
                        ff.cancel()
                    break
    except concurrent.futures.TimeoutError:
        pass
    pool.shutdown(wait=False)

    if not results:
        return urls

    results.sort(key=lambda x: x[0], reverse=True)
    sorted_urls = [url for _, url in results]
    probed_set = set(sorted_urls)
    sorted_urls.extend(u for u in urls if u not in probed_set)
    return sorted_urls


def merge_default_proxies(configured: List[str]) -> List[str]:
    """合并用户代理配置与默认代理：保留用户顺序，补入缺失项，不删除用户项。

    比较时忽略尾部斜杠与大小写差异，避免同一代理因写法不同被重复追加。
    """
    merged = [str(p).strip() for p in (configured or []) if str(p).strip()]
    seen = {p.rstrip('/').lower() for p in merged}
    for default in ProjectGlobal.PROXIES:
        key = default.rstrip('/').lower()
        if key not in seen:
            merged.append(default)
            seen.add(key)
    return merged


def probe_and_sort_sources(urls: List[str], direct_url: str = None,
                           direct_min_speed: float = 100 * 1024) -> List[str]:
    """先验 Range(206) 再按实测速度降序排列候选源。

    一次 Range 请求同时完成「可用性预检」与「测速排序」：剔除失效或不
    支持 Range 的镜像，避免 MUDL 在多源并行时把分段浪费在坏源上。
    全部预检失败时原样返回，防止预检误判导致原本可下的链接被全部剔除。

    direct_url 达标时只返回直连：用户开着全局/TUN 代理时，直连本身就走
    梯子，再掺国内代理会绕道节点、反而更容易失败；只有直连不可用或过慢
    时才交给代理源。
    """
    import requests

    PROBE_BYTES = 64 * 1024
    PROBE_TIMEOUT = 5
    headers = {
        'Range': f'bytes=0-{PROBE_BYTES - 1}',
        'User-Agent': ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
                       'AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36'),
        'Accept-Encoding': 'identity',
    }

    def _probe(url):
        try:
            start = time.perf_counter()
            downloaded = 0
            with requests.get(url, headers=headers, stream=True,
                              timeout=(3, PROBE_TIMEOUT)) as r:
                # 200：目标文件小于探测范围或源忽略 Range，只要有数据就仍可用；
                # 只有明确错误码才判定为坏源
                if r.status_code not in (200, 206):
                    return (None, url)
                for chunk in r.iter_content(16 * 1024):
                    if chunk:
                        downloaded += len(chunk)
                    if downloaded >= PROBE_BYTES:
                        break
            elapsed = time.perf_counter() - start
            if downloaded <= 0 or elapsed <= 0:
                return (None, url)
            return (downloaded / elapsed, url)
        except Exception:
            return (None, url)

    if not urls:
        return []
    # 跳过短时拉黑的坏源；直连始终保留（用户网络可能随时恢复，且是最终兜底）
    now = time.time()
    for host, deadline in list(_dead_sources.items()):
        if now >= deadline:
            _dead_sources.pop(host, None)
    alive = [u for u in urls if u == direct_url or not _is_dead(u)]
    if not alive:
        # 全部被拉黑时忽略拉黑重探，避免永久无源可用
        clear_dead_sources()
        alive = list(urls)

    with concurrent.futures.ThreadPoolExecutor(
            max_workers=min(len(alive), 16)) as pool:
        probed = list(pool.map(_probe, alive))

    results = []
    for speed, url in probed:
        if speed is None:
            if url != direct_url:
                _mark_dead(url)
        else:
            results.append((speed, url))

    if not results:
        return alive
    results.sort(key=lambda x: x[0], reverse=True)
    if direct_url:
        for speed, url in results:
            if url == direct_url:
                if speed >= direct_min_speed:
                    return [direct_url]
                break
    return [url for _, url in results]
