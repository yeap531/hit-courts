# -*- coding: utf-8 -*-
"""哈工大统一身份认证（ids.hit.edu.cn）的 HTTP 登录，换取场馆预约站 token。

流程：GET 登录页拿 pwdEncryptSalt/execution → POST 表单（密码 AES-CBC 加密）
→ 302 到 service?ticket=ST-… → venue.login2(ticket) 得到 token。
新设备首次登录 CAS 会跳到二次验证（reAuthCheck），发短信验证码到绑定手机。
请求 rememberMe，仍有效的 CAS 会话可用来申请新的 ticket。实际有效期由学校决定。
"""

from __future__ import annotations

import base64
import json
import re
import secrets

import requests
import venue
from Crypto.Cipher import AES

CAS = "https://ids.hit.edu.cn/authserver"
SERVICE = "http://venue-book.hit.edu.cn/?renew=true"
_AES_CHARS = "ABCDEFGHJKMNPQRSTWXYZabcdefhijkmnprstwxyz2345678"
_SALT_RE = re.compile(r'id="pwdEncryptSalt" value="([^"]+)"')
_EXECUTION_RE = re.compile(r'id="pwdFromId".*?name="execution" value="([^"]+)"', re.S)
_ERROR_RE = re.compile(r'id="showErrorTip"[^>]*>(.*?)</span>', re.S)
_TICKET_RE = re.compile(r"[?&]ticket=([\w-]+)")
_TOKEN_RE = re.compile(r"[0-9a-fA-F]{32}")


class CasError(RuntimeError):
    pass


class LoginRejected(CasError):
    pass


SMS_REAUTH_TYPE = "3"


class ReAuthRequired(CasError):
    """密码正确但 CAS 要求二次验证；短信已发出，state["message"] 是发送提示。"""

    def __init__(self, state: dict) -> None:
        super().__init__(state["message"])
        self.state = state


def new_session() -> requests.Session:
    session = requests.Session()
    session.trust_env = False
    session.headers["User-Agent"] = venue.UA
    session.proxies = {"http": venue.PROXY, "https": venue.PROXY} if venue.PROXY else {}
    return session


def _random(n: int) -> str:
    return "".join(secrets.choice(_AES_CHARS) for _ in range(n))


def encrypt_password(password: str, salt: str) -> str:
    plain = (_random(64) + password).encode()
    plain += bytes([16 - len(plain) % 16]) * (16 - len(plain) % 16)
    cipher = AES.new(salt.encode(), AES.MODE_CBC, _random(16).encode())
    return base64.b64encode(cipher.encrypt(plain)).decode()


def need_captcha(session: requests.Session, username: str) -> bool:
    response = session.get(f"{CAS}/checkNeedCaptcha.htl", params={"username": username}, timeout=20)
    response.raise_for_status()
    return response.json().get("isNeed") is True


def captcha_image(session: requests.Session) -> bytes:
    return session.get(f"{CAS}/getCaptcha.htl", timeout=20).content


def _probe_login(session: requests.Session) -> tuple[str | None, str]:
    """访问登录页，跟着认证站内部跳转找 ticket；同时记下跳转链，拿不到时用来说明原因。"""
    url, params, hops = f"{CAS}/login", {"service": SERVICE}, []
    for _ in range(4):
        response = session.get(url, params=params, allow_redirects=False, timeout=20)
        response.raise_for_status()
        if not response.headers.get("Location"):
            hops.append(f"HTTP {response.status_code} 无跳转")
            break
        location = requests.compat.urljoin(response.url, response.headers["Location"])
        hops.append(f"HTTP {response.status_code} {location.split('?')[0].replace(CAS, '')}")
        match = _TICKET_RE.search(location)
        if match:
            return match.group(1), " → ".join(hops)
        if not location.startswith(CAS):
            break
        url, params = location, None
    return None, " → ".join(hops)


def ticket_from_cookie(session: requests.Session) -> str | None:
    """CAS 会话仍有效时，登录页直接 302 带 ticket 回来。"""
    return _probe_login(session)[0]


