#Requires -Version 5.1
[CmdletBinding()]
param([string]$Python = $env:PYTHON)

$ErrorActionPreference = 'Stop'
if ($env:OS -ne 'Windows_NT' -or -not $env:LOCALAPPDATA) {
    throw '请在 Windows 当前用户的 PowerShell 中安装。'
}

$launcherArgs = @()
if (-not $Python) {
    if (Get-Command py.exe -CommandType Application -ErrorAction SilentlyContinue) {
        $Python = 'py.exe'
        $launcherArgs = @('-3')
    } else {
        $Python = 'python.exe'
    }
}
$launcher = Get-Command $Python -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $launcher) {
    throw '需要 Python 3.10 或更高版本。可用 .\install.ps1 -Python "C:\路径\python.exe" 指定。'
}

# Keep the piped Python source ASCII for Windows PowerShell 5.1. Paths travel
# as native arguments or environment entries so Unicode paths remain intact.
$installer = @'
from contextlib import ExitStack
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys

if sys.platform != "win32" or sys.version_info < (3, 10):
    sys.exit("Windows and Python 3.10+ required")

src = Path(sys.argv[1])
base = Path(os.environ["LOCALAPPDATA"]) / "HIT-Courts"
codex = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
skill = codex / "skills" / "hit-courts"
for dest in (base, skill):
    if not dest.is_absolute() or ".." in dest.parts:
        sys.exit(f"Invalid installation path: {dest}")
    for candidate in [dest, *dest.parents]:
        try:
            attrs = candidate.lstat().st_file_attributes
        except FileNotFoundError:
            continue
        if candidate == dest:
            sys.exit(f"Already exists, no changes made: {dest}")
        if attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            sys.exit(f"Refusing to install via a reparse point: {candidate}")

def copy_new(source, dest):
    with source.open("rb") as inp, dest.open("xb") as out:
        shutil.copyfileobj(inp, out)

# Only roll back directories exclusively created by this invocation.
with ExitStack() as rollback:
    base.mkdir(parents=True)
    rollback.callback(shutil.rmtree, base)
    app = base / "app"
    app.mkdir()
    env = base / "runtime"
    subprocess.run([sys.executable, "-IB", "-X", "utf8", "-m", "venv", str(env)], check=True)
    python = [str(env / "Scripts/python.exe"), "-IB", "-X", "utf8"]
    subprocess.run(python + ["-m", "pip", "install", "--disable-pip-version-check",
                             "--only-binary=:all:", "-r", str(src / "requirements.txt")], check=True)
    for source in [*(src / "app").glob("*.py"), src / "app/login.html"]:
        copy_new(source, app / source.name)
    subprocess.run(python + [str(app / "qc.py"), "sports"], check=True)
    skill.mkdir(parents=True)
    rollback.callback(shutil.rmtree, skill)
    copy_new(src / "skills/hit-courts/SKILL.md", skill / "SKILL.md")
    cli = base / "bin/qc.cmd"
    cli.parent.mkdir()
    with cli.open("x", encoding="ascii", newline="\r\n") as out:
        out.write("@echo off\nsetlocal DisableDelayedExpansion\n")
        out.write(r'"%~dp0..\runtime\Scripts\python.exe" -IB -X utf8 "%~dp0..\app\qc.py" %*' + "\n")
        out.write("exit /b %errorlevel%\n")
    rollback.pop_all()
'@

$installer | & $launcher.Source @launcherArgs -IB -X utf8 - $PSScriptRoot
if ($LASTEXITCODE -ne 0) {
    throw '安装未完成，请检查 Python 版本、路径与依赖下载结果。'
}
Write-Host '已安装 CLI 和 Codex Skill。请本人在 PowerShell 打开登录页。'
Write-Host '& "$env:LOCALAPPDATA\HIT-Courts\bin\qc.cmd" login --web'
Write-Host '需要定时预约时可在仓库目录运行 .\background.ps1 enable'
