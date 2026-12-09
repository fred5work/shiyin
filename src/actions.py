"""动作执行：点网页按钮 / 点坐标 / 模拟按键 / 输入文字 / 执行命令 / 提示音。跨平台。

「点网页按钮」是主路径：通过 CDP 在页面里点，不占鼠标、不怕窗口被遮住，
还能按步骤等二次确认弹窗（开价 → 预热 → 去预热）。
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import time

import browser
import embedded

IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"

# ---------------- Windows ----------------
if IS_WIN:
    import ctypes
    from ctypes import wintypes

    KEYEVENTF_KEYUP = 0x0002
    KEYEVENTF_UNICODE = 0x0004

    VK = {
        "ctrl": 0x11, "control": 0x11, "alt": 0x12, "menu": 0x12,
        "shift": 0x10, "win": 0x5B, "cmd": 0x5B,
        "enter": 0x0D, "return": 0x0D, "space": 0x20, "tab": 0x09,
        "esc": 0x1B, "escape": 0x1B, "backspace": 0x08, "delete": 0x2E,
        "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
        "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
        "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73, "f5": 0x74,
        "f6": 0x75, "f7": 0x76, "f8": 0x77, "f9": 0x78, "f10": 0x79,
        "f11": 0x7A, "f12": 0x7B,
        "0": 0x30, "1": 0x31, "2": 0x32, "3": 0x33, "4": 0x34,
        "5": 0x35, "6": 0x36, "7": 0x37, "8": 0x38, "9": 0x39,
    }

    def _key_down(code, up=False):
        flags = KEYEVENTF_KEYUP if up else 0
        ctypes.windll.user32.keybd_event(code, 0, flags, 0)

    def press_hotkey(spec: str):
        parts = [p.strip().lower() for p in spec.replace("+", " ").split() if p.strip()]
        codes = []
        for p in parts:
            code = VK.get(p)
            if code is None and len(p) == 1:
                code = ord(p.upper())
            if code is not None:
                codes.append(code)
        for c in codes:
            _key_down(c, False)
            time.sleep(0.02)
        for c in reversed(codes):
            _key_down(c, True)
            time.sleep(0.02)

    def type_text(text: str):
        for ch in text:
            code = ord(ch)
            ctypes.windll.user32.keybd_event(0, code, KEYEVENTF_UNICODE, 0)
            ctypes.windll.user32.keybd_event(0, code, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, 0)
            time.sleep(0.01)

    def beep():
        import winsound
        winsound.MessageBeep()


# ---------------- macOS ----------------
elif IS_MAC:
    _MAC_KEYCODE = {
        "return": 36, "enter": 36, "tab": 48, "space": 49, "delete": 51,
        "esc": 53, "escape": 53, "left": 123, "right": 124, "down": 125, "up": 126,
        "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97,
    }

    def _osa(script: str):
        subprocess.run(["osascript", "-e", script], capture_output=True, timeout=5)

    def press_hotkey(spec: str):
        parts = [p.strip().lower() for p in spec.replace("+", " ").split() if p.strip()]
        mods = []
        key = None
        for p in parts:
            if p in ("ctrl", "control"):
                mods.append("control down")
            elif p == "alt":
                mods.append("option down")
            elif p == "shift":
                mods.append("shift down")
            elif p in ("cmd", "win", "command"):
                mods.append("command down")
            else:
                key = p
        using = "{" + ", ".join(mods) + "}" if mods else "{}"
        if key is None:
            return
        if key in _MAC_KEYCODE:
            _osa(f'tell application "System Events" to key code {_MAC_KEYCODE[key]} using {using}')
        else:
            _osa(f'tell application "System Events" to keystroke "{key}" using {using}')

    def type_text(text: str):
        safe = text.replace("\\", "\\\\").replace('"', '\\"')
        _osa(f'tell application "System Events" to keystroke "{safe}"')

    def beep():
        _osa("beep 2")


# ---------------- 其他平台 ----------------
else:
    def press_hotkey(spec: str):
        raise RuntimeError("当前系统不支持模拟按键")

    def type_text(text: str):
        raise RuntimeError("当前系统不支持输入文字")

    def beep():
        print("\a", end="", flush=True)


# ---------------- 坐标点击（网页按钮点不到时的兜底） ----------------
def click_point(x: int, y: int):
    if IS_MAC:
        import Quartz  # pyobjc-framework-Quartz
        for ev_type in (Quartz.kCGEventMouseMoved, Quartz.kCGEventLeftMouseDown,
                        Quartz.kCGEventLeftMouseUp):
            ev = Quartz.CGEventCreateMouseEvent(None, ev_type, (x, y), Quartz.kCGMouseButtonLeft)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)
            time.sleep(0.05)
        return
    if IS_WIN:
        import ctypes
        ctypes.windll.user32.SetCursorPos(int(x), int(y))
        time.sleep(0.05)
        ctypes.windll.user32.mouse_event(0x0002, 0, 0, 0, 0)  # LEFTDOWN
        ctypes.windll.user32.mouse_event(0x0004, 0, 0, 0, 0)  # LEFTUP
        return
    raise RuntimeError("当前系统不支持坐标点击")


def _page_click(action: dict) -> str:
    steps = action.get("steps")
    if not steps:
        steps = browser.parse_steps(str(action.get("value") or ""))
    if not steps and action.get("selector"):
        steps = [{"selector": action["selector"]}]
    # 优先走拾音自带的浏览器窗口：只有一个页面，登录态固定在拾音里
    if embedded.available() and action.get("target", "embedded") != "chrome":
        try:
            return embedded.run_steps(steps)
        except Exception as e:
            return f"内嵌浏览器失败：{e}"
    port = int(action.get("port") or browser.DEFAULT_PORT)
    url_contains = str(action.get("url_contains") or "")
    return browser.run_steps(steps, port=port, url_contains=url_contains)


def execute(action: dict) -> str:
    """执行一条动作，返回可读结果。"""
    if not action:
        return "无动作"
    kind = (action.get("type") or "").lower()
    value = action.get("value", "")
    try:
        if kind in ("page_click", "click", "web_click"):
            return _page_click(action)
        if kind in ("app_macro", "app_seq", "软件流程", "macro"):
            return _app_macro(action)
        if kind in ("click_point", "point"):
            raw = str(value)
            xs, _, ys = raw.partition(",")
            click_point(int(float(xs)), int(float(ys)))
            return f"点击坐标 {raw}"
        if kind == "hotkey":
            press_hotkey(str(value))
            return f"按键 {value}"
        if kind == "text":
            type_text(str(value))
            return f"输入「{value}」"
        if kind == "command":
            subprocess.Popen(str(value), shell=True)
            return f"命令 {value}"
        if kind == "beep":
            beep()
            return "提示音"
        return f"未知动作 {kind}"
    except Exception as e:
        return f"动作失败：{e}"

# ---------------- 启动电脑上的软件 ----------------
_APP_CACHE: list[dict] = []
_APP_LOOKS_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.\-]*$")

# 大家习惯叫的中文名，和系统里真实的 App 名/包名对不上，先翻译一道
_APP_ALIAS = {
    "微信": ["WeChat", "com.tencent.xinWeChat"],
    "wechat": ["WeChat", "com.tencent.xinWeChat"],
    "企业微信": ["企业微信", "com.tencent.WeWorkMac"],
    "qq": ["QQ", "com.tencent.qq"],
    "tim": ["TIM"],
    "飞书": ["飞书", "Lark", "Feishu"],
    "lark": ["Lark", "飞书"],
    "钉钉": ["钉钉", "DingTalk"],
    "剪映": ["剪映专业版", "剪映", "VideoFusion"],
    "剪映专业版": ["剪映专业版", "剪映", "VideoFusion"],
    "抖音": ["抖音"],
    "直播伴侣": ["直播伴侣", "抖音直播伴侣"],
    "谷歌浏览器": ["Google Chrome"],
    "chrome": ["Google Chrome"],
    "safari": ["Safari"],
    "浏览器": ["Safari"],
    "访达": ["Finder"],
    "备忘录": ["Notes"],
    "计算器": ["Calculator"],
    "终端": ["Terminal"],
    "系统设置": ["System Settings", "系统设置"],
    "音乐": ["Music"],
    "提示词": [],
}


def _app_roots():
    return ["/Applications", os.path.expanduser("~/Applications"),
            "/System/Applications", "/System/Applications/Utilities"]


def list_apps() -> list[dict]:
    """列出本机已装软件（扫一次就缓存）。"""
    global _APP_CACHE
    if _APP_CACHE:
        return _APP_CACHE
    import plistlib
    for root in _app_roots():
        try:
            names = os.listdir(root)
        except OSError:
            continue
        for fn in names:
            if not fn.endswith(".app"):
                continue
            path = os.path.join(root, fn)
            name = fn[:-4]
            bundle = ""
            try:
                with open(os.path.join(path, "Contents", "Info.plist"), "rb") as f:
                    info = plistlib.load(f)
                name = info.get("CFBundleDisplayName") or info.get("CFBundleName") or name
                bundle = info.get("CFBundleIdentifier") or ""
            except Exception:
                pass
            _APP_CACHE.append({"name": str(name), "file": fn[:-4],
                               "bundle": bundle, "path": path})
    _APP_CACHE.sort(key=lambda a: a["name"].lower())
    return _APP_CACHE


def resolve_app(name: str) -> str:
    """把「微信 / WeChat / 某个路径 / bundle id」解析成一个能打开的目标。"""
    raw = str(name or "").strip().strip('"')
    if not raw:
        raise RuntimeError("没写要打开的软件名")
    if raw.startswith("/"):
        return raw
    if raw.lower().endswith(".app"):
        return raw
    q = raw.lower()
    apps = list_apps()
    for alias in _APP_ALIAS.get(q, []):
        al = alias.lower()
        for a in apps:
            if a["name"].lower() == al or a["file"].lower() == al or a["bundle"].lower() == al:
                return a["path"]
    checks = [
        lambda a: a["name"].lower() == q,
        lambda a: a["file"].lower() == q,
        lambda a: a["bundle"].lower() == q,
        lambda a: q in a["name"].lower(),
        lambda a: q in a["file"].lower(),
        lambda a: q in a["bundle"].lower(),
    ]
    for check in checks:
        for a in apps:
            if check(a):
                return a["path"]
    if _APP_LOOKS_ID.match(raw) and "." in raw:
        return raw  # 看起来是 bundle id
    return raw


def launch_app(name: str) -> str:
    target = resolve_app(name)
    if IS_MAC:
        if target.startswith("/"):
            subprocess.Popen(["open", "-a", target])
        else:
            subprocess.Popen(["open", "-b", target])
    elif IS_WIN:
        subprocess.Popen(f'start "" "{target}"', shell=True)
    else:
        raise RuntimeError("当前系统不支持启动软件")
    return target


# ---------------- 软件操作流程（打开软件 → 点输入框 → 输入……） ----------------
_MACRO_VERBS = ("打开", "启动", "open", "launch", "点", "点击", "click",
                "输入", "type", "text", "等", "等待", "wait", "按键", "快捷键",
                "key", "hotkey", "提示音", "beep")
_MACRO_RE = re.compile(r"^(%s)\s*:?\s*(.*)$" % "|".join(_MACRO_VERBS), re.I)


def _app_macro(action: dict) -> str:
    raw = str(action.get("value") or "")
    rows = [x.strip() for x in raw.splitlines() if x.strip() and not x.strip().startswith("//")]
    if not rows:
        return "没有填写软件操作步骤"
    done, last_app = [], ""
    for row in rows:
        m = _MACRO_RE.match(row)
        if not m:
            done.append(f"跳过「{row}」")
            continue
        verb = m.group(1).lower()
        arg = (m.group(2) or "").strip()
        if verb in ("打开", "启动", "open", "launch"):
            launch_app(arg)
            last_app = arg
            done.append(f"打开 {arg}")
            time.sleep(0.8)
        elif verb in ("点", "点击", "click"):
            xs, _, ys = arg.replace("，", ",").partition(",")
            click_point(int(float(xs)), int(float(ys)))
            done.append(f"点 {arg}")
            time.sleep(0.15)
        elif verb in ("输入", "type", "text"):
            type_text(arg)
            done.append(f"输入「{arg[:12]}」")
        elif verb in ("等", "等待", "wait"):
            time.sleep(float(arg or 1))
            done.append(f"等 {arg or 1}s")
        elif verb in ("按键", "快捷键", "key", "hotkey"):
            press_hotkey(arg)
            done.append(f"按键 {arg}")
        elif verb in ("提示音", "beep"):
            beep()
            done.append("提示音")
    return f"{last_app + '：' if last_app else ''}" + " → ".join(done)


def pick_point(seconds: float = 3.0, timeout: float = 20.0):
    """让用户把鼠标移到要点的位置、按一下，返回屏幕坐标。"""
    if not IS_MAC:
        raise RuntimeError("坐标拾取目前只支持 macOS")
    import Quartz
    time.sleep(max(0.0, seconds))
    start = time.time()
    was_down = False
    while time.time() - start < timeout:
        down = Quartz.CGEventSourceButtonState(
            Quartz.kCGEventSourceStateCombinedSessionState, Quartz.kCGMouseButtonLeft)
        loc = Quartz.CGEventGetLocation(Quartz.CGEventCreate(None))
        if down and not was_down:
            return int(round(loc.x)), int(round(loc.y))
        was_down = bool(down)
        time.sleep(0.03)
    return None
