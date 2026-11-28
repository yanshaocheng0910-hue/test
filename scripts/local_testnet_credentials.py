"""Local-only masked entry and Windows CurrentUser DPAPI storage for ONE test profile.

No HTTP, clipboard access, account authorization or trading. Never print credential values.
The workbench loads this file into its allowlisted environment only at next startup.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import uuid

PROFILE = "binance_spot_testnet"
NAMES = ("QUANT1_BINANCE_SPOT_TESTNET_API_KEY", "QUANT1_BINANCE_SPOT_TESTNET_API_SECRET")


class CredentialError(ValueError):
    """Only static, nonsecret messages may be emitted."""


def store_path() -> Path:
    local = os.environ.get("LOCALAPPDATA")
    if os.name != "nt" or not local:
        raise CredentialError("测试网加密配置仅支持当前 Windows 用户。")
    return Path(local) / "Quant1" / "credentials" / "binance_spot_testnet.dpapi"


class Blob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]


def _crypt(data: bytes, *, decrypt: bool) -> bytes:
    if os.name != "nt":
        raise CredentialError("Windows DPAPI 不可用。")
    source = ctypes.create_string_buffer(data)
    incoming = Blob(len(data), ctypes.cast(source, ctypes.POINTER(ctypes.c_ubyte)))
    output = Blob()
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    if decrypt:
        fn = crypt32.CryptUnprotectData
        fn.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p,
                       ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    else:
        fn = crypt32.CryptProtectData
        fn.argtypes = [ctypes.POINTER(Blob), wintypes.LPCWSTR, ctypes.c_void_p,
                       ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    fn.restype = wintypes.BOOL
    try:
        # UI_FORBIDDEN, no LOCAL_MACHINE flag: bound to current Windows user.
        if not fn(ctypes.byref(incoming), None, None, None, None, 1, ctypes.byref(output)):
            raise CredentialError("测试网配置加密或解密失败；不会读取其他账户或回退主网。")
        return ctypes.string_at(output.pbData, output.cbData)
    finally:
        ctypes.memset(source, 0, len(data))
        if output.pbData:
            ctypes.memset(output.pbData, 0, output.cbData)
            kernel32.LocalFree(ctypes.cast(output.pbData, ctypes.c_void_p))


def _validate(key: str, secret: str) -> tuple[str, str]:
    for value in (key, secret):
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9]{32,256}", value):
            raise CredentialError("请填写完整的 HMAC API Key 和 Secret，不要包含空格或换行。")
    if key == secret:
        raise CredentialError("API Key 和 Secret 不能相同，请分别复制。")
    return key, secret


def save_credentials(key: str, secret: str, path: Path | None = None) -> None:
    key, secret = _validate(key, secret)
    path = path if path is not None else store_path()
    payload = json.dumps({"schema": 1, "profile": PROFILE, "api_key": key, "api_secret": secret}).encode()
    encrypted = _crypt(payload, decrypt=False)
    path.parent.mkdir(parents=True, exist_ok=True)
    # MSIX may redirect LocalAppData from C: to D:. Resolve the EXISTING
    # parent before constructing both paths; resolving the nonexistent destination
    # alone can retain C: and cause ERROR_NOT_SAME_DEVICE during atomic replace.
    path = path.parent.resolve(strict=True) / path.name
    # Only ciphertext is ever written. Existing ciphertext gets a recoverable backup.
    if path.exists():
        shutil.copy2(path, path.with_name(path.name + ".bak-" + uuid.uuid4().hex))
    fd, temp = tempfile.mkstemp(prefix=".testnet-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as target:
            target.write(encrypted)
            target.flush()
            os.fsync(target.fileno())
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def load_credentials(path: Path | None = None) -> dict[str, str]:
    path = path if path is not None else store_path()
    if not path.exists():
        return {}
    try:
        if path.is_symlink() or path.stat().st_size > 16384:
            raise ValueError
        value = json.loads(_crypt(path.read_bytes(), decrypt=True))
        if set(value) != {"schema", "profile", "api_key", "api_secret"}:
            raise ValueError
        if value["schema"] != 1 or value["profile"] != PROFILE:
            raise ValueError
        key, secret = _validate(value["api_key"], value["api_secret"])
        return dict(zip(NAMES, (key, secret)))
    except Exception:
        raise CredentialError("本机测试网加密配置无效或不属于当前用户，请重新配置；内容不回显。") from None


def merge_credentials(environment: dict[str, str], path: Path | None = None) -> None:
    """Explicit complete process pair wins; never mix secrets from two sources."""
    count = sum(bool(environment.get(name)) for name in NAMES)
    if count == 1:
        raise CredentialError("进程中的测试网凭证只有一项；拒绝与加密文件混配。")
    if count == 0:
        environment.update(load_credentials(path))


def show_setup() -> None:
    import tkinter as tk
    from tkinter import messagebox, ttk

    root = tk.Tk()
    root.title("Quant1 · 现货测试网密钥配置（保存修复版）")
    root.geometry("640x430")
    root.resizable(False, False)
    root.attributes("-topmost", True)
    root.after(800, lambda: root.attributes("-topmost", False))
    frame = ttk.Frame(root, padding=24)
    frame.pack(fill="both", expand=True)
    ttk.Label(frame, text="仅配置 Binance Spot Testnet", font=("Microsoft YaHei UI", 15, "bold")).pack(anchor="w")
    ttk.Label(frame, text="密钥必须来自 testnet.binance.vision，不能使用币安主网或 Demo 密钥。\n仅本机加密保存；不联网、不启动策略、不下单。", wraplength=590).pack(anchor="w", pady=(10, 16))
    entries = []
    for label in ("API Key", "Secret Key"):
        ttk.Label(frame, text=label).pack(anchor="w")
        entry = ttk.Entry(frame, show="*", width=75)
        entry.pack(anchor="w", fill="x", pady=(4, 12))
        entries.append(entry)
    confirmed = tk.BooleanVar(value=False)
    ttk.Checkbutton(frame, text="我确认这是现货测试网专用密钥，不是主网密钥。", variable=confirmed).pack(anchor="w", pady=(0, 10))
    note = tk.StringVar(value="保存后需重新加载工作台；不代表账户已联通或交易已授权。")
    ttk.Label(frame, textvariable=note, wraplength=585).pack(anchor="w")

    def close():
        for entry in entries:
            entry.delete(0, "end")
        root.destroy()

    def save():
        if not confirmed.get():
            messagebox.showwarning("请确认环境", "请确认密钥来自现货测试网。", parent=root)
            return
        try:
            save_credentials(entries[0].get(), entries[1].get())
        except CredentialError as exc:
            messagebox.showerror("未保存", str(exc), parent=root)
            return
        except OSError as exc:
            code = exc.winerror if getattr(exc, "winerror", None) is not None else exc.errno
            messagebox.showerror("未保存", f"本机文件保存失败（系统错误码 {code}）。请把错误码告诉我，不需要重新生成密钥。", parent=root)
            return
        except Exception:
            messagebox.showerror("未保存", "本机配置程序异常，尚未确认保存。请告知此提示，不要发送密钥。", parent=root)
            return
        for entry in entries:
            entry.delete(0, "end")
        messagebox.showinfo("已加密保存", "密钥已用当前 Windows 用户加密保存。\n请回到聊天告诉我“保存好了”，以重新加载工作台。\n尚未联网验证，也未授权或启动交易。", parent=root)
        close()

    buttons = ttk.Frame(frame)
    buttons.pack(anchor="e", pady=16)
    ttk.Button(buttons, text="取消", command=close).pack(side="left", padx=8)
    ttk.Button(buttons, text="加密保存（不交易）", command=save).pack(side="left")
    root.protocol("WM_DELETE_WINDOW", close)
    entries[0].focus_set()
    root.mainloop()


if __name__ == "__main__":
    show_setup()
