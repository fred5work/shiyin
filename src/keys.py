"""全局键盘按键监听：Windows 低级钩子 / macOS CGEventTap。

只读不吞键——回调里立刻把事件放行，不影响系统和其他程序。
用途：把小米蓝牙遥控器（SayAll 已映射成键盘按键）接到同一套规则上。
"""
from __future__ import annotations

import ctypes
import sys
import threading
import time

IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"

# 单击 / 双击 / 长按的门槛（毫秒）
LONG_PRESS_MS = 620      # 超过这个时长算长按
DOUBLE_GAP_MS = 300      # 两次短按间隔小于这个算双击
_DOUBLE_TAIL_MS = 900    # 双击后这段时间内的收尾不再判单击

if IS_WIN:
    from ctypes import wintypes

# ---------------- 键名表（统一小写，两边一致） ----------------
_VK_NAME = {
    0x70: "f1", 0x71: "f2", 0x72: "f3", 0x73: "f4", 0x74: "f5", 0x75: "f6",
    0x76: "f7", 0x77: "f8", 0x78: "f9", 0x79: "f10", 0x7A: "f11", 0x7B: "f12",
    0x7C: "f13", 0x7D: "f14", 0x7E: "f15", 0x7F: "f16",
    0x80: "f17", 0x81: "f18", 0x82: "f19", 0x83: "f20",
    0xAF: "volup", 0xAE: "voldown", 0xAD: "mute",
    0x26: "up", 0x28: "down", 0x25: "left", 0x27: "right",
    0x0D: "enter", 0x1B: "esc", 0x20: "space", 0x09: "tab", 0x08: "backspace",
    0xB3: "playpause", 0xB0: "next", 0xB1: "prev",
    0x30: "0", 0x31: "1", 0x32: "2", 0x33: "3", 0x34: "4",
    0x35: "5", 0x36: "6", 0x37: "7", 0x38: "8", 0x39: "9",
}

_MAC_KEYCODE = {
    122: "f1", 120: "f2", 99: "f3", 118: "f4", 96: "f5", 97: "f6",
    98: "f7", 100: "f8", 101: "f9", 109: "f10", 103: "f11", 111: "f12",
    105: "f13", 107: "f14", 113: "f15", 106: "f16",
    64: "f17", 79: "f18", 80: "f19", 90: "f20",
    72: "volup", 73: "voldown", 74: "mute",
    126: "up", 125: "down", 123: "left", 124: "right",
    36: "enter", 53: "esc", 49: "space", 48: "tab", 51: "backspace",
    16: "playpause", 17: "next", 18: "prev",
    29: "0", 18: "1", 19: "2", 20: "3", 21: "4",
    23: "5", 22: "6", 26: "7", 28: "8", 25: "9",
    # 数字小键盘区（定制小键盘多数落在这里）
    82: "kp0", 83: "kp1", 84: "kp2", 85: "kp3", 86: "kp4",
    87: "kp5", 88: "kp6", 89: "kp7", 91: "kp8", 92: "kp9",
    65: "kpdot", 67: "kpstar", 75: "kpslash", 78: "kpminus",
    69: "kpplus", 76: "kpenter", 81: "kpequal", 71: "kpclear",
    0: "a", 1: "s", 2: "d", 3: "f", 5: "g", 4: "h", 6: "z", 7: "x",
    8: "c", 9: "v", 11: "b", 45: "n", 46: "m", 12: "q", 13: "w", 14: "e",
    15: "r", 32: "u", 34: "i", 31: "o", 35: "p", 37: "l", 38: "j", 40: "k",
}

# Windows 侧补上字母键（VK_A..VK_Z）
add_vk = {chr(ord("a") + i): 0x41 + i for i in range(26)}
for _ch, _vk in add_vk.items():
    _VK_NAME.setdefault(_vk, _ch)

