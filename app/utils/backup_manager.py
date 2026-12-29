"""
Copyright (c) 2026 綦恒智
Email: bmscriptsbox@163.com
SPDX-License-Identifier: MIT
SPDX-License-Identifier: LicenseRef-Commons-Clause

盒子配置备份/恢复：
- 导出可移植 JSON 快照（manifest.json + config.json，可选 script_data/）为 zip；
- 恢复前自动备份当前状态；支持设置、热键、定时任务、脚本元数据、参数记忆、右键菜单；
- 不包含账号 token、微信登录态、代理/推送凭据、运行历史、缓存与脚本代码。
"""
import json
import os
import tempfile
import threading
import uuid
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

from app.utils.log_manager import BM_LOG
from app.utils.tools import BmTools


BACKUP_FORMAT = 'bmscriptsbox-backup'
BACKUP_SCHEMA_VERSION = 1
MAX_AUTO_BACKUPS = 10
AUTO_BACKUP_DEBOUNCE_SECONDS = 5.0

_auto_state_lock = threading.Lock()
_auto_run_lock = threading.RLock()
_auto_timer = None
_auto_reasons = set()
_auto_running = False
_auto_rerun_reasons = set()

PORTABLE_CONFIG_FIELDS = (
    'mouse_middle', 'shortcut_key_rouse', 'shortcut_key_wake',
    'desktop_inform', 'start_to_tray', 'default_panel', 'http_port',
    'auto_backup_enabled', 'auto_backup_dir', 'script_auto_update',
    'script_categories', 'debug_mode',
)
PORTABLE_CONFIGS_JSON_KEYS = ('LANGUAGE', 'PROXIES')


def _now() -> datetime:
    return datetime.now()


def get_app_version() -> str:
    try:
        path = BmTools.get_resources_path() / 'version.json'
        if path.exists():
            data = json.loads(path.read_text(encoding='utf-8'))
            return str(data.get('version') or '')
    except Exception:
        pass
    return ''


def _backup_dir() -> Path:
    return Path(BmTools.get_root_path()) / 'BmData' / 'backups'


def _config_value(key, default=None):
    try:
        from app.data import ConfigDatabase
        cfg = ConfigDatabase.get_all() or {}
        return cfg.get(key, default)
    except Exception:
        return default


def is_auto_backup_enabled() -> bool:
    value = _config_value('auto_backup_enabled', True)
    return bool(value) if value is not None else True


def get_auto_backup_dir() -> Path:
    raw = str(_config_value('auto_backup_dir', '') or '').strip()
    if not raw:
        return _backup_dir()
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = Path(BmTools.get_root_path()) / path
    return path


def _export_settings() -> dict:
    try:
        from app.data import ConfigDatabase
        cfg = ConfigDatabase.get_all() or {}
    except Exception as exc:
        BM_LOG.warning(f"备份读取配置失败: {exc}")
        return {}
    return {key: cfg.get(key) for key in PORTABLE_CONFIG_FIELDS if key in cfg}


def _export_configs_json() -> dict:
    path = BmTools.get_resources_path() / 'configs.json'
    try:
        if path.exists():
            data = json.loads(path.read_text(encoding='utf-8'))
            return {k: data[k] for k in PORTABLE_CONFIGS_JSON_KEYS if k in data}
    except Exception as exc:
        BM_LOG.warning(f"备份读取 configs.json 失败: {exc}")
    return {}


def _export_context_menu():
    path = Path(BmTools.get_root_path()) / 'BmContext' / 'BmContext.json'
    try:
        if path.exists():
            data = json.loads(path.read_text(encoding='utf-8'))
            if isinstance(data, dict):
                return data
    except Exception as exc:
        BM_LOG.warning(f"备份读取 BmContext.json 失败: {exc}")
    return None


def _export_scripts() -> list:
    try:
        from app.data import ScriptDatabase
        scripts = ScriptDatabase.get_all_scripts()
        return [s.model_dump(mode='json') for s in scripts]
    except Exception as exc:
        BM_LOG.warning(f"备份读取脚本元数据失败: {exc}")
        return []


def _export_tasks() -> list:
    try:
        from app.data import TaskDatabase
        tasks = TaskDatabase.get_all_tasks()
    except Exception as exc:
        BM_LOG.warning(f"备份读取定时任务失败: {exc}")
        return []
    result = []
    for task in tasks or []:
        item = dict(task)
        item['executed_count'] = 0  # 运行计数属于本机状态，不作为可恢复配置
        result.append(item)
    return result


