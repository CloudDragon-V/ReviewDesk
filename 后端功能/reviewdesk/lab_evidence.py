"""Read the version-bound evidence and virtual employee trace from a Lab export."""

import json
from io import BytesIO
from zipfile import BadZipFile, ZipFile
from zlib import error as CompressionError

from .production_store import bounded_json


ACTORS = {"purchaser": "采购员", "warehouse": "仓管员 / 质检", "production": "生产员", "system": "场景调度器"}


def journal_step(event: object) -> dict | None:
    """Select the employee action fields shared by Lab imports and stored evidence."""
    if not isinstance(event, dict) or not all(isinstance(event.get(key), str) for key in ("actor", "title", "status")):
        return None
    if not isinstance(event.get("detail", ""), str) or type(event.get("sim_minute")) is not int or event["sim_minute"] < 0:
        return None
    return {"actor": event["actor"], "title": event["title"], "detail": event.get("detail", ""),
            "status": event["status"], "sim_minute": event["sim_minute"]}


def _member(archive: ZipFile, name: str, limit: int) -> bytes:
    entries = [entry for entry in archive.infolist() if entry.filename == name]
    if len(entries) != 1:
        if not entries and name == "reviewdesk-evidence.json":
            raise ValueError("请先在 ReviewDesk Lab 中绑定代码版本模板，再导出实验包。")
        raise ValueError(f"实验包需要一份 {name}。")
    if entries[0].file_size > limit:
        raise ValueError(f"实验包中的 {name} 超过大小限制。")
    return archive.read(entries[0])


def preview_lab_evidence(contents: bytes) -> dict:
    try:
        with ZipFile(BytesIO(contents)) as archive:
            evidence = json.loads(_member(archive, "reviewdesk-evidence.json", 262144))
            trace = _member(archive, "events.jsonl", 16 * 1024 * 1024)
        metrics = evidence.get("metrics") if isinstance(evidence, dict) else None
        if not isinstance(metrics, dict) or not isinstance(metrics.get("run_id"), str) or not metrics["run_id"]:
            raise ValueError("实验摘要缺少运行编号。")
        steps = []
        for line in trace.splitlines():
            if not line.strip():
                continue
            event = json.loads(line)
            if not isinstance(event, dict) or event.get("run_id") != metrics["run_id"]:
                raise ValueError("实验步骤与摘要中的运行编号不一致。")
            step = journal_step(event)
            if step is None:
                raise ValueError("实验步骤缺少人员、时间或动作信息。")
            step["actor"] = ACTORS.get(step["actor"], step["actor"])
            steps.append(step)
        metrics["lab_events"] = sorted(steps, key=lambda item: item["sim_minute"])
        bounded_json(metrics, 65536)
        bounded_json(evidence, 262144)
        return evidence
    except (BadZipFile, CompressionError, EOFError, RuntimeError, UnicodeError, json.JSONDecodeError, RecursionError):
        raise ValueError("实验包内容无法读取，请重新选择 ReviewDesk Lab 导出的 ZIP。") from None
