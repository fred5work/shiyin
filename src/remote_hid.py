"""Read physical buttons from the macOS HID helper."""
from __future__ import annotations

import json
import subprocess
import sys
import threading

import config

BUTTONS = {
    "up": "方向上", "down": "方向下", "left": "方向左", "right": "方向右",
    "ok": "确定", "back": "返回", "menu": "菜单", "home": "主页",
    "volume_up": "音量＋", "volume_down": "音量－", "voice": "语音键",
}


class RemoteHID:
    def __init__(self, on_button):
        self.on_button = on_button
        self.ready = False
        self.input_permission = None
        self.devices = []
        self.error = ""
        self._process = None
        self._lock = threading.Lock()

    def start(self):
        if sys.platform != "darwin":
            return
        with self._lock:
            if self._process and self._process.poll() is None:
                return
            helper = config.app_dir() / "tools" / "remote-hid"
            try:
                process = subprocess.Popen(
                    [str(helper), "--seize", "--mirror"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL, text=True,
                )
            except OSError:
                self.error = "无法启动拾音蓝牙按键接收器"
                return
            self.error = ""
            self._process = process
            threading.Thread(target=self._read, args=(process,), daemon=True).start()

    def _read(self, process):
        with process.stdout:
            for line in process.stdout:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                with self._lock:
                    if process is not self._process:
                        return
                    kind = event.get("type")
                    if kind == "ready":
                        self.ready = True
                        self.input_permission = event.get("inputPermission")
                    elif kind == "devices":
                        self.devices = event["names"]
                    elif kind == "error":
                        self.error = f"无法读取蓝牙 HID（{event.get('code')}）。请检查 macOS 的输入监控权限。"
                if kind == "button" and event.get("button") in BUTTONS:
                    self.on_button("remote:" + event["button"], event.get("pressed") is True)
        with self._lock:
            if process is self._process:
                self.ready = False
                self.devices = []
                if not self.error:
                    self.error = "蓝牙按键接收器已退出"

    def stop(self):
        with self._lock:
            process = self._process
            self._process = None
            self.ready = False
            self.devices = []
            self.input_permission = None
        if process:
            process.stdin.close()
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                process.terminate()