def _export_param_memory() -> dict:
    try:
        from app.data.model import ScriptParamMemory, ensure_tables
        ensure_tables()
        result = {}
        for row in ScriptParamMemory.select():
            try:
                params = json.loads(row.params) if row.params else {}
            except Exception:
                params = {}
            result[row.script_id] = {
                'params': params if isinstance(params, dict) else {},
                'updated_at': row.updated_at.isoformat() if row.updated_at else None,
            }
        return result
    except Exception as exc:
        BM_LOG.warning(f"备份读取参数记忆失败: {exc}")
        return {}


def build_snapshot(include_script_data: bool = True) -> dict:
    manifest = {
        'format': BACKUP_FORMAT,
        'schema_version': BACKUP_SCHEMA_VERSION,
        'app_version': get_app_version(),
        'created_at': _now().isoformat(),
        'includes_script_data': bool(include_script_data),
    }
    config = {
        'settings': _export_settings(),
        'configs_json': _export_configs_json(),
        'context_menu': _export_context_menu(),
        'scripts': _export_scripts(),
        'scheduled_tasks': _export_tasks(),
        'script_param_memory': _export_param_memory(),
    }
    return {'manifest': manifest, 'config': config}


def export_backup(path, include_script_data: bool = True) -> dict:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    snapshot = build_snapshot(include_script_data=include_script_data)
    tmp_path = path.with_name(path.name + '.tmp')
    script_data_root = Path(BmTools.get_root_path()) / 'BmData' / 'script_data'
    data_count = 0
    try:
        with zipfile.ZipFile(tmp_path, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr('manifest.json',
                        json.dumps(snapshot['manifest'], ensure_ascii=False, indent=2))
            zf.writestr('config.json',
                        json.dumps(snapshot['config'], ensure_ascii=False, indent=2))
            local_packages = 0
            root = Path(BmTools.get_root_path())
            from app.servers.scripts.script_export import build_single_script_zip
            for script in snapshot['config']['scripts']:
                if not _is_local_badge(script.get('badge')):
                    continue
                sid = str(script.get('id') or '')
                script_dir = root / 'BmScripts' / sid
                if (not script_dir.is_dir()
                        or not (script_dir / 'bm-scripts-box-rc.toml').is_file()):
                    continue
                with tempfile.TemporaryDirectory(prefix='bm_bak_pkg_') as tmp:
                    inner = build_single_script_zip(
                        script_dir, Path(tmp) / f'{sid}.zip')
                    zf.writestr(f'script_packages/{sid}.zip',
                                inner.read_bytes())
                local_packages += 1
            if include_script_data and script_data_root.is_dir():
                for file_path in sorted(script_data_root.rglob('*')):
                    if not file_path.is_file():
                        continue
                    rel = file_path.relative_to(script_data_root)
                    zf.write(file_path, 'script_data/' + rel.as_posix())
                    data_count += 1
        os.replace(tmp_path, path)
    finally:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except Exception:
            pass
    return {
        'path': str(path),
        'manifest': snapshot['manifest'],
        'scripts': len(snapshot['config']['scripts']),
        'tasks': len(snapshot['config']['scheduled_tasks']),
        'script_data_files': data_count,
        'local_packages': local_packages,
    }


def _read_backup(path) -> tuple:
    path = Path(path)
    if not path.is_file():
        raise ValueError(f'备份文件不存在: {path}')
    try:
        zf = zipfile.ZipFile(path, 'r')
    except Exception as exc:
        raise ValueError(f'备份文件不是有效的 ZIP: {exc}') from exc
    return zf


def get_backup_summary(path) -> dict:
    with _read_backup(path) as zf:
        names = set(zf.namelist())
        if 'manifest.json' not in names or 'config.json' not in names:
            raise ValueError('备份文件缺少 manifest.json 或 config.json')
        manifest = json.loads(zf.read('manifest.json').decode('utf-8'))
        config = json.loads(zf.read('config.json').decode('utf-8'))
        if not isinstance(manifest, dict) or manifest.get('format') != BACKUP_FORMAT:
            raise ValueError('备份文件格式不受支持')
        try:
            schema = int(manifest.get('schema_version') or 0)
        except Exception:
            schema = 0
        if schema < 1 or schema > BACKUP_SCHEMA_VERSION:
            raise ValueError(f'备份文件版本不受支持: {schema}')
        script_data_files = sum(
            1 for n in names
            if n.startswith('script_data/') and not n.endswith('/')
        )
        return {
            'manifest': manifest,
            'scripts': len(config.get('scripts') or []),
            'tasks': len(config.get('scheduled_tasks') or []),
            'script_data_files': script_data_files,
        }


def _parse_dt(value, default=None):
    if isinstance(value, datetime):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return datetime.fromisoformat(value.replace('Z', '+00:00'))
        except Exception:
            pass
    return default or _now()


def _is_local_badge(value) -> bool:
    try:
        from app.utils.badge import is_local_badge
        return bool(is_local_badge(value))
    except Exception:
        return value == '本地'


def _script_row_from_item(item: dict):
    """把快照脚本对象转换成可写入 app_scripts 的字段字典；非法项返回 None"""
    if not isinstance(item, dict):
        return None
    if not item.get('id') or not item.get('name') or not item.get('language') or not item.get('entry'):
        return None
    from app.data.database import ScriptDatabase
    from app.data.model import Script
    script_fields = {f.name for f in Script._meta.sorted_fields}
    json_fields = set(ScriptDatabase.JSON_FIELDS)
    row = {}
    for key, value in item.items():
        if key not in script_fields:
            continue
        if key in json_fields:
            row[key] = json.dumps(
                value if value is not None else ({} if key == 'triggers_schema' else []),
                ensure_ascii=False)
        elif key in ('created_at', 'updated_at', 'last_run_at'):
            row[key] = _parse_dt(value) if value is not None else (
                None if key == 'last_run_at' else _now())
        else:
            row[key] = value
    row.setdefault('language_version', '0.0.0')
    row.setdefault('created_at', _now())
    row.setdefault('updated_at', _now())
    return row


def _apply_script_metadata(item: dict) -> bool:
    """存在则更新、不存在则新增脚本元数据（不负责脚本代码安装）"""
    from app.data.model import Script, ensure_tables
    row = _script_row_from_item(item)
    if row is None:
        return False
    ensure_tables()
    script_id = row['id']
    existing = Script.get_or_none(Script.id == script_id)
    if existing is not None:
        update_data = {k: v for k, v in row.items()
                       if k not in ('id', 'created_at')}
        if update_data:
            Script.update(**update_data).where(Script.id == script_id).execute()
    else:
        Script.create(**row)
    return True


def resolve_cloud_sources(script_ids) -> dict:
    """用社区批量接口按脚本 ID 解析市场脚本仓库地址 -> {id: (url, branch)}"""
    ids = [str(i) for i in dict.fromkeys(script_ids or []) if str(i).strip()]
    if not ids:
        return {}
    try:
        from app.cloud.api.api import UserApi
        resp = UserApi().get_scripts_version(script_ids=ids) or {}
        if not resp.get('success'):
            return {}
        data = resp.get('data') or {}
        raw = data.get('data') if isinstance(data, dict) else data
        result = {}
        if isinstance(raw, list):
            for item in raw:
                if isinstance(item, dict) and item.get('script_id') and item.get('repository_url'):
                    result[str(item['script_id'])] = (
                        str(item['repository_url']),
                        str(item.get('default_branch') or 'main'),
                    )
        elif isinstance(raw, dict):
            for key, item in raw.items():
                if isinstance(item, dict) and item.get('repository_url'):
                    result[str(item.get('script_id') or key)] = (
                        str(item['repository_url']),
                        str(item.get('default_branch') or 'main'),
                    )
        return result
    except Exception as exc:
        BM_LOG.warning(f"解析云端脚本仓库地址失败: {exc}")
        return {}


def _default_install_cloud_script(script_id: str, url: str, branch: str,
                                  consent_callback=None, progress=None):
    from app.servers.scripts import InstallScript
    installer = InstallScript(consent_callback=consent_callback)
    if progress:
        installer.progress_signal.connect(
            lambda data: progress('install', script_id,
                                  str((data or {}).get('msg') or '') if isinstance(data, dict) else str(data)))
    installer.install_from_cloud(script_id=script_id, script_git_url=url,
                                 branch=branch, notify=False)


def _default_uninstall_script(script_id: str):
    """同步卸载市场脚本：清理数据库/菜单/任务/热键/脚本目录（保留 data_dir）"""
    from app.data import ScriptDatabase
    from app.data.database import TaskDatabase
    from app.servers.context import ContextManager
    from app.servers.monitor import HotkeyManager
    from app.utils import BmTools

    ScriptDatabase.delete_script(script_id)
    try:
        ContextManager().remove_script_menu(script_id)
    except Exception as exc:
        BM_LOG.warning(f"同步卸载移除菜单失败 {script_id}: {exc}")
    try:
        TaskDatabase.delete_task_by_script_id(script_id)
    except Exception as exc:
        BM_LOG.warning(f"同步卸载清理任务失败 {script_id}: {exc}")
    try:
        HotkeyManager().reload_hotkeys()
    except Exception as exc:
        BM_LOG.warning(f"同步卸载重载热键失败 {script_id}: {exc}")
    script_dir = BmTools.get_script_dir_path(script_id)
    if script_dir.exists():
        try:
            if not BmTools.remove_dir(script_dir):
                if not BmTools.mark_reboot_delete(script_dir):
                    BmTools.add_pending_deletion(script_dir)
        except Exception as exc:
            BM_LOG.warning(f"同步卸载删除目录失败 {script_id}: {exc}")


def sync_scripts_from_snapshot(snapshot_scripts, *, resolve_sources=None,
                               installer=None, uninstaller=None, progress=None,
                               install_missing: bool = True,
                               uninstall_extra: bool = True,
                               consent_callback=None) -> dict:
    """按脚本 ID 同步市场脚本：装缺少的、卸多出的，本地脚本保留。

    badge 为本地徽章（'本地'）的脚本视为本地脚本，不参与安装/卸载对比。
    """
    from app.data import ScriptDatabase
    from app.data.model import Script, ensure_tables

    report = {
        'installed': [],
        'uninstalled': [],
        'updated': [],
        'preserved_local': [],
        'skipped_local': [],
        'pending': [],
        'errors': [],
    }
    snap_items = {}
    for item in snapshot_scripts or []:
        if isinstance(item, dict) and item.get('id'):
            snap_items[str(item['id'])] = item
    if not snap_items:
        return report

    snap_cloud = {sid for sid, item in snap_items.items()
                  if not _is_local_badge(item.get('badge'))}
    snap_local = {sid for sid, item in snap_items.items()
                  if _is_local_badge(item.get('badge'))}

    ensure_tables()
    current_rows = {str(s.id): s for s in Script.select()}
    current_cloud = {sid for sid, row in current_rows.items()
                     if not _is_local_badge(row.badge)}
    current_local = {sid for sid, row in current_rows.items()
                     if _is_local_badge(row.badge)}
    report['preserved_local'] = sorted(
        sid for sid in current_local if sid not in snap_local)

    def emit(action, sid, detail=''):
        if progress:
            try:
                progress(action, sid, detail)
            except Exception:
                pass

    # 1. 卸载 B 多出来的市场脚本（保留本地脚本）
    if uninstall_extra:
        extra = sorted(current_cloud - snap_cloud)
        for sid in extra:
            emit('uninstall', sid)
            try:
                if uninstaller is not None:
                    uninstaller(sid)
                else:
                    _default_uninstall_script(sid)
                report['uninstalled'].append(sid)
            except Exception as exc:
                BM_LOG.warning(f"同步卸载脚本失败 {sid}: {exc}")
                report['errors'].append(
                    {'script_id': sid, 'action': 'uninstall', 'error': str(exc)})

    # 2. 安装 B 缺少的市场脚本：仅凭脚本 ID 解析仓库地址后走正常安装流程
    missing = sorted(snap_cloud - set(current_cloud))
    if missing and install_missing:
        resolve_fn = resolve_sources or resolve_cloud_sources
        try:
            sources = resolve_fn(missing) or {}
        except Exception as exc:
            BM_LOG.warning(f"解析待安装脚本仓库地址失败: {exc}")
            sources = {}
        for sid in missing:
            src = sources.get(sid)
            if isinstance(src, dict):
                url = src.get('repository_url') or src.get('url')
                branch = src.get('default_branch') or src.get('branch') or 'main'
            elif isinstance(src, (tuple, list)) and len(src) >= 2:
                url, branch = src[0], src[1]
            elif isinstance(src, str) and src:
                url, branch = src, 'main'
            else:
                url, branch = None, None
            if not url:
                report['pending'].append({
                    'script_id': sid,
                    'name': snap_items.get(sid, {}).get('name', ''),
                    'reason': '未找到市场仓库信息或脚本未发布',
                })
                continue
            emit('install', sid)
            try:
                if installer is not None:
                    installer(sid, url, branch)
                else:
                    _default_install_cloud_script(
                        sid, url, branch,
                        consent_callback=consent_callback,
                        progress=progress)
                report['installed'].append(sid)
            except Exception as exc:
                BM_LOG.warning(f"同步安装脚本失败 {sid}: {exc}")
                report['errors'].append(
                    {'script_id': sid, 'action': 'install', 'error': str(exc)})
    elif missing and not install_missing:
        for sid in missing:
            report['pending'].append({
                'script_id': sid,
                'name': snap_items.get(sid, {}).get('name', ''),
                'reason': '未启用自动安装',
            })

    # 3. 还原脚本元数据：市场脚本全部还原；本地脚本仅在本机已有代码/记录时还原
    for sid in sorted(snap_cloud):
        if Script.get_or_none(Script.id == sid) is None:
            continue
        if _apply_script_metadata(snap_items[sid]):
            report['updated'].append(sid)
    for sid in sorted(snap_local):
        if sid in current_rows or BmTools.get_script_dir_path(sid).exists():
            if _apply_script_metadata(snap_items[sid]):
                report['updated'].append(sid)
        else:
            report['skipped_local'].append(sid)
    return report


def _restore_db(config: dict):
    from app.data import ConfigDatabase, ProjectGlobal
    from app.data.model import (
        db, ensure_tables, Config, Script, Task, ScriptParamMemory,
    )

    ensure_tables()
    settings = config.get('settings') or {}
    scripts = config.get('scripts') or []
    tasks = config.get('scheduled_tasks') or []
    memory = config.get('script_param_memory') or {}

    task_fields = {f.name for f in Task._meta.sorted_fields}
    local_ids = {str(s.id) for s in Script.select() if _is_local_badge(s.badge)}
    existing_ids = {str(s.id) for s in Script.select()}
    snapshot_ids = {str(s.get('id')) for s in scripts
                    if isinstance(s, dict) and s.get('id')}
    snapshot_local = {str(s.get('id')) for s in scripts
                      if isinstance(s, dict) and s.get('id')
                      and _is_local_badge(s.get('badge'))}
    missing_local = snapshot_local - existing_ids
    # 本机独有本地脚本（快照里没有）的任务保留，不随云端任务替换
    preserve_local = {sid for sid in local_ids if sid not in snapshot_ids}

    with db.atomic():
        config_row, _ = Config.get_or_create(id=1)
        for key in PORTABLE_CONFIG_FIELDS:
            if key not in settings:
                continue
            value = settings[key]
            if key == 'shortcut_key_rouse':
                if not isinstance(value, list):
                    value = [str(value)] if value else []
                value = json.dumps([str(x) for x in value])
            elif key == 'script_categories':
                if not isinstance(value, list):
                    value = []
                value = json.dumps(
                    sorted({str(x).strip()[:20] for x in value if str(x).strip()}),
                    ensure_ascii=False)
            setattr(config_row, key, value)
        config_row.save()

        # 保留本机独有本地脚本的既有任务；其余任务按快照替换
        if preserve_local:
            Task.delete().where(~(Task.script_id << list(preserve_local))).execute()
        else:
            Task.delete().execute()
        for item in tasks:
            if not isinstance(item, dict) or not item.get('task_name') or not item.get('script_id'):
                continue
            script_id = str(item.get('script_id'))
            if script_id in preserve_local or script_id in missing_local:
                continue
            row = {}
            for key, value in item.items():
                if key not in task_fields or key == 'task_id':
                    continue
                if key in ('task_parameter', 'task_params'):
                    row[key] = json.dumps(value if value is not None else ({} if key == 'task_params' else []),
                                          ensure_ascii=False)
                elif key in ('created_time', 'updated_time'):
                    row[key] = _parse_dt(value)
                elif key == 'sync_id':
                    row[key] = value or uuid.uuid4().hex
                elif key == 'executed_count':
                    row[key] = 0
                else:
                    row[key] = value
            row['sync_id'] = row.get('sync_id') or uuid.uuid4().hex
            row['executed_count'] = 0
            row.setdefault('created_time', _now())
            row.setdefault('updated_time', _now())
            Task.create(**row)

        ScriptParamMemory.delete().execute()
        if isinstance(memory, dict):
            for script_id, entry in memory.items():
                if not isinstance(entry, dict):
                    continue
                params = entry.get('params')
                if not isinstance(params, dict):
                    params = {}
                ScriptParamMemory.create(
                    script_id=str(script_id),
                    params=json.dumps(params, ensure_ascii=False),
                    updated_at=_parse_dt(entry.get('updated_at')),
                )
    try:
        ProjectGlobal.CONFIG = ConfigDatabase.get_all()
    except Exception:
        pass


def _write_json_atomic(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + '.',
                                    suffix='.tmp', dir=str(path.parent))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp_name, path)
    finally:
        try:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
        except Exception:
            pass


