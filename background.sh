#!/bin/bash
# Only an explicit enable or disable changes this user's launchd configuration.
set -eu
umask 077
if [[ $# -ne 1 || ( $1 != enable && $1 != disable ) || $(uname -s) != Darwin || $EUID -eq 0 ]]; then
    echo '请用普通 macOS 用户执行 ./background.sh enable 或 ./background.sh disable' >&2
    exit 1
fi
python="$HOME/.local/share/hit-qc/runtime/bin/python3"
if [[ ! -x "$python" ]]; then
    echo '请先执行 ./install.sh' >&2
    exit 1
fi
exec "$python" -IB - "$1" <<'PY'
import os
from pathlib import Path
import plistlib
import pwd
import subprocess
import sys

home = Path(os.environ["HOME"])
uid = os.getuid()
if not home.is_absolute() or home != Path(pwd.getpwuid(uid).pw_dir):
    sys.exit("请使用当前 macOS 登录用户的实际主目录。")
label = "local.hit-qc.tick"
domain = f"gui/{uid}"
cli = home / ".local/bin/qc"
folder = home / "Library/LaunchAgents"
target = folder / (label + ".plist")
if any(p.is_symlink() for p in (home, folder.parent, folder, target, cli)):
    sys.exit("检测到符号链接，未修改启动项。")
config = dict(Label=label, ProgramArguments=[str(cli), "tick"], RunAtLoad=True,
              StartInterval=60, ProcessType="Background", Umask=0o077)

def ctl(*args, **kw):
    return subprocess.run(["/bin/launchctl", *args], **kw)

exists = target.exists()
if exists:
    if not target.is_file() or target.stat().st_uid != uid or plistlib.loads(target.read_bytes()) != config:
        sys.exit(f"已有其他配置，未修改 {target}")
loaded = ctl("print", domain + "/" + label, capture_output=True, text=True)
if loaded.returncode == 0:
    lines = {line.strip() for line in loaded.stdout.splitlines()}
    if not exists or f"path = {target}" not in lines or f"program = {cli}" not in lines:
        sys.exit("同名任务不属于当前安装，未修改。")

if sys.argv[1] == "enable":
    if not cli.is_file() or not os.access(cli, os.X_OK):
        sys.exit("未找到可执行的 qc，请先安装。")
    if loaded.returncode:
        folder.mkdir(parents=True, exist_ok=True)
        created = False
        try:
            if not exists:
                with target.open("xb") as output:
                    created = True
                    plistlib.dump(config, output)
            ctl("bootstrap", domain, str(target), check=True)
        except Exception:
            if created:
                target.unlink()
            raise
    print("后台调度已启用。可用 qc status 查看执行状态。")
else:
    if loaded.returncode == 0:
        ctl("bootout", domain, str(target), check=True)
    if exists:
        target.unlink()
    print("后台调度已关闭。登录信息与预约记录已保留。")
PY
