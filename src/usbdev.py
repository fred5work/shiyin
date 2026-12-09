"""USB 设备检测：确认定制小键盘是否真的插在电脑上。

小键盘是 Homertech 的 USB HID，VID 0x276d / PID 0xffe3；
识别时先比 VID/PID（可在 config.ui.keypad_vid / keypad_pid 覆盖），
认不出来再退回按名称关键词匹配。
"""
from __future__ import annotations

import json
import re
import subprocess

DEFAULT_VID = "0x276d"
DEFAULT_PID = "0xffe3"
NAME_HINTS = ("homertech", "keypad", "小键盘", "元音", "光圈")


def _norm(v):
    m = re.search(r"0x[0-9a-fA-F]{4}", str(v or ""))
    return m.group(0).lower() if m else ""


def list_devices():
    """返回当前挂着的 USB 设备（含名称、VID/PID、厂商、位置）。"""
    try:
        out = subprocess.run(["system_profiler", "SPUSBDataType", "-json"],
                             capture_output=True, text=True, timeout=25).stdout
        data = json.loads(out or "{}")
    except Exception:
        return []
    devs = []

    def walk(nodes):
        for n in nodes or []:
            if not isinstance(n, dict):
                continue
            if n.get("_name"):
                devs.append({
                    "name": n.get("_name", "") or "",
                    "vid": _norm(n.get("vendor_id")),
                    "pid": _norm(n.get("product_id")),
                    "manufacturer": n.get("manufacturer", "") or "",
                    "serial": n.get("serial_num", "") or "",
                    "location": n.get("location_id", "") or "",
                })
            walk(n.get("_items"))

    walk(data.get("SPUSBDataType"))
    return devs


def scan(ui_cfg=None):
    cfg = ui_cfg or {}
    want_vid = _norm(cfg.get("keypad_vid")) or DEFAULT_VID
    want_pid = _norm(cfg.get("keypad_pid")) or DEFAULT_PID
    devs = list_devices()
    hit = next((d for d in devs if d["vid"] == want_vid and d["pid"] == want_pid), None)
    if not hit:
        hit = next((d for d in devs
                    if any(h in (d["name"] + " " + d["manufacturer"]).lower() for h in NAME_HINTS)),
                   None)
    return {
        "ok": True,
        "connected": bool(hit),
        "device": hit,
        "want": {"vid": want_vid, "pid": want_pid},
        "devices": [d for d in devs if d["vid"] and "hub" not in d["name"].lower()],
    }