import copy


def _menu_walk(items):
    for item in items or []:
        if not isinstance(item, dict):
            continue
        yield item
        submenu = item.get('submenu')
        if isinstance(submenu, list):
            yield from _menu_walk(submenu)


def _filter_menu_refs(menu: dict, valid_ids):
    if not isinstance(menu, dict):
        return menu
    menu = copy.deepcopy(menu)

    def _filter(items):
        out = []
        for item in items or []:
            if not isinstance(item, dict):
                out.append(item)
                continue
            sid = item.get('scriptId')
            if sid and valid_ids is not None and str(sid) not in valid_ids:
                continue
            if isinstance(item.get('submenu'), list):
                item['submenu'] = _filter(item['submenu'])
            out.append(item)
        return out

    menu['menuItems'] = _filter(menu.get('menuItems') or [])
    return menu


def _collect_local_menu_items(menu: dict, local_ids) -> list:
    if not isinstance(menu, dict) or not local_ids:
        return []
    result = []
    for item in _menu_walk(menu.get('menuItems') or []):
        sid = item.get('scriptId')
        if sid and str(sid) in local_ids:
            result.append(copy.deepcopy(item))
    return result


def _merge_context_menu(snapshot_menu: dict, local_items: list, valid_ids) -> dict:
    menu = _filter_menu_refs(snapshot_menu, valid_ids)
    if not local_items or not isinstance(menu, dict):
        return menu
    existing_ids = {str(item.get('scriptId')) for item in
                    _menu_walk(menu.get('menuItems') or []) if item.get('scriptId')}
    to_add = [copy.deepcopy(item) for item in local_items
              if item.get('scriptId') and str(item.get('scriptId')) not in existing_ids]
    if not to_add:
        return menu
    menu_items = menu.setdefault('menuItems', [])
    container = next((m for m in menu_items
                      if isinstance(m, dict) and isinstance(m.get('submenu'), list)), None)
    if container is None:
        container = {
            'name': '不忙盒子', 'father': '无', 'level': 1,
            'target': ['files', 'directory', 'background'],
            'iconPath': '', 'submenu': [],
        }
        menu_items.append(container)
    for item in to_add:
        item['father'] = container.get('name', '不忙盒子')
        container['submenu'].append(item)
    return menu


