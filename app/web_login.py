"""Short-lived, loopback-only UI. CAS cookies stay server-side in the local keychain."""

import base64
import json
import os
import secrets
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import hit_cas as cas
import session
from slots import Problem


class Flow:
    def __init__(self, locked):
        self.locked = locked
        self.conn = None
        self.result = None
        self.step = "login"
        self.name = ""
        self.password = ""
        self.sms = None

    def close(self):
        self.password = ""
        if self.conn is not None:
            self.conn.close()
            self.conn = None

    def process(self, path, data):
        if path == "/api/login" and self.step in ("login", "captcha"):
            name = data["username"].strip()
            password = data["password"]
            if not name or not password or not isinstance(password, str):
                return {"error": "请填写学号和密码。"}
            remember = data.get("remember") is True
            with self.locked() as state:
                old = session.keychain()
                session.validate_owner(state, name, old)
            if self.step != "captcha" or name != self.name:
                self.close()
                self.conn = cas.password_session(old["cookies"] if old else [])
                self.name = name
                if cas.need_captcha(self.conn, name):
                    self.step = "captcha"
                    image = base64.b64encode(cas.captcha_image(self.conn)).decode()
                    return {"step": "captcha", "image": "data:image/jpeg;base64," + image}
            challenge = data.get("captcha", "").strip()
            self.step = "login"
            self.remember = remember
            self.password = password if remember else ""
            try:
                ticket = cas.login(self.conn, name, password, challenge, send_sms=False)
            except cas.ReAuthRequired as extra:
                self.sms = extra.state
                self.step = "sms"
                return {"step": self.step}
        elif path == "/api/sms" and self.step == "sms":
            cas.send_reauth_code(self.conn, self.sms)
            self.step = "verify"
            return {"step": "verify"}
        elif path == "/api/verify" and self.step == "verify":
            ticket = cas.submit_reauth(self.conn, data["code"].strip())
        else:
            return {"error": "当前步骤已失效，请关闭此页并重新运行 qc login --web。"}
        with self.locked() as state:
            self.result = session.finish(
                state, self.conn, ticket, self.name, self.password, self.remember, session.keychain()
            )
        self.close()
        self.step = "done"
        return {"step": "done", "remember": self.remember}


class Handler(BaseHTTPRequestHandler):
    timeout = 5

    def log_message(self, *args):
        pass

    def respond(self, code, data, html=False):
        raw = data.encode() if html else json.dumps(data, ensure_ascii=False).encode()
        nonce = self.server.nonce
        self.send_response(code)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header(
            "Content-Security-Policy",
            f"default-src 'none'; style-src 'nonce-{nonce}'; script-src 'nonce-{nonce}'; img-src data:; connect-src 'self'; frame-ancestors 'none'; form-action 'none'; base-uri 'none'",
        )
        self.send_header(
            "Content-Type", ("text/html" if html else "application/json") + "; charset=utf-8"
        )
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path != "/" or self.headers.get("Host") != self.server.host:
            return self.respond(404, {})
        return self.respond(200, self.server.page, True)

    def do_POST(self):
        s = self.server
        if (
            self.headers.get("Host") != s.host
            or self.headers.get("Origin") != s.url
            or self.headers.get_content_type() != "application/json"
            or not secrets.compare_digest(self.headers.get("X-QC-CSRF", "").encode(), s.nonce.encode())
        ):
            return self.respond(403, {})
        try:
            size = int(self.headers["Content-Length"])
            if not 0 < size <= 16384:
                raise ValueError()
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise ValueError()
        except (TypeError, ValueError):
            return self.respond(400, {})
        with s.guard:
            if time.monotonic() >= s.deadline or s.flow.result:
                return self.respond(410, {"error": "登录页已关闭。"})
            try:
                reply = s.flow.process(self.path, data)
            except Problem as err:
                reply = {"error": err.result["message"]}
            except cas.LoginRejected:
                reply = {"error": "学校未接受登录信息，请核对后重试。"}
            except cas.CasError:
                reply = {"error": "学校验证未完成，请检查验证码或重新启动登录。"}
            except Exception:
                reply = {"error": "连接或验证失败，请重新运行 qc login --web。"}
            try:
                self.respond(200, reply)
            finally:
                if s.flow.result:
                    s.finished.set()


class Server(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        # Avoid logging paths, form data or upstream errors.
        pass


def serve(locked, no_open=False):
    with Server(("127.0.0.1", 0), Handler) as s:
        s.host = f"127.0.0.1:{s.server_port}"
        s.url = "http://" + s.host
        s.nonce = secrets.token_urlsafe(32)
        s.page = (
            Path(__file__)
            .with_name("login.html")
            .read_text(encoding="utf-8")
            .replace("__QC_CSRF__", s.nonce)
        )
        s.flow = Flow(locked)
        s.finished = threading.Event()
        s.guard = threading.Lock()
        s.timeout = 0.25
        s.deadline = time.monotonic() + 600
        if not no_open and os.name == "nt":
            os.startfile(s.url + "/")
        elif not no_open:
            subprocess.run(["/usr/bin/open", s.url + "/"], capture_output=True, timeout=10)
        print(json.dumps({"status": "login_pending", "url": s.url + "/", "expiresIn": 600}), flush=True)
        try:
            while not s.finished.is_set() and time.monotonic() < s.deadline:
                s.handle_request()
        finally:
            with s.guard:
                s.flow.close()
        if not s.flow.result:
            raise Problem("expired", "登录页已过期，请重新运行 qc login --web。")
        return s.flow.result
