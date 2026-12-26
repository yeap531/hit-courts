"""Venue discovery, validated selection and order boundary."""

import time
from dataclasses import replace
from datetime import datetime, timedelta

import booking
from session import Account, now
from slots import Problem, list_slots, price_of, select


def sports():
    return [{"sport": key, "label": val["label"]} for key, val in booking.SPORTS.items()]


def category(s):
    for key, desc in booking.SPORTS.items():
        if s in (key, desc["label"], desc["keyword"], desc["keyword"] + "球", desc["label"] + "场"):
            return key
    raise Problem("bad_sport", "项目不支持。", sports=sports())


def places(ctx):
    rows = booking.ok(booking.call(ctx, "/api/index/place"), "场馆")["data"]
    return {
        p["id"]: " ".join(p["name"].split()) for p in rows if type(p.get("id")) is int and p.get("name")
    }


def projects(ctx, place):
    items = booking.ok(booking.call(ctx, "/api/organization/sport/list", {"placeId": place}), "项目")[
        "data"
    ]
    return [s for s in items if type(s.get("id")) is int and s.get("name")]


def lookup(ctx, place, venue):
    pairs = []
    for item in projects(ctx, place):
        for key, desc in booking.SPORTS.items():
            if desc["keyword"] in item["name"]:
                pairs.append(
                    (
                        dict(
                            sport=key,
                            sportId=item["id"],
                            sportName=item["name"],
                            placeId=place,
                            venue=venue,
                        ),
                        item,
                    )
                )
    return pairs


def discover(account, sport=None, place=None):
    names = account.read(places)
    if place is not None and place not in names:
        raise Problem("unknown_venue", "当前账号查不到该场馆。")
    matches = []
    failed = []
    # Retain only public IDs and labels. Never reuse availability or pricing.
    catalog = account.state.data.setdefault("catalog", {})
    stamp = now()
    queried = 0
    for number, name in names.items():
        if place and place != number:
            continue
        saved = catalog.get(str(number))
        if (
            not place
            and saved
            and saved["name"] == name
            and timedelta(0) <= stamp - datetime.fromisoformat(saved["at"]) < timedelta(hours=4)
        ):
            pairs = [(entry, {"id": entry["sportId"]}) for entry in saved["entries"]]
        else:
            if queried:
                time.sleep(0.32)
            queried += 1
            try:
                pairs = account.read(lambda ctx, n=number, v=name: lookup(ctx, n, v))
            except booking.AuthExpired:
                raise
            except (booking.BookingError, OSError, ValueError, KeyError, TypeError):
                failed.append(dict(placeId=number, venue=name))
                continue
            catalog[str(number)] = {
                "at": stamp.isoformat(),
                "name": name,
                "entries": [m for m, _ in pairs],
            }
        matches.extend(pair for pair in pairs if not sport or pair[0]["sport"] == sport)
    if queried:
        account.state.save()
    return matches, failed


def read_calendar(account, args, day):
    choices, failed = discover(account, args.sport, args.place_id)
    if args.sport_id:
        choices = [pair for pair in choices if pair[0]["sportId"] == args.sport_id]
    if not choices:
        raise Problem("no_match", "没有匹配场馆或项目，先用 venues 核实。", unreadable=failed)
    if args.cmd == "book" and (len(choices) != 1 or failed):
        raise Problem(
            "choose_venue", "请明确选择场馆和项目。", venues=[m for m, _ in choices], unreadable=failed
        )
    result = []
    for idx, (meta, item) in enumerate(choices):
        if idx:
            time.sleep(0.32)
        try:
            days = account.read(
                lambda ctx, meta=meta, item=item: booking.public_days(
                    booking.days(replace(ctx, place_id=meta["placeId"]), item)
                )
            )
            rows = list_slots(days, day, now(), meta["sport"])
            if args.cmd == "book":
                rows = select(rows, args.span)
            elif args.span:
                start, end = args.span
                rows = [
                    s
                    for s in rows
                    if (
                        s["startTime"] == start
                        if not end
                        else start <= s["startTime"] and s["endTime"] <= end
                    )
                ]
            result.append({**meta, "date": str(day), "slots": rows})
        except (Problem, booking.AuthExpired) as exc:
            if args.cmd == "book" or not isinstance(exc, Problem) or exc.result["code"] != "no_schedule":
                raise
            failed.append(dict(**meta, reason="no_schedule"))
        except (booking.BookingError, OSError, ValueError, TypeError, KeyError):
            if args.cmd == "book":
                raise
            failed.append(dict(**meta, reason="read_failed"))
    return dict(
        calendars=result, unreadable=failed, unpaid=account.profile["unpaid"], asOf=now().isoformat()
    )


