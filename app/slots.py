import re
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation

BJ = timezone(timedelta(hours=8))


class Problem(Exception):
    def __init__(self, code, message, **info):
        self.result = dict(ok=False, code=code, message=message, **info)
        super().__init__(message)


def parse_day(value, today):
    offsets = {"今天": 0, "明天": 1, "后天": 2}
    if value in offsets:
        d = today + timedelta(days=offsets[value])
    elif re.fullmatch(r"周[一二三四五六日天]", value):
        d = today + timedelta(
            days=("一二三四五六日".index(value[1].replace("天", "日")) - today.weekday()) % 7
        )
    else:
        try:
            d = date.fromisoformat(value)
        except ValueError:
            raise Problem("bad_date", "请输入今天、明天、后天、周几或 YYYY-MM-DD。")
    if not 0 <= (d - today).days < 14:
        raise Problem("bad_date", "只支持北京时间今天起 14 天内。")
    return d


def parse_time(value):
    m = re.fullmatch(r"([01]?\d|2[0-3])(?::([0-5]\d))?", value)
    if not m:
        raise Problem("bad_time", "时间请用 24 小时制，例如 19-21 或 19:30-20:30。")
    return f"{int(m[1]):02d}:{m[2] or '00'}"


def parse_span(value):
    start, sep, end = value.partition("-")
    a, b = parse_time(start), parse_time(end) if sep else None
    if b and b <= a:
        raise Problem("bad_time", "结束时间必须晚于开始时间，暂不支持跨日。")
    return a, b


def price_of(raw):
    try:
        n = Decimal(str(raw))
        if n.is_finite() and 0 <= n <= 100000 and n.as_tuple().exponent >= -2:
            return n
    except InvalidOperation:
        pass
    return None


def list_slots(days, day, now, sport):
    real = {date.fromisoformat(item["date"]): item["slots"] for item in days}
    if not real or day not in real and (day <= max(real) or sport != "badminton"):
        raise Problem("no_schedule", "场馆未返回当天时段，无法判断余量。")
    template = day not in real
    rows = []
    for slot in real[min(real)] if template else real[day]:
        a, b = [parse_time(slot[k]) for k in ("startTime", "endTime")]
        if a >= b:
            raise Problem("bad_schedule", "场馆时段异常。")
        # Same release rules as booking_plan.release_moment and the web calendar.
        offset = 1 if "12:00" <= a < "14:00" else 6
        release = (
            datetime.combine(day - timedelta(days=offset), time(12), BJ)
            if sport == "badminton"
            else None
        )
        if datetime.combine(day, time.fromisoformat(a), BJ) <= now:
            state = "past"
        elif not template and slot.get("status") == "候补":
            state = "waitlist"
        elif release and release > now and (template or not slot.get("bookable")):
            state = "scheduled"
        elif template:
            state = "unknown"
        elif slot.get("bookable") is True:
            state = "available"
        else:
            state = "unavailable"
        rows.append(
            {
                "date": str(day),
                "startTime": a,
                "endTime": b,
                "state": state,
                "estimatedReleaseAt": release.isoformat() if release else None,
                "template": template,
                "price": None if template else slot.get("price"),
                "remaining": None if template else slot.get("surplusNum"),
            }
        )
    return sorted(rows, key=lambda r: r["startTime"])


def select(rows, span):
    if not span:
        return rows
    a, b = span
    picked = (
        [r for r in rows if r["startTime"] == a]
        if not b
        else [r for r in rows if a <= r["startTime"] < b]
    )
    if (
        not picked
        or picked[0]["startTime"] != a
        or (b and picked[-1]["endTime"] != b)
        or (not b and len(picked) != 1)
        or any(x["endTime"] != y["startTime"] for x, y in zip(picked, picked[1:]))
    ):
        raise Problem("no_exact_match", "没有完整匹配的连续时段，请先查当天时段表。")
    return picked