def _restore_files(config: dict, root: Path, valid_script_ids=None,
                   preserve_menu_items=None):
    # configs.json：只覆盖备份中出现的可移植键，保留其它本机配置
    cfg_json = config.get('configs_json')
    if isinstance(cfg_json, dict) and cfg_json:
        path = BmTools.get_resources_path() / 'configs.json'
        try:
            existing = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
            if not isinstance(existing, dict):
                existing = {}
            for key in PORTABLE_CONFIGS_JSON_KEYS:
                if key in cfg_json:
                    existing[key] = cfg_json[key]
            _write_json_atomic(path, existing)
        except Exception as exc:
            BM_LOG.warning(f"恢复 configs.json 失败: {exc}")
            raise
    # 右键菜单配置：过滤掉本机不存在的脚本项，并保留本机本地脚本的菜单项
    context_menu = config.get('context_menu')
    if isinstance(context_menu, dict):
        path = root / 'BmContext' / 'BmContext.json'
        menu = _merge_context_menu(context_menu, preserve_menu_items or [],
                                   valid_script_ids)
        _write_json_atomic(path, menu)


def _restore_script_data(zf: zipfile.ZipFile, root: Path) -> int:
    target_root = root / 'BmData' / 'script_data'
    count = 0
    for name in zf.namelist():
        if not name.startswith('script_data/') or name.endswith('/'):
            continue
        rel = name[len('script_data/'):]
        parts = Path(rel).parts
        if not parts or '..' in parts or Path(rel).is_absolute():
            continue
        dest = target_root.joinpath(*parts)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with zf.open(name) as src, open(dest, 'wb') as dst:
            dst.write(src.read())
        count += 1
    return count