def reserve(state, account, args, day):
    result = read_calendar(account, args, day)
    if args.cmd == "slots":
        return result
    calendar = result["calendars"][0]
    rows = calendar["slots"]
    costs = [price_of(s["price"]) for s in rows]
    estimate = str(sum(costs)) if None not in costs else None
    conflicts = [
        p
        for p in state.data["plans"]
        if p["date"] == str(day)
        and p["state"] not in ("skipped", "failed")
        and any(p["startTime"] < r["endTime"] and p["endTime"] > r["startTime"] for r in rows)
    ]
    blocked = []
    if not rows or any(r["state"] not in ("available", "scheduled") for r in rows):
        blocked.append("slot_unavailable")
    if conflicts:
        blocked.append("check_existing_plan")
    if account.profile["unpaid"] and any(c is None or c > 0 for c in costs):
        blocked.append("unpaid")
    info = dict(
        **calendar,
        estimatedYuan=estimate,
        conflicts=conflicts,
        blocked=blocked,
        unpaid=account.profile["unpaid"],
    )
    if not args.submit:
        return dict(status="preview", **info)
    if blocked:
        raise Problem("blocked", "未提交，请核对阻止原因。", **info)
    if any(r["state"] == "scheduled" for r in rows) and not state.automatic():
        raise Problem("scheduler_required", "未启用定时执行，未写入计划。")
    if any(starts(r) <= now() for r in rows):
        raise Problem("past", "时段已开始，未提交。")
    plans = state.data["plans"]
    new = []
    for r in rows:
        p = {k: v for k, v in calendar.items() if k != "slots"}
        p.update({k: r[k] for k in ("startTime", "endTime", "price")})
        p.update(
            id=len(plans) + 1,
            state="waiting",
            orderId=None,
            fireAt=r["estimatedReleaseAt"] if r["state"] == "scheduled" else now().isoformat(),
        )
        plans.append(p)
        new.append(p)
    state.save()
    for p in new:
        if datetime.fromisoformat(p["fireAt"]) <= now():
            execute(state, account, p)
    return dict(status="plan_created", targets=new)


def starts(row):
    return datetime.fromisoformat(row["date"] + "T" + row["startTime"] + ":00+08:00")


def prepare(ctx, p):
    ctx = replace(ctx, place_id=p["placeId"])
    if places(ctx).get(p["placeId"]) != p["venue"]:
        raise Problem("venue_changed", "场馆已变更。")
    item = next(
        (
            item
            for meta, item in lookup(ctx, p["placeId"], p["venue"])
            if all(meta[k] == p[k] for k in ("sportId", "sport", "sportName"))
        ),
        None,
    )
    if not item:
        raise Problem("sport_changed", "场馆项目已变更。")
    return ctx, item


def execute(state, account, p):
    fire = datetime.fromisoformat(p["fireAt"])
    if starts(p) <= now() or now() > fire + timedelta(seconds=90):
        p.update(state="skipped", reason="missed_window")
        state.save()
        return

    def preflight(c):
        ctx, item = prepare(c, p)
        time.sleep(max(0, (fire - now()).total_seconds()))
        for n in range(4):
            try:
                choice = booking.available_area(ctx, item, p["date"], p["startTime"], p["endTime"])
                break
            except booking.NotReleased:
                if n == 3:
                    raise
                time.sleep(1)
        actual = price_of(choice.get("price"))
        expected = price_of(p["price"])
        if expected is not None and (actual is None or actual > expected):
            raise Problem("price_changed", "价格上涨或无法核实，未下单。")
        if booking.me(ctx)["unpaid"] and actual != 0:
            raise Problem("unpaid", "有待支付订单。")
        pre, path, body = booking.order_request(
            ctx, item, choice, p["date"], p["startTime"], p["endTime"]
        )
        booking.precheck(ctx, pre)
        body["code"] = booking.captcha(ctx)
        return ctx, path, body

    try:
        ctx, path, body = account.read(preflight)
        if starts(p) <= now() or now() > fire + timedelta(seconds=90):
            raise Problem("missed_window", "错过执行窗口。")
    except Exception as exc:
        p.update(
            state="failed",
            reason=exc.result["code"] if isinstance(exc, Problem) else "preparation_failed",
        )
        state.save()
        return
    # Durable write BEFORE sending. A crash at any point past this line cannot requeue.
    p.update(state="unknown", reason="verify_in_app")
    state.save()
    try:
        order = booking.submit_order(ctx, path, body)
        if type(order) is int and order > 0:
            p.update(state="done", orderId=order, reason=None)
    except Exception:
        return
    state.save()


def tick(state):
    due = sorted([p for p in state.data["plans"] if p["state"] == "waiting"], key=lambda p: p["fireAt"])
    current = now()
    for p in due:
        if current > datetime.fromisoformat(p["fireAt"]) + timedelta(seconds=90) or starts(p) <= current:
            p.update(state="skipped", reason="missed_window")
    due = [p for p in due if p["state"] == "waiting"]
    near = [p for p in due if datetime.fromisoformat(p["fireAt"]) <= current + timedelta(seconds=80)]
    auth = state.data.get("auth", {})
    state.data["lastTick"] = current.isoformat()
    state.save()
    if not state.data.get("owner") or auth.get("paused"):
        return {"status": "needs_login"}
    lead = (datetime.fromisoformat(due[0]["fireAt"]) - current).total_seconds() if due else None
    interval = timedelta(minutes=10 if lead is not None and lead < 3600 else 240)
    last = auth.get("lastVerified")
    if not near and last and current - datetime.fromisoformat(last) < interval:
        return {"status": "idle"}
    retry = state.data.get("nextProbe")
    if not near and retry and current < datetime.fromisoformat(retry):
        return {"status": "cooldown"}
    state.data["nextProbe"] = (current + timedelta(minutes=10)).isoformat()
    state.save()
    account = Account(state)
    if near:
        time.sleep(max(0, lead - 18))
    account.check()
    for p in near:
        execute(state, account, p)
    return {"status": "checked", "targets": near}
