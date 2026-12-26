# -*- coding: utf-8 -*-
"""场馆站业务链：登录态校验、时段/场地查询、真实下单。"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from typing import Any

import venue

SPORTS = {
    "badminton": {"label": "羽毛球", "keyword": "羽毛球"},
    "gym": {"label": "健身房", "keyword": "健身"},
    "table_tennis": {"label": "乒乓球馆", "keyword": "乒乓"},
    "swim": {"label": "游泳馆", "keyword": "游泳"},
}
DEFAULT_SPORT = "badminton"
MAX_CAPTCHA_ATTEMPTS = 15


class BookingError(RuntimeError):
    pass


class AuthExpired(BookingError):
    pass


class NotReleased(BookingError):
    """时段还没放出或暂无可选场地，可在放场窗口内重试。"""


class OrderRejected(BookingError):
    """场馆明确拒绝了这笔订单，没有产生订单，可以换验证码再试。"""


@dataclass(frozen=True)
class Ctx:
    token: str
    server_pub: Any
    place_id: int


def context(token: str, place_id: int) -> Ctx:
    try:
        server_pub = venue.fetch_server_pub(token)
    except venue.VenueAuthenticationError:
        raise AuthExpired("登录已失效") from None
    except venue.VenueHttpError as exc:
        if exc.status in (401, 403):
            raise AuthExpired("登录已失效") from None
        raise BookingError(f"场馆服务异常（HTTP {exc.status}）") from None
    return Ctx(token, server_pub, place_id)


def call(ctx: Ctx, path: str, payload: dict | None = None, *, empty: bool = False) -> dict:
    try:
        if empty:
            response = venue.biz(path, None, ctx.token, ctx.server_pub, raw_body="")
        else:
            response = venue.biz(path, payload or {}, ctx.token, ctx.server_pub)
    except venue.VenueHttpError as exc:
        if exc.status in (401, 403):
            raise AuthExpired("登录已失效") from None
        raise BookingError(f"场馆服务异常（HTTP {exc.status}）") from None
    except OSError as exc:
        raise BookingError(f"连接场馆服务失败：{exc}") from None
    if not isinstance(response, dict) or "_raw" in response or "_decfail" in response:
        raise BookingError("场馆服务响应无法解析")
    return response


def ok(response: dict, label: str) -> dict:
    if response.get("code") == 0:
        return response
    if response.get("code") in (401, 403):
        raise AuthExpired("登录已失效")
    raise BookingError(
        f"{label}失败：{response.get('msg') or response.get('message') or '远端未说明原因'}"
    )


def me(ctx: Ctx) -> dict:
    data = ok(call(ctx, "/api/me/get"), "获取个人信息").get("data") or {}
    if not isinstance(data, dict) or type(data.get("hasUnPay")) is not bool:
        raise BookingError("场馆个人资料异常，无法确认未支付状态")
    return {"name": str(data.get("trueName") or ""), "unpaid": data["hasUnPay"]}


def days(ctx: Ctx, sport_item: dict) -> list[dict]:
    data = (
        ok(
            call(ctx, "/api/place/time/get2", {"placeId": ctx.place_id, "sportId": sport_item["id"]}),
            "获取时段",
        ).get("data")
        or []
    )
    return [day for day in data if isinstance(day, dict)]


def slot_status(slot: dict) -> tuple[str, bool]:
    message = str(slot.get("areaStateMes") or "")
    substitute = slot.get("substituteStatus") is True or "候补" in message
    try:
        surplus = float(slot.get("surplusNum") or 0)
    except (TypeError, ValueError):
        surplus = 0
    if (
        slot.get("state") == 1
        and slot.get("appointmentStatus") in (None, 0)
        and surplus > 0
        and not substitute
    ):
        return "可预约", True
    return ("候补", False) if substitute else ("不可预约", False)


def public_days(raw_days: list[dict]) -> list[dict]:
    result = []
    for day in raw_days:
        slots = []
        for slot in day.get("timeData") or []:
            status, bookable = slot_status(slot)
            slots.append(
                {
                    "startTime": slot.get("startTime"),
                    "endTime": slot.get("endTime"),
                    "price": slot.get("price"),
                    "surplusNum": slot.get("surplusNum"),
                    "status": status,
                    "bookable": bookable,
                }
            )
        result.append({"date": day.get("date"), "slots": slots})
    return result


def available_area(ctx: Ctx, sport_item: dict, date: str, start_time: str, end_time: str) -> dict:
    """放场窗口内直接查场地，不先拉整张时段表；未放出或暂无场地都按 NotReleased 重试。"""
    response = call(
        ctx,
        "/api/place/time/sessionUsed",
        {
            "placeId": ctx.place_id,
            "sportId": sport_item["id"],
            "date": date,
            "startTime": start_time,
            "endTime": end_time,
            "allowbundling": sport_item.get("allowbundling"),
        },
    )
    if response.get("code") in (401, 403):
        raise AuthExpired("登录已失效")
    if response.get("code") != 0:
        raise NotReleased(str(response.get("msg") or "该时段尚未开放")[:60])
    for area in (response.get("data") or {}).get("allowList") or []:
        if (
            isinstance(area, dict)
            and area.get("state") in (0, 1)
            and "候补" not in str(area.get("stateMes") or "")
        ):
            return area
    raise NotReleased("暂无可用场地")


def captcha(ctx: Ctx) -> int:
    from captcha import solve

    for _ in range(MAX_CAPTCHA_ATTEMPTS):
        response = ok(call(ctx, "/verifyOrderCode", empty=True), "获取验证码")
        image = base64.b64decode(str(response["data"]["baseCode"]).split(",", 1)[-1])
        answer = solve(image)
        if answer is None:
            continue
        check = call(ctx, "/checkOrderVerifyCode", {"code": answer})
        if check.get("code") in (401, 403):
            raise AuthExpired("登录已失效")
        if check.get("code") == 0 and (check.get("data") or {}).get("checkStatus") is True:
            return answer
    raise BookingError("验证码连续识别失败")


def bundled_precheck(ctx: Ctx, sport_item: dict, date: str) -> tuple[str, dict]:
    return "/api/checkSessionType2", {"placeId": ctx.place_id, "sportId": sport_item["id"], "date": date}


def order_request(
    ctx: Ctx, sport_item: dict, area: dict, date: str, start_time: str, end_time: str
) -> tuple[tuple[str, dict], str, dict]:
    """返回 (前置校验请求, 下单路径, 下单 payload)，payload 还缺验证码 code。"""
    if area.get("allowbundling").__class__ is int and area["allowbundling"] == 1:
        payload = {
            "cost": area.get("price"),
            "placeId": ctx.place_id,
            "sportId": sport_item["id"],
            "date": date,
            "startTime": start_time,
            "endTime": end_time,
        }
        return bundled_precheck(ctx, sport_item, date), "/api/order2", payload
    return ("/api/checkSessionType", {"sessionId": area["id"]}), "/api/order", {"sessionId": area["id"]}


def precheck(ctx: Ctx, request: tuple[str, dict]) -> None:
    ok(call(ctx, *request), "预约前置校验")


def submit_order(ctx: Ctx, path: str, payload: dict) -> int:
    response = call(ctx, path, payload)
    order_id = (
        (response.get("data") or {}).get("orderId") if isinstance(response.get("data"), dict) else None
    )
    if response.get("code") == 0 and type(order_id) is int and order_id > 0:
        return order_id
    if (
        type(response.get("code")) is int
        and response["code"] not in (0, 401, 403)
        and response.get("msg")
    ):
        raise OrderRejected("场馆未确认订单")
    raise BookingError("订单结果未知")