SUPPORTED = [
    "f1", "f2", "f3", "f4", "f5", "f6", "f7", "f8", "f9", "f10", "f11", "f12",
    "f13", "f14", "f15", "f16", "f17", "f18", "f19", "f20",
    "volup", "voldown", "mute", "up", "down", "left", "right",
    "enter", "esc", "space", "tab", "backspace", "playpause", "next", "prev",
    "0", "1", "2", "3", "4", "5", "6", "7", "8", "9",
    "kp0", "kp1", "kp2", "kp3", "kp4", "kp5", "kp6", "kp7", "kp8", "kp9",
    "kpenter", "kpdot", "kpstar", "kpslash", "kpminus", "kpplus", "kpequal", "kpclear",
    "a", "b", "c", "d", "e", "f", "g", "h", "i", "j", "k", "l", "m",
    "n", "o", "p", "q", "r", "s", "t", "u", "v", "w", "x", "y", "z",
]

# 键名到人话：界面上不再出现 f7 / volup 这种写法
LABELS = {
    "f1": "F1", "f2": "F2", "f3": "F3", "f4": "F4", "f5": "F5", "f6": "F6",
    "f7": "F7", "f8": "F8", "f9": "F9", "f10": "F10", "f11": "F11", "f12": "F12",
    "volup": "音量＋", "voldown": "音量－", "mute": "静音",
    "up": "方向↑", "down": "方向↓", "left": "方向←", "right": "方向→",
    "enter": "回车", "esc": "Esc", "space": "空格", "tab": "Tab",
    "backspace": "退格", "playpause": "播放/暂停", "next": "下一曲", "prev": "上一曲",
    "kp0": "小键盘 0", "kp1": "小键盘 1", "kp2": "小键盘 2", "kp3": "小键盘 3",
    "kp4": "小键盘 4", "kp5": "小键盘 5", "kp6": "小键盘 6", "kp7": "小键盘 7",
    "kp8": "小键盘 8", "kp9": "小键盘 9", "kpenter": "小键盘回车",
    "kpdot": "小键盘 .", "kpstar": "小键盘 *", "kpslash": "小键盘 /",
    "kpminus": "小键盘 -", "kpplus": "小键盘 +", "kpequal": "小键盘 =",
    "kpclear": "小键盘 Clear",
    "brightup": "亮度＋", "brightdown": "亮度－",
    "capslock": "CapsLock", "help": "Help", "power": "电源键", "eject": "弹出",
    "fast": "快进", "rewind": "快退", "illumup": "键盘灯＋", "illumdown": "键盘灯－",
}

# 这些键通常只有遥控器/媒体键才有，用来判断绑的到底是键盘还是遥控器
REMOTE_HINTS = {"volup", "voldown", "mute", "playpause", "next", "prev"}


def label(name: str) -> str:
    """把 f8 / volup 变成 F8 / 音量＋。"""
    n = (name or "").strip().lower()
    if n in LABELS:
        return LABELS[n]
    if len(n) == 1:
        return n.upper()
    return n.upper() if len(n) <= 4 else n


def looks_remote(name: str) -> bool:
    """按键是否更像来自遥控器。"""
    return (name or "").strip().lower() in REMOTE_HINTS


def suggest(used: list[str]) -> str:
    """推荐一个还没被占用的键：先 F7~F12，再看数字。"""
    taken = {(u or "").lower() for u in (used or [])}
    for k in ["f7", "f8", "f9", "f10", "f11", "f12", "f6", "f5"]:
        if k not in taken:
            return k
    for k in SUPPORTED:
        if k not in taken:
            return k
    return "f7"


def available() -> bool:
    if IS_WIN or IS_MAC:
        return True
    return False


def permission_hint() -> str:
    if IS_MAC:
        return ("macOS 需要在「系统设置 → 隐私与安全性 → 辅助功能」里允许拾音，"
                "授权后重启应用才生效")
    if IS_WIN:
        return "Windows 无需额外授权"
    return "当前系统不支持全局按键监听"