def login(
    session: requests.Session, username: str, password: str, captcha: str = "", *, send_sms: bool = True
) -> str:
    """用学号密码登录，返回 ticket。密码只在本次请求中使用。"""
    ticket = ticket_from_cookie(session)
    if ticket:
        return ticket
    page = session.get(f"{CAS}/login", params={"service": SERVICE}, timeout=20)
    page.raise_for_status()
    salt = _SALT_RE.search(page.text)
    execution = _EXECUTION_RE.search(page.text)
    if not salt or not execution:
        raise CasError("统一身份认证页面结构变化，无法登录")
    response = session.post(
        f"{CAS}/login",
        params={"service": SERVICE},
        data={
            "username": username,
            "password": encrypt_password(password, salt.group(1)),
            "captcha": captcha,
            "_eventId": "submit",
            "cllt": "userNameLogin",
            "dllt": "generalLogin",
            "lt": "",
            "execution": execution.group(1),
            "rememberMe": "true",
        },
        allow_redirects=False,
        timeout=20,
    )
    location = response.headers.get("Location", "")
    match = _TICKET_RE.search(location)
    if match:
        return match.group(1)
    if "reAuthCheck" in location:
        if not requests.compat.urljoin(response.url, location).startswith(CAS + "/"):
            raise CasError("无法确认验证页面来源")
        state = reauth_state(session, requests.compat.urljoin(response.url, location))
        state["message"] = (
            send_reauth_code(session, state) if send_sms else "学校要求再次验证，请在页面完成登录"
        )
        raise ReAuthRequired(state)
    error = _ERROR_RE.search(response.text)
    message = re.sub(r"<[^>]+>", "", error.group(1)).strip() if error else ""
    if message:
        raise LoginRejected(message)
    raise CasError(f"统一身份认证登录失败（HTTP {response.status_code}）")


def _reauth_field(page: str, name: str) -> str:
    match = re.search(name + r"\s*[:=]\s*[\"']([^\"']*)[\"']", page)
    return match.group(1) if match else ""


def reauth_state(session: requests.Session, reauth_url: str) -> dict:
    page = session.get(reauth_url, timeout=20).text
    return {"url": reauth_url, "userId": _reauth_field(page, "reAuthUserId")}


def send_reauth_code(session: requests.Session, state: dict) -> str:
    """发送短信验证码，返回 CAS 的提示（含打码手机号）。"""
    sent = session.post(
        f"{CAS}/dynamicCode/getDynamicCodeByReauth.do",
        data={"userName": state["userId"], "authCodeTypeName": "reAuthDynamicCodeType"},
        timeout=20,
    ).json()
    if sent.get("res") not in ("success", "other_success", "code_time_fail"):
        raise CasError(sent.get("returnMessage") or "验证码发送失败")
    return f"{sent.get('returnMessage') or '验证码已发送'}{sent.get('mobile') or ''}"


def submit_reauth(session: requests.Session, code: str) -> str:
    """提交短信验证码完成二次验证，返回 ticket。"""
    result = session.post(
        f"{CAS}/reAuthCheck/reAuthSubmit.do",
        data={
            "service": SERVICE,
            "reAuthType": SMS_REAUTH_TYPE,
            "isMultifactor": "true",
            "password": "",
            "dynamicCode": code,
            "uuid": "",
            "answer1": "",
            "answer2": "",
            "otpCode": "",
        },
        timeout=20,
    ).json()
    ticket, hops = _probe_login(session)
    if ticket:
        return ticket
    raise CasError(
        f"{result.get('msg') or '二次验证未通过'}（CAS 返回 code={result.get('code')}；登录页 {hops}）"
    )


def _find_token(value):
    """login2 响应里的 token：先按字段名找，再找 32 位 hex 形态的字符串。"""
    if isinstance(value, dict):
        for key, item in value.items():
            if key.lower() in ("token", "authorization") and isinstance(item, str) and item:
                return item
        for item in value.values():
            found = _find_token(item)
            if found:
                return found
    elif isinstance(value, list):
        for item in value:
            found = _find_token(item)
            if found:
                return found
    elif isinstance(value, str) and _TOKEN_RE.fullmatch(value):
        return value
    return None


def _shape(value):
    """只描述结构不带值，报错时说明响应长什么样。"""
    if isinstance(value, dict):
        return {key: _shape(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_shape(item) for item in value[:3]]
    if isinstance(value, str):
        return f"str[{len(value)}]"
    return value


def venue_token(ticket: str) -> str:
    response = venue.login2(ticket)
    token = _find_token(response)
    if not token:
        raise CasError(
            f"场馆站换取 token 失败，响应结构：{json.dumps(_shape(response), ensure_ascii=False)[:300]}"
        )
    return token


def serialize_cookies(session: requests.Session) -> list[dict]:
    return [
        {
            "name": c.name,
            "value": c.value,
            "domain": c.domain,
            "path": c.path,
            "secure": c.secure,
            "expires": c.expires,
            "rest": dict(c._rest),
        }
        for c in session.cookies
        if c.domain.lstrip(".") == "ids.hit.edu.cn"
    ]


def session_from_cookies(cookies: list[dict]) -> requests.Session:
    session = new_session()
    for cookie in cookies:
        session.cookies.set_cookie(requests.cookies.create_cookie(**cookie))
    return session


def password_session(cookies: list[dict]) -> requests.Session:
    # 手工登录必须验证本次提交的密码，只复用设备 Cookie，不复用已有的单点登录会话。
    return session_from_cookies([c for c in cookies if c["name"] not in ("CASTGC", "JSESSIONID")])
