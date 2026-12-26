"""Local Windows session storage. Call under the same account lock as on macOS."""

import ctypes
import json
import os
import tempfile
from ctypes import wintypes
from pathlib import Path

from slots import Problem

_UI_FORBIDDEN = 0x01
_MAX_SIZE = 1024 * 1024


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.c_void_p)]


def _dpapi(raw: bytes, *, protect: bool) -> bytes:
    if not 0 < len(raw) <= _MAX_SIZE:
        raise ValueError
    crypt = ctypes.WinDLL("crypt32.dll", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32.dll", use_last_error=True)
    free = kernel.LocalFree
    free.argtypes = [ctypes.c_void_p]
    free.restype = ctypes.c_void_p
    func = crypt.CryptProtectData if protect else crypt.CryptUnprotectData
    blob_ptr = ctypes.POINTER(_Blob)
    func.argtypes = [
        blob_ptr,
        wintypes.LPCWSTR if protect else ctypes.POINTER(wintypes.LPWSTR),
        blob_ptr,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        blob_ptr,
    ]
    func.restype = wintypes.BOOL
    buf = ctypes.create_string_buffer(raw)
    src = _Blob(len(raw), ctypes.addressof(buf))
    dst = _Blob()
    try:
        # No CRYPTPROTECT_LOCAL_MACHINE flag. Interactive UI is never required by the task.
        if not func(ctypes.byref(src), None, None, None, None, _UI_FORBIDDEN, ctypes.byref(dst)):
            raise ctypes.WinError(ctypes.get_last_error())
        if not dst.pbData or not 0 < dst.cbData <= _MAX_SIZE:
            raise ValueError
        return ctypes.string_at(dst.pbData, dst.cbData)
    finally:
        ctypes.memset(buf, 0, len(buf))
        if dst.pbData:
            ctypes.memset(dst.pbData, 0, dst.cbData)
            free(dst.pbData)


def _write(path: Path, encrypted: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = tempfile.NamedTemporaryFile(dir=path.parent, prefix=".qc-", delete=False)
    try:
        with tmp:
            tmp.write(encrypted)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def keychain(data=None, *, path=None):
    """Return None only for a missing item or a successful write. No plaintext fallback."""
    try:
        if os.name != "nt":
            raise OSError
        if path is None:
            path = Path(os.environ["LOCALAPPDATA"]) / "HIT-Courts" / "data" / "session.dpapi"
        path = Path(path)
        if not path.is_absolute() or path.is_symlink():
            raise ValueError
        if data is not None:
            if not isinstance(data, dict):
                raise ValueError
            raw = json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
            _write(path, _dpapi(raw, protect=True))
            return None
        try:
            with path.open("rb") as f:
                encrypted = f.read(_MAX_SIZE + 1)
        except FileNotFoundError:
            return None
        item = json.loads(_dpapi(encrypted, protect=False).decode("utf-8"))
        if not isinstance(item, dict):
            raise ValueError
        return item
    except (KeyError, OSError, ValueError, TypeError, RecursionError, ctypes.ArgumentError):
        raise Problem(
            "keychain_locked", "无法读写本机 DPAPI 会话，请检查当前 Windows 用户和文件权限。"
        ) from None