def _install_local_packages(zf, progress=None, consent_callback=None) -> dict:
    """从备份 zip 的 script_packages/ 安装本地脚本（逐条走本地安装流程）"""
    names = sorted(n for n in zf.namelist()
                   if n.startswith('script_packages/') and n.endswith('.zip'))
    report = {'installed': [], 'failed': []}
    if not names:
        return report
    from app.servers.scripts import InstallScript

    with tempfile.TemporaryDirectory(prefix='bm_bak_local_') as tmp:
        tmp_dir = Path(tmp)
        for name in names:
            sid = Path(name).stem
            if progress:
                try:
                    progress('install_local', sid, name)
                except Exception:
                    pass
            target = tmp_dir / Path(name).name
            target.write_bytes(zf.read(name))
            try:
                InstallScript(consent_callback=consent_callback).install_from_local(
                    str(target))
                report['installed'].append(sid)
            except Exception as exc:
                BM_LOG.warning(f"恢复本地脚本包失败 {sid}: {exc}")
                report['failed'].append({'script_id': sid, 'error': str(exc)})
    return report


def restore_backup(path, auto_backup: bool = True,
                   restore_script_data: bool = True,
                   sync_scripts: bool = True,
                   resolve_sources=None,
                   installer=None,
                   uninstaller=None,
                   progress=None,
                   consent_callback=None) -> dict:
    """从备份 zip 恢复盒子状态。

    参数：
        path: 备份 zip 路径。
        auto_backup: 恢复前是否自动生成一份当前状态快照（失败不影响恢复）。
        restore_script_data: 是否把备份内的 BmData/script_data/<script_id>/ 恢复到本机。
        sync_scripts:
            是否按脚本 ID 同步市场脚本（reconcile）：
            - True（默认）：对比快照中的云端脚本 ID 与本机已安装市场脚本，
              缺失的通过社区接口解析仓库地址后走正常安装流程自动安装；
              本机多出的市场脚本走正常卸载流程清理（保留 data_dir）；
              本地脚本（badge='本地'）不参与卸载对比；备份内 script_packages/
              中的本地脚本包会逐条重新安装，无法解析来源或离线时记为 pending，
              不中断恢复。
            - False：不自动安装/卸载脚本，只把快照元数据应用到本机已有脚本；
              快照里缺失的市场脚本记为 pending，本机多出的市场脚本保留。
            不论是 True 还是 False，本机本地脚本的数据库记录都不会被删除；
            快照里的本地脚本只有在本机已有脚本目录/记录时才还原元数据。
        resolve_sources: 可选注入的仓库地址解析函数，签名 (list[script_id]) -> {id: (url, branch)}；
                        默认使用 UserApi().get_scripts_version()。
        installer: 可选注入的安装函数，签名 (script_id, url, branch)；
                  默认调用 InstallScript.install_from_cloud()。
        uninstaller: 可选注入的卸载函数，签名 (script_id)；
                    默认走真实卸载清理（数据库/菜单/任务/热键/脚本目录）。
        progress: 可选进度回调，签名 (action, script_id, detail='')，
                  action 为 'install' / 'uninstall' 等。
        consent_callback: 安装时外部二进制下载确认回调，传给 InstallScript。

    返回：
        dict，包含 scripts / tasks / script_data_files 数量，
        以及 sync 字段（reconcile 报告：installed / uninstalled / updated /
        preserved_local / skipped_local / pending / errors）。
    """
    summary = get_backup_summary(path)
    with _read_backup(path) as zf:
        config = json.loads(zf.read('config.json').decode('utf-8'))
        if not isinstance(config, dict):
            raise ValueError('备份配置内容无效')
        if auto_backup:
            try:
                create_auto_backup('before_restore', force=True)
            except Exception as exc:
                BM_LOG.warning(f"恢复前自动备份失败: {exc}")

        from app.data.model import Script, ensure_tables
        ensure_tables()
        current_local_ids = {
            str(row.id) for row in Script.select() if _is_local_badge(row.badge)
        }
        root = Path(BmTools.get_root_path())
        ctx_path = root / 'BmContext' / 'BmContext.json'
        current_menu = None
        if ctx_path.exists():
            try:
                current_menu = json.loads(ctx_path.read_text(encoding='utf-8'))
            except Exception:
                current_menu = None
        local_menu_items = _collect_local_menu_items(current_menu, current_local_ids)

        sync_report = sync_scripts_from_snapshot(
            config.get('scripts') or [],
            resolve_sources=resolve_sources,
            installer=installer,
            uninstaller=uninstaller,
            progress=progress,
            install_missing=bool(sync_scripts),
            uninstall_extra=bool(sync_scripts),
            consent_callback=consent_callback,
        )
        local_report = (_install_local_packages(
            zf, progress=progress, consent_callback=consent_callback)
            if sync_scripts else {'installed': [], 'failed': []})

        _restore_db(config)
        valid_script_ids = {str(row.id) for row in Script.select()}
        _restore_files(config, root, valid_script_ids=valid_script_ids,
                       preserve_menu_items=local_menu_items)
        restored_files = 0
        if restore_script_data:
            restored_files = _restore_script_data(zf, root)
    return {
        'scripts': summary['scripts'],
        'tasks': summary['tasks'],
        'script_data_files': restored_files,
        'sync': sync_report,
        'local_packages': local_report,
    }


