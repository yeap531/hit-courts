# -*- coding: utf-8 -*-
"""场馆预约 - 加密信封库
协议:
  认证    : HTTP 头 Authorization: <token>  (token = 浏览器 localStorage["Authorization"])
  握手    : POST /signToken, 头 randomCode=random(24), body=AES-ECB({"token":..}, randomCode[4:20])
            → 返回服务端固定 publicKey (RSA-1024)
  业务请求: {data: b64(AES-ECB(json, K)),  md5: b64(RSA-PKCS1(md5hex(data)+K, serverPub))}   K=random16 字母数字串
  业务响应: {data,md5} → K' = hex→bytes(md5[-32:]), 明文=AES-ECB-dec(data,K')
"""

import base64
import hashlib
import json
import secrets
import string
import urllib.error
import urllib.request

from Crypto.Cipher import AES, PKCS1_v1_5
from Crypto.PublicKey import RSA

BASE = "http://venue-book.hit.edu.cn/school"
PROXY = ""  # 空字符串=直连
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
_alnum = string.ascii_letters + string.digits


class VenueHttpError(RuntimeError):
    def __init__(self, status, body=""):
        self.status = status
        self.body = body[:200]
        super().__init__(f"场馆服务返回 HTTP {status}: {self.body}")


class VenueAuthenticationError(RuntimeError):
    def __init__(self, response=None):
        self.response = response
        super().__init__(f"场馆服务拒绝当前凭证: {str(response)[:200]}")


def _pad(b):
    n = 16 - len(b) % 16
    return b + bytes([n]) * n


def _unpad(b):
    return b[: -b[-1]] if b and 0 < b[-1] <= 16 else b


def aes_enc(txt, key):
    return base64.b64encode(AES.new(key, AES.MODE_ECB).encrypt(_pad(txt.encode()))).decode()


def aes_dec(b64, key):
    return _unpad(AES.new(key, AES.MODE_ECB).decrypt(base64.b64decode(b64))).decode("utf-8")


def rand(n):
    return "".join(secrets.choice(_alnum) for _ in range(n))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _http(path, body_bytes, headers, method="POST"):
    op = urllib.request.build_opener(
        NoRedirect(), urllib.request.ProxyHandler({"http": PROXY, "https": PROXY} if PROXY else {})
    )
    req = urllib.request.Request(BASE + path, data=body_bytes, headers=headers, method=method)
    try:
        with op.open(req, timeout=25) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as ex:
        return ex.code, ex.read().decode("utf-8", "replace")


def _base_headers(token=None):
    h = {
        "Content-Type": "application/json",
        "User-Agent": UA,
        "Origin": "http://venue-book.hit.edu.cn",
        "Referer": "http://venue-book.hit.edu.cn/?renew=true&",
        "Accept": "application/json, text/plain, */*",
    }
    if token:
        h["Authorization"] = token
    return h


def _sealed(path, obj):
    """randomCode 信封: 头 randomCode=random(24), body=AES-ECB(json, randomCode[4:20]), 响应同钥解密"""
    rc = rand(24)
    k0 = rc[4:20].encode()
    body = json.dumps(aes_enc(json.dumps(obj), k0)).encode()
    hdr = _base_headers()
    hdr["randomCode"] = rc
    st, resp = _http(path, body, hdr)
    if not 200 <= st < 300:
        raise VenueHttpError(st, resp)
    return json.loads(aes_dec(resp.strip('"'), k0))


def sign_token(token):
    return _sealed("/signToken", {"token": token})


def login2(ticket):
    return _sealed("/login2", {"ticket": ticket})  # CAS ticket 换 token


def fetch_server_pub(token):
    response = sign_token(token)
    if isinstance(response, dict) and response.get("code") in (401, 403):
        raise VenueAuthenticationError("expired")
    if not isinstance(response, dict) or response.get("code", 0) != 0:
        raise VenueHttpError(502)
    return RSA.import_key(base64.b64decode(response["data"]["publicKey"]))


def biz(path, plaintext_obj, token, server_pub, method="POST", raw_body=None):
    if raw_body is not None:
        body = raw_body.encode()
    else:
        K = rand(16)
        data = aes_enc(json.dumps(plaintext_obj, separators=(",", ":")), K.encode())
        md5 = base64.b64encode(
            PKCS1_v1_5.new(server_pub).encrypt((hashlib.md5(data.encode()).hexdigest() + K).encode())
        ).decode()
        body = json.dumps({"data": data, "md5": md5}).encode()
    st, resp = _http(path, body, _base_headers(token), method)
    if not 200 <= st < 300:
        raise VenueHttpError(st, resp)
    try:
        j = json.loads(resp)
    except:
        return {"_http": st, "_raw": resp[:200]}
    if isinstance(j, dict) and "md5" in j and len(j.get("md5", "")) >= 32:
        try:
            return json.loads(aes_dec(j["data"], bytes.fromhex(j["md5"][-32:])))
        except Exception as e:
            return {"_decfail": str(e), "_raw": j}
    return j
