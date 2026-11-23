"""Quality views, requirement snapshots and bounded, read-only review tasks.

Dimensions are independent of defect category, impact and human triage. A valid
source citation is never treated as evidence that a defect was reproduced.
"""

from dataclasses import replace
import hashlib
import json

from .context import redact_secrets
from .models import Finding

DIMENSIONS = ("robustness", "functionality", "efficiency")
DIMENSION_LABELS = dict(zip(DIMENSIONS, ("健壮性", "功能性", "效率性")))
VERIFICATION_STATUSES = {"unverified", "supported", "refuted", "inconclusive"}
SPECIFICATION_SOURCES = {"user_requirement", "interface_contract", "test_expectation", "readme", "comment"}
MAX_SPECIFICATION_CHARS = 8000
DIMENSION_MAPPING_VERSION = "quality-v5-1"

# Mapping concerns explicit rule semantics, never the old category as a whole.
RULE_DIMENSIONS = {
    "PY001": ("functionality",), "PY002": ("robustness",),
    "PY003": ("robustness",), "PY004": ("robustness",),
    "PY005": ("functionality",), "PY006": ("robustness", "functionality"),
    "PY007": ("robustness",), "PY008": ("functionality",),
    "PY009": ("functionality",), "PY010": ("functionality",),
    "PY012": ("functionality",), "PY014": ("robustness",),
    "F821": ("functionality",), "F822": ("functionality",),
    "F823": ("robustness", "functionality"), "QV5_B04": ("robustness",),
    **{f"QV5_E0{n}": ("efficiency",) for n in range(1, 5)},
}

TASKS = (
    ("B01", "robustness", (), "追踪空值和缺键从返回点到使用点，结合上游校验、默认值和字段约定定位遗漏。"),
    ("B02", "robustness", ("PY003", "PY004"), "检查异常被吞、取消或退出被拦截的路径，说明失败后果和合适的异常处理。"),
    ("B03", "robustness", ("PY002",), "检查可变默认值的跨调用修改，区分意外共享、只读使用和有意缓存。"),
    ("B04", "robustness", ("QV5_B04",), "关联资源创建、使用与关闭，检查异常路径的with/finally清理和关闭责任。"),
    ("F01", "functionality", (), "依据登记需求或返回类型，检查各分支返回值与调用者使用是否一致。"),
    ("F02", "functionality", (), "核对需求规定的范围、单位、舍入和状态边界，并通过spec_refs引用对应要求。"),
    ("F03", "functionality", (), "串联业务入口、状态更新、持久化提交和成功返回，定位中断或遗漏的环节。"),
    ("F04", "functionality", ("PY008", "PY010", "PY012"), "依据Python语义检查恒真断言、重复键和固定条件，说明实际影响。"),
    ("E01", "efficiency", ("QV5_E01",), "检查循环中的list成员查找，结合循环次数和列表长度提出方案，并核对set的语义差异。"),
    ("E02", "efficiency", ("QV5_E02",), "检查循环I/O、远程或数据库请求，结合调用次数提出批处理或缓存方案，保持事务和返回顺序。"),
    ("E03", "efficiency", ("QV5_E03",), "检查循环中的重复不变计算，结合变量更新、别名和副作用判断外提或缓存机会。"),
    ("E04", "efficiency", ("QV5_E04",), "检查整量读取和重复列表构造，结合数据规模、遍历方式与资源生命周期提出内存优化。"),
)


def normalize_review_dimensions(value: list[str] | None, *, allow_empty: bool = False) -> list[str]:
    """Validate a selection, returning canonical order without inventing tags."""
    if value is None:
        if allow_empty:
            raise ValueError("问题方向必须是列表；未归类使用空列表。")
        return list(DIMENSIONS)
    if (not isinstance(value, list) or len(value) > 3
            or any(not isinstance(item, str) or item not in DIMENSIONS for item in value)):
        raise ValueError("审查方向只能为健壮性、功能性和效率性。")
    if len(set(value)) != len(value) or (not value and not allow_empty):
        raise ValueError("请至少选择一个审查方向，且不要重复。")
    return [item for item in DIMENSIONS if item in value]


def normalize_specification(value: dict | None) -> dict:
    """Freeze a bounded, redacted requirement snapshot and verify supplied IDs."""
    if value is None or value == {}:
        return {}
    keys = {"text", "title", "source", "version", "confirmed_by", "id", "sha256"}
    if not isinstance(value, dict) or set(value) - keys:
        raise ValueError("需求快照包含不支持的字段。")
    snapshot = {}
    for key, default, maximum in (("text", "", MAX_SPECIFICATION_CHARS), ("title", "", 200),
                                  ("source", "user_requirement", 40), ("version", "", 120),
                                  ("confirmed_by", "", 120)):
        item = value.get(key, default)
        if not isinstance(item, str) or len(item) > maximum or "\x00" in item:
            raise ValueError(f"需求字段 {key} 格式无效或超过长度限制。")
        snapshot[key] = redact_secrets(item.strip())
    if not snapshot["text"]:
        raise ValueError("需求正文不能为空；无需求时请使用空对象。")
    if snapshot["source"] not in SPECIFICATION_SOURCES:
        raise ValueError("未知的需求证据来源。")
    encoded = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    digest = hashlib.sha256(encoded).hexdigest()
    snapshot.update(id="spec-" + digest[:16], sha256=digest)
    if any(key in value and value[key] != snapshot[key] for key in ("id", "sha256")):
        raise ValueError("需求内容与快照标识不一致，请重新预览。")
    return snapshot


def bounded_strings(value: object, *, maximum: int = 8, length: int = 500) -> list[str]:
    """Validate short string lists instead of coercing untrusted model values."""
    if (not isinstance(value, list) or len(value) > maximum
            or any(not isinstance(item, str) or not item.strip() or len(item) > length for item in value)):
        raise ValueError("候选列表字段格式或长度无效。")
    normalized = [redact_secrets(item.strip()) for item in value]
    if len(normalized) != len(set(normalized)):
        raise ValueError("候选列表字段重复。")
    return normalized


def annotate_static_finding(finding: Finding) -> Finding:
    """Apply an explicit rule map only to newly produced static findings."""
    dimensions = list(RULE_DIMENSIONS.get(finding.rule_id, ()))
    condition = finding.condition or "执行到所标记语句时。"
    if finding.rule_id == "PY002":
        condition = "多次调用省略该参数，且函数修改默认对象时，修改会影响后续调用。"
    elif finding.rule_id == "PY004":
        condition = "匹配异常发生，且后续流程依赖该操作成功时。"
    return replace(finding, review_dimensions=dimensions,
                   primary_dimension=dimensions[0] if dimensions else None, condition=condition)


def task_prompt(dimensions: list[str]) -> str:
    """Build a single-flow task checklist with counterevidence requirements."""
    return "\n本次审查方向：" + ", ".join(dimensions) + "\n检查任务：\n" + "\n".join(
        f"{identifier}: {instruction}" for identifier, dimension, _, instruction in TASKS if dimension in dimensions)


def task_coverage(dimensions: list[str], *, model_requested: bool = False, failed: bool = False) -> list[dict]:
    """Distinguish local partial support from an optional model task request."""
    output = []
    for identifier, dimension, rules, instruction in TASKS:
        state = ("not_selected" if dimension not in dimensions else "model_failed" if failed else
                 "model_requested" if model_requested else "static_partial" if rules else "not_covered")
        output.append({"id": identifier, "dimension": dimension, "status": state,
                       "local_rules": list(rules), "instruction": instruction})
    return output