AUTO_BACKUP_PREFIX = 'BmScriptsBox-auto-'


def create_auto_backup(reason: str = 'auto', force: bool = False):
    """创建自动备份到配置的自动备份目录（空/不可用时回退 BmData/backups）。

    force=True 用于更新前/恢复前安全快照，不受自动备份开关影响。
    """
    if not force and not is_auto_backup_enabled():
        return None
    with _auto_run_lock:
        try:
            backup_dir = get_auto_backup_dir()
            try:
                backup_dir.mkdir(parents=True, exist_ok=True)
            except Exception as exc:
                BM_LOG.warning(f"自动备份目录不可用 {backup_dir}: {exc}，回退默认目录")
                backup_dir = _backup_dir()
                backup_dir.mkdir(parents=True, exist_ok=True)
            stamp = _now().strftime('%Y%m%d-%H%M%S')
            safe_reason = ''.join(ch for ch in str(reason or 'auto') if ch.isalnum() or ch in '-_') or 'auto'
            path = backup_dir / f'{AUTO_BACKUP_PREFIX}{stamp}-{safe_reason}.zip'
            result = export_backup(path)
            # 只清理本软件生成的自动快照，避免误删用户目录中的其它文件
            backups = sorted(backup_dir.glob(f'{AUTO_BACKUP_PREFIX}*.zip'),
                             key=lambda p: p.stat().st_mtime, reverse=True)
            for old in backups[MAX_AUTO_BACKUPS:]:
                try:
                    old.unlink()
                except Exception:
                    pass
            BM_LOG.info(f"已创建自动备份: {path}")
            return result
        except Exception as exc:
            BM_LOG.warning(f"创建自动备份失败: {exc}")
            return None


