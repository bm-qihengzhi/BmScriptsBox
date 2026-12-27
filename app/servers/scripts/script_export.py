"""
Copyright (c) 2026 綦恒智
Email: bmscriptsbox@163.com
SPDX-License-Identifier: MIT
SPDX-License-Identifier: LicenseRef-Commons-Clause

本地脚本批量导出：只打包脚本本体与依赖声明，排除本机环境与状态文件。
导出包为单个 zip，内含 N 个合法的单脚本 zip，可直接被本地批量安装逐条消费。
"""
import json
import tempfile
import zipfile
from pathlib import Path

from app.utils.badge import is_local_badge

PACKAGE_FORMAT = 'bm-scripts-package'
PACKAGE_VERSION = 1
MANIFEST_NAME = 'manifest.json'

EXCLUDE_DIRS = {
    '.venv', 'node_modules', '__pycache__', '.git',
    '.pytest_cache', '.mypy_cache', '.idea', '.vscode',
}
EXCLUDE_FILES = {
    '.bm-installed.json', '.bm-source.json', '.bm-sync-manifest.json',
    '.gitignore',
}
EXCLUDE_SUFFIXES = ('.pyc', '.pyo')


def should_include(rel_path: str) -> bool:
    """判断脚本目录下的相对路径是否应写入导出包"""
    parts = Path(str(rel_path).replace('\\', '/')).parts
    if not parts:
        return False
    if any(part in EXCLUDE_DIRS for part in parts[:-1]):
        return False
    name = parts[-1]
    if name in EXCLUDE_FILES or name.endswith(EXCLUDE_SUFFIXES):
        return False
    return True


def build_single_script_zip(script_dir: Path, out_zip: Path) -> Path:
    """把一个脚本目录打成合法的单脚本 zip（根平铺，仅一个 TOML）"""
    with zipfile.ZipFile(out_zip, 'w', zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(script_dir.rglob('*')):
            if not path.is_file():
                continue
            rel = path.relative_to(script_dir).as_posix()
            if should_include(rel):
                zf.write(path, arcname=rel)
    return out_zip


def build_script_package(entries: list, out_zip: Path) -> dict:
    """生成统一脚本包：市场脚本记 UUID，本地脚本打干净 zip。

    entries: [(script_info, script_dir), ...]，script_info 需有 id/name/badge
    """
    out_zip = Path(out_zip)
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    manifest = {
        'format': PACKAGE_FORMAT,
        'version': PACKAGE_VERSION,
        'market': [],
        'local': [],
    }
    with tempfile.TemporaryDirectory(prefix='bm_pkg_') as tmp:
        tmp_dir = Path(tmp)
        with zipfile.ZipFile(out_zip, 'w', zipfile.ZIP_DEFLATED) as zf:
            for script, script_dir in entries:
                sid = str(script.id)
                if is_local_badge(getattr(script, 'badge', '')):
                    script_dir = Path(script_dir)
                    if not script_dir.is_dir():
                        continue
                    inner = build_single_script_zip(
                        script_dir, tmp_dir / f'{sid}.zip')
                    arc = f'packages/{sid}.zip'
                    zf.write(inner, arcname=arc)
                    manifest['local'].append({
                        'id': sid, 'name': script.name, 'package': arc,
                    })
                else:
                    manifest['market'].append({
                        'id': sid, 'name': script.name,
                        'badge': getattr(script, 'badge', ''),
                    })
            zf.writestr(MANIFEST_NAME,
                        json.dumps(manifest, ensure_ascii=False, indent=2))
    return manifest


def read_script_package(zip_path):
    """读取统一脚本包 manifest；非本格式返回 None"""
    try:
        with zipfile.ZipFile(zip_path, 'r') as zf:
            if MANIFEST_NAME not in zf.namelist():
                return None
            data = json.loads(zf.read(MANIFEST_NAME).decode('utf-8'))
            if isinstance(data, dict) and data.get('format') == PACKAGE_FORMAT:
                return data
    except Exception:
        return None
    return None


def is_script_package(zip_path) -> bool:
    return read_script_package(zip_path) is not None


def extract_package_members(zip_path, dest_dir) -> list:
    """把脚本包内 packages/*.zip 解压到 dest_dir，返回 [(entry, path)]"""
    manifest = read_script_package(zip_path) or {}
    dest_dir = Path(dest_dir)
    result = []
    with zipfile.ZipFile(zip_path, 'r') as zf:
        names = set(zf.namelist())
        for entry in manifest.get('local') or []:
            arc = entry.get('package') or ''
            if arc not in names:
                continue
            target = dest_dir / Path(arc).name
            target.write_bytes(zf.read(arc))
            result.append((entry, target))
    return result
