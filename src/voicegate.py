"""遥控器语音自动切源：哪台虚拟声卡正在出声音，就把输入设备切过去。

SayAll（无线麦）会把小米遥控器语音键按住期间的声音灌进一台虚拟声卡
（历史上叫 MiRemoteV 2ch，也可能被它们改选成别的虚拟设备），
这里轮询听一下，谁有真实电平就切谁，用户不用手点下拉框。
"""
from __future__ import annotations

import threading
import time

import numpy as np
import sounddevice as sd

HINTS = ("miremote", "sayall", "remotemic", "remote mic", "tvremote", "oray")
THRESHOLD = 0.02      # 峰值门槛，压过底噪又不至于要求吼
PROBE_SEC = 0.5       # 每台设备听多久
GAP_SEC = 0.25        # 两轮之间歇一下，别一直攥着设备
COOLDOWN = 2.0        # 触发后这段时间不再重复触发


class VoiceGate:
    def __init__(self, on_voice):
        self.on_voice = on_voice
        self._running = False
        self._thread = None
        self._last_fire = 0.0
        self.error = ""

    def candidates(self):
        out = []
        try:
            for i, d in enumerate(sd.query_devices()):
                if d.get("max_input_channels", 0) <= 0:
                    continue
                name = d.get("name") or ""
                low = name.lower()
                if any(h in low for h in HINTS):
                    out.append((i, name))
        except Exception:
            pass
        return out

    def start(self):
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self):
        self._running = False

    def _loop(self):
        while self._running:
            for idx, name in self.candidates():
                if not self._running:
                    return
                if time.monotonic() - self._last_fire < COOLDOWN:
                    time.sleep(0.2)
                    continue
                try:
                    rate = int(sd.query_devices(idx).get("default_samplerate") or 48000)
                    rec = sd.rec(int(PROBE_SEC * rate), samplerate=rate, channels=1,
                                 device=idx, dtype="float32")
                    sd.wait()
                    peak = float(np.abs(rec).max()) if rec.size else 0.0
                except Exception as e:
                    self.error = str(e)
                    continue
                if peak >= THRESHOLD:
                    self._last_fire = time.monotonic()
                    try:
                        self.on_voice(idx, name)
                    except Exception:
                        pass
                    break
            time.sleep(GAP_SEC)