class KeyListener:
    """后台线程监听全局按键，按下时回调 on_key(名字)。"""

    def __init__(self, on_key, on_voice=None):
        # on_key(name, gesture)：gesture ∈ single / double / long
        self.on_key = on_key
        self.on_voice = on_voice          # 按住说话：on_voice(True) / on_voice(False)
        self._voice_down = False
        self._voice_last = 0.0
        self._pending: dict[str, threading.Timer] = {}
        self._down_at: dict[str, float] = {}
        self._gesture_lock = threading.Lock()
        self._after_double: dict[str, float] = {}
        self._running = False
        self._nx_last = {}
        self._thread: threading.Thread | None = None
        self._hook = None
        self._proc = None
        self._thread_id = None
        self.error: str | None = None

    def _record_nx(self, name, is_down):
        """系统功能键（亮度/音量/自定义媒体键）：按下算一次单击。"""
        if not is_down:
            return
        now = time.monotonic()
        last = self._nx_last.get(name, 0)
        if now - last < 0.25:
            return
        self._nx_last[name] = now
        self._emit(name, "single")

    def _emit(self, name, gesture):
        try:
            self.on_key(name, gesture)
        except TypeError:
            # 兼容老的 on_key(name) 单参回调
            self.on_key(name)
        except Exception:
            pass

    def press(self, name):
        """按下：双击靠"上一句还在等"来判定，响应比等松手更快。"""
        now = time.monotonic()
        fire_double = False
        with self._gesture_lock:
            self._down_at[name] = now
            timer = self._pending.pop(name, None)
            if timer is not None:
                timer.cancel()
                self._after_double[name] = now
                fire_double = True
        if fire_double:
            self._emit(name, "double")

    def release(self, name):
        now = time.monotonic()
        with self._gesture_lock:
            started = self._down_at.pop(name, None)
            if started is None:
                return
            duration = (now - started) * 1000.0
            if duration >= LONG_PRESS_MS:
                self._pending.pop(name, None)
                fire = "long"
            else:
                last_double = self._after_double.get(name)
                if last_double and (now - last_double) * 1000.0 < _DOUBLE_TAIL_MS:
                    # 第二下松手：双击已经发过了，这里不再补单击
                    self._after_double.pop(name, None)
                    return
                fire = "single"
        if fire == "long":
            self._emit(name, "long")
            return
        timer = threading.Timer(DOUBLE_GAP_MS / 1000.0,
                                lambda: self._fire_single(name))
        timer.daemon = True
        with self._gesture_lock:
            self._pending[name] = timer
        timer.start()

    def _fire_single(self, name):
        with self._gesture_lock:
            if self._pending.pop(name, None) is None:
                return
            self._after_double.pop(name, None)
        self._emit(name, "single")

    def start(self):
        if self._running:
            return
        if not available():
            raise RuntimeError("当前系统不支持全局按键监听")
        self._running = True
        self.error = None
        target = self._run_windows if IS_WIN else self._run_macos
        self._thread = threading.Thread(target=target, daemon=True)
        self._thread.start()
        if False and IS_MAC and self.on_voice:
            # 暂停：ctypes 直接开 IOHIDManager 在 app 进程里会段错误（每 5 秒崩一次）
            threading.Thread(target=self._run_mi_voice, daemon=True).start()

    def stop(self):
        self._running = False
        if IS_WIN and self._thread_id:
            try:
                WM_QUIT = 0x0012
                ctypes.windll.user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
            except Exception:
                pass
        if IS_MAC:
            try:
                import Quartz
                if self._tap:
                    Quartz.CGEventTapEnable(self._tap, False)
            except Exception:
                pass
        self._thread = None

    # ---------------- Windows ----------------
    def _run_windows(self):
        WH_KEYBOARD_LL = 13
        WM_KEYDOWN, WM_SYSKEYDOWN = 0x0100, 0x0104
        WM_KEYUP, WM_SYSKEYUP = 0x0101, 0x0105
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        self._thread_id = kernel32.GetCurrentThreadId()

        class KBDLLHOOKSTRUCT(ctypes.Structure):
            _fields_ = [("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD),
                        ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                        ("dwExtraInfo", ctypes.c_void_p)]

        HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int,
                                      wintypes.WPARAM, wintypes.LPARAM)

        def proc(nCode, wParam, lParam):
            if nCode == 0 and wParam in (WM_KEYDOWN, WM_SYSKEYDOWN, WM_KEYUP, WM_SYSKEYUP):
                kb = ctypes.cast(lParam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                name = _VK_NAME.get(int(kb.vkCode)) or f"vk{int(kb.vkCode)}"
                try:
                    if wParam in (WM_KEYDOWN, WM_SYSKEYDOWN):
                        self.press(name)
                    else:
                        self.release(name)
                except Exception:
                    pass
            # 放行：不影响系统和其他程序
            return user32.CallNextHookEx(None, nCode, wParam, lParam)

        self._proc = HOOKPROC(proc)
        self._hook = user32.SetWindowsHookExW(
            WH_KEYBOARD_LL, self._proc, kernel32.GetModuleHandleW(None), 0)
        if not self._hook:
            self.error = "键盘钩子安装失败"
            self._running = False
            return
        msg = wintypes.MSG()
        while self._running and user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        try:
            user32.UnhookWindowsHookEx(self._hook)
        except Exception:
            pass
        self._hook = None

    # ---- 小米遥控器「语音键」：设备级监听（page 7 / usage 0x3e）----
    MI_VOICE_USAGE = 0x3E

    def _run_mi_voice(self):
        """只认「小米蓝牙语音遥控器」发来的那颗语音键，键盘 F5 不受影响。"""
        import ctypes
        import ctypes.util
        IOKit = ctypes.CDLL(ctypes.util.find_library("IOKit"))
        CF = ctypes.CDLL(ctypes.util.find_library("CoreFoundation"))
        CF.CFStringCreateWithCString.restype = ctypes.c_void_p
        CF.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
        CF.CFStringGetCString.restype = ctypes.c_int
        CF.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
        CF.CFGetTypeID.restype = ctypes.c_ulong
        CF.CFGetTypeID.argtypes = [ctypes.c_void_p]
        CF.CFStringGetTypeID.restype = ctypes.c_ulong
        CF.CFRunLoopGetCurrent.restype = ctypes.c_void_p
        CF.CFRunLoopRunInMode.restype = ctypes.c_int
        CF.CFRunLoopRunInMode.argtypes = [ctypes.c_void_p, ctypes.c_double, ctypes.c_bool]
        IOKit.IOHIDManagerCreate.restype = ctypes.c_void_p
        IOKit.IOHIDManagerCreate.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        IOKit.IOHIDManagerSetDeviceMatching.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        IOKit.IOHIDManagerRegisterInputValueCallback.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
        IOKit.IOHIDManagerScheduleWithRunLoop.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
        IOKit.IOHIDManagerOpen.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        IOKit.IOHIDValueGetIntegerValue.restype = ctypes.c_long
        IOKit.IOHIDValueGetIntegerValue.argtypes = [ctypes.c_void_p]
        IOKit.IOHIDValueGetElement.restype = ctypes.c_void_p
        IOKit.IOHIDValueGetElement.argtypes = [ctypes.c_void_p]
        IOKit.IOHIDElementGetUsagePage.restype = ctypes.c_uint32
        IOKit.IOHIDElementGetUsagePage.argtypes = [ctypes.c_void_p]
        IOKit.IOHIDElementGetUsage.restype = ctypes.c_uint32
        IOKit.IOHIDElementGetUsage.argtypes = [ctypes.c_void_p]
        IOKit.IOHIDElementGetDevice.restype = ctypes.c_void_p
        IOKit.IOHIDElementGetDevice.argtypes = [ctypes.c_void_p]
        IOKit.IOHIDDeviceGetProperty.restype = ctypes.c_void_p
        IOKit.IOHIDDeviceGetProperty.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        STR_TID = CF.CFStringGetTypeID()

        def prop(dev, key):
            try:
                ck = CF.CFStringCreateWithCString(None, key.encode(), 0x08000100)
                v = IOKit.IOHIDDeviceGetProperty(dev, ck)
                if not v or CF.CFGetTypeID(v) != STR_TID:
                    return ""
                buf = ctypes.create_string_buffer(512)
                if CF.CFStringGetCString(v, buf, 512, 0x08000100):
                    return buf.value.decode("utf-8", "ignore")
            except Exception:
                pass
            return ""

        def fire(down):
            self._voice_down = down
            self._voice_last = time.monotonic()
            if self.on_voice:
                threading.Thread(target=self.on_voice, args=(down,), daemon=True).start()

        CB = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)

        def cb(ctx, result, sender, value):
            try:
                el = IOKit.IOHIDValueGetElement(value)
                if not el:
                    return
                if IOKit.IOHIDElementGetUsagePage(el) != 7:
                    return
                if IOKit.IOHIDElementGetUsage(el) != self.MI_VOICE_USAGE:
                    return
                dev = IOKit.IOHIDElementGetDevice(el)
                name = prop(dev, "Product")
                if not any(k in name for k in ("小米", "Mi RC", "Mi Remote", "Xiaomi", "xiaomi")):
                    return
                down = IOKit.IOHIDValueGetIntegerValue(value) != 0
                if down != self._voice_down:
                    fire(down)
            except Exception:
                pass

        try:
            mgr = IOKit.IOHIDManagerCreate(None, 0)
            IOKit.IOHIDManagerSetDeviceMatching(mgr, None)
            IOKit.IOHIDManagerRegisterInputValueCallback(mgr, ctypes.cast(CB(cb), ctypes.c_void_p), None)
            rl = CF.CFRunLoopGetCurrent()
            mode = CF.CFStringCreateWithCString(None, b"kCFRunLoopDefaultMode", 0x08000100)
            IOKit.IOHIDManagerScheduleWithRunLoop(mgr, rl, mode)
            IOKit.IOHIDManagerOpen(mgr, 0)
        except Exception as e:
            self.error = f"遥控器语音键监听没起来：{e}"
            return
        while self._running:
            CF.CFRunLoopRunInMode(mode, 0.2, False)

    # ---------------- macOS ----------------
    SYSDEF = 14  # kCGEventSystemDefined（pyobjc 无此常量名）

    def _run_macos(self):
        import Quartz

        NX_NAMES = {0: "volup", 1: "voldown", 2: "brightup", 3: "brightdown",
                    4: "capslock", 5: "help", 6: "power", 7: "eject",
                    16: "playpause", 17: "next", 18: "prev",
                    19: "fast", 20: "rewind", 21: "illumup", 22: "illumdown"}

        def cb(proxy, event_type, event, refcon):
            # 系统会把长时间运行的 tap 停掉，收到这个要立刻重新打开
            if event_type in (0xFFFFFFFE, 0xFFFFFFFF):
                try:
                    Quartz.CGEventTapEnable(self._tap, True)
                except Exception:
                    pass
                return None
            if self._running and event_type in (Quartz.kCGEventKeyDown,
                                                Quartz.kCGEventKeyUp):
                code = Quartz.CGEventGetIntegerValueField(
                    event, Quartz.kCGKeyboardEventKeycode)
                name = _MAC_KEYCODE.get(int(code)) or f"key{int(code)}"
                try:
                    if event_type == Quartz.kCGEventKeyDown:
                        self.press(name)
                    else:
                        self.release(name)
                except Exception:
                    pass
            return event

        self._tap = Quartz.CGEventTapCreate(
            Quartz.kCGSessionEventTap,
            Quartz.kCGHeadInsertEventTap,
            Quartz.kCGEventTapOptionListenOnly,
            Quartz.CGEventMaskBit(Quartz.kCGEventKeyDown)
            | Quartz.CGEventMaskBit(Quartz.kCGEventKeyUp)
            | Quartz.CGEventMaskBit(self.SYSDEF),
            cb, None)
        if not self._tap:
            self.error = ("无法创建键盘监听：" + permission_hint())
            self._running = False
            return
        runloop = Quartz.CFRunLoopGetCurrent()
        source = Quartz.CFMachPortCreateRunLoopSource(None, self._tap, 0)
        Quartz.CFRunLoopAddSource(runloop, source, Quartz.kCFRunLoopDefaultMode)
        Quartz.CGEventTapEnable(self._tap, True)
        while self._running:
            Quartz.CFRunLoopRunInMode(Quartz.kCFRunLoopDefaultMode, 0.2, False)

    _tap = None
