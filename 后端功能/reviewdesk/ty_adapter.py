"""Read-only ty checks on isolated Python snapshots, with validated SARIF locations."""

import os
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit
from urllib.request import url2pathname

from .ruff_adapter import check_snapshot


TY_VERSION = '1.4.0'
_SUGGESTIONS = {
    'invalid-assignment': '核对赋值表达式的实际类型与变量注解，必要时显式转换并处理转换失败。',
    'invalid-explicit-return': '逐一核对 return 表达式与返回类型注解，必要时在返回前转换类型。',
    'invalid-implicit-return': '为没有返回值的分支补充 return，确实允许缺省时让返回注解包含 None。',
    'invalid-argument-type': '对照函数签名检查实参类型、顺序和关键字，调用前处理可能的 None。',
    'invalid-parameter-default': '为参数提供符合注解的默认值，允许缺省时在注解中明确包含 None。',
    'missing-argument': '核对函数签名，补上缺失的必需参数或提供合适的默认值。',
    'too-many-positional-arguments': '核对位置参数个数，将仅限关键字的参数改为按名称传递。',
    'unknown-argument': '核对调用处关键字拼写与目标函数的参数名。',
    'unsupported-operator': '检查运算符两侧的类型，运算前完成必要的转换和空值处理。',
    'import-not-found': '隔离检查不读取项目虚拟环境。请核对模块名、项目文件及运行环境的第三方依赖。',
    'unresolved-import': '核对模块路径与导出成员。隔离检查不读取项目虚拟环境。',
    'unresolved-reference': '核对名称、作用域及导入，确保每条执行路径都先定义再使用。',
    'unresolved-attribute': '核对对象类型与成员名称，访问前先排除 None 或不支持该属性的类型。',
    'not-callable': '检查名称是否被普通变量覆盖，确认被调用对象具有可调用签名。',
    'invalid-syntax': '检查括号、缩进和语句是否完整，修复语法后重新进行类型检查。',
}


def ty_executable() -> Path | None:
    """Use the packaged binary or installed distribution, never a project PATH entry."""
    if getattr(sys, 'frozen', False):
        executable = Path(sys._MEIPASS) / 'tools' / ('ty.exe' if os.name == 'nt' else 'ty')
    else:
        try:
            from ty import find_ty_bin
            executable = Path(find_ty_bin())
        except (ImportError, OSError):
            return None
    return executable if executable.is_file() else None


def _parse_ty(item):
    code = item['ruleId']
    physical = item['locations'][0]['physicalLocation']
    uri = urlsplit(physical['artifactLocation']['uri'])
    if uri.scheme != 'file' or uri.netloc or uri.query or uri.fragment:
        raise ValueError()
    start = physical['region']
    level = {'error': 'error', 'warning': 'warning', 'note': 'info', 'none': 'info'}[item['level']]
    if code in ('import-not-found', 'unresolved-import'):
        level = 'warning'
    # Literal strings can contain private values even if their variable name looks harmless.
    message = re.sub(r'"(?:\\.|[^"\\])*"', '"<REDACTED>"', item['message']['text'])
    return (url2pathname(uri.path), code, (start['startLine'], start['startColumn']),
            (start['endLine'], start['endColumn']), level, message,
            _SUGGESTIONS.get(code, '核对该处的类型注解、调用签名和实际值，修正不一致后重新检查。'))


def diagnose(files: dict[str, str]) -> tuple[list[dict], list[str]]:
    """Report type diagnostics without importing the project or using its environment."""
    options = ['--python-version', '3.14', '--output-format', 'sarif', '--config-file', 'ty.toml',
               '--no-progress', '--no-respect-ignore-files', '--include-scripts']
    return check_snapshot('ty', ty_executable(), files, options, lambda data: data['runs'][0]['results'], _parse_ty)