def _auto_reason_text(reasons) -> str:
    cleaned = []
    for reason in sorted(set(r for r in reasons if r)):
        safe = ''.join(ch for ch in str(reason) if ch.isalnum() or ch in '-_')
        if safe:
            cleaned.append(safe)
    return '-'.join(cleaned)[:80] or 'change'


def request_auto_backup(reason: str, delay: float = AUTO_BACKUP_DEBOUNCE_SECONDS) -> bool:
    """请求一次防抖自动备份：短时间内多次变更合并为一次自动快照。

    触发点：设置变更、热键变更、右键菜单变更、脚本安装/卸载/更新、定时任务增删改等。
    """
    if not is_auto_backup_enabled():
        return False
    global _auto_timer
    with _auto_state_lock:
        _auto_reasons.add(str(reason or 'change'))
        if _auto_timer is not None:
            try:
                _auto_timer.cancel()
            except Exception:
                pass
        timer = threading.Timer(max(0.0, float(delay)), _run_pending_auto_backup)
        timer.daemon = True
        _auto_timer = timer
        timer.start()
    return True


def _run_pending_auto_backup():
    global _auto_timer, _auto_running, _auto_rerun_reasons
    with _auto_state_lock:
        reasons = sorted(_auto_reasons)
        _auto_reasons.clear()
        _auto_timer = None
        if _auto_running:
            _auto_rerun_reasons.update(reasons)
            return
        _auto_running = True
    try:
        if reasons and is_auto_backup_enabled():
            create_auto_backup('change-' + _auto_reason_text(reasons))
    finally:
        with _auto_state_lock:
            _auto_running = False
            rerun = _auto_rerun_reasons
            _auto_rerun_reasons = set()
            if rerun:
                _auto_reasons.update(rerun)
                timer = threading.Timer(
                    AUTO_BACKUP_DEBOUNCE_SECONDS, _run_pending_auto_backup)
                timer.daemon = True
                _auto_timer = timer
                timer.start()


