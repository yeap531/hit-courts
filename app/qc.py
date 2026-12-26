"""HIT sports CLI for a single OS user."""

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import booking
import courts
import hit_cas
import requests
import session
from slots import Problem, parse_day, parse_span

WIN = os.name == "nt"
if WIN:
    import msvcrt

    ROOT = Path(os.environ["LOCALAPPDATA"]) / "HIT-Courts" / "data"
else:
    import fcntl

    ROOT = Path.home() / "Library/Application Support/HIT-QC"

LABEL = "local.hit-qc.tick"


def acquire(handle):
    if not WIN:
        return fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    # Windows byte-range locks may extend past EOF. Closing the descriptor unlocks it.
    handle.seek(0)
    try:
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError as exc:
        if exc.errno not in (11, 13, 36) and getattr(exc, "winerror", None) not in (32, 33):
            raise
        raise BlockingIOError from exc


def windows_scheduler():
    # Only accept an enabled task with this installation's interpreter and arguments.
    import xml.etree.ElementTree as ET

    try:
        binary = Path(os.environ["SystemRoot"]) / "System32" / "schtasks.exe"
        result = subprocess.run(
            [str(binary), "/Query", "/TN", "HIT-Courts-Tick", "/XML"],
            capture_output=True,
            timeout=5,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if result.returncode:
            return False
        raw = result.stdout
        if b"\x00" in raw[:10]:
            text = raw.decode("utf-16")
        else:
            text = raw.decode("utf-8-sig")
        root = ET.fromstring(text.strip())
        base = ROOT.parent
        action = root.find("./{*}Actions/{*}Exec")
        if action is None or root.findtext("./{*}Settings/{*}Enabled") == "false":
            return False
        return (
            Path(action.findtext("{*}Command", "").strip('"')) == base / "runtime/Scripts/pythonw.exe"
            and action.findtext("{*}Arguments") == f'-IB -X utf8 "{base / "app/qc.py"}" tick'
        )
    except (OSError, UnicodeError, ET.ParseError, subprocess.TimeoutExpired):
        return False


class State:
    def __init__(self, root):
        self.file = root / "state.json"
        self.data = (
            json.loads(self.file.read_text(encoding="utf-8")) if self.file.exists() else {"plans": []}
        )

    def save(self):
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=self.file.parent, delete=False) as f:
            json.dump(self.data, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(f.name, self.file)

    def automatic(self):
        if WIN:
            return active_runner(self.file.parent) or windows_scheduler()
        task = subprocess.run(
            ["/bin/launchctl", "print", f"gui/{os.getuid()}/{LABEL}"],
            capture_output=True,
            text=True,
            timeout=4,
        )
        program = f"program = {Path.home() / '.local/bin/qc'}"
        return (
            task.returncode == 0 and program in {line.strip() for line in task.stdout.splitlines()}
        ) or active_runner(self.file.parent)


def active_runner(root):
    with (root / "runner.lock").open("a+b") as lock:
        try:
            acquire(lock)
            return False
        except BlockingIOError:
            return True


@contextmanager
def locked(root):
    with (root / "lock").open("a+b") as lock:
        try:
            acquire(lock)
        except BlockingIOError:
            raise Problem("busy", "另一次查询、登录或下单正在执行。")
        yield State(root)


def run(root):
    with (root / "runner.lock").open("a+b") as runner:
        try:
            acquire(runner)
        except BlockingIOError:
            raise Problem("busy", "调度器已启动。")
        while True:
            try:
                with locked(root) as state:
                    result = courts.tick(state)
                if result["status"] != "idle":
                    print(json.dumps(result, ensure_ascii=False), flush=True)
            except Exception as err:
                print(json.dumps(failure(err), ensure_ascii=False), flush=True)
            time.sleep(30)


def probe():
    # Check public entry points only. No credential or identity is sent.
    result = {}
    with hit_cas.new_session() as s:
        for key, url in [("cas", hit_cas.CAS + "/login"), ("venue", hit_cas.SERVICE)]:
            try:
                r = s.get(
                    url,
                    params={"service": hit_cas.SERVICE} if key == "cas" else {},
                    timeout=8,
                    allow_redirects=False,
                )
                valid = (
                    bool(hit_cas._SALT_RE.search(r.text) and hit_cas._EXECUTION_RE.search(r.text))
                    if key == "cas"
                    else "工大APP" in r.content.decode("utf8", "replace")
                )
                result[key] = {"http": r.status_code, "recognized": r.status_code == 200 and valid}
            except requests.RequestException:
                result[key] = {"recognized": False}
    if not all(x["recognized"] for x in result.values()):
        raise Problem("entry_unavailable", "部分入口响应异常。", **result)
    return {"entryPoints": result, "authenticated": False, "scope": "public_only"}


def dispatch(args, state):
    cmd = args.cmd
    if cmd == "status":
        return {
            "configured": bool(state.data.get("owner")),
            "scheduler": state.automatic(),
            "lastTick": state.data.get("lastTick"),
            "auth": state.data.get("auth", {}),
            "waiting": sum(p["state"] == "waiting" for p in state.data["plans"]),
        }
    if cmd == "plans":
        day = str(parse_day(args.day, session.now().date())) if args.day else None
        return {"targets": [p for p in state.data["plans"] if not day or day == p["date"]]}
    if cmd == "login":
        return session.login(state, args.remember)
    if cmd == "tick":
        return courts.tick(state)
    if cmd in ("book", "slots"):
        day = parse_day(args.day, session.now().date())
        args.span = parse_span(args.span) if args.span else None
        if cmd == "book" and args.submit and not args.place_id:
            raise Problem("missing_venue", "提交必须指定 --place-id。")
    if cmd in ("venues", "book", "slots"):
        args.sport = courts.category(args.sport) if args.sport else None
        if args.place_id is not None and args.place_id <= 0:
            raise Problem("bad_place", "场馆编号必须为正整数。")
    account = session.Account(state)
    if cmd in ("check", "me"):
        return account.check()
    if cmd == "venues":
        pairs, failed = courts.discover(account, args.sport, args.place_id)
        return dict(venues=[p for p, _ in pairs], unreadable=failed, asOf=session.now().isoformat())
    return courts.reserve(state, account, args, day)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Problem("usage", "命令格式有误，请用 qc --help 查看用法。")


def parser():
    p = Parser(
        prog="qc", description="哈工大运动场馆预约，时间为北京时间，结果为 JSON。", allow_abbrev=False
    )
    sub = p.add_subparsers(dest="cmd", required=True)
    for cmd, help_text in [
        ("sports", "列出支持项目，无需登录"),
        ("probe", "检查学校公开入口"),
        ("status", "本地登录、续期与调度状态"),
        ("check", "实际验证场馆会话，必要时续期"),
        ("me", "与 check 相同"),
        ("run", "在当前终端持续运行调度器"),
        ("tick", "执行一次到期检查"),
    ]:
        sub.add_parser(cmd, help=help_text)
    auth = sub.add_parser("login", help="本人在终端登录", allow_abbrev=False)
    auth.add_argument("--remember", action="store_true", help="授权在本机加密保存密码以便自动重登")
    auth.add_argument(
        "--web", action="store_true", help="在本机打开网页登录，是否记住密码由本人在页内选择"
    )
    auth.add_argument("--no-open", action="store_true", help="配合 --web，仅打印本机临时地址")
    sub.add_parser("plans", help="回查本机计划和结果").add_argument("day", nargs="?")
    for cmd, desc in [
        ("venues", "查询真实场馆及项目编号"),
        ("slots", "查询时段与余量"),
        ("book", "预览或明确下单"),
    ]:
        c = sub.add_parser(cmd, help=desc, allow_abbrev=False)
        c.add_argument(
            "--sport", required=cmd == "book", help="羽毛球、健身房、乒乓球馆、游泳馆，也接受英文键"
        )
        c.add_argument("--place-id", type=int, help="学校实际场馆编号")
        if cmd != "venues":
            c.add_argument("day", help="今天、明天、后天、周三或 YYYY-MM-DD")
            c.add_argument(
                "span", nargs="?" if cmd == "slots" else None, help="19-21、19:30-20:30 或起点 19"
            )
            c.add_argument("--sport-id", type=int, help="学校实际项目编号")
        if cmd == "book":
            c.add_argument("--submit", action="store_true", help="执行真实预约，已放场可能立即下单")
    return p


def main():
    os.umask(0o077)
    args = parser().parse_args()
    if args.cmd == "sports":
        return {"sports": courts.sports()}
    if args.cmd == "probe":
        return probe()
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    if (
        ROOT.is_symlink()
        or (WIN and ROOT.stat().st_file_attributes & 0x400)
        or (not WIN and (ROOT.stat().st_uid != os.getuid() or ROOT.stat().st_mode & 0o077))
    ):
        raise Problem("insecure_directory", "请检查预约数据目录权限。")
    if args.cmd == "login":
        if args.web:
            if args.remember:
                raise Problem("usage", "网页登录时请在页面内选择是否保存密码。")
            import web_login

            return web_login.serve(lambda: locked(ROOT), args.no_open)
        if args.no_open:
            raise Problem("usage", "--no-open 需要和 --web 一起使用。")
    if args.cmd == "run":
        return run(ROOT)
    with locked(ROOT) as state:
        return dispatch(args, state)


def failure(err):
    if isinstance(err, Problem):
        return err.result
    if isinstance(err, hit_cas.CasError):
        code, msg = "cas_error", "学校认证未完成，请检查验证方式。"
    elif isinstance(err, (requests.RequestException, booking.BookingError, OSError)):
        code, msg = "service_error", "无法完成请求，未自动重发订单。"
    elif isinstance(err, (KeyboardInterrupt, EOFError)):
        code, msg = "interrupted", "操作中断，若已提交请用 plans 核单。"
    else:
        code, msg = "invalid_response", "数据或运行环境异常，请核对计划，勿直接重试。"
    return dict(ok=False, code=code, message=msg)


if __name__ == "__main__":
    try:
        data = dict(ok=True, **main())
    except (Exception, KeyboardInterrupt) as error:
        data = failure(error)
    print(json.dumps(data, ensure_ascii=False, separators=(",", ":")))
    sys.exit(0 if data["ok"] else 2)
