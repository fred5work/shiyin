"""配置读写：所有设置和口令规则都存在一个 JSON 文件里，用户可手改，界面也能改。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path


def app_dir() -> Path:
    """应用资源目录（源码运行 = 项目根；打包后 = PyInstaller 的资源根，含 models/ui）。"""
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass)
        base = Path(sys.executable).resolve().parent
        if (base / "_internal").is_dir():
            return base / "_internal"
        return base
    return Path(__file__).resolve().parent.parent


def user_dir() -> Path:
    """用户数据目录：配置、日志。"""
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", "")) / "Shiyin"
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / "Shiyin"
    else:
        base = Path.home() / ".config" / "shiyin"
    base.mkdir(parents=True, exist_ok=True)
    return base


CONFIG_PATH = user_dir() / "config.json"

DEFAULT_RULES = [
    {
        "id": "r1",
        "name": "开价",
        "phrases": ["开价", "开拍卖", "开始竞价", "开拍"],
        "keys": ["f7"],
        "match": "contains",
        "cooldown": 2.0,
        "enabled": True,
        "action": {"type": "page_click", "value": "开价"},
    },
    {
        "id": "r2",
        "name": "预热",
        "phrases": ["预热", "开预热", "预热一下"],
        "keys": ["f8"],
        "match": "contains",
        "cooldown": 3.0,
        "enabled": True,
        # 点「预热」后会弹二次确认，等它出现再点「去预热」
        "action": {"type": "page_click", "value": "预热\n去预热|确定|确认"},
    },
    {
        "id": "r3",
        "name": "上链接",
        "phrases": ["上链接", "上一号链接", "把一号链接上一下"],
        "keys": ["f9"],
        "match": "contains",
        "cooldown": 2.0,
        "enabled": True,
        "action": {"type": "page_click", "value": "上链接|上架|添加商品"},
    },
    {
        "id": "r4",
        "name": "测试提示音",
        "phrases": ["测试一下", "你在吗"],
        "match": "contains",
        "cooldown": 2.0,
        "enabled": True,
        "action": {"type": "beep"},
    },
]

DEFAULT_CONFIG = {
    "source": "mic",               # mic | loopback（Windows 系统声音）
    "input_device": None,          # None = 系统默认
    "language": "zh",              # zh | en | ja | ko | yue | auto
    "use_itn": True,               # 自动标点、数字归一
    "vad_threshold": 0.5,
    "min_silence": 0.32,
    "min_speech": 0.2,
    "max_speech": 8.0,
    "dedupe_seconds": 4.0,
    "cdp_port": 9222,              # 浏览器调试端口（点网页按钮用）
    "port": 53388,                 # 界面端口，固定住，重启后地址不变
    "llm": {                       # AI 辅助，默认关闭
        "enabled": False,
        "provider": "deepseek",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
        "api_key": "",
        "mode": "fallback",
        "timeout": 8,
    },
    "rules": DEFAULT_RULES,
}


def load() -> dict:
    if CONFIG_PATH.exists():
        try:
            data = json.loads(CONFIG_PATH.read_text("utf-8"))
        except Exception:
            data = {}
    else:
        data = {}
    merged = dict(DEFAULT_CONFIG)
    merged.update({k: v for k, v in data.items() if v is not None or k == "input_device"})
    if not isinstance(merged.get("rules"), list) or not merged["rules"]:
        merged["rules"] = DEFAULT_RULES
    return merged


def save(cfg: dict) -> None:
    text = json.dumps(cfg, ensure_ascii=False, indent=2)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=CONFIG_PATH.parent,
                                     prefix=".config-", delete=False) as stream:
        temp_path = Path(stream.name)
        try:
            stream.write(text)
            stream.close()
            temp_path.replace(CONFIG_PATH)
        finally:
            temp_path.unlink(missing_ok=True)


def model_paths() -> dict:
    root = app_dir()
    return {
        "sense_voice": root / "models" / "sense-voice" / "model.int8.onnx",
        "tokens": root / "models" / "sense-voice" / "tokens.txt",
        "vad": root / "models" / "vad" / "silero_vad.onnx",
    }
