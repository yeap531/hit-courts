"""No real session, keychain or network. Use the production CLI parser and on-disk plan store."""

import copy
import os
import sys
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import booking
import courts
import hit_cas
import qc
import session
import venue
from slots import Problem

os.umask(0o077)
tmp = tempfile.TemporaryDirectory()
qc.ROOT = Path(tmp.name)
today = session.now().date()
tomorrow = str(today + timedelta(days=1))
future = str(today + timedelta(days=9))
secret = None
events = []


def keychain(data=None):
    global secret
    if data is not None:
        secret = copy.deepcopy(data)
    return copy.deepcopy(secret)


def stop(*a, **kw):
    raise AssertionError("unmocked upstream")


def run(*args, error=None):
    sys.argv = ["qc", *args]
    try:
        data = qc.main()
        assert not error, (error, data)
        return data
    except Problem as e:
        if e.result["code"] != error:
            raise
        return e.result


def reply(path, payload, *args, **kw):
    global expired, mode
    if path == "/api/me/get":
        if expired:
            expired = False
            return dict(code=401)
        return dict(code=0, data=dict(trueName="fixture", hasUnPay=False))
    if path == "/api/index/place":
        return dict(code=0, data=[dict(id=72, name="综合体育中心"), dict(id=81, name="游泳馆")])
    if path == "/api/organization/sport/list":
        return dict(
            code=0,
            data=[
                dict(id=i + 1, name=s, allowbundling=1)
                for i, s in enumerate(
                    ["羽毛球", "健身房", "乒乓球"] if payload["placeId"] == 72 else ["游泳"]
                )
            ],
        )
    if path == "/api/place/time/get2":
        return dict(
            code=0,
            data=[
                dict(
                    date=tomorrow,
                    timeData=[
                        dict(
                            startTime=f"{n}:00",
                            endTime=f"{n + 1}:00",
                            price=10,
                            surplusNum=3 if n != 18 else 0,
                            state=1,
                        )
                        for n in range(17, 22)
                    ],
                )
            ],
        )
    if path == "/api/place/time/sessionUsed":
        return dict(code=0, data=dict(allowList=[dict(state=1, allowbundling=1, price=10)]))
    if path == "/api/checkSessionType2":
        return dict(code=0)
    if path == "/api/order2":
        events.append("order")
        if mode == "drop":
            raise TimeoutError()
        if mode == "missing":
            return dict(code=0, data={})
        if mode == "unauth":
            return dict(code=401, msg="expired")
        if mode == "crash":
            raise KeyboardInterrupt()
        return dict(code=0, data=dict(orderId=297))
    raise AssertionError(path)


def auth(session, name, pw, *a, **kw):
    assert kw["send_sms"] is False
    events.append("password")
    return "test"


expired = False
mode = "ok"
session.keychain = keychain
session.getpass.getpass = lambda prompt: "never-printed"
hit_cas.login = auth
hit_cas.need_captcha = lambda *a: False
hit_cas.venue_token = lambda *a: "new-session"
hit_cas.send_reauth_code = stop
hit_cas.ticket_from_cookie = lambda *a: "test"
venue._http = stop
venue.fetch_server_pub = lambda *a: None
venue.biz = reply
qc.requests.Session.send = stop
booking.captcha = lambda *a: 2
qc.State.automatic = lambda *a: False
run("me", error="login_required")
with (
    patch.object(sys.stdin, "isatty", return_value=True),
    patch.object(sys.stderr, "isatty", return_value=True),
):
    run("login", "--remember")
assert "never-printed" not in (qc.ROOT / "state.json").read_text(encoding="utf-8")
if os.name != "nt":
    assert (qc.ROOT / "state.json").stat().st_mode & 0o777 == 0o600
assert run("status")["auth"]["passwordSaved"]
with qc.locked(qc.ROOT) as state:
    state.data["auth"].pop("retryAt", None)
    state.save()
expired = True
assert run("check")["method"] == "cookie"
assert run("check")["method"] == "cookie" and events == ["password"]
with qc.locked(qc.ROOT) as state:
    state.data["auth"].pop("retryAt", None)
    state.save()
expired = True
hit_cas.ticket_from_cookie = lambda *a: None
assert run("check")["method"] == "keychain" and events == ["password"] * 2
print(
    "PASS separate foreground login, cookie renewal, password fallback, disk does not contain password"
)
assert len(run("venues")["venues"]) == 4
r = run("slots", "明天", "19-21")
assert len(r["calendars"]) == 4
assert all(len(c["slots"]) == 2 and c["slots"][0]["remaining"] == 3 for c in r["calendars"])
for label in ("羽毛球场", "健身房", "乒乓球馆", "游泳馆"):
    preview = run("book", "明天", "19-21", "--sport", label)
    assert preview["estimatedYuan"] == "20" and preview["blocked"] == []