def flush_pending_auto_backup():
    """立即执行尚未触发的防抖自动备份（测试/退出前使用）"""
    global _auto_timer
    with _auto_state_lock:
        timer = _auto_timer
        _auto_timer = None
        if timer is not None:
            try:
                timer.cancel()
            except Exception:
                pass
        reasons = sorted(_auto_reasons)
        _auto_reasons.clear()
    if reasons and is_auto_backup_enabled():
        create_auto_backup('change-' + _auto_reason_text(reasons))


def cancel_pending_auto_backup():
    """取消尚未触发的自动备份定时器（测试清理用）"""
    global _auto_timer
    with _auto_state_lock:
        if _auto_timer is not None:
            try:
                _auto_timer.cancel()
            except Exception:
                pass
            _auto_timer = None
        _auto_reasons.clear()
        _auto_rerun_reasons.clear()


def maybe_create_daily_backup() -> bool:
    """自动备份开启时每天最多一份快照；已有 24 小时内的快照则跳过"""
    try:
        if not is_auto_backup_enabled():
            return False
        backup_dir = get_auto_backup_dir()
        if backup_dir.is_dir():
            backups = sorted(backup_dir.glob(f'{AUTO_BACKUP_PREFIX}*.zip'),
                             key=lambda p: p.stat().st_mtime, reverse=True)
            if backups:
                latest = datetime.fromtimestamp(backups[0].stat().st_mtime)
                if _now() - latest < timedelta(hours=24):
                    return False
        return create_auto_backup('daily') is not None
    except Exception as exc:
        BM_LOG.warning(f"检查每日自动备份失败: {exc}")
        return False


def check_database_integrity() -> tuple:
    """运行 SQLite PRAGMA integrity_check；返回 (ok, message)"""
    try:
        from app.data.model import db, db_path
        if not db_path.exists():
            return False, '数据库文件不存在'
        rows = db.execute_sql('PRAGMA integrity_check').fetchall()
        messages = [str(row[0]) for row in rows]
        if messages == ['ok']:
            return True, 'ok'
        return False, '; '.join(messages[:5])
    except Exception as exc:
        return False, str(exc)
