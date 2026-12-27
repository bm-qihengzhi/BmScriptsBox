"""
Copyright (c) 2026 綦恒智
Email: bmscriptsbox@163.com
SPDX-License-Identifier: MIT
SPDX-License-Identifier: LicenseRef-Commons-Clause
"""

import functools
import json
import time
import uuid
from datetime import datetime
from typing import  Any, List, Optional

from app.data.toml_schemas import ScriptTomlConfig, TriggersConfig
from playhouse.shortcuts import model_to_dict
from peewee import OperationalError
from .model import db, Script, Config, Task, TaskRun, ScriptParamMemory, ensure_tables
from .schemas import ScriptEntity


def _request_auto_backup(reason: str):
    try:
        from app.utils import backup_manager
        backup_manager.request_auto_backup(reason)
    except Exception:
        pass


def _retry_on_lock(times: int = 3, base_delay: float = 0.2):
    """SQLite 写并发偶发 'database is locked' 时的退避重试（busy_timeout 之外的最后一道保险）"""
    def deco(fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            for attempt in range(times):
                try:
                    return fn(*args, **kwargs)
                except OperationalError as e:
                    if 'locked' not in str(e).lower() or attempt == times - 1:
                        raise
                    time.sleep(base_delay * (attempt + 1))
        return wrapper
    return deco


class ScriptDatabase:
    """脚本库管理逻辑"""

    # 定义需要自动处理 JSON 的字段
    JSON_FIELDS = [
        'binaries', 'dependencies', 'inputs_schema', 'outputs_schema',
        'params_schema', 'triggers_schema', 'models_schema'
    ]

    @staticmethod
    def _parse_dict(data: dict) -> dict:
        """解析数据库返回的 dict，处理 JSON 和时间格式"""
        for field in ScriptDatabase.JSON_FIELDS:
            value = data.get(field)

            # 修复报错 2 & 3: 如果是字符串则解析，如果是 None 则赋空容器
            if isinstance(value, str) and value.strip():
                try:
                    data[field] = json.loads(value)
                except json.JSONDecodeError:
                    data[field] = [] if field != 'triggers_schema' else {}
            elif value is None:
                data[field] = [] if field != 'triggers_schema' else {}

        # 补丁：处理 badge 等可能为 None 的字符串字段
        if data.get('badge') is None: data['badge'] = ""
        if data.get('desc') is None: data['desc'] = ""

        return data

    @staticmethod
    @_retry_on_lock()
    def insert_or_update(script_info: dict):
        """插入或更新脚本 (适配最新字段名)"""
        ensure_tables()
        triggers = script_info.get('triggers', {})

        insert_data = {
            'id': script_info['id'],
            'name': script_info['name'],
            'icon': script_info.get('icon', ''),
            'version': script_info.get('version', '0.1.0'),
            'desc': script_info.get('desc', ''),
            'language': script_info['language'],
            'language_version': script_info.get('language_version', '0.0.0'),
            'entry': script_info['entry'],
            'terminal': script_info.get('terminal', 'never'),
            'binaries': json.dumps(script_info.get('binaries', [])),
            'dependencies': json.dumps(script_info.get('dependencies', [])),
            'inputs_schema': json.dumps(script_info.get('inputs', [])),
            'outputs_schema': json.dumps(script_info.get('outputs', [])),
            'params_schema': json.dumps(script_info.get('params', [])),
            'workflow_enabled': script_info.get('workflow_enabled', True),
            'is_node': script_info.get('is_node', False),
            'schedule_enabled': script_info.get('schedule_enabled', False),
            'params_form_enabled': script_info.get('params_form_enabled', False),
            'concurrency': script_info.get('concurrency', 'single'),
            'triggers_schema': json.dumps(triggers),
            'hotkey': script_info.get('hotkey'),
            'hotkey_active': script_info.get('hotkey_active', False),
            'quick_copy_active': script_info.get('quick_copy_active', False),
            'updated_at': datetime.now()
        }

        Script.insert(insert_data).on_conflict(
            conflict_target=[Script.id],
            update=insert_data
        ).execute()


    @staticmethod
    def get_all_scripts() -> List[ScriptEntity]:
        ensure_tables()
        scripts = Script.select().order_by(Script.pin.desc(), Script.created_at.desc())
        result = []
        for s in scripts:
            # 1. 转为 dict
            data = model_to_dict(s)
            # 2. 处理 JSON 字符串转 dict (已经在 _parse_dict 处理过)
            parsed_data = ScriptDatabase._parse_dict(data)
            # 3. 压入 Pydantic 模型进行校验和清洗
            result.append(ScriptEntity.model_validate(parsed_data))
        return result

    @staticmethod
    def get_script_by_id(script_id: str) -> Optional[ScriptEntity]:
        """根据脚本 ID 获取单个脚本详情"""
        ensure_tables()
        try:
            # 1. 从数据库查询
            script = Script.get_or_none(Script.id == script_id)
            if not script:
                return None

            # 2. 转换为字典并处理 JSON 字段
            data = model_to_dict(script)
            parsed_data = ScriptDatabase._parse_dict(data)

            # 3. 校验并转换为 Pydantic 模型
            return ScriptEntity.model_validate(parsed_data)
        except Exception as e:
            from app.utils import BM_LOG
            BM_LOG.warning(f"获取脚本详情失败 {script_id}: {e}")
            return None


    @staticmethod
    @_retry_on_lock()
    def update_status(script_id: str, field: str, value: Any):
        """通用的状态修改方法 (修改 pin, hotkey_active 等)"""
        ensure_tables()
        # 1. 执行原始更新
        field_obj = getattr(Script, field)
        query = Script.update({field_obj: value}).where(Script.id == script_id)
        query.execute()

        # 2. 增加联动清理逻辑
        if field == "hotkey" and value is None:
            Script.update(hotkey_active=False).where(Script.id == script_id).execute()

    @staticmethod
    def get_categories() -> List[str]:
        """全部自定义分类：脚本已用分类 ∪ 用户创建但暂为空的分类"""
        ensure_tables()
        names = {
            (s.category or '').strip()
            for s in Script.select(Script.category)
            if (s.category or '').strip()
        }
        try:
            cfg = Config.get_or_create(id=1)[0]
            extra = json.loads(cfg.script_categories or '[]')
            names.update(str(n).strip() for n in extra if str(n).strip())
        except (TypeError, ValueError):
            pass
        return sorted(names)

    @staticmethod
    @_retry_on_lock()
    def add_category(name: str) -> bool:
        """新建分类（允许暂为空分类）；已存在或非法返回 False"""
        name = (name or '').strip()[:20]
        if not name or name in ScriptDatabase.get_categories():
            return False
        cfg = Config.get_or_create(id=1)[0]
        try:
            extra = json.loads(cfg.script_categories or '[]')
        except (TypeError, ValueError):
            extra = []
        extra.append(name)
        cfg.script_categories = json.dumps(sorted(set(extra)), ensure_ascii=False)
        cfg.save()
        return True

    @staticmethod
    @_retry_on_lock()
    def update_category(old: str, new: str) -> int:
        """重命名或删除分类：批量迁移脚本并同步分类清单；new='' 表示移入未分类"""
        ensure_tables()
        count = (Script.update(category=new)
                 .where(Script.category == (old or ''))
                 .execute())
        cfg = Config.get_or_create(id=1)[0]
        try:
            extra = json.loads(cfg.script_categories or '[]')
        except (TypeError, ValueError):
            extra = []
        extra = [new if n == old else n for n in extra]
        if new:
            extra.append(new)
        cfg.script_categories = json.dumps(
            sorted({str(n).strip() for n in extra if str(n).strip()}),
            ensure_ascii=False)
        cfg.save()
        return count

    @staticmethod
    @_retry_on_lock()
    def update_run_stats(script_id: str):
        """更新运行次数和最后运行时间"""
        ensure_tables()
        Script.update(
            run_count=Script.run_count + 1,
            last_run_at=datetime.now()
        ).where(Script.id == script_id).execute()

    @staticmethod
    def delete_script(script_id: str):
        """根据 ID 删除脚本"""
        ensure_tables()
        if Script.delete().where(Script.id == script_id).execute():
            return True
        else:
            return False

    @staticmethod
    def from_config_model(config: ScriptTomlConfig, badge:str=''):
        """
        直接从校验成功的 Pydantic 模型对象构造数据库 Script 模型
        """
        ensure_tables()
        info = config.info
        runtime = config.runtime
        triggers = config.triggers or TriggersConfig()

        # 热键唯一性防御：被其它脚本占用时忽略本脚本声明，避免安装因 IntegrityError 失败
        hotkey_value = triggers.shortcut.hotkey if hasattr(triggers.shortcut, 'hotkey') else None
        if hotkey_value:
            holder = Script.get_or_none(Script.hotkey == hotkey_value)
            if holder and str(holder.id) != str(info.id):
                from app.utils import BM_LOG
                BM_LOG.warning(
                    f"热键 {hotkey_value} 已被脚本 {holder.id} 占用，忽略脚本 {info.id} 的热键声明")
                hotkey_value = None

        # 2. 构造入库字典
        data = {
            'id': str(info.id),  # UUID 转字符串存入数据库
            'name': info.name,
            'icon': info.icon,
            'version': info.version,
            'desc': info.desc,
            'badge': badge,

            'language': runtime.language,
            'language_version': runtime.language_version,  # 别忘了新加的字段
            'entry': runtime.entry,
            'terminal': runtime.terminal,
            # Pydantic 对象转 JSON 字符串
            'binaries': json.dumps([b.model_dump() for b in (runtime.binaries or [])]),

            'inputs_schema': json.dumps([i.model_dump() for i in config.inputs]),
            'outputs_schema': json.dumps([o.model_dump() for o in config.outputs]),
            'params_schema': json.dumps([p.model_dump() for p in config.params]),
            'models_schema': json.dumps([m.model_dump() for m in config.models]),
            'workflow_enabled': config.workflow.get("workflow_enabled", True),
            'is_node': bool(config.node and config.node.enabled),
            'schedule_enabled': bool(config.schedule and config.schedule.enabled),
            'params_form_enabled': bool(config.params_form and config.params_form.enabled),
            'concurrency': runtime.concurrency,

            # 触发器配置直接 model_dump 序列化
            'triggers_schema': json.dumps(triggers.model_dump()),

            # 冗余字段用于快速查询
            'hotkey': hotkey_value,
            'hotkey_active': triggers.shortcut.enabled,
            'quick_copy_active': triggers.quick_copy.enabled,

            'updated_at': datetime.now()
        }

        # 3. 执行插入/更新（保留用户状态：category / pin / created_at / run_count / last_run_at 不覆盖）
        update_fields = {
            k: v for k, v in data.items()
            if k not in ('category', 'pin', 'created_at', 'run_count', 'last_run_at')
        }
        return (Script.insert(data)
                .on_conflict(conflict_target=[Script.id], update=update_fields)
                .execute())

    @staticmethod
    def get_raw_row(script_id: str) -> Optional[dict]:
        """获取脚本原始数据库行（dict，含 pin/统计等全部字段），供回滚还原用"""
        ensure_tables()
        try:
            script = Script.get_or_none(Script.id == script_id)
            if not script:
                return None
            return model_to_dict(script)
        except Exception as e:
            from app.utils import BM_LOG
            BM_LOG.warning(f"获取脚本原始行失败 {script_id}: {e}")
            return None

    @staticmethod
    @_retry_on_lock()
    def restore_row(data: dict):
        """按原始行整体还原脚本记录（回滚用，保留 pin/统计等全部字段）"""
        if not data:
            return False
        ensure_tables()
        Script.insert(data).on_conflict_replace().execute()
        return True

    @staticmethod
    def get_param_memory(script_id: str) -> dict:
        """读取脚本参数表单的记忆值（上次确认的 params 覆盖）"""
        ensure_tables()
        row = ScriptParamMemory.get_or_none(ScriptParamMemory.script_id == script_id)
        if not row or not row.params:
            return {}
        try:
            val = json.loads(row.params)
            return val if isinstance(val, dict) else {}
        except Exception:
            return {}

    @staticmethod
    @_retry_on_lock()
    def save_param_memory(script_id: str, params: dict):
        """保存脚本参数表单的记忆值（参数确认运行后）"""
        ensure_tables()
        ScriptParamMemory.delete().where(ScriptParamMemory.script_id == script_id).execute()
        ScriptParamMemory.create(
            script_id=script_id,
            params=json.dumps(params or {}, ensure_ascii=False),
        )
        _request_auto_backup('param_memory')


class ConfigDatabase:
    """全局配置管理逻辑"""

    @staticmethod
    def get_all() -> dict:
        """获取全部配置"""
        ensure_tables()
        config, _ = Config.get_or_create(id=1)
        data = model_to_dict(config)
        # 解析快捷键列表
        if data.get('shortcut_key_rouse'):
            data['shortcut_key_rouse'] = json.loads(data['shortcut_key_rouse'])
        if data.get('script_categories'):
            try:
                data['script_categories'] = json.loads(data['script_categories'])
            except (TypeError, ValueError):
                data['script_categories'] = []
        return data

    @staticmethod
    def update_item(key: str, value: Any):
        """更新单个配置项"""
        ensure_tables()
        config = Config.get_or_create(id=1)[0]
        if key in ("shortcut_key_rouse", "script_categories") and isinstance(value, list):
            value = json.dumps(value, ensure_ascii=False)
        setattr(config, key, value)
        config.save()



class TaskDatabase:
    """定时任务数据库操作类"""

    @staticmethod
    def create_task(task_data: dict) -> dict:
        """创建定时任务"""
        ensure_tables()
        try:
            task = Task.create(
                sync_id=task_data.get('sync_id') or uuid.uuid4().hex,
                task_name=task_data['task_name'],
                task_type=task_data['task_type'],
                script_id=task_data['script_id'],
                icon = task_data['icon'],
                is_active=task_data.get('is_active', True),
                task_parameter=json.dumps(task_data.get("task_parameter", [])),
                task_parameter_type=task_data.get('task_parameter_type'),
                task_params=json.dumps(task_data.get("task_params", {})),
                max_run_count=task_data.get('max_run_count'),
                executed_count=task_data.get('executed_count', 0),
                wechat_push=task_data.get('wechat_push', False),
                interval_seconds=task_data.get('interval_seconds'),
                jitter_seconds=task_data.get('jitter_seconds'),
                min_interval_seconds=task_data.get('min_interval_seconds'),
                max_interval_seconds=task_data.get('max_interval_seconds'),
                delay_seconds=task_data.get('delay_seconds'),
                daily_time=task_data.get('daily_time'),
                weekly_weekday=task_data.get('weekly_weekday'),
                weekly_time=task_data.get('weekly_time'),
                monthly_day=task_data.get('monthly_day'),
                monthly_time=task_data.get('monthly_time'),
                updated_time=datetime.now()
            )

            _request_auto_backup('scheduled_task')
            return TaskDatabase._task_to_dict(task)

        except Exception as e:
            raise ValueError(f"创建定时任务失败: {str(e)}")

    @staticmethod
    def update_task(task_id: int, task_data: dict) -> dict:
        """更新定时任务"""
        ensure_tables()
        try:
            task = Task.get_or_none(Task.task_id == task_id)
            if not task:
                raise ValueError(f"任务 {task_id} 不存在")

            # 更新字段
            update_fields = {
                'task_name': task_data.get('task_name', task.task_name),
                'task_type': task_data.get('task_type', task.task_type),
                'script_id': task_data.get('script_id', task.script_id),
                'icon': task_data.get('icon', task.icon),
                'is_active': task_data.get('is_active', task.is_active),
                "task_parameter": json.dumps(task_data.get("task_parameter")) if task_data.get(
                    "task_parameter") else task.task_parameter,
                'task_parameter_type': task_data.get('task_parameter_type', task.task_parameter_type),
                'task_params': json.dumps(task_data["task_params"]) if "task_params" in task_data else task.task_params,
                'max_run_count': task_data.get('max_run_count', task.max_run_count),
                'executed_count': task_data.get('executed_count', task.executed_count),
                'wechat_push': task_data.get('wechat_push', task.wechat_push),
                'interval_seconds': task_data.get('interval_seconds', task.interval_seconds),
                'jitter_seconds': task_data.get('jitter_seconds', task.jitter_seconds),
                'min_interval_seconds': task_data.get('min_interval_seconds', task.min_interval_seconds),
                'max_interval_seconds': task_data.get('max_interval_seconds', task.max_interval_seconds),
                'delay_seconds': task_data.get('delay_seconds', task.delay_seconds),
                'daily_time': task_data.get('daily_time', task.daily_time),
                'weekly_weekday': task_data.get('weekly_weekday', task.weekly_weekday),
                'weekly_time': task_data.get('weekly_time', task.weekly_time),
                'monthly_day': task_data.get('monthly_day', task.monthly_day),
                'monthly_time': task_data.get('monthly_time', task.monthly_time),
                'updated_time': datetime.now()
            }

            # 启用已跑满的任务 → 计数清零重新一轮
            if update_fields.get('is_active') is True:
                cur = Task.get(Task.task_id == task_id)
                if cur.max_run_count is not None and cur.executed_count >= cur.max_run_count:
                    update_fields['executed_count'] = 0

            # 执行更新
            Task.update(**update_fields).where(Task.task_id == task_id).execute()

            # 返回更新后的任务
            updated_task = Task.get(Task.task_id == task_id)
            _request_auto_backup('scheduled_task')
            return TaskDatabase._task_to_dict(updated_task)

        except Exception as e:
            raise ValueError(f"更新定时任务失败: {str(e)}")

    @staticmethod
    def get_task(task_id: int) -> Optional[dict]:
        """根据ID获取定时任务"""
        ensure_tables()
        task = Task.get_or_none(Task.task_id == task_id)
        if task:
            return TaskDatabase._task_to_dict(task)
        return None

    def get_task_by_name(self, task_name: str) -> Optional[dict]:
        """根据任务名称获取定时任务"""
        ensure_tables()
        task = Task.get_or_none(Task.task_name == task_name)
        if task:
            return TaskDatabase._task_to_dict(task)
        return None

    @staticmethod
    def get_all_tasks() -> list:
        """获取所有定时任务"""
        ensure_tables()
        tasks = Task.select().order_by(Task.created_time.desc())
        return [TaskDatabase._task_to_dict(t) for t in tasks]

    @staticmethod
    def get_active_tasks() -> list:
        """获取所有启用的定时任务"""
        ensure_tables()
        tasks = Task.select().where(Task.is_active == True).order_by(Task.created_time.desc())
        return [TaskDatabase._task_to_dict(t) for t in tasks]

    @staticmethod
    def delete_task(task_id: int) -> bool:
        """删除定时任务"""
        ensure_tables()
        task = Task.get_or_none(Task.task_id == task_id)
        if task:
            TaskDatabase._delete_task_runs(task_id)
            task.delete_instance()
            _request_auto_backup('scheduled_task')
            return True
        return False

    @staticmethod
    def delete_task_by_script_id(script_id: str) -> bool:
        ensure_tables()
        # 先删这些任务的执行历史
        for t in Task.select().where(Task.script_id == script_id):
            TaskDatabase._delete_task_runs(t.task_id)
        # 删除所有匹配的记录
        deleted_count = Task.delete().where(Task.script_id == script_id).execute()
        if deleted_count > 0:
            _request_auto_backup('scheduled_task')
        return deleted_count > 0

    @staticmethod
    def toggle_task_status(task_id: int) -> dict:
        """切换任务启用状态"""
        ensure_tables()
        task = Task.get_or_none(Task.task_id == task_id)
        if not task:
            raise ValueError(f"任务 {task_id} 不存在")

        task.is_active = not task.is_active
        task.updated_time = datetime.now()
        task.save()
        _request_auto_backup('scheduled_task')

        return TaskDatabase._task_to_dict(task)

    @staticmethod
    @_retry_on_lock()
    def increment_executed_count(task_id: int):
        """已执行次数 +1（间隔类任务计数）"""
        ensure_tables()
        Task.update(executed_count=Task.executed_count + 1).where(Task.task_id == task_id).execute()

    @staticmethod
    def _task_to_dict(task: Task) -> dict:
        """将Task对象转换为字典"""
        data = model_to_dict(task, backrefs=False)
        data['task_parameter'] = json.loads(data['task_parameter'])
        data['task_params'] = json.loads(data['task_params']) if data.get('task_params') else {}

        # 格式化时间字段
        if 'created_time' in data:
            data['created_time'] = data['created_time'].isoformat()
        if 'updated_time' in data:
            data['updated_time'] = data['updated_time'].isoformat()

        return data

    @staticmethod
    def _task_run_to_dict(run: TaskRun) -> dict:
        """将 TaskRun 对象转换为字典"""
        data = model_to_dict(run, backrefs=False)
        if 'run_at' in data:
            data['run_at'] = data['run_at'].isoformat()
        return data

    @staticmethod
    @_retry_on_lock()
    def record_task_run(task_id, script_id, status, code=None, msg=None, duration_ms=None) -> TaskRun:
        """写入一条定时任务历史执行记录（只记 code+msg，业务键不落库）"""
        ensure_tables()
        return TaskRun.create(
            task_id=task_id,
            script_id=script_id,
            status=status,
            code=code,
            msg=msg,
            duration_ms=duration_ms,
        )

    @staticmethod
    def get_task_runs(task_id: int, limit: int = None) -> list:
        """获取某任务的执行历史（新→旧）"""
        ensure_tables()
        query = TaskRun.select().where(TaskRun.task_id == task_id).order_by(TaskRun.run_at.desc())
        if limit:
            query = query.limit(limit)
        return [TaskDatabase._task_run_to_dict(r) for r in query]

    @staticmethod
    def get_latest_task_run(task_id: int) -> Optional[dict]:
        """获取某任务最近一次执行记录"""
        ensure_tables()
        run = (TaskRun.select().where(TaskRun.task_id == task_id)
               .order_by(TaskRun.run_at.desc()).first())
        return TaskDatabase._task_run_to_dict(run) if run else None

    @staticmethod
    def _delete_task_runs(task_id: int):
        """删除某任务的全部执行历史（任务被删时级联清理）"""
        try:
            TaskRun.delete().where(TaskRun.task_id == task_id).execute()
        except Exception:
            pass