print("PASS 4 sports, 2 places, 8 calendar slots and 4 previews")
assert len(run("plans")["targets"]) == 0
opts = ["--sport", "乒乓球", "--place-id", "72", "--submit"]
run("book", "明天", "18-20", *opts, error="blocked")
for mode, n in [("ok", 19), ("drop", 20), ("missing", 21), ("unauth", 17)]:
    result = run("book", "明天", str(n), *opts)
    assert result["targets"][0]["state"] == ("done" if mode == "ok" else "unknown"), result
    run("book", "明天", str(n), *opts, error="blocked")
assert events.count("order") == 4
print("PASS timeout, body 401, missing order ID, repeats blocked, verified successful order")
opts[1] = "羽毛球"
run("book", future, "19", *opts, error="scheduler_required")
qc.State.automatic = lambda *a: True
assert run("book", future, "19", *opts)["targets"][0]["state"] == "waiting"
with qc.locked(qc.ROOT) as st:
    st.data["plans"][-1]["fireAt"] = session.now().isoformat()
    st.save()
mode = "crash"
try:
    run("tick")
except KeyboardInterrupt:
    pass
assert run("plans", future)["targets"][0]["state"] == "unknown"
run("tick")
assert events.count("order") == 5
print("PASS restart after interrupted order never repeats")
with qc.locked(qc.ROOT) as state:
    state.data["auth"].pop("retryAt", None)
    state.save()
expired = True


def mfa(*a, **kw):
    assert kw["send_sms"] is False
    raise hit_cas.ReAuthRequired(dict(message="manual"))


hit_cas.login = mfa
assert run("check", error="login_required")["reason"] == "multifactor"
assert run("status")["auth"]["paused"] == "multifactor"
assert run("tick")["status"] == "needs_login"
assert len(run("plans")["targets"]) == 5
print("PASS MFA pauses without SMS and plans retained")
# Time jump across a month: preserved local session, expired venue and expired CAS.
original = session.now
hit_cas.login = auth
with (
    patch.object(sys.stdin, "isatty", return_value=True),
    patch.object(sys.stderr, "isatty", return_value=True),
):
    run("login", "--remember")


def ahead():
    return original() + timedelta(days=45)


session.now = ahead
courts.now = ahead
expired = True
assert run("tick")["status"] == "checked"
assert run("status")["auth"]["method"] == "keychain"
print("PASS 45-day-old synthetic state, failed CAS + renewed venue credentials")
with qc.locked(qc.ROOT) as st:
    st.data["auth"].pop("retryAt", None)
    st.save()


# operation failure after valid me must keep cooldown
def forbidden(path, *a, **kw):
    if path == "/api/index/place":
        return dict(code=403)
    return reply(path, *a, **kw)


venue.biz = forbidden
run("venues", error="refresh_failed")
count = events.count("password")
run("venues", error="cooldown")
assert events.count("password") == count
print("PASS repeated 403 with valid me cannot cause repeated login")
venue.biz = reply
with qc.locked(qc.ROOT) as st:
    st.data["auth"].pop("retryAt", None)
    st.save()


def interrupted(path, *a, **kw):
    if path == "/api/me/get":
        return dict(code=0, data={})
    return reply(path, *a, **kw)


venue.biz = interrupted
try:
    run("check")
except booking.BookingError:
    pass
else:
    raise AssertionError("malformed profile accepted")
venue.biz = reply
print("PASS invalid profile not accepted as verified")
with (
    patch.object(sys.stdin, "isatty", return_value=True),
    patch.object(sys.stderr, "isatty", return_value=True),
):
    run("login")
expired = True
assert run("check", error="login_required")["reason"] == "session_expired"
assert secret["password"] == ""
print("PASS session-only login does not retain password")

# Login page and terminal share persistence. Captcha and MFA stay interactive.
from web_login import Flow

flow = Flow(lambda: qc.locked(qc.ROOT))
hit_cas.need_captcha = lambda *a: True
hit_cas.captcha_image = lambda *a: b"fixture-image"
hit_cas.login = mfa
sms = []
hit_cas.send_reauth_code = lambda *a: sms.append(True)
hit_cas.submit_reauth = lambda *a: "fixture-ticket"
form = dict(username=secret["user"], password="synthetic", remember=True)
assert flow.process("/api/login", form)["step"] == "captcha"
assert flow.process("/api/login", dict(form, captcha="fixture"))["step"] == "sms"
assert not sms
assert flow.process("/api/sms", {})["step"] == "verify"
assert flow.process("/api/sms", {}).get("error") and len(sms) == 1
assert flow.process("/api/verify", dict(code="fixture")) == dict(step="done", remember=True)
assert flow.password == "" and flow.conn is None and run("check")["passwordSaved"]
print("PASS interactive browser steps and no unsolicited SMS")
