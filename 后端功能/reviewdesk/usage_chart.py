"""Local-calendar totals from durable, one-row-per-request cloud receipts."""

import json
import re
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation

_MODEL = re.compile(r"(?:deepseek|gpt)-[a-z0-9][a-z0-9.-]{0,91}", re.ASCII)
_UNKNOWN_MODEL = "未标明模型"


def _instant(timestamp):
    if not isinstance(timestamp, str) or len(timestamp) > 64:
        return None
    try:
        instant = datetime.fromisoformat(timestamp)
        if instant.tzinfo is None:
            instant = instant.replace(tzinfo=UTC)
        instant = instant.astimezone(UTC)
        if instant.year in (1, 9999):
            instant.astimezone()  # Validate local representability before indexing a boundary date.
        return instant
    except (ValueError, OverflowError, OSError):
        return None


def _receipt(raw):
    try:
        value = json.loads(raw or "{}")
    except (ValueError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


def calendar_entry(status: str, usage: dict, updated_at: str) -> tuple[str, str | None]:
    """Normalize the bounded receipt timestamp once, independent of the current display timezone."""
    instant = _instant(usage.get("recorded_at")) or _instant(updated_at)
    if (status not in ("submitted", "response_received", "failed_with_usage", "outcome_unknown")
            or usage.get("provider") not in ("", None, "openai", "deepseek") or instant is None):
        return "", None
    model = usage.get("model")
    if not isinstance(model, str) or len(model) > 96 or not _MODEL.fullmatch(model):
        model = _UNKNOWN_MODEL
    return instant.isoformat(), model


def _calendar_snapshot(db):
    """Index changed receipts in bounded batches, then keep a consistent read snapshot."""
    while True:
        db.execute("BEGIN")
        if not db.execute("SELECT 1 FROM receipt_calendar WHERE instant IS NULL LIMIT 1").fetchone():
            return
        db.commit()
        db.execute("BEGIN IMMEDIATE")
        rows = db.execute("""
            SELECT c.job_id,r.status,r.updated_at,
                   CASE WHEN length(CAST(r.usage AS BLOB)) <= 16384 THEN r.usage END AS receipt
            FROM receipt_calendar c LEFT JOIN usage_receipts r ON r.job_id=c.job_id
            WHERE c.instant IS NULL LIMIT 512
        """)
        batch = [(*calendar_entry(row["status"], _receipt(row["receipt"]), row["updated_at"]), row["job_id"])
                 for row in rows]
        db.executemany("UPDATE receipt_calendar SET instant=?,model=? WHERE job_id=?", batch)
        db.commit()


def _money(value):
    """Receipt amounts are estimates already computed at the time of the request."""
    if not isinstance(value, (str, int, float)) or isinstance(value, bool) or len(str(value)) > 48:
        return None
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        return None
    exponent = amount.as_tuple().exponent
    if isinstance(exponent, int) and -16 <= exponent <= 10 and 0 <= amount < 10**10:
        return amount
    return None


def _empty():
    return {"count": 0, "input": None, "output": None, "tokens": None,
            "cny": None, "usd": None, "unknown_usage": 0, "unknown_price": 0}


def _add(row, prompt, completion, cny, usd):
    row["count"] += 1
    if prompt is None:
        row["unknown_usage"] += 1
        return
    row["input"] = (row["input"] or 0) + prompt
    row["output"] = (row["output"] or 0) + completion
    row["tokens"] = row["input"] + row["output"]
    if cny is None:
        row["unknown_price"] += 1
    else:
        row["cny"] = (row["cny"] or 0) + cny
    if usd is not None:
        row["usd"] = (row["usd"] or 0) + usd


def weekly_usage(work, monday: date, model: str = "") -> dict:
    """Read cloud receipts only. Amounts are known subtotals, never imputed prices."""
    if type(monday) is not date or not isinstance(model, str) or len(model) > 96:
        raise ValueError("请选择有效日期与模型。")
    monday -= timedelta(days=monday.weekday())
    if monday > date.max - timedelta(days=6):
        raise ValueError("请选择完整的自然周。")
    days = [dict(_empty(), date=(monday + timedelta(days=i)).isoformat()) for i in range(7)]
    total = _empty()
    # UTC date bounds include an extra day on both sides. Final bucketing uses
    # the machine's local timezone for each instant, including DST transitions.
    lower = date.fromordinal(max(1, monday.toordinal() - 1)).isoformat()
    upper = date.fromordinal(min(date.max.toordinal(), monday.toordinal() + 7)).isoformat() + "Z"
    # This table is upserted by job_id. Joining reports, proposals or task results
    # would count a single response more than once and could fetch private source.
    with work.store.connect() as db:
        _calendar_snapshot(db)
        models = [row[0] for row in db.execute(
            "SELECT DISTINCT model FROM receipt_calendar WHERE model IS NOT NULL ORDER BY model")]
        first = db.execute("SELECT MIN(instant) FROM receipt_calendar WHERE instant>''").fetchone()[0]
        earliest = datetime.fromisoformat(first).astimezone().date() if first else None
        rows = db.execute("""
            SELECT c.instant,CASE WHEN length(CAST(r.usage AS BLOB)) <= 16384 THEN r.usage END AS receipt
            FROM receipt_calendar c JOIN usage_receipts r ON r.job_id=c.job_id
            WHERE c.instant BETWEEN ? AND ? AND (?='' OR c.model=?)
        """, (lower, upper, model, model))
        for row in rows:
            day = datetime.fromisoformat(row["instant"]).astimezone().date()
            index = (day - monday).days
            if not 0 <= index < 7:
                continue
            usage = _receipt(row["receipt"])
            prompt, completion = usage.get("prompt_tokens"), usage.get("completion_tokens")
            if usage.get("actual") is not True or not all(
                    type(n) is int and 0 <= n <= 2_000_000 for n in (prompt, completion)):
                prompt = completion = cny = usd = None
            else:
                cny = _money(usage.get("estimated_cost_cny"))
                usd = _money(usage.get("estimated_cost_usd"))
            for bucket in (days[index], total):
                _add(bucket, prompt, completion, cny, usd)
    for bucket in (*days, total):
        for currency in ("cny", "usd"):
            if bucket[currency] is not None:
                bucket[currency] = format(bucket[currency], "f")
    return {"models": models, "monday": monday.isoformat(), "days": days, "total": total,
            "earliest": earliest.isoformat() if earliest else None}
