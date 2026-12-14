"""优先复用已导出的文具数据，需要时再查询 Yoseka Stationery 公开目录。"""

import argparse
import csv
import json
import re
import sys
import unicodedata
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

from items import COLUMNS, collect

ROOT = Path(__file__).resolve().parent
EXPORT = re.compile(r"yoseka_[1-9][0-9]{0,2}(?:_[0-9]{8}_[0-9]{6}_[0-9]{6})?\.(?:json|csv)")


def options() -> dict:
    """读取同目录配置，限制每次运行的请求数量和等待时间。"""
    try:
        config = json.loads((ROOT / "config.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        raise ValueError("请确认 config.json 和 main.py 在一起，且配置是有效的 UTF-8 JSON。") from None
    limits = {"count": 250, "max_pages": 5, "timeout_seconds": 120}
    if not isinstance(config, dict) or config.keys() != limits.keys():
        raise ValueError("配置只需填写 count、max_pages 和 timeout_seconds 三项。")
    for key, maximum in limits.items():
        if type(config[key]) is not int or not 1 <= config[key] <= maximum:
            raise ValueError(f"配置项 {key} 应为 1 到 {maximum} 的整数。")
    return config


def safe_cell(value: str) -> str:
    """CSV 中防止表格程序执行公式，JSON 始终保留原值。"""
    leading = unicodedata.normalize("NFKC", value).lstrip()
    return "'" + value if leading.startswith(("=", "+", "-", "@")) else value


def _history() -> list[Path]:
    """按最近修改时间列出本示例的导出文件，JSON 与 CSV 共享文件名。"""
    times = {}
    for path in ROOT.glob("yoseka_*"):
        if EXPORT.fullmatch(path.name) and not path.is_symlink() and path.is_file():
            name = path.with_suffix("")
            times[name] = max(times.get(name, 0), path.stat().st_mtime_ns)
    return sorted(times, key=lambda path: (times[path], path.name), reverse=True)


def _read(path: Path) -> list:
    if path.is_symlink() or not path.is_file():
        return []
    try:
        if path.stat().st_size > 2 * 1024 * 1024:
            raise ValueError
        with path.open(encoding="utf-8-sig", newline="") as source:
            if path.suffix == ".json":
                rows = json.load(source)
                if not isinstance(rows, list):
                    raise ValueError
                return rows
            reader = csv.DictReader(source, strict=True)
            if reader.fieldnames != list(COLUMNS):
                raise ValueError
            rows = []
            for row in reader:
                if None in row or None in row.values():
                    continue
                for name, value in row.items():
                    if value.startswith("'") and safe_cell(value[1:]) == value:
                        row[name] = value[1:]
                rows.append(row)
            return rows
    except (OSError, ValueError, RecursionError, csv.Error):
        print(f"跳过无法读取的文件 {path.name}，原件保留。", flush=True)
        return []


def _saved_rows(history: list[Path]) -> Iterator[object]:
    for name in history:
        yield from _read(name.with_suffix(".json"))
        yield from _read(name.with_suffix(".csv"))


def export(rows: list[dict[str, str]], history: list[Path]) -> None:
    """已有相同结果时直接复用，写新结果时保留所有旧文件。"""
    name = f"yoseka_{len(rows)}"
    for old in history:
        if old.name.split("_")[1] != str(len(rows)):
            continue
        previous_json, previous_csv = old.with_suffix(".json"), old.with_suffix(".csv")
        if _read(previous_json) == rows and _read(previous_csv) == rows:
            print(f"使用已有结果，共 {len(rows)} 款。\n表格  {previous_csv}\n数据  {previous_json}", flush=True)
            return
    if any((ROOT / f"{name}.{ext}").exists() for ext in ("csv", "json")):
        name += datetime.now().strftime("_%Y%m%d_%H%M%S_%f")
    json_path = ROOT / f"{name}.json"
    csv_path = ROOT / f"{name}.csv"
    with json_path.open("x", encoding="utf-8") as output:
        json.dump(rows, output, ensure_ascii=False, indent=2)
        output.write("\n")
    with csv_path.open("x", encoding="utf-8-sig", newline="") as output:
        writer = csv.writer(output, quoting=csv.QUOTE_ALL)
        writer.writerow(rows[0].keys())
        for row in rows:
            writer.writerow(safe_cell(value) for value in row.values())
    print(f"导出完成，共 {len(rows)} 款。\n表格  {csv_path}\n数据  {json_path}", flush=True)


def main(refresh: bool = False) -> int:
    """取得指定数量的不同文具后才导出，主动刷新时忽略历史。"""
    try:
        config = options()
        history = [] if refresh else _history()
        rows = collect(**config, saved=_saved_rows(history))
        export(rows, history)
    except (OSError, ValueError) as exc:
        print(f"未完成。{exc}", file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--refresh", action="store_true", help="忽略本地记录，重新查询库存与价格并另存")
    sys.exit(main(refresh=parser.parse_args().refresh))
