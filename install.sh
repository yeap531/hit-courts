#!/bin/bash
# Fresh, per-user macOS installation. No authentication or background jobs here.
set -eu
umask 077
cd "$(dirname "$0")"
if [[ $# -ne 0 || $(uname -s) != Darwin || $EUID -eq 0 ]]; then
    echo '请用普通 macOS 用户执行 ./install.sh' >&2
    exit 1
fi
python="${PYTHON:-python3}"
if ! command -v "$python" >/dev/null || ! "$python" -IB -c 'import sys; sys.exit(sys.version_info < (3,10))'; then
    echo '需要 Python 3.10 或更新版本。可用 PYTHON=/path/to/python3 ./install.sh 指定解释器。' >&2
    exit 1
fi
if ! /usr/bin/xcrun --find swiftc >/dev/null 2>&1; then
    echo '缺少 Swift 编译器，请先安装 Xcode Command Line Tools。' >&2
    exit 1
fi
exec "$python" -IB - <<'PY'
from contextlib import ExitStack
import os
from pathlib import Path
import shutil
import subprocess
import sys

home = Path(os.environ["HOME"])
codex = Path(os.environ.get("CODEX_HOME") or home / ".codex")
base = home / ".local/share/hit-qc"
cli = home / ".local/bin/qc"
skill = codex / "skills/hit-courts"
for target in (base, cli, skill):
    if not target.is_absolute() or ".." in target.parts:
        sys.exit(f"安装路径必须为绝对路径，不能包含 ..，请检查 {target}")
    for parent in target.parents:
        if parent.is_symlink():
            sys.exit(f"安装目录包含符号链接，未继续安装 {parent}")
        if parent == home or parent == codex:
            break
    if target.exists() or target.is_symlink():
        sys.exit(f"已有同名文件或目录，未覆盖 {target}")

def copy_new(source, dest, mode):
    with open(source, "rb") as src, dest.open("xb") as out:
        shutil.copyfileobj(src, out)
    dest.chmod(mode)

# Virtual environments record absolute paths. Build in place with rollback
# limited to the paths created by this invocation. Publish the command last.
with ExitStack() as rollback:
    base.mkdir(parents=True, mode=0o700)
    rollback.callback(shutil.rmtree, base)
    app = base / "app"
    app.mkdir(mode=0o700)
    env = base / "runtime"
    subprocess.run([sys.executable, "-IB", "-m", "venv", str(env)], check=True)
    py = str(env / "bin/python3")
    subprocess.run([py, "-IB", "-m", "pip", "install", "--disable-pip-version-check",
                    "--only-binary=:all:", "-r", "requirements.txt"], check=True)
    for source in [*Path("app").glob("*.py"), Path("app/login.html")]:
        copy_new(source, app / source.name, 0o600)
    helper = app / "hit-qc-keychain"
    subprocess.run(["/usr/bin/xcrun", "swiftc", "-O", "app/keychain.swift",
                    "-o", str(helper)], check=True)
    helper.chmod(0o700)
    subprocess.run([py, "-IB", str(app / "qc.py"), "sports"], check=True)
    skill.mkdir(parents=True, mode=0o700)
    rollback.callback(shutil.rmtree, skill)
    copy_new("skills/hit-courts/SKILL.md", skill / "SKILL.md", 0o600)
    cli.parent.mkdir(parents=True, exist_ok=True)
    with open("app/qc", "rb") as src, cli.open("xb") as out:
        rollback.callback(cli.unlink)
        shutil.copyfileobj(src, out)
    cli.chmod(0o700)
    rollback.pop_all()

print(f"已安装 {cli} 和 {skill}")
print('请本人在终端运行 "$HOME/.local/bin/qc" login --web。需要后台调度时另行执行 ./background.sh enable。')
PY
