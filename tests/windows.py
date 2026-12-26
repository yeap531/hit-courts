"""Windows runner smoke test using a synthetic session only, with no school requests."""

import json
import os
import secrets
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen

base = Path(os.environ["LOCALAPPDATA"]) / "HIT-Courts"
sys.path.insert(0, str(base / "app"))
import qc
import windows_store
from slots import Problem

with TemporaryDirectory(prefix="qc 测试 ") as folder:
    root = Path(folder)
    path = root / "demo.dpapi"
    assert windows_store.keychain(path=path) is None
    marker = secrets.token_hex(16)
    windows_store.keychain(dict(value=marker), path=path)
    assert marker.encode() not in path.read_bytes()
    read = """import sys
sys.path.insert(0,sys.argv[1])
from windows_store import keychain
assert keychain(path=sys.argv[2])['value']==sys.stdin.read()
"""
    subprocess.run(
        [sys.executable, "-IB", "-X", "utf8", "-c", read, str(base / "app"), str(path)],
        input=marker,
        text=True,
        check=True,
    )
    windows_store.keychain(dict(value="new"), path=path)
    assert windows_store.keychain(path=path) == dict(value="new")
    path.write_bytes(b"bad")
    try:
        windows_store.keychain(path=path)
    except Problem as err:
        assert err.result["code"] == "keychain_locked"
    else:
        raise AssertionError("corrupt data accepted")
    print("PASS DPAPI cross-process, update and fail closed")
    with qc.locked(root) as state:
        state.data["label"] = "羽毛球"
        state.save()
        try:
            with qc.locked(root):
                raise AssertionError("two writers")
        except Problem as e:
            assert e.result["code"] == "busy"
    with qc.locked(root) as restored:
        assert restored.data["label"] == "羽毛球"
    print("PASS Windows exclusive lock and UTF-8 state")
proc = subprocess.Popen(
    [sys.executable, "-IB", "-X", "utf8", str(base / "app/qc.py"), "login", "--web", "--no-open"],
    stdout=subprocess.PIPE,
)
try:
    url = json.loads(proc.stdout.readline())["url"]
    assert url.startswith("http://127.0.0.1:")
    with urlopen(url, timeout=5) as r:
        assert r.status == 200 and "登录哈工大账号" in r.read().decode()
    print("PASS Windows login page on loopback")
finally:
    proc.terminate()
    proc.wait(timeout=10)
