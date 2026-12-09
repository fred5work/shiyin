"""本机输入法：列出系统里真正启用/已装的输入法，并把当前输入源切成指定的那个。

macOS 用的是 Carbon 的 Text Input Source Services（TIS）。这里用 ctypes 直接调，
不依赖第三方包；切换效果和「系统设置 → 键盘 → 输入源」里选一下完全一样。
"""
from __future__ import annotations

import ctypes
import sys
import threading
from concurrent.futures import Future
from functools import wraps

_HI_PATH = "/System/Library/Frameworks/Carbon.framework/Frameworks/HIToolbox.framework/HIToolbox"
_CF_PATH = "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
_UTF8 = 0x08000100


def _on_main_thread(method):
    @wraps(method)
    def dispatch(*args, **kwargs):
        if sys.platform != "darwin" or threading.current_thread() is threading.main_thread():
            return method(*args, **kwargs)

        from PyObjCTools import AppHelper

        result = Future()

        def invoke():
            if result.set_running_or_notify_cancel():
                try:
                    result.set_result(method(*args, **kwargs))
                except Exception as error:
                    result.set_exception(error)

        AppHelper.callAfter(invoke)
        try:
            return result.result(timeout=4)
        except TimeoutError as error:
            result.cancel()
            raise RuntimeError("输入法服务暂未就绪，请稍后重试") from error

    return dispatch

# 不算「输入法」的系统源，界面上不列
_SKIP_IDS = {
    "com.apple.CharacterPaletteIM", "com.apple.inputmethod.ironwood",
    "com.apple.PressAndHold", "com.apple.inputmethod.EmojiFunctionRowItem",
    "com.apple.keylayout.US",  # 纯英文布局还是留着，用户可能要用
}
_SKIP_BUNDLES = {"com.apple.CharacterPaletteIM", "com.apple.inputmethod.ironwood",
                 "com.apple.PressAndHold", "com.apple.inputmethod.EmojiFunctionRowItem"}


def _libs():
    if sys.platform != "darwin":
        raise RuntimeError("只有 macOS 能切换输入法")
    try:
        hi = ctypes.CDLL(_HI_PATH)
        cf = ctypes.CDLL(_CF_PATH)
    except OSError as e:
        raise RuntimeError(f"系统输入法框架不可用：{e}")
    ptr = ctypes.c_void_p
    hi.TISCreateInputSourceList.restype = ptr
    hi.TISCreateInputSourceList.argtypes = [ptr, ctypes.c_uint8]
    hi.TISGetInputSourceProperty.restype = ptr
    hi.TISGetInputSourceProperty.argtypes = [ptr, ptr]
    hi.TISSelectInputSource.restype = ctypes.c_int32
    hi.TISSelectInputSource.argtypes = [ptr]
    hi.TISCopyCurrentKeyboardInputSource.restype = ptr
    cf.CFArrayGetCount.restype = ctypes.c_long
    cf.CFArrayGetCount.argtypes = [ptr]
    cf.CFArrayGetValueAtIndex.restype = ptr
    cf.CFArrayGetValueAtIndex.argtypes = [ptr, ctypes.c_long]
    cf.CFStringGetCString.restype = ctypes.c_bool
    cf.CFStringGetCString.argtypes = [ptr, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
    cf.CFBooleanGetValue.restype = ctypes.c_bool
    cf.CFBooleanGetValue.argtypes = [ptr]
    cf.CFRelease.restype = None
    cf.CFRelease.argtypes = [ptr]
    return hi, cf


def _prop_keys(hi):
    return {k: ctypes.c_void_p.in_dll(hi, k).value for k in (
        "kTISPropertyInputSourceID", "kTISPropertyLocalizedName",
        "kTISPropertyBundleID", "kTISPropertyInputSourceIsEnabled",
        "kTISPropertyInputSourceIsSelectCapable")}


def _str(cf, ref):
    if not ref:
        return ""
    buf = ctypes.create_string_buffer(1024)
    return buf.value.decode("utf-8", "ignore") if cf.CFStringGetCString(ref, buf, 1024, _UTF8) else ""


def _iter_sources(all_installed: bool):
    hi, cf = _libs()
    keys = _prop_keys(hi)
    arr = hi.TISCreateInputSourceList(None, bool(all_installed))
    if not arr:
        return
    try:
        for i in range(cf.CFArrayGetCount(arr)):
            src = cf.CFArrayGetValueAtIndex(arr, i)

            def prop(name):
                return hi.TISGetInputSourceProperty(src, keys[name])

            enabled = prop("kTISPropertyInputSourceIsEnabled")
            selectable = prop("kTISPropertyInputSourceIsSelectCapable")
            yield src, {
                "id": _str(cf, prop("kTISPropertyInputSourceID")),
                "name": _str(cf, prop("kTISPropertyLocalizedName")),
                "bundle": _str(cf, prop("kTISPropertyBundleID")),
                "enabled": bool(enabled and cf.CFBooleanGetValue(enabled)),
                "selectable": bool(selectable and cf.CFBooleanGetValue(selectable)),
            }
    finally:
        cf.CFRelease(arr)


@_on_main_thread
def list_imes(all_installed: bool = False) -> list[dict]:
    """已启用（或已安装）的输入法，按能选的优先。"""
    rows = []
    for _, info in _iter_sources(all_installed):
        if not info["id"] or not info["selectable"]:
            continue
        if info["bundle"] in _SKIP_BUNDLES:
            continue
        if info["id"].startswith(("com.apple.inputmethod.Emoji", "com.apple.PressAndHold")):
            continue
        rows.append(info)
    seen = set()
    out = []
    for r in rows:
        if r["id"] in seen:
            continue
        seen.add(r["id"])
        out.append(r)
    return out


@_on_main_thread
def current_ime() -> dict | None:
    hi, cf = _libs()
    keys = _prop_keys(hi)
    src = hi.TISCopyCurrentKeyboardInputSource()
    if not src:
        return None
    try:
        return {
            "id": _str(cf, hi.TISGetInputSourceProperty(src, keys["kTISPropertyInputSourceID"])),
            "name": _str(cf, hi.TISGetInputSourceProperty(src, keys["kTISPropertyLocalizedName"])),
            "bundle": _str(cf, hi.TISGetInputSourceProperty(src, keys["kTISPropertyBundleID"])),
        }
    finally:
        cf.CFRelease(src)


@_on_main_thread
def select_ime(target: str) -> dict:
    """把当前输入源切成 target（输入源 ID 或 bundle ID 或名字里的一段）。"""
    q = (target or "").strip().lower()
    if not q:
        raise RuntimeError("没指定输入法")
    for src, info in _iter_sources(True):
        matches = q in (info["id"].lower(), info["bundle"].lower()) or q in info["name"].lower()
        if info["selectable"] and matches:
            hi, _ = _libs()
            rc = hi.TISSelectInputSource(src)
            if rc != 0:
                raise RuntimeError(f"切换输入法失败（错误码 {rc}）")
            return {"ok": True, "id": want["id"], "name": want["name"], "bundle": want["bundle"]}
    raise RuntimeError(f"系统里没有找到可切换的「{target}」输入法")
