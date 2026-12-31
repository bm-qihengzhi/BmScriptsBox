"""
Copyright (c) 2026 綦恒智
Email: bmscriptsbox@163.com
SPDX-License-Identifier: MIT
SPDX-License-Identifier: LicenseRef-Commons-Clause
"""
import json
import tomllib
import zipfile
from pathlib import Path

from app.data.toml_schemas import ScriptTomlConfig, ScriptLoadResult
from app.utils import BmError
from pydantic import ValidationError


class TomlManager:
    """
    toml数据读取验证类
    """

    def read_package_json_by_dir(self, script_dir: str):
        """读取目录中的package.json"""
        script_path = Path(script_dir)
        package_file = script_path / 'package.json'
        if not package_file.exists():
            raise BmError('install.config.missing_manifest', file='package.json')
        try:
            with open(package_file, 'r', encoding='utf-8') as f:
                data = json.load(f)
            return data
        except Exception as e:
            raise Exception(f"读取package.json文件错误: {e}")

    def read_package_json_by_zip(self, zip_path):
        """读取zip根目录下的package.json,适用于javascript脚本"""
        zip_path = Path(zip_path)
        if not zip_path.exists():
            raise BmError('install.package.not_found', path=str(zip_path))
        if zip_path.suffix != '.zip':
            raise BmError('install.package.not_zip', path=str(zip_path))

        try:
            with zipfile.ZipFile(zip_path, 'r') as zf:
                # 严格匹配根目录下的 package.json (精确匹配)
                package_files = [
                    f for f in zf.namelist()
                    if f == "package.json"  # 严格等于根目录文件名
                ]

                if not package_files:
                    # 尝试带BOM的UTF-8编码常见情况
                    package_files = [
                        f for f in zf.namelist()
                        if f.lower() == "package.json" and '/' not in f
                    ]
                    if not package_files:
                        raise BmError('install.config.missing_package_json')

                if len(package_files) > 1:
                    # 安全机制：理论上不可能，但防御性编程
                    raise BmError('install.config.multiple_package_json')

                package_file = package_files[0]
                content = zf.read(package_file).decode('utf-8-sig')  # 处理BOM

                try:
                    return json.loads(content)  # 正确解析为Python字典
                except json.JSONDecodeError as e:
                    raise BmError('install.config.invalid_json',
                                      file=package_file) from e

        except zipfile.BadZipFile as e:
            raise BmError('install.package.corrupt_zip', path=str(zip_path)) from e
        except BmError:
            raise
        except Exception as e:
            raise BmError('install.package.corrupt_zip',
                          path=str(zip_path)) from e



    def read_pyproject_toml_from_dir(self, script_dir: str) ->dict:
        """读取目录中的pyproject.toml"""
        try:
            pyproject_file = Path(script_dir) / 'pyproject.toml'
            if not pyproject_file.exists():
                raise BmError('install.config.missing_manifest', file='pyproject.toml')
            with open(pyproject_file, 'rb') as f:
                data = tomllib.load(f)
            return data
        except Exception as e:
            raise BmError('install.config.read_failed') from e

    def read_toml_id_from_zip(self, zip_path):
        """从压缩包的bm-scripts-box-rc.toml中读取脚本ID"""
        with zipfile.ZipFile(zip_path, 'r') as zf:
            toml_file = self._pick_toml_from_zip(zf.namelist())
            toml_content = zf.read(toml_file).decode('utf-8')
            data = tomllib.loads(toml_content)
            return data['bmscriptsbox']['info']['id']

    TOML_FILENAME = 'bm-scripts-box-rc.toml'

    @classmethod
    def _pick_toml_from_zip(cls, names: list) -> str:
        """从 zip 条目名中选取配置文件：取层级最浅者；同层级出现多个则报错。"""
        matches = [n for n in names
                   if n.endswith(cls.TOML_FILENAME) and not n.endswith('/')]
        if not matches:
            raise BmError('install.config.missing')
        matches.sort(key=lambda n: (n.count('/'), len(n)))
        top_depth = matches[0].count('/')
        same_depth = [n for n in matches if n.count('/') == top_depth]
        if len(same_depth) > 1:
            raise BmError('install.config.multiple', file=cls.TOML_FILENAME)
        return matches[0]

    def find_toml_file(self, script_dir):
        """定位目录下的脚本配置文件：取层级最浅者；同层级出现多个则报错。"""
        script_path = Path(script_dir)
        files = list(script_path.rglob(self.TOML_FILENAME))
        if not files:
            raise BmError('install.config.missing')
        files.sort(key=lambda p: (len(p.relative_to(script_path).parts), str(p)))
        top_depth = len(files[0].relative_to(script_path).parts)
        same_depth = [p for p in files
                      if len(p.relative_to(script_path).parts) == top_depth]
        if len(same_depth) > 1:
            raise BmError('install.config.multiple', file=self.TOML_FILENAME)
        return files[0]


    def read_toml_from_dir(self, script_dir: str) -> ScriptLoadResult:
        """读取文件夹下toml配置文件、用于云端按照"""
        try:
            script_path = Path(script_dir)
            try:
                toml_file = self.find_toml_file(script_path)
            except (FileNotFoundError, ValueError) as e:
                return ScriptLoadResult(success=False, error_messages=[str(e)])
            with open(toml_file, 'rb') as f:
                data = tomllib.load(f)

        except Exception as e:
            return ScriptLoadResult(success=False, error_messages=[f"文件读取失败: {str(e)}"])

        return self.serialize_toml_data(data, script_dir)

    def serialize_toml_data(self, toml_data: dict, script_dir: str) -> ScriptLoadResult:
        """将原始字典转换为经过校验的模型对象"""
        root_data = toml_data.get('bmscriptsbox')
        if not root_data:
            return ScriptLoadResult(success=False, error_messages=["配置文件格式错误：缺少 [bmscriptsbox] 根节点"])

        # --- 定义语义化映射表 (汉化) ---
        LOC_MAP = {
            "info": "基本信息",
            "id": "唯一标识(ID)",
            "name": "脚本名称",
            "version": "版本号",
            "environment": "运行环境",
            "language": "编程语言",
            "entry": "入口文件",
            "triggers": "触发器设置",
            "context_menu": "右键菜单",
            "shortcut": "快捷键",
            "inputs": "输入参数",
            "outputs": "输出参数",
            "params": "运行参数",
            "type": "参数类型",
            "default": "默认值",
            "required": "是否必填",
            "choices": "可选值列表",
            "description": "参数描述",
            "secret": "是否敏感参数",
            "node": "可作为节点",
            "compat": "兼容性要求",
            "box_version": "最低盒子版本",
            "notes": "运行条件说明",
            "enabled": "是否启用"
        }

        try:
            # 执行校验
            script_obj = ScriptTomlConfig.model_validate(
                root_data,
                context={"script_dir": script_dir}
            )
            return ScriptLoadResult(success=True, config=script_obj)

        except ValidationError as e:
            semantic_errors = []

            for error in e.errors():
                loc_path = " -> ".join([LOC_MAP.get(str(l), str(l)) for l in error['loc']])
                #  语义化错误原因
                err_type = error['type']
                # 默认保留 Pydantic 的原始消息作为保底；BmError 会带 "Value error, " 前缀
                err_msg = error['msg'].removeprefix("Value error, ")

                if err_type == "uuid_parsing":
                    err_msg = "不是有效的 UUID 格式 (标准格式如: xxxxxxxx-xxxx-...)"
                elif err_type == "string_too_short":
                    err_msg = "不能为空 (至少需要 1 个字符)"
                elif err_type == "string_pattern_mismatch":
                    # 针对版本号这种正则匹配
                    if "version" in str(error['loc']):
                        err_msg = "格式不正确 (应为数字组成的语义化版本，如: 1.0.0)"
                    else:
                        err_msg = "格式校验不通过"
                elif err_type == "missing":
                    err_msg = "此项为必填项，但配置文件中缺失"

                # C. 获取输入值
                input_val = error.get('input', '无')

                # 组装成最终的语义化消息；业务错误码文案已完整，不再拼字段路径与当前值
                if err_type == "value_error":
                    detail = f"❌ {err_msg}"
                else:
                    detail = f"❌ 【{loc_path}】: {err_msg} (当前值: '{input_val}')"
                semantic_errors.append(detail)

            return ScriptLoadResult(success=False, error_messages=semantic_errors)


