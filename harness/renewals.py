"""Renewal calendar (v0.20.11 Phase B).

Pure calendar math over renewal rows, harness-computed. Dates are
calendar dates, not instants: a renewal dated 2027-02-15 is on
2027-02-15 in every timezone, so parsing takes the date part of an
ISO value and never converts through a timezone (the classic edge
where a UTC-midnight timestamp renders as the previous day west of
Greenwich). "Today" is injectable so month edges, leap years, and
overdue boundaries are testable; the dashboard passes the local
date, which is the seller's calendar day.

Rows in: dicts with account, date (ISO date or datetime string),
amount (number or None), stage, type. Rows with no parseable date
are counted as undated, never placed on a guessed day.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta


def parse_calendar_date(value) -> date | None:
    """An ISO date/datetime as a calendar date, no timezone shift.

    A datetime string keeps its written date part: the record says
    2027-02-15, the calendar shows 2027-02-15.
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if len(text) < 10:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _month_key(day: date) -> str:
    return "%04d-%02d" % (day.year, day.month)


def _add_months(year: int, month: int, count: int) -> tuple[int, int]:
    total = (year * 12 + (month - 1)) + count
    return total // 12, total % 12 + 1


def build_calendar(
    rows: list[dict], today: date | None = None, months: int = 6
) -> dict:
    """Bucket renewal rows into calendar months from today's month.

    Returns {today, months: [{month, label, count, value, items}],
    overdue: [...], windows: {next_30/60/90: {count, value}},
    undated: n, total_count, total_value}. Value sums known amounts
    only; None when no amount in the bucket is known, never 0 for
    unknown. Overdue items also appear in their month bucket when
    that month is in range; the overdue list is the action list.
    """
    today = today or date.today()
    months = max(1, min(int(months or 6), 24))
    buckets: dict[str, list[dict]] = {}
    for offset in range(months):
        year, month = _add_months(today.year, today.month, offset)
        buckets["%04d-%02d" % (year, month)] = []
    overdue: list[dict] = []
    undated = 0
    windows = {30: [], 60: [], 90: []}
    total_value: float | None = None
    total_count = 0
    for row in rows or []:
        day = parse_calendar_date(row.get("date"))
        if day is None:
            undated += 1
            continue
        amount = row.get("amount")
        try:
            amount = float(amount) if amount is not None else None
        except (TypeError, ValueError):
            amount = None
        item = {
            "account": row.get("account"),
            "date": day.isoformat(),
            "days_out": (day - today).days,
            "amount": amount,
            "stage": row.get("stage"),
            "type": row.get("type"),
            "name": row.get("name"),
        }
        total_count += 1
        if amount is not None:
            total_value = (total_value or 0) + amount
        if day < today:
            overdue.append(item)
        key = _month_key(day)
        if key in buckets:
            buckets[key].append(item)
        for window in windows:
            if today <= day <= today + timedelta(days=window):
                windows[window].append(item)

    def summarize(items: list[dict]) -> dict:
        amounts = [i["amount"] for i in items if i["amount"] is not None]
        return {
            "count": len(items),
            "value": sum(amounts) if amounts else None,
        }

    month_views = []
    for key in sorted(buckets):
        items = sorted(buckets[key], key=lambda i: (i["date"], i["account"] or ""))
        year, month = int(key[:4]), int(key[5:7])
        label = date(year, month, 1).strftime("%B %Y")
        month_views.append({
            "month": key, "label": label, "items": items,
            **summarize(items),
        })
    overdue.sort(key=lambda i: (i["date"], i["account"] or ""))
    return {
        "today": today.isoformat(),
        "months": month_views,
        "overdue": overdue,
        "windows": {
            "next_%dd" % window: summarize(items)
            for window, items in windows.items()
        },
        "undated": undated,
        "total_count": total_count,
        "total_value": total_value,
    }
