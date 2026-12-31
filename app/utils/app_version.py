"""
Copyright (c) 2026 綦恒智
Email: bmscriptsbox@163.com
SPDX-License-Identifier: MIT
SPDX-License-Identifier: LicenseRef-Commons-Clause
"""
"""盒子自身版本号读取。

源码态：项目根 `pyproject.toml` 的 `project.version` 才是真值
（`app/resources/version.json` 是发布清单，源码仓库里是陈旧值）。
发布态：没有 pyproject.toml，回退读 `app/resources/version.json` 的 `version`。
"""
import json
import tomllib
from pathlib import Path

from app.utils import BmTools

_FALLBACK_VERSION = '0'


def _read_pyproject_version() -> str:
    pyproject = BmTools.get_root_path() / 'pyproject.toml'
    try:
        with open(pyproject, 'rb') as f:
            data = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError):
        return ''
    project = data.get('project') or {}
    return str(project.get('version') or '').strip()


def _read_manifest_version() -> str:
    manifest = BmTools.get_resources_path() / 'version.json'
    try:
        with open(manifest, encoding='utf-8') as f:
            return str((json.load(f) or {}).get('version') or '').strip()
    except (OSError, ValueError):
        return ''


def get_app_version() -> str:
    """当前盒子版本号（源码态取 pyproject.toml，发布态取 version.json）。"""
    return _read_pyproject_version() or _read_manifest_version() or _FALLBACK_VERSION


def parse_version(version: str):
    """把版本串解析为可比较的元组，非法片段按 0 处理。"""
    parts = []
    for chunk in str(version or '').strip().lstrip('vV').split('.')[:3]:
        digits = ''.join(ch for ch in chunk if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


def version_matches(current: str, requirement: str) -> bool:
    """判断当前版本是否满足版本约束（支持 >=, >, <=, <, ==, !=）。

    约束里可含多个条件（如 ">=2.4.0,<3.0.0"），全部满足才算通过。
    """
    from packaging.specifiers import SpecifierSet
    from packaging.version import Version

    req = str(requirement or '').strip()
    if not req:
        return True
    try:
        spec = SpecifierSet(req)
    except Exception:
        # 约束本身非法：不做阻断，交由 schema 校验报错
        return True
    try:
        return bool(spec.contains(Version(str(current or '0').strip())))
    except Exception:
        return False


def format_version(version: str) -> str:
    """给用户看的版本串（去掉前缀 v，非法输入原样返回）。"""
    text = str(version or '').strip()
    return text[1:] if text[:1] in ('v', 'V') else text
