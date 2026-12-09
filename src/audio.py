"""音频采集：麦克风（全平台）+ Windows 系统声音回环。

统一输出 float32 单声道 16kHz，交给识别引擎。
"""
from __future__ import annotations

import re
import sys
import threading

import numpy as np
import sounddevice as sd

SAMPLE_RATE = 16000
BLOCK = 1024  # 每次回调 64ms


class MicCapture:
    """sounddevice 输入流，回调里把 float32 数据交给处理函数。"""

    def __init__(self, device=None, on_audio=None):
        self.device = device
        self.on_audio = on_audio
        self.stream = None
        self.level = 0.0
        self.error = None

    def start(self):
        def cb(indata, frames, time_info, status):
            if status:
                pass
            data = indata[:, 0].copy() if indata.ndim > 1 else indata.copy()
            peak = float(np.abs(data).max()) if data.size else 0.0
            self.level = peak
            if self.on_audio:
                self.on_audio(data)

        self.stream = sd.InputStream(
            device=self.device,
            channels=1,
            samplerate=SAMPLE_RATE,
            blocksize=BLOCK,
            dtype="float32",
            callback=cb,
        )
        self.stream.start()

    def stop(self):
        if self.stream is not None:
            try:
                self.stream.stop()
                self.stream.close()
            finally:
                self.stream = None


class LoopbackCapture:
    """Windows WASAPI 系统回环（pyaudiowpatch）。非 Windows 环境不可用。"""

    def __init__(self, device_index=None, on_audio=None):
        self.device_index = device_index
        self.on_audio = on_audio
        self.level = 0.0
        self._pa = None
        self._stream = None
        self._thread = None
        self._running = False
        self.rate = SAMPLE_RATE
        self.error = None

    @staticmethod
    def available() -> bool:
        return sys.platform == "win32"

    @staticmethod
    def list_devices():
        if sys.platform != "win32":
            return []
        try:
            import pyaudiowpatch as pyaudio
            p = pyaudio.PyAudio()
            try:
                out = []
                for i in range(p.get_device_count()):
                    info = p.get_device_info_by_index(i)
                    if info.get("isLoopbackDevice"):
                        out.append({"index": i, "name": info["name"],
                                    "rate": int(info["defaultSampleRate"])})
                if not out:
                    try:
                        lb = p.get_default_wasapi_loopback()
                        out.append({"index": lb["index"], "name": lb["name"],
                                    "rate": int(lb["defaultSampleRate"])})
                    except Exception:
                        pass
                return out
            finally:
                p.terminate()
        except Exception:
            return []

    def _pick_device(self, p):
        if self.device_index is not None:
            return p.get_device_info_by_index(self.device_index)
        try:
            return p.get_default_wasapi_loopback()
        except Exception:
            for i in range(p.get_device_count()):
                info = p.get_device_info_by_index(i)
                if info.get("isLoopbackDevice"):
                    return info
            raise RuntimeError("找不到系统声音回环设备")

    def start(self):
        import pyaudiowpatch as pyaudio
        self._pa = pyaudio.PyAudio()
        info = self._pick_device(self._pa)
        self.rate = int(info["defaultSampleRate"])
        self._running = True

        def run():
            chunk = int(self.rate * 0.05)
            try:
                self._stream = self._pa.open(
                    format=pyaudio.paFloat32,
                    channels=int(info["maxInputChannels"]) or 1,
                    rate=self.rate,
                    input=True,
                    input_device_index=int(info["index"]),
                    frames_per_buffer=chunk,
                )
                while self._running:
                    try:
                        raw = self._stream.read(chunk, exception_on_overflow=False)
                    except Exception as e:
                        self.error = str(e)
                        break
                    arr = np.frombuffer(raw, dtype=np.float32)
                    ch = int(info["maxInputChannels"]) or 1
                    if ch > 1:
                        arr = arr.reshape(-1, ch).mean(axis=1)
                    self.level = float(np.abs(arr).max()) if arr.size else 0.0
                    if self.rate != SAMPLE_RATE:
                        arr = _resample(arr, self.rate, SAMPLE_RATE)
                    if self.on_audio:
                        self.on_audio(arr.astype(np.float32))
            except Exception as e:
                self.error = str(e)
            finally:
                try:
                    if self._stream is not None:
                        self._stream.stop_stream()
                        self._stream.close()
                except Exception:
                    pass
                self._stream = None

        self._thread = threading.Thread(target=run, daemon=True)
        self._thread.start()

    def stop(self):
        self._running = False
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None


