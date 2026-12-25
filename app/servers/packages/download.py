"""
Copyright (c) 2026 綦恒智
Email: bmscriptsbox@163.com
SPDX-License-Identifier: MIT
SPDX-License-Identifier: LicenseRef-Commons-Clause
"""
import json
import os
import subprocess
import time
from pathlib import Path
from urllib.parse import unquote, urlparse

from PySide6.QtCore import QObject, Signal, Slot
from xsideui import XI18N

from app.data import ProjectGlobal
from app.utils import BmError, BM_LOG
from app.utils.region import is_china
from app.utils.proxy import probe_and_sort_sources


class _SlowDownload(RuntimeError):
    """下载速度过慢触发的换源信号"""


class XDownLoad(QObject):
    """下载器 - 基于 MUDL (mudl.exe) 的多线程多源下载"""
    download_progress = Signal(dict)
    """
    格式约定：{'status':True,'msg':"xxx完成"}
    """
    download_finished = Signal(str)
    download_error = Signal(str)

    CONNECTIONS = 8
    TIMEOUT = 20
    RETRIES = 5
    MAX_SOURCES = 16
    PROGRESS_INTERVAL = 0.3
    SLOW_SPEED_THRESHOLD = 100 * 1024  # 100KB/s 以下视为慢速
    SLOW_DURATION = 10.0  # 连续慢速达 10 秒触发换源

    def __init__(self):
        super().__init__()
        self._is_china = is_china()
        self._proc = None

    @property
    def mudl_path(self) -> Path:
        """定位并校验 MUDL 可执行文件"""
        path = Path(__file__).parent / 'mudl.exe'
        if not path.exists():
            raise BmError('install.tool.missing', tool=str(path))
        return path

    @Slot(str, str)
    def start_download_task(self, url, folder):
        """
        这是子线程的真正入口。
        使用 @Slot 装饰器确保它作为一个槽函数被正确识别。
        """
        try:
            result = self.download(url, folder)
            self.download_finished.emit(result)
        except Exception as e:
            self.download_error.emit(str(e))

    def download(self, down_url: str, save_folder, cn_url: str = None,
                 output_filename: str = None) -> str:
        if not down_url:
            raise BmError('download.url.empty')

        parsed_url = urlparse(down_url)
        is_github = "github" in parsed_url.netloc.lower()

        if output_filename:
            filename = output_filename
        else:
            filename = Path(unquote(parsed_url.path)).name
        if not filename:
            raise BmError('download.url.no_filename', url=down_url)

        save_dir = Path(save_folder)
        save_dir.mkdir(parents=True, exist_ok=True)

        # 国内镜像：只要提供就永远优先（不按地区门控，兼容挂梯子场景）
        base = []
        if cn_url:
            BM_LOG.info("使用国内镜像下载地址")
            base.append(cn_url)
        proxies = self._build_proxy_urls(down_url) if is_github else []
        # 回退源剔除 cn_url：它一旦失效（证书过期/404/域名失效），
        # 不能让坏源继续留在每一轮重试里拖垮整体下载
        fallback = proxies + [down_url] if is_github else [down_url]

        if self._is_china:
            # 中国区：镜像 → GitHub代理 → 原始链接，一次跑完
            sources = base + proxies + [down_url]
            try:
                return self._run_mudl(sources, filename, save_dir, is_github,
                                      watchdog=True, direct_url=down_url)
            except (_SlowDownload, RuntimeError) as exc:
                if fallback == sources:
                    BM_LOG.warning("无国内镜像可剔除，跳过无效重试")
                    raise
                BM_LOG.info(f"国内镜像下载失败或过慢（{exc}），剔除镜像后重试")
                # 回退时禁用直连优先，让代理源有机会接管
                return self._run_mudl(fallback, filename, save_dir,
                                      is_github, watchdog=False)

        # 非中国区：同样把代理与直连一起交给预检测速，不靠地区猜测用户网络。
        # 例如开了 TUN + 规则模式时出口 IP 在境外，但 codeload 可能没走隧道；
        # 实测预检能直接挑出可用通路，无需用户自己改代理规则。
        first_sources = base + proxies + [down_url]
        try:
            return self._run_mudl(first_sources, filename, save_dir,
                                  is_github, watchdog=True,
                                  direct_url=down_url)
        except (_SlowDownload, RuntimeError):
            if not is_github:
                if not base:
                    raise
                BM_LOG.info("直连下载失败，剔除国内镜像后重试")
                return self._run_mudl([down_url], filename, save_dir,
                                      is_github, watchdog=False)
            if fallback == first_sources:
                BM_LOG.warning("无国内镜像可剔除、无代理源可切换，跳过无效重试")
                raise
            BM_LOG.info("直连下载失败或过慢，剔除国内镜像并切换 GitHub 代理源重试")
            return self._run_mudl(fallback, filename, save_dir,
                                  is_github, watchdog=False)

    def _run_mudl(self, sources: list, filename: str, save_dir: Path,
                  is_github: bool, watchdog: bool = True,
                  direct_url: str = None) -> str:
        """执行一次 MUDL 下载并返回保存路径，失败抛 RuntimeError"""
        save_path = save_dir / filename

        deduped = []
        for s in sources:
            if s not in deduped:
                deduped.append(s)
        candidates = deduped[:self.MAX_SOURCES]
        sources = probe_and_sort_sources(candidates, direct_url=direct_url)
        if sources == [direct_url] and len(candidates) > 1:
            BM_LOG.info(
                f"直连预检达标，优先直连下载（跳过 {len(candidates) - 1} 个代理源）")
        elif len(sources) < len(candidates):
            BM_LOG.info(
                f"预检剔除 {len(candidates) - len(sources)} 个不可用源，"
                f"保留 {len(sources)} 个")

        self.download_progress.emit({
            'status': True,
            'kind': 'sources',
            'sources': len(sources),
            'msg': XI18N.x_tr("Downloading from %1 sources ...").replace("%1", str(len(sources))),
        })

        cmd = [
            str(self.mudl_path),
            '-q',
            '-c', str(self.CONNECTIONS),
            '--progress', 'json',
            '-d', str(save_dir),
            '-o', filename,
            '--timeout', str(self.TIMEOUT),
            '--retries', str(self.RETRIES),
        ] + sources

        BM_LOG.debug(f"[MUDL] {' '.join(cmd[:8])} ...")
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding='utf-8',
            errors='replace',
            bufsize=1,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0,
        )
        self._proc = proc

        last_log = ""
        last_emit_time = 0.0
        slow_since = None
        done_bytes = 0  # MUDL 上报的完成字节数，用于退出码异常时的产物完整性校验
        early_done = False  # 产物已完整、主动结束进程
        try:
            for line in proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    evt = json.loads(line)
                except ValueError:
                    last_log = line[-500:]
                    BM_LOG.debug(f"[MUDL] {line}")
                    continue

                if evt.get('s') == 'dl':
                    now = time.time()
                    speed = evt.get('sp', 0)
                    downloaded = evt.get('dl', 0)
                    total = evt.get('sz', 0)

                    # 慢速看门狗：已收数据且未完成时，持续低于阈值达 SLOW_DURATION 则换源
                    if watchdog and is_github and downloaded > 0 and not (total > 0 and downloaded >= total):
                        if speed < self.SLOW_SPEED_THRESHOLD:
                            if slow_since is None:
                                slow_since = now
                            elif now - slow_since >= self.SLOW_DURATION:
                                BM_LOG.warning(
                                    f"下载速度过慢 ({speed / 1024:.0f} KB/s)，中止并切换源")
                                proc.terminate()
                                proc.wait()
                                raise _SlowDownload(
                                    f"下载速度过慢 ({speed / 1024:.0f} KB/s)，切换源")
                        else:
                            slow_since = None

                    if now - last_emit_time >= self.PROGRESS_INTERVAL:
                        self._emit_from_event(evt)
                        last_emit_time = now

                    # 字节已收满且产物大小对得上就收工：MUDL 往往在 100% 之后还要等
                    # 连接收尾（TLS 等）到 --timeout 才发 done，小文件白等十几秒
                    if (total > 0 and downloaded >= total
                            and self._artifact_complete(save_path, total)):
                        BM_LOG.info(
                            f"[MUDL] 进度已 100%（{total} 字节）且产物完整，提前结束进程")
                        done_bytes = total
                        early_done = True
                        proc.terminate()
                        break
                elif evt.get('s') == 'done':
                    done_bytes = evt.get('dl', 0) or 0
                    last_log = f"完成 {done_bytes} 字节"
                    # 产物已按上报字节数落盘：立刻结束进程，不再等 MUDL 的连接收尾超时
                    # （直连 GitHub 时一个小 zip 下完还要白等满 --timeout 才退出）
                    if self._artifact_complete(save_path, done_bytes):
                        BM_LOG.info(
                            f"[MUDL] 已收到 done 且产物完整（{done_bytes} 字节），提前结束进程")
                        early_done = True
                        proc.terminate()
                        break
        finally:
            self._proc = None

        returncode = proc.wait()

        # 我们主动结束的进程退出码没有参考价值，产物大小已在结束前校验过
        if early_done:
            self.download_finished.emit(str(save_path))
            return str(save_path)

        # 产物完整性优先于退出码：
        # MUDL 在多余连接超时/TLS 异常时会把退出码置为非 0，但目标文件其实已经完整落盘
        # （典型场景：ModelScope 上只有几百字节的 config.json / preprocessor_config.json）。
        # 只要收到 done 事件且产物大小与其一致，就按成功处理，避免把已完成的下载误判为失败。
        if returncode != 0 and self._artifact_complete(save_path, done_bytes):
            BM_LOG.warning(
                f"[MUDL] 退出码 {returncode}，但产物已完整（{done_bytes} 字节），按成功处理: {save_path}"
            )
            self.download_finished.emit(str(save_path))
            return str(save_path)

        if returncode != 0:
            error_msg = f"下载失败: {last_log or f'MUDL 退出码 {returncode}'}"
            if is_github and self._is_china:
                error_msg += (
                    "\n【检测到您处于中国区环境】\n"
                    "1. 请尝试【关闭】科学上网/加速器后重试（直连镜像站）。\n"
                    "2. 如果必须使用代理，请确保开启了【全局/TUN模式】且节点有效。"
                )
            else:
                error_msg += "\n请检查网络连接或链接是否失效。"
            raise RuntimeError(error_msg)

        if not save_path.exists() or save_path.stat().st_size == 0:
            raise BmError('download.result.missing', path=str(save_path))

        self.download_finished.emit(str(save_path))
        return str(save_path)

    def cancel(self):
        """中断当前下载进程"""
        if self._proc is not None and self._proc.poll() is None:
            try:
                self._proc.terminate()
                BM_LOG.info("已发送下载取消请求")
            except Exception as e:
                BM_LOG.warning(f"取消下载失败: {e}")

    # --- 内部辅助方法 ---

    @staticmethod
    def _build_proxy_urls(target_url: str) -> list:
        """根据代理前缀列表生成完整代理下载地址"""
        return [f"{prefix.rstrip('/')}/{target_url}" for prefix in ProjectGlobal.PROXIES]

    def _emit_from_event(self, evt: dict):
        """将 MUDL JSON 进度事件转换为前端进度文案"""
        downloaded = evt.get('dl', 0)
        total = evt.get('sz', 0)
        speed = evt.get('sp', 0)

        if total > 0:
            perc = evt.get('p', 0.0)
            msg = (XI18N.x_tr("Progress: %1% | %2 | %3 / %4")
                   .replace("%1", f"{perc:.1f}")
                   .replace("%2", self._fmt_speed(speed))
                   .replace("%3", self._fmt_size(downloaded))
                   .replace("%4", self._fmt_size(total)))
        else:
            msg = (XI18N.x_tr("Downloaded: %1 | %2")
                   .replace("%1", self._fmt_size(downloaded))
                   .replace("%2", self._fmt_speed(speed)))

        self.download_progress.emit({
            'status': True,
            'kind': 'progress',
            'p': evt.get('p', 0.0),
            'sp': speed,
            'dl': downloaded,
            'sz': total,
            'msg': msg,
        })

    @staticmethod
    def _fmt_speed(speed) -> str:
        if speed < 1024 * 1024:
            return f"{speed / 1024:.1f} KB/s"
        return f"{speed / 1024 / 1024:.1f} MB/s"

    @staticmethod
    def _fmt_size(size) -> str:
        """小文件用 KB，避免 351 字节显示成 0.0MB"""
        if size < 1024 * 1024:
            return f"{size / 1024:.1f}KB"
        return f"{size / 1024 / 1024:.1f}MB"

    @staticmethod
    def verify_sha256(path, expected: str) -> bool:
        """校验文件 sha256（十六进制、大小写不敏感）；异常一律视为不通过"""
        from app.servers.packages.integrity import sha256_file
        try:
            return sha256_file(path).lower() == (expected or '').strip().lower()
        except Exception:
            return False

    @staticmethod
    def _artifact_complete(save_path: Path, done_bytes: int) -> bool:
        """
        校验 MUDL 退出码异常时产物是否其实已完整。

        MUDL 结束前会上报 done 事件及实际写入字节数，以此为准判断产物完整性，
        避免「文件已下载完整但退出码非 0」被误判为失败。
        """
        if done_bytes <= 0:
            return False
        try:
            return save_path.is_file() and save_path.stat().st_size == done_bytes
        except OSError:
            return False