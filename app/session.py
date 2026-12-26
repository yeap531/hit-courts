"""One local user. Call under the inter-process lock in qc.py."""

import getpass
import json
import secrets
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

import booking
import hit_cas as cas
from slots import BJ, Problem

HELPER = Path(__file__).resolve().with_name("hit-qc-keychain")


def now():
    return datetime.now(BJ)


def keychain(data=None):
    if sys.platform == "win32":
        from windows_store import keychain as dpapi

        return dpapi(data)
    read = data is None
    proc = subprocess.run(
        [str(HELPER), "read" if read else "save"],
        input=b"" if read else json.dumps(data).encode(),
        capture_output=True,
        timeout=12,
    )
    if read and proc.returncode == 3:
        return None
    if proc.returncode:
        raise Problem("keychain_locked", "请解锁本机登录钥匙串或检查授权，未清除原会话。")
    if read:
        return json.loads(proc.stdout)


def login(state, remember):
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        raise Problem("interactive_only", "请本人在终端执行 qc login。")
    print(
        "学校认证使用 HTTPS，场馆接口沿用原站 HTTP，会话传输存在风险。仅在可信网络继续。",
        file=sys.stderr,
    )
    print(
        "学校密码将在本机加密保存。" if remember else "仅保存登录会话，不保存密码。",
        file=sys.stderr,
    )
    old = keychain()
    name = getpass.getpass("学号（不回显）: ").strip()
    validate_owner(state, name, old)
    password = getpass.getpass("统一身份认证密码: ")
    if not password:
        raise Problem("empty_password", "未输入密码。")
    with cas.password_session(old["cookies"] if old else []) as session:
        challenge = ""
        if cas.need_captcha(session, name):
            with tempfile.TemporaryDirectory() as tmp:
                image = Path(tmp) / "captcha.jpg"
                image.write_bytes(cas.captcha_image(session))
                print(f"请本人查看临时图片 {image}", file=sys.stderr)
                challenge = getpass.getpass("图形验证码: ").strip()
        try:
            ticket = cas.login(session, name, password, challenge, send_sms=False)
        except cas.ReAuthRequired as extra:
            print("学校要求短信验证。发送验证码请按 y 再回车。", file=sys.stderr)
            if sys.stdin.readline().strip().lower() != "y":
                raise Problem("sms_required", "登录已暂停，未发短信。")
            cas.send_reauth_code(session, extra.state)
            ticket = cas.submit_reauth(session, getpass.getpass("短信验证码: ").strip())
        return finish(state, session, ticket, name, password, remember, old)


def validate_owner(state, name, old):
    if (
        not name
        or (old and old["user"] != name)
        or (state.data.get("owner") and (not old or state.data["owner"] != old["binding"]))
    ):
        raise Problem("account_mismatch", "仅支持原绑定账号，不能把已有计划转给其他账号。")


def finish(state, session, ticket, name, password, remember, old):
    validate_owner(state, name, old)
    secret = {
        "binding": old["binding"] if old else secrets.token_hex(16),
        "user": name,
        "cookies": cas.serialize_cookies(session),
        "token": cas.venue_token(ticket),
        "password": password if remember else "",
    }
    booking.me(booking.context(secret["token"], 0))
    keychain(secret)
    state.data["owner"] = secret["binding"]
    state.data["auth"] = {
        "method": "interactive",
        "lastRenewed": now().isoformat(),
        "lastVerified": now().isoformat(),
        "passwordSaved": remember,
        "paused": None,
    }
    state.save()
    return {"status": "logged_in", **state.data["auth"]}


class Account:
    def __init__(self, state):
        self.state = state
        self.meta = state.data.setdefault("auth", {})
        if self.meta.get("paused"):
            raise Problem("login_required", "请本人重新登录，计划已保留。", reason=self.meta["paused"])
        self.secret = keychain()
        if not self.secret:
            raise Problem("login_required", "请本人先在终端执行 qc login。")
        if state.data.get("owner") != self.secret["binding"]:
            raise Problem("account_mismatch", "请本人重新登录并确认绑定账号。")
        self.context = None

    def pause(self, reason):
        self.meta["paused"] = reason
        self.state.save()
        raise Problem("login_required", "学校要求本人重新登录，计划已保留。", reason=reason)

    def refresh(self):
        if self.meta.get("paused"):
            self.pause(self.meta["paused"])
        if self.meta.get("retryAt") and datetime.fromisoformat(self.meta["retryAt"]) > now():
            raise Problem("cooldown", "认证暂不可用，稍后再查。", retryAt=self.meta["retryAt"])
        user = self.secret
        method = "cookie"
        with cas.session_from_cookies(user["cookies"]) as session:
            try:
                ticket = cas.ticket_from_cookie(session)
                if not ticket:
                    if not user["password"]:
                        self.pause("session_expired")
                    if cas.need_captcha(session, user["user"]):
                        self.pause("captcha")
                    method = "keychain"
                    # Persist before attempting password login, even across crashes.
                    self.meta["retryAt"] = (now() + timedelta(minutes=30)).isoformat()
                    self.state.save()
                    try:
                        ticket = cas.login(session, user["user"], user["password"], send_sms=False)
                    except cas.ReAuthRequired:
                        self.pause("multifactor")
                    except cas.LoginRejected:
                        self.pause("password_rejected")
                    except cas.CasError:
                        self.pause("authentication_changed")
                user["token"] = cas.venue_token(ticket)
            finally:
                user["cookies"] = cas.serialize_cookies(session)
                keychain(user)
        self.meta.update(
            method=method,
            lastRenewed=now().isoformat(),
            retryAt=(now() + timedelta(seconds=60)).isoformat(),
        )
        self.state.save()
        self.context = None

    def read(self, operation):
        for attempt in range(2):
            try:
                if self.context is None:
                    ctx = booking.context(self.secret["token"], 0)
                    self.profile = booking.me(ctx)
                    self.context = ctx
                result = operation(self.context)
                if not getattr(self, "verified", False) or attempt:
                    self.meta.update(lastVerified=now().isoformat())
                    self.verified = True
                    self.state.save()
                return result
            except booking.AuthExpired:
                self.context = None
                if attempt:
                    self.meta["retryAt"] = (now() + timedelta(minutes=15)).isoformat()
                    self.state.save()
                    raise Problem("refresh_failed", "续期后场馆仍拒绝会话，请稍后再查。")
                self.refresh()

    def check(self):
        self.read(lambda ctx: None)
        return {"status": "verified", "unpaid": self.profile["unpaid"], **self.meta}