def _resample(data: np.ndarray, src: int, dst: int) -> np.ndarray:
    if src == dst or data.size == 0:
        return data
    n = int(round(len(data) * dst / src))
    if n <= 0:
        return data
    x_old = np.linspace(0, 1, len(data), endpoint=False)
    x_new = np.linspace(0, 1, n, endpoint=False)
    return np.interp(x_new, x_old, data).astype(np.float32)


BT_HINTS = ("bluetooth", "蓝牙", "wireless", "airpods", "beats", "buds", "wh-",
             "wf-", "bose", "jbl", "mijia", "rugged", "iphone", "ipad", "remote",
             "遥控", "xiaomi", "小米", "soundcore", "sony", "anker", "edifier", "漫步者")
BUILTIN_HINTS = ("built-in", "builtin", "内建", "macbook", "imac", "mac mini", "内置")
VIRTUAL_HINTS = ("soundflower", "loopback", "virtual", "vb-audio", "voicemeeter",
                 "blackhole", "existential", "aggregate", "multi-output",
                 "miremote", "虚拟", "wemeet", "会议记录", "oray", "ndi audio")
VCH_RE = re.compile(r"\b\d+ch\b")   # 虚拟声卡爱用「MiRemoteV 2ch」这种命名


REMOTE_HINTS = ("miremote", "mi remote", "miremotev", "remotevoice",
                "remote voice", "遥控器语音", "遥控语音", "语音遥控")


def device_kind(name: str) -> str:
    """把系统输入设备分成 蓝牙 / 内建 / 虚拟 / 遥控器语音 / 其它，界面上好分组。"""
    low = (name or "").lower()
    if any(h in low for h in REMOTE_HINTS):
        return "virtual"   # MiRemoteV 是 UU远程 的虚拟声卡，不是小米遥控器
    if any(h in low for h in VIRTUAL_HINTS) or VCH_RE.search(low):
        return "virtual"
    if any(h in low for h in BT_HINTS):
        return "bluetooth"
    if any(h in low for h in BUILTIN_HINTS):
        return "builtin"
    if any(h in low for h in ("usb", "type-c", "wireless receiver", "dji", "rode",
                              "hyperx", "razer", "elgato", "fifine", "tonor")):
        return "usb"
    return "other"


def rescan():
    """让 CoreAudio 重新枚举一次设备。

    蓝牙耳机/手机刚连上时，系统端口已经有了，但 sounddevice 还是旧快照，
    表现为"设备明明连着，下拉框里却没有"。
    """
    try:
        sd._terminate()
        sd._initialize()
        return True
    except Exception:
        return False


def list_input_devices():
    """列出可用麦克风（带 kind：bluetooth / builtin / usb / virtual / other）。"""
    out = []
    try:
        default_in = sd.default.device[0]
    except Exception:
        default_in = None
    for i, d in enumerate(sd.query_devices()):
        if d.get("max_input_channels", 0) > 0:
            name = d["name"]
            out.append({
                "index": i,
                "name": name,
                "channels": d["max_input_channels"],
                "rate": int(d.get("default_samplerate", 0)),
                "default": i == default_in,
                "kind": device_kind(name),
            })
    out.sort(key=lambda x: ({"remote": 0, "bluetooth": 1, "builtin": 2, "usb": 3,
                             "other": 4, "virtual": 5}.get(x["kind"], 4), x["index"]))
    return out
