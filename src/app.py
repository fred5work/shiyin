"""拾音 · 主程序：把采集、识别、规则、动作、界面串起来。"""
from __future__ import annotations

import collections
import os
import json
import urllib.request
import plistlib
import re
import logging
import queue
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import webview

import browser
import embedded
import overlay
import audio
import config
import keys
import remote_hid
import usbdev
import subwin
import typein
import llm
import actions
import ime
from actions import execute
from engine import Engine
from review import LiveReview, METRICS, PAID_METRICS
from rules import RuleMatcher, matches_price_link, normalize, price_intent
from server import EventBus, make_server

LOG_PATH = config.user_dir() / "app.log"

# 这些关键词出现在设备名里，基本可以判定是虚拟声卡，而不是真的麦克风
VIRTUAL_HINTS = audio.VIRTUAL_HINTS
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    handlers=[logging.FileHandler(LOG_PATH, encoding="utf-8")],
)
log = logging.getLogger("shiyin")
AI_TRIGGER_CONFIDENCE = 0.80
LOCAL_CORRECTION_CONFIDENCE = 0.95


class App:
    def __init__(self):
        self._started_at = time.monotonic()
        self._speech_stats_lock = threading.Lock()
        self._cfg_lock = threading.RLock()
        self._speech_stats = {
            "segments": 0, "characters": 0, "matched_segments": 0, "last_triggered": [],
        }
        self._last_action = None
        self._live_context = {}
        self._live_context_seen = 0.0
        self.cfg = config.load()
        self.bus = EventBus()
        self.reviews = LiveReview(config.user_dir() / "live-reviews.sqlite3")
        # 主界面窗口与地址：改完 ui/index.html 可以热重载，不用重启程序
        self.win = None
        self.ui_url = ""
        # 页面插件通道：插件一直在轮询，就把动作交给它执行
        self.ext_q = queue.Queue()
        self._ext_seen = 0.0
        self._last_text = ""
        self._last_text_ts = ""
        # 识别文本序号：文本可能连续相同，插件靠序号才知道「又来了一句」
        self._text_seq = 0
        self._last_hit = None
        self._picking = False
        self._pick_kind = "step"
        self.matcher = RuleMatcher(self.cfg.get("rules", []), self.cfg.get("dedupe_seconds", 4.0))
        self.capture = None
        self.listening = False
        self.live_stats = {}
        self.link_states = {}
        self.engine = Engine(
            self.cfg,
            on_result=self._on_result,
            on_status=self._on_status,
            on_error=lambda m: self._log("error", m),
            on_transcript=self._record_review_speech,
        )
        self._action_q: queue.Queue = queue.Queue()
        self._action_thread = threading.Thread(target=self._action_worker, daemon=True)
        threading.Thread(target=self._stats_loop, daemon=True).start()
        self._action_thread.start()
        self._llm_q: queue.Queue = queue.Queue()
        threading.Thread(target=self._llm_worker, daemon=True).start()
        self.keyer = keys.KeyListener(self._on_key, self._on_voice)
        self._voice_auto = False
        self._capture_evt: threading.Event | None = None
        self._capture_key: str | None = None
        self._last_key = ("", "")
        self.last_keys = collections.deque(maxlen=25)
        self.native_remote = remote_hid.RemoteHID(self._on_remote_button)
        self.native_remote.start()
        # 启动就开监听：这样「录按键」不必先点开始监听
        try:
            self.keyer.start()
        except Exception:
            pass
        self._last_level_push = 0.0
        self._peak_since_start = 0.0

    # ---------- 事件 ----------
    def _log(self, level: str, message: str):
        log.info("%s: %s", level, message)
        self.bus.publish({"type": "log", "level": level, "message": message,
                          "ts": time.strftime("%H:%M:%S")})

    def _on_status(self, state: str, message: str):
        self.bus.publish({"type": "status", "state": state, "message": message})

    def _record_review_speech(self, text: str, duration: float):
        try:
            self.reviews.add_speech(text, duration)
        except (OSError, sqlite3.Error) as e:
            self._log("error", f"保存直播转写失败：{e}")

    def _on_result(self, text: str, dur: float, audio_len: float):
        hits = self.matcher.highlight(text)
        result = self.matcher.match_all(text)
        if not hits and not self.matcher.has_held_keyword(text):
            correction = self._local_correction(text)
            if correction and matches_price_link(correction[0], text):
                rule, phrase = correction
                hits = [phrase]
                rid = rule.get("id") or rule.get("name")
                status = "hit" if self.matcher.claim(rule, rid) else "cooldown"
                result = [(rule, phrase, status)]
        triggered = [phrase for _, phrase, status in result if status == "hit"]
        characters = sum(char.isalnum() for char in text)
        with self._speech_stats_lock:
            stats = self._speech_stats
            self._speech_stats = {
                "segments": stats["segments"] + 1,
                "characters": stats["characters"] + characters,
                "matched_segments": stats["matched_segments"] + int(bool(hits)),
                "last_triggered": triggered or stats["last_triggered"],
            }
        self._last_text = text
        self._last_text_ts = time.strftime("%H:%M:%S")
        self._text_seq += 1
        if triggered:
            rule = next((r for r, _, s in result if s == "hit"), None) or {}
            self._last_hit = {
                "phrase": triggered[0],
                "rule": rule.get("name") or "",
                "rule_id": rule.get("id"),
                "link": str(rule.get("link") or ""),
                "seq": self._text_seq,
                "ts": time.strftime("%H:%M:%S"),
            }
        self.bus.publish({"type": "transcript", "text": text, "hits": hits,
                          "triggered": triggered, "speech_stats": self._speech_snapshot(),
                          "duration": round(dur, 2), "audio_len": round(audio_len, 1),
                          "ts": time.strftime("%H:%M:%S")})
        for rule, phrase, status in result:
            if status == "link_mismatch":
                self._log("error", f"「{phrase}」与规则绑定的商品链接不同，未执行价格动作")
                continue
            if status == "cooldown":
                self.bus.publish({"type": "log", "level": "muted",
                                  "message": f"「{phrase}」命中但冷却中，忽略",
                                  "ts": time.strftime("%H:%M:%S")})
                continue
            self._action_q.put((rule, phrase))
        # 本地没命中才交给大模型兜底（纠错 + 语义判定），绝不进主链路
        if not hits and not self.matcher.has_held_keyword(text) and llm.enabled(self.cfg):
            self._llm_q.put((text, time.time()))

    def _speech_snapshot(self):
        return {
            **self._speech_stats,
            "last_action": self._last_action,
            "session": self._started_at,
            "uptime": time.monotonic() - self._started_at,
        }

    def _remember_action(self, name, phrase, started, status, result):
        with self._speech_stats_lock:
            if self._last_action and started < self._last_action["started_at"]:
                return
            self._last_action = {
                "name": name, "phrase": phrase, "started_at": started,
                "status": status, "result": result,
                "elapsed": None if status == "queued" else round(max(0, time.time() - started), 2),
            }
        self.bus.publish({"type": "speech_stats", "stats": self._speech_snapshot()})

    def _local_correction(self, text):
        try:
            entry = self.reviews.find_correction(normalize(text))
        except sqlite3.Error as e:
            self._log("error", f"读取本地纠错词库失败：{e}")
            return None
        if entry:
            for rule in self.cfg.get("rules", []):
                if rule.get("enabled", True) and (rule.get("id") or rule.get("name")) == entry["rule_id"]:
                    phrase = next((p for p in rule.get("phrases", [])
                                   if normalize(p) == normalize(entry["corrected"])), None)
                    if phrase:
                        return rule, phrase
        return None

    def _llm_worker(self):
        while True:
            text, heard_at = self._llm_q.get()
            mode = (self.cfg.get("llm") or {}).get("mode", "fallback")
            try:
                res = llm.analyze(text, self.cfg.get("rules", []), self.cfg)
            except Exception as e:
                self.bus.publish({"type": "llm", "state": "error", "message": str(e)})
                self._log("error", f"AI 辅助调用失败：{e}")
                continue
            if not res:
                continue
            self.bus.publish({"type": "llm", "state": "ok", "text": text,
                              "corrected": res["corrected"], "rule_id": res["rule_id"],
                              "confidence": res["confidence"], "cost": res["cost"],
                              "mode": mode})
            rid = res.get("rule_id")
            if not rid:
                continue
            rule = next((r for r in self.cfg.get("rules", [])
                         if (r.get("id") or r.get("name")) == rid), None)
            if not rule or not rule.get("enabled", True) or not matches_price_link(rule, text):
                continue
            if res["confidence"] >= AI_TRIGGER_CONFIDENCE and not self.matcher.highlight(text):
                try:
                    self.reviews.suggest_phrase(heard_at, text, res["corrected"], rid, res["confidence"])
                except sqlite3.Error as e:
                    self._log("error", f"保存话术建议失败：{e}")
            if not res["confidence"] >= AI_TRIGGER_CONFIDENCE or self.matcher.has_held_keyword(text):
                continue
            if not self.matcher.claim(rule, rid):
                continue
            heard = normalize(text)
            corrected = normalize(res["corrected"])
            if (res["confidence"] >= LOCAL_CORRECTION_CONFIDENCE and 2 <= len(heard) <= 80
                    and heard != corrected and corrected in {normalize(p) for p in rule.get("phrases", [])}):
                try:
                    self.reviews.save_correction(heard, res["corrected"], rid)
                except sqlite3.Error as e:
                    self._log("error", f"保存本地纠错词库失败：{e}")
            self._log("ai", f"AI 判定「{text}」→「{rule.get('name')}」"
                            f"（置信度 {res['confidence']:.2f}，{res['cost']}s）")
            self._action_q.put((rule, f"AI:{rule.get('name')}"))

    GESTURE_LABELS = {"single": "单击", "double": "双击", "long": "长按"}

    def _voice_app_running(self):
        """SayAll（RemoteMic）是否正在跑：遥控器语音要靠它把声音灌进虚拟声卡。"""
        try:
            out = subprocess.run(["pgrep", "-f", "RemoteMic"], capture_output=True, text=True)
            return bool((out.stdout or "").strip())
        except Exception:
            return False

    def _voice_app(self, on: bool):
        """按需开关遥控器语音应用，不用的时候退掉，避免它一直抢蓝牙、反复弹窗。"""
        try:
            if on:
                subprocess.run(["open", "-a", "SayAll"], check=False)
            else:
                subprocess.run(["osascript", "-e", 'quit app "SayAll"'], check=False)
            return {"ok": True, "running": self._voice_app_running()}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def _on_remote_button(self, name, pressed):
        if name == "voice":
            self._on_voice(pressed)
            return
        if pressed:
            # 遥控器偶尔会自己连发（卡键/接触不良），同一键 250ms 内只认一次，免得动作被刷爆
            now = time.monotonic()
            last = getattr(self, "_remote_last", {})
            if now - last.get(name, 0.0) < 0.25:
                return
            last[name] = now
            self._remote_last = last
            self.keyer.press(name)
        else:
            self.keyer.release(name)

    def _on_voice(self, down: bool):
        """按住遥控器语音键：按下开始收音，松手停并出字。"""
        try:
            if down:
                if not self.listening:
                    self._voice_auto = True
                    self.start()
                    self._log("info", "遥控器语音键：开始收音")
                else:
                    self._voice_auto = False
            else:
                if getattr(self, "_voice_auto", False):
                    self._voice_auto = False
                    self.stop()
                    self._log("info", "遥控器语音键：松手收尾")
        except Exception as e:
            self._log("error", f"语音键触发失败：{e}")

    def _on_key(self, name: str, gesture: str = "single"):
        """遥控器/键盘触发：和语音走同一条规则、同一个动作队列。

        gesture 区分单击 / 双击 / 长按，规则里用 `enter:double` 这种写法绑。
        """
        gesture = gesture if gesture in self.GESTURE_LABELS else "single"
        # 留一份最近的按键记录：排查硬件（比如小键盘到底发什么键码）时直接看
        try:
            self.last_keys.append({"key": name, "label": keys.label(name),
                                   "gesture": gesture, "ts": time.strftime("%H:%M:%S")})
        except Exception:
            pass
        # 每次按键都推给界面：按到哪个键，界面上哪个键就亮一下
        try:
            self.bus.publish({"type": "keypress", "key": name, "gesture": gesture})
        except Exception:
            pass
        self._last_key = (f"{name}·{self.GESTURE_LABELS[gesture]}"
                          if gesture != "single" else name,
                          time.strftime("%H:%M:%S"))
        # 正在「录按键」：只把这次按键收走，不触发规则
        if self._capture_evt is not None:
            self._capture_key = name
            self._capture_evt.set()
            return
        if not self.listening or self.cfg.get("key_remote", True) is False:
            return
        hit = self.matcher.match_key(name, gesture)
        if not hit:
            return
        rule, key = hit
        shown = remote_hid.BUTTONS.get(name.removeprefix("remote:"), keys.label(name)) + (
            "" if gesture == "single" else "·" + self.GESTURE_LABELS[gesture])
        self.bus.publish({"type": "log", "level": "key",
                          "message": f"按键「{shown}」→「{rule.get('name')}」",
                          "ts": time.strftime("%H:%M:%S")})
        self._action_q.put((rule, f"按键:{key}"))

    def capture_key(self, timeout: float = 8.0):
        """等用户按下一个键，返回键名；用来「按一下就绑定」。"""
        if not keys.available():
            return {"ok": False, "error": "当前系统不支持按键监听"}
        if not self.keyer._running:
            try:
                self.keyer.start()
            except Exception as e:
                return {"ok": False, "error": str(e)}
            time.sleep(0.3)
            if not self.keyer._running and not self.native_remote.ready:
                return {"ok": False, "error": self.keyer.error or "按键监听未启动"}
        self._capture_key = None
        self._capture_evt = threading.Event()
        try:
            self.bus.publish({"type": "capture", "state": "waiting"})
            self._capture_evt.wait(timeout)
            name = self._capture_key
        finally:
            self._capture_evt = None
        self.bus.publish({"type": "capture", "state": "done", "key": name})
        if not name:
            return {"ok": False, "error": f"{int(timeout)} 秒内没有收到按键"}
        # 顺手告诉界面：这键叫什么、像不像遥控器、有没有被别的规则占着
        owner = None
        for r in self.cfg.get("rules", []):
            if name in [(k or "").lower() for k in (r.get("keys") or [])]:
                if r.get("name") != getattr(self, "_editing_rule", None):
                    owner = r.get("name")
                    break
        return {"ok": True, "key": name, "label": remote_hid.BUTTONS.get(name.removeprefix("remote:"), keys.label(name)),
                "remote": name.startswith("remote:") or keys.looks_remote(name), "owner": owner}

    def _silence_check(self):
        """监听开始 4 秒后仍没有信号：虚拟声卡就点名换掉，真实麦克风只说没信号。

        以前不管选的是什么都提示"可能是虚拟声卡，建议更换设备"，用户选着内建
        麦克风也被劝换，属于自己吓自己。
        """
        def check():
            time.sleep(4)
            if not self.listening or self._peak_since_start >= 0.005:
                return
            devs = audio.list_input_devices()
            cur = self.cfg.get("input_device")
            target = next((d for d in devs if d.get("index") == cur), None) \
                or next((d for d in devs if d.get("default")), None)
            name = (target or {}).get("name") or ""
            kind = (target or {}).get("kind") or ""
            if kind == "virtual" or any(h in name.lower() for h in VIRTUAL_HINTS):
                msg = f"「{name}」是虚拟声卡，收不到麦克风声音，换一个真实麦克风"
                level = "error"
            else:
                msg = "4 秒内没收到声音：先确认麦克风没被静音、没选错设备"
                level = "info"
            self.bus.publish({"type": "hint", "message": msg})
            self._log(level, msg)
        threading.Thread(target=check, daemon=True).start()

    def _with_link(self, rule: dict) -> dict:
        """把规则绑定的商品链接传给扩展，用来限定目标所在的商品行。"""
        act = dict(rule.get("action") or {})
        link_id = str(rule.get("link") or "").strip()
        kind = (act.get("type") or "").lower()
        if not link_id or kind not in ("page_click", "click", "web_click"):
            return act
        ent = (self.cfg.get("links") or {}).get(link_id) or {}
        act["bound_link"] = {
            "number": link_id, "selector": str(ent.get("selector") or "").strip(),
            "text": str(ent.get("text") or "").strip(),
        }
        return act

    def _action_worker(self):
        while True:
            rule, phrase = self._action_q.get()
            started = time.time()
            act = self._with_link(rule)
            # 插件在线就直接交给它：它在真实页面里点，最可靠
            if time.time() - self._ext_seen < 8 and act.get("type") in (
                    "page_click", "click", "web_click"):
                self._remember_action(rule.get("name"), phrase, started, "queued", "等待直播页面回执")
                self.ext_q.put({"name": rule.get("name"), "phrase": phrase,
                                "action": act,
                                "phrases": rule.get("phrases") or [],
                                "price_intent": price_intent(rule),
                                "tab_id": rule.get("_tab_id"),
                                "started_at": started,
                                "expires_at": time.time() + 15,
                                "ts": time.strftime("%H:%M:%S")})
                out = "已交给页面插件"
            elif act.get("bound_link") or rule.get("_tab_id"):
                out = "页面插件未连接，请刷新抖音中控台后重试"
                self._remember_action(rule.get("name"), phrase, started, "failed", out)
            else:
                out = execute(act)
                self._remember_action(rule.get("name"), phrase, started, "returned", out)
            self.bus.publish({
                "type": "action", "rule": rule.get("name"), "phrase": phrase,
                "action": act, "result": out,
                "cost": round(time.time() - started, 3),
                "ts": time.strftime("%H:%M:%S"),
            })
            self._log("action", f"命中「{phrase}」→ {out}")

    # ---------- 采集 ----------
    def _on_audio(self, samples):
        if self.engine:
            self.engine.feed(samples)
        level = float(self.capture.level) if self.capture else 0.0
        self._peak_since_start = max(self._peak_since_start, level)
        now = time.time()
        if now - self._last_level_push > 0.08:
            self._last_level_push = now
            self.bus.publish({"type": "level", "value": min(1.0, level * 3)})

    def _guard_input_device(self):
        """别让输入设备落在虚拟声卡上。

        这类设备（遥控器虚拟麦、会议虚拟麦、路由工具）常常电平恒 0，
        表现就是"明明在说话却一个字都识别不出来"，很难自己想到是设备选错了。
        显式指定和系统默认两种情况都要检查。
        """
        devs = audio.list_input_devices()
        if not devs:
            return
        idx = self.cfg.get("input_device")
        if idx is not None:
            target = next((d for d in devs if d.get("index") == idx), None)
            if not target:
                self.cfg["input_device"] = None
                config.save(self.cfg)
                self._log("error", f"输入设备 {idx} 已不存在，改回系统默认")
                return
        else:
            target = next((d for d in devs if d.get("default")), None)
            if not target:
                return
        name = (target.get("name") or "").lower()
        if not any(h in name for h in VIRTUAL_HINTS):
            return
        fb = next((d for d in devs
                   if "built-in" in (d.get("name") or "").lower()
                   or "macbook" in (d.get("name") or "").lower()
                   or "内建" in (d.get("name") or "")), None)
        if not fb:
            return
        self.cfg["input_device"] = fb["index"]
        config.save(self.cfg)
        msg = f"「{target.get('name')}」是虚拟声卡，已自动切到「{fb.get('name')}」"
        self._log("error", msg)
        self.bus.publish({"type": "hint", "message": msg})

    def _page_stats(self):
        try:
            raw = embedded._eval(embedded.STATS_JS)
            data = json.loads(raw) if isinstance(raw, str) else (raw or {})
        except Exception as e:
            return {"ok": False, "error": str(e)}
        st = data.get("live") or {}
        if st:
            st["ts"] = time.time()
            self.live_stats = st
            self.bus.publish({"type": "live_stats", "stats": st})
        lk = data.get("links") or {}
        if lk:
            self.link_states = {"items": lk, "ts": time.time()}
            self.bus.publish({"type": "link_states", "states": self.link_states})
        return {"ok": True, "live": st, "links": lk}

    def _stats_loop(self):
        while True:
            time.sleep(5)
            try:
                info = embedded.info()
                if info.get("ready") and "/dashboard/live/control" in (info.get("url") or ""):
                    self._page_stats()
            except Exception:
                pass

    def start(self):
        if self.listening:
            return {"ok": True, "listening": True}
        src = self.cfg.get("source", "mic")
        if src != "loopback":
            self._guard_input_device()
        try:
            if src == "loopback":
                if not audio.LoopbackCapture.available():
                    raise RuntimeError("当前系统不支持系统声音回环（仅 Windows）")
                self.capture = audio.LoopbackCapture(
                    device_index=self.cfg.get("input_device"), on_audio=self._on_audio)
            else:
                self.capture = audio.MicCapture(
                    device=self.cfg.get("input_device"), on_audio=self._on_audio)
            self.capture.start()
            self.engine.start()
            self._start_keys()
            self.listening = True
            self._peak_since_start = 0.0
            self._silence_check()
            self.bus.publish({"type": "listening", "value": True, "source": src})
            self._log("info", f"开始监听（{src}）")
            return {"ok": True, "listening": True}
        except Exception as e:
            self._log("error", f"启动失败：{e}")
            self.listening = False
            return {"ok": False, "error": str(e)}

    def _start_keys(self):
        """按键监听失败不影响语音，只提示一次。"""
        if not keys.available():
            return
        try:
            self.keyer.start()
            self._log("info", "按键触发已开启（只读，不影响系统）")
        except Exception as e:
            self._log("error", f"按键监听未能开启：{e}")

    def stop(self):
        self.listening = False
        # 键盘监听保持常开：停止语音后仍可「录按键」，也不会触发规则（由 listening 把关）
        try:
            if self.capture is not None:
                self.capture.stop()
                self.capture = None
        except Exception as e:
            self._log("error", f"停止采集失败：{e}")
        try:
            self.engine.stop()
        except Exception as e:
            self._log("error", f"停止识别失败：{e}")
        self.bus.publish({"type": "listening", "value": False})
        self._log("info", "已停止监听")
        return {"ok": True, "listening": False}

    def shutdown(self):
        self.native_remote.stop()
        try:
            self.stop()
        except Exception:
            pass

    # ---------- 状态 ----------
    def state(self):
        devs = audio.list_input_devices()
        port = int(self.cfg.get("cdp_port") or browser.DEFAULT_PORT)
        llm_cfg = self.cfg.get("llm") or {}
        return {
            "listening": self.listening,
            "voice_app": self._voice_app_running(),
            "live_stats": getattr(self, "live_stats", {}),
            "link_states": getattr(self, "link_states", {}),
            "last_keys": list(self.last_keys),
            "speech_stats": self._speech_snapshot(),
            "source": self.cfg.get("source"),
            "input_device": self.cfg.get("input_device"),
            "devices": devs,
            "bt_inputs": [d for d in devs if d.get("kind") == "bluetooth"],
            "loopbacks": audio.LoopbackCapture.list_devices(),
            "rules": self.cfg.get("rules", []),
            "links": self.cfg.get("links") or {},
            "config": {k: v for k, v in self.cfg.items()
                       if k not in ("rules", "llm")},
            "models_ready": self.engine.recognizer is not None,
            "platform": sys.platform,
            "browser": browser.status(port),
            "embedded": embedded.info(),
            "keys": {
                "supported": keys.available(),
                "listening": bool(self.keyer._running),
                "error": self.keyer.error,
                "hint": keys.permission_hint(),
            },
            "llm": {
                "enabled": bool(llm_cfg.get("enabled")),
                "provider": llm_cfg.get("provider", "deepseek"),
                "model": llm_cfg.get("model", ""),
                "base_url": llm_cfg.get("base_url", ""),
                "mode": llm_cfg.get("mode", "fallback"),
                "timeout": llm_cfg.get("timeout", 8),
                "has_key": bool(llm_cfg.get("api_key")),
                "ready": llm.enabled(self.cfg),
                "providers": {k: {"label": v["label"], "model": v["model"],
                                  "base_url": v["base_url"], "key_url": v["key_url"]}
                              for k, v in llm.PROVIDERS.items()},
            },
        }

    def save_config(self, patch: dict):
        patch = patch or {}
        with self._cfg_lock:
            updated = {**self.cfg, **patch}
            if "ui" in patch:
                updated["ui"] = {**(self.cfg.get("ui") or {}), **(patch["ui"] or {})}
            if "llm" in patch:
                incoming = dict(patch["llm"] or {})
                if not incoming.get("api_key"):
                    incoming.pop("api_key", None)  # 留空 = 沿用旧 Key
                updated["llm"] = {**(self.cfg.get("llm") or {}), **incoming}
            config.save(updated)
            self.cfg.update(updated)
            if "rules" in patch:
                self.matcher.set_rules(updated["rules"])
            self.bus.publish({"type": "rules", "rules": self.cfg.get("rules", [])})
        return {"ok": True}

    # SayAll 把遥控器的物理键映射成电脑按键，这里照它的映射表反推我们的键名
    REMOTE_TARGET_TO_KEY = {
        "arrowUp": "up", "arrowDown": "down", "arrowLeft": "left", "arrowRight": "right",
        "returnKey": "enter", "deleteBackward": "backspace",
        "volumeUp": "volup", "volumeDown": "voldown",
        "escape": "esc", "space": "space", "tab": "tab",
        "appSwitcher": "", "contextMenu": "", "showDesktop": "",
    }
    REMOTE_LABELS = {
        "up": "上", "down": "下", "left": "左", "right": "右", "ok": "OK",
        "back": "返回", "menu": "菜单", "home": "首页", "tv": "TV",
        "volume_up": "音量＋", "volume_down": "音量－", "power": "电源",
    }
    REMOTE_ORDER = ["up", "down", "left", "right", "ok", "back", "menu", "home",
                    "tv", "volume_up", "volume_down", "power"]

    # 名字里出现就认定是遥控器/手柄一类的输入设备（主流品牌都覆盖）
    REMOTE_NAME_HINTS = (
        "remote", "遥控", "siri remote", "apple tv", "atv remote", "appletv",
        "xiaomi", "小米", "mi box", "mi tv", "rc001", "rc002", "xmrm",
        "samsung", "三星", "one remote", "bn59", "smart control",
        "lg ", "magic remote", "an-mr", "mr-", "mr2",
        "sony", "索尼", "rmf-", "rmt-", "rmt-",
        "fire tv", "firetv", "alexa", "amazon", "roku", "nvidia", "shield",
        "chromecast", "google tv", "xbox", "dualsense", "dualshock", "ps5",
        "air mouse", "airmouse", "飞鼠", "mx3", "g10 ", "g20s", "wechip",
        "翻页笔", "演示器", "遥控器", "controller", "gamepad", "手柄",
    )
    # SayAll 里记录过的型号 → 更好读的名字
    MODEL_NAMES = {
        "rc001": "小米遥控器 2", "rc002": "小米遥控器 2S",
        "atvremote1": "Apple TV Remote", "siriremote": "Siri Remote",
        "magicremote": "LG Magic Remote", "oneremote": "三星 One Remote",
        "firetvremote": "Fire TV Remote", "rokuremote": "Roku Remote",
        "airmouse": "飞鼠 / Air Mouse", "mx3": "MX3 飞鼠",
    }
    # 蓝牙设备类里 peripheral 大类的遥控器/HID 子类
    HID_MINORS = {0x10, 0x20, 0x30, 0xC0, 0xC1, 0xC2}

    @classmethod
    def _is_remote(cls, name: str, major=None, minor=None) -> bool:
        """是不是遥控器一类的设备。

        先看名字（覆盖小米/Apple/Samsung/LG/Sony/Fire TV/Roku/飞鼠/翻页笔等），
        名字认不出来再看蓝牙设备类：只有 peripheral 大类下的 HID 子类才算，
        不会把音箱、耳机、手机误判成遥控器。
        """
        low = (name or "").lower().strip()
        if not low:
            return False
        if any(hit in low for hit in cls.REMOTE_NAME_HINTS):
            # 「wireless」「buds」这类名字容易和耳机撞车，排除一下
            if any(bad in low for bad in ("buds", "headphone", "耳机", "speaker",
                                          "音箱", "keyboard", "键盘", "mouse", "鼠标")):
                return False
            return True
        try:
            major_i = int(major or 0)
            minor_i = int(minor or 0)
        except (TypeError, ValueError):
            return False
        return major_i == 5 and minor_i in cls.HID_MINORS

    @classmethod
    def _guess_remote_model(cls, name: str) -> str:
        """从蓝牙设备名里猜一个能看的型号名。"""
        low = (name or "").lower()
        for key, label in (("rc002", "小米遥控器 2S"), ("rc001", "小米遥控器 2"),
                           ("mi tv", "小米电视遥控器"), ("xiaomi", "小米遥控器"),
                           ("小米", "小米遥控器"), ("apple tv", "Apple TV Remote"),
                           ("siri remote", "Siri Remote"), ("bn59", "三星 One Remote"),
                           ("samsung", "三星遥控器"), ("an-mr", "LG Magic Remote"),
                           ("lg ", "LG 遥控器"), ("rmf-", "索尼遥控器"),
                           ("sony", "索尼遥控器"), ("fire", "Fire TV Remote"),
                           ("roku", "Roku Remote"), ("shield", "NVIDIA Shield Remote"),
                           ("xbox", "Xbox 手柄"), ("dualsense", "PS5 手柄"),
                           ("飞鼠", "飞鼠"), ("mx3", "MX3 飞鼠"),
                           ("air mouse", "飞鼠"), ("翻页", "翻页笔"),
                           ("controller", "手柄"), ("手柄", "手柄")):
            if key in low:
                return label
        return name or "遥控器"

    def _bt_devices(self):
        """已配对设备 + 连接状态：先用自带 btctl，读不到退回 system_profiler。"""
        tool = Path(__file__).resolve().parent.parent / "tools" / "btctl"
        if tool.exists():
            try:
                out = subprocess.run([str(tool), "list"], capture_output=True,
                                     text=True, timeout=15).stdout
                data = json.loads(out or "{}")
                if data.get("ok"):
                    return data.get("paired") or []
            except (OSError, ValueError, subprocess.SubprocessError):
                pass
        try:
            raw = subprocess.run(["system_profiler", "SPBluetoothDataType"],
                                 capture_output=True, text=True, timeout=25).stdout
        except (OSError, subprocess.SubprocessError):
            return []
        devices, section, current = [], "", None
        for line in raw.splitlines():
            text = line.strip()
            if text in ("Connected:", "Not Connected:"):
                section = "connected" if text == "Connected:" else "paired"
                current = None
                continue
            if not text or ":" not in text:
                continue
            indent = len(line) - len(line.lstrip())
            if indent == 10 and text.endswith(":"):
                current = {"name": text[:-1], "connected": section == "connected", "address": ""}
                devices.append(current)
                continue
            if current is not None and indent >= 14:
                key, _, value = text.partition(":")
                if key.strip() == "Address":
                    current["address"] = value.strip()
        return devices

    def _sayall_state(self):
        """读 SayAll 的按键映射，遥控器到底映射成了哪些键。"""
        info = {"installed": Path("/Applications/SayAll.app").exists(),
                "bindings": {}, "device": "", "uid": ""}
        path = Path.home() / "Library/Preferences/com.hd838a.RemoteMic.plist"
        try:
            data = plistlib.loads(path.read_bytes())
        except (OSError, ValueError):
            return info
        raw = data.get("buttonBindings")
        if isinstance(raw, (bytes, bytearray)):
            try:
                info["bindings"] = json.loads(bytes(raw).decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                info["bindings"] = {}
        elif isinstance(raw, dict):
            info["bindings"] = raw
        info["uid"] = str(data.get("selectedAudioDeviceUID") or "")
        profiles = data.get("remoteDeviceProfiles")
        if isinstance(profiles, (bytes, bytearray)):
            try:
                parsed = json.loads(bytes(profiles).decode("utf-8"))
                if isinstance(parsed, list) and parsed:
                    info["device"] = str(parsed[0].get("model") or "")
            except (ValueError, UnicodeDecodeError):
                pass
        return info

    def remote_panel(self, include_devices=True):
        """遥控器对接面板：真实蓝牙状态 + 型号 + 每个物理键绑到哪条规则。"""
        native = sys.platform == "darwin"
        if native:
            self.native_remote.start()
        state = ({"installed": True, "bindings": remote_hid.BUTTONS, "device": "", "uid": ""}
                 if native else self._sayall_state())
        devices = self._bt_devices() if include_devices else []
        remotes = [d for d in devices
                   if self._is_remote(d.get("name"), d.get("major"), d.get("minor"))]
        live = next((d for d in remotes if d.get("connected")), None)
        paired = live or (remotes[0] if remotes else None)
        connected = bool(self.native_remote.devices) if native else bool(live)
        bt_name = (paired or {}).get("name") or next(iter(self.native_remote.devices), "")
        model_name = (self.MODEL_NAMES.get(state["device"], state["device"] or "")
                      or self._guess_remote_model(bt_name) or "")
        owner = {}
        for rule in self.cfg.get("rules") or []:
            for key in rule.get("keys") or []:
                owner[str(key).lower()] = {"id": rule.get("id") or rule.get("name"),
                                           "name": rule.get("name") or "", "phrases": rule.get("phrases") or [],
                                           "action_type": (rule.get("action") or {}).get("type")}
        items = []
        for physical, target in (state["bindings"] or {}).items():
            our_key = "remote:" + physical if native else self.REMOTE_TARGET_TO_KEY.get(str(target), "")
            slots, rule = {}, None
            if our_key:
                bases = [our_key]
                if our_key.startswith("remote:"):
                    bases.append(our_key[len("remote:"):])
                alias = {"ok": "enter", "enter": "ok"}
                for base in list(bases):
                    alt = alias.get(base.removeprefix("remote:"))
                    if alt:
                        bases.append("remote:" + alt if base.startswith("remote:") else alt)
                for gesture in ("single", "double", "long"):
                    hit = None
                    for base in bases:
                        probe = base if gesture == "single" else f"{base}:{gesture}"
                        hit = hit or owner.get(probe)
                        if gesture == "single" and not hit:
                            hit = owner.get(base)
                    slots[gesture] = hit
                rule = slots.get("single") or slots.get("double") or slots.get("long")
            items.append({
                "id": physical,
                "label": (target if native else self.REMOTE_LABELS.get(physical, physical)),
                "mac": "蓝牙直连" if native else str(target),
                "key": our_key,
                "supported": bool(our_key),
                "rule": rule,
                "slots": slots,
            })
        items.sort(key=lambda x: self.REMOTE_ORDER.index(x["id"])
                   if x["id"] in self.REMOTE_ORDER else 99)
        return {
            "ok": True, "installed": state["installed"], "configured": bool(state["bindings"]),
            "device": state["device"], "model": model_name, "uid": state["uid"],
            "connected": connected,
            "native": native, "ready": self.native_remote.ready, "error": self.native_remote.error,
            "input_permission": self.native_remote.input_permission,
            "bt": {"name": bt_name,
                   "address": (paired or {}).get("address") or "",
                   "paired": bool(paired or connected), "connected": connected},
            "bt_all": [{"name": d.get("name") or "", "address": d.get("address") or "",
                        "connected": bool(d.get("connected")),
                        "remote": self._is_remote(d.get("name"), d.get("major"),
                                                  d.get("minor"))}
                       for d in devices[:20]],
            "last_key": self._last_key[0], "last_key_ts": self._last_key[1],
            "keys": items,
        }

    EXT_ID = "accelnmhidffadheijgiegbpbnljaemh"
    EXT_FILES = ["review-metrics.js", "content.js"]

    def inject_ext(self):
        """强制把插件注进所有抖音/抖店页面。

        正常情况 Chrome 自己在 document_idle 注入就够了，但浏览器被手动拉起、
        扩展被重载过、页面在扩展更新前就打开时，控制条会整块消失——用户看到的
        就是"装了但什么都没有"。这里从扩展的后台脚本直接 executeScript，
        不管页面什么时候打开的都能补上。
        """
        port = int(self.cfg.get("cdp_port") or 9222)
        try:
            targets = json.load(urllib.request.urlopen(
                f"http://127.0.0.1:{port}/json/list", timeout=3))
        except Exception as exc:
            return {"ok": False, "error": f"连不上浏览器调试口（{port}）：{exc}"}
        sw = next((t for t in targets
                   if t.get("type") == "service_worker" and self.EXT_ID in (t.get("url") or "")),
                  None)
        if not sw:
            return {"ok": False,
                    "error": "插件后台没在跑：在扩展页点一次「重新加载」，再回来点这个按钮"}
        js = """
        (async () => {
          const tabs = await chrome.tabs.query({url: ["*://*.jinritemai.com/*", "*://*.douyin.com/*"]});
          const out = [];
          for (const t of tabs) {
            try {
              await chrome.scripting.executeScript({
                target: {tabId: t.id}, files: %s
              });
              out.push({url: (t.url || "").slice(0, 90), ok: true});
            } catch (e) {
              out.push({url: (t.url || "").slice(0, 90), ok: false,
                        err: String((e && e.message) || e).slice(0, 160)});
            }
          }
          return JSON.stringify({count: out.length, tabs: out});
        })()
        """ % json.dumps(self.EXT_FILES)
        try:
            raw = browser._evaluate(sw["webSocketDebuggerUrl"], js, timeout=12.0)
            data = json.loads(raw) if isinstance(raw, str) else (raw or {})
        except Exception as exc:
            return {"ok": False, "error": f"注入失败：{exc}"}
        ok_n = sum(1 for t in (data.get("tabs") or []) if t.get("ok"))
        self._log("info", f"已强制注入插件：成功 {ok_n}/{data.get('count') or 0} 个页面")
        return {"ok": ok_n > 0 or not data.get("count"),
                "count": data.get("count") or 0, "success": ok_n,
                "tabs": data.get("tabs") or []}

    def audio_scan(self):
        """重新扫一遍输入设备 + 蓝牙，专门给「音源」用。

        蓝牙耳机/手机/遥控器刚连上的时候，CoreAudio 端口已经有了，但
        sounddevice 还是旧快照，下拉框里看不到——所以这里先 terminate/initialize。
        另外把「蓝牙里已配对、但系统没把它当输入设备」的挑出来单独提示，
        省得用户对着一个不存在的选项反复试。
        """
        audio.rescan()
        inputs = audio.list_input_devices()
        bt_devices = self._bt_devices()
        bt_inputs = [d for d in inputs if d.get("kind") == "bluetooth"]
        bt_names = {(d.get("name") or "").lower() for d in bt_inputs}
        paired_only = []
        for d in bt_devices:
            name = (d.get("name") or "").strip()
            if not name or name.lower() in bt_names:
                continue
            if not self._is_remote(name, d.get("major"), d.get("minor")) and \
                    not any(h in name.lower() for h in ("iphone", "ipad", "airpods",
                                                        "buds", "beats", "bose", "jbl",
                                                        "wh-", "wf-", "soundcore",
                                                        "sony", "漫步者", "edifier")):
                continue
            paired_only.append({
                "name": name, "connected": bool(d.get("connected")),
                "kind": "remote" if self._is_remote(name, d.get("major"), d.get("minor"))
                        else "audio",
            })
        tips = []
        if bt_inputs:
            tips.append("蓝牙收音走 HFP 通道：延迟比有线高 100~200ms，"
                        "口令之间稍停半拍更容易命中")
        if paired_only:
            tips.append("有蓝牙设备已配对但系统没把它当输入设备："
                        "在系统设置 › 声音 › 输入 里选它一次，或先在蓝牙里点连接")
        if not bt_inputs and not paired_only:
            tips.append("没扫到蓝牙音源：手机做直播音源要先用蓝牙连上这台 Mac，"
                        "遥控器语音要它自身支持 BLE 麦克风")
        return {"ok": True, "inputs": inputs, "bluetooth": bt_inputs,
                "paired_only": paired_only, "tips": tips,
                "source": self.cfg.get("source", "mic")}

    def bt_connect(self, payload: dict):
        """连接 / 断开已配对的蓝牙设备（遥控器）。"""
        address = str(payload.get("address") or "").strip()
        if not address:
            return {"ok": False, "error": "缺少设备地址"}
        tool = Path(__file__).resolve().parent.parent / "tools" / "btctl"
        if not tool.exists():
            return {"ok": False, "error": "蓝牙工具还没编译（tools/btctl）"}
        action = "disconnect" if payload.get("off") else "connect"
        try:
            out = subprocess.run([str(tool), action, address], capture_output=True,
                                 text=True, timeout=25).stdout
            return json.loads(out or "{}")
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            return {"ok": False, "error": str(exc)}

    def _btctl(self, args, timeout=40):
        tool = Path(__file__).resolve().parent.parent / "tools" / "btctl"
        if not tool.exists():
            return {"ok": False, "error": "蓝牙工具还没编译（tools/btctl）"}
        try:
            proc = subprocess.run([str(tool), *args], capture_output=True,
                                  text=True, timeout=timeout)
            for line in (proc.stdout or "").splitlines():
                line = line.strip()
                if line.startswith("{"):
                    return json.loads(line)
            return {"ok": False, "error": (proc.stderr or "没有返回").strip()[:160]}
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            return {"ok": False, "error": str(exc)}

    def remote_scan(self):
        """扫周边（含未配对）蓝牙，挑出像遥控器的设备，供一键配对。"""
        res = self._btctl(["scan"], timeout=45)
        found = res.get("found") or []
        cand, others = [], []
        for dev in found:
            name = str(dev.get("name") or "")
            if not name:
                continue
            item = {"name": name, "address": dev.get("address") or "",
                    "paired": bool(dev.get("paired")),
                    "connected": bool(dev.get("connected")),
                    "rssi": dev.get("rssi")}
            if self._is_remote(name, dev.get("major"), dev.get("minor")):
                item["model"] = self._guess_remote_model(name)
                cand.append(item)
            else:
                others.append(item)
        paired = []
        for dev in (self._bt_devices() or []):
            name = str(dev.get("name") or "")
            if self._is_remote(name):
                paired.append({"name": name, "address": dev.get("address"),
                               "connected": bool(dev.get("connected")),
                               "model": self._guess_remote_model(name)})
        return {"ok": True, "candidates": cand, "paired": paired,
                "others": others[:8],
                "tip": ("没扫到遥控器：先让遥控器进配对模式（一般是同时按住「主页+菜单」3 秒，"
                        "指示灯快闪），放近一点再扫一次") if not cand else
                       f"找到 {len(cand)} 个可能的遥控器，点「配对」，系统弹窗时选允许"}

    def bt_pair(self, payload: dict):
        """从拾音直接发起配对：系统会弹「是否允许连接」，点允许即可。"""
        address = str(payload.get("address") or "").strip()
        if not address:
            return {"ok": False, "error": "缺少设备地址"}
        res = self._btctl(["pair", address], timeout=45)
        if res.get("ok"):
            res["message"] = "已配对并连接"
        else:
            res.setdefault("message", "配对没完成，确认遥控器还在配对模式、离电脑近一点")
        return res

    def bind_key(self, payload: dict):
        """把一个遥控器键的某一种按法（单击/双击/长按）绑到规则，或解绑。

        同一个键的三种按法可以分别绑三条不同规则；同一个「键+按法」只能属于
        一条规则，绑新的会自动从旧规则里摘掉。
        """
        key = str(payload.get("key") or "").strip().lower()
        gesture = str(payload.get("gesture") or "single").strip().lower()
        if gesture not in ("single", "double", "long"):
            gesture = "single"
        rule_id = str(payload.get("rule_id") or "").strip()
        if not key:
            return {"ok": False, "error": "缺少按键"}
        bind_name = key if gesture == "single" else f"{key}:{gesture}"
        drop = {key, f"{key}:single"} if gesture == "single" else {bind_name}
        rules = [dict(r) for r in (self.cfg.get("rules") or [])]
        for rule in rules:
            rule["keys"] = [k for k in (rule.get("keys") or [])
                            if str(k).strip().lower() not in drop]
        if rule_id:
            target = next((r for r in rules
                           if str(r.get("id") or r.get("name")) == rule_id), None)
            if target is None:
                return {"ok": False, "error": "找不到这条规则"}
            target["keys"] = list(target.get("keys") or []) + [bind_name]
            target["key_source"] = "remote"
        self.save_config({"rules": rules})
        return {"ok": True, "key": key, "gesture": gesture,
                "bind": bind_name, "rule_id": rule_id}

    # ---------------- 开播前检查 ----------------
    _PAGE_JS = r"""
(() => {
  const vis = el => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
    return r.width > 4 && r.height > 4 && s.visibility !== 'hidden' && s.display !== 'none' && Number(s.opacity) > 0.15; };
  const texts = [];
  [...document.querySelectorAll('button,a[href],[role="button"],input[type="button"],input[type="submit"]')]
    .filter(vis).forEach(n => { const t = (n.innerText || n.value || '').replace(/\s+/g, '').trim();
      if (t && t.length <= 12 && !texts.includes(t)) texts.push(t); });
  const ROW = '[class*="goodsItem-"],[data-link-number],[data-product-id],.goodsItem,.goods-item';
  const rows = [...document.querySelectorAll(ROW)].filter(r => vis(r) && !r.querySelector(ROW));
  const shortest = el => {           // 商品卡常套好几层同名 class，取最外层那一个
    let cur = el, outer = el;
    while (cur && cur.parentElement) {
      const p = cur.parentElement;
      if (p.matches && p.matches(ROW)) outer = p; else break;
      cur = p;
    }
    return outer;
  };
  const sel = row => {
    const cls = [...row.classList].filter(c => /^goodsItem-/.test(c) || c === 'rpa_lc__live-goods__goods-item');
    if (!cls.length || !row.parentElement) return '';
    const same = [...row.parentElement.children].filter(c => c.tagName === row.tagName);
    const nth = same.indexOf(row) + 1;
    return 'div.' + cls.join('.') + (same.length > 1 ? ':nth-of-type(' + nth + ')' : '');
  };
  const cards = rows.map(shortest);
  const uniq = [...new Set(cards)];
  return JSON.stringify({ url: location.href, buttons: texts.slice(0, 300), goods: uniq.length,
    goodsTexts: uniq.slice(0, 12).map(r => (r.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 24)),
    goodsSelectors: uniq.map(sel) });
})()
"""

    def _page_bundle(self):
        """当前直播后台页面上有哪些可见按钮、几个商品卡。"""
        port = int(self.cfg.get("cdp_port") or 9222)
        try:
            pages = browser.list_pages(port)
        except Exception as e:
            return {"error": f"连不上浏览器调试口：{e}"}
        target = next((p for p in pages if "live/control" in (p.get("url") or "")), None)
        if not target:
            return {"error": "没有打开直播后台页面（dashboard/live/control）"}
        try:
            raw = browser._evaluate(target["webSocketDebuggerUrl"], self._PAGE_JS, timeout=6.0)
            return json.loads(raw) if isinstance(raw, str) else (raw or {})
        except Exception as e:
            return {"error": f"页面没响应：{e}"}

    def preflight(self):
        """开播前体检：口令、规则、链接、页面按钮，一次全查。"""
        rules = [dict(r) for r in (self.cfg.get("rules") or [])]
        links = self.cfg.get("links") or {}
        enabled = [r for r in rules if r.get("enabled", True)]
        errors, warns, passes = [], [], []
        page = self._page_bundle()
        buttons = [str(b) for b in (page.get("buttons") or [])]
        goods_selectors = page.get("goodsSelectors") or []

        def name_of(rule):
            name = str(rule.get("name") or "(未命名)")
            link = str(rule.get("link") or "").strip()
            return ("链接" + link + "-" + name) if link else name

        def rid_of(rule):
            return str(rule.get("id") or rule.get("name") or "")

        def core_name(rule):
            """规则名剥掉「链接N-」和「讲解N号链接」这类修饰，剩下的才是按钮文字。"""
            name = str(rule.get("name") or "")
            name = re.sub(r"^链接\d+[-－]", "", name)
            name = re.sub(r"^讲解\d+号链接$", "讲解", name)
            return name

        def guess_button(rule):
            """按规则名 / 现有候选，在页面按钮里猜一个最接近的。"""
            want = core_name(rule).replace(" ", "")
            if want:
                same = [b for b in buttons if b == want]
                if same:
                    return same[0]
                fuzzy = [b for b in buttons if want in b or b in want]
                if fuzzy:
                    return fuzzy[0]
            for cand in rule.get("phrases") or []:
                text = str(cand).replace(" ", "")
                if text in buttons:
                    return text
            return ""

        # 1) 每条规则都得有触发方式
        for rule in rules:
            if not (rule.get("phrases") or []) and not (rule.get("keys") or []):
                errors.append({"title": f"规则「{name_of(rule)}」没有触发方式",
                               "detail": "既没口令也没按键，永远不会执行", "rule": name_of(rule),
                               "rid": rid_of(rule)})
        # 2) 网页点击类必须有目标
        for rule in enabled:
            action = rule.get("action") or {}
            if str(action.get("type") or "") in ("page_click", "click", "web_click") \
                    and not str(action.get("value") or "").strip():
                guess = guess_button(rule)
                item = {"title": f"规则「{name_of(rule)}」没选按钮",
                        "detail": "动作是网页点击，但目标是空的" + (f"，可自动填「{guess}」" if guess else ""),
                        "rule": name_of(rule), "rid": rid_of(rule)}
                if guess:
                    item["fix"] = {"kind": "button", "rid": rid_of(rule), "button": guess}
                errors.append(item)
        # 3) 口令跨规则重复
        seen = {}
        for rule in enabled:
            for phrase in rule.get("phrases") or []:
                key = re.sub(r"[\s，。！？、,.!?]+", "", str(phrase)).lower()
                if key:
                    seen.setdefault(key, []).append(name_of(rule))
        dup = {k: v for k, v in seen.items() if len(v) > 1}
        for key, names in dup.items():
            errors.append({"title": f"口令「{key}」重复", "detail": "同时在：" + "、".join(names) + "，说一次会连着触发", "rule": "、".join(names)})
        # 4) 按键跨规则重复
        kmap = {}
        for rule in enabled:
            for key in rule.get("keys") or []:
                kmap.setdefault(str(key).lower(), []).append(name_of(rule))
        for key, names in kmap.items():
            if len(names) > 1:
                errors.append({"title": f"按键「{key}」重复", "detail": "同时绑在：" + "、".join(names), "rule": "、".join(names)})
        # 5) 冷却太短
        for rule in enabled:
            try:
                cd = float(rule.get("cooldown", 2))
            except (TypeError, ValueError):
                cd = 2.0
            if cd < 1:
                warns.append({"title": f"规则「{name_of(rule)}」冷却只有 {cd:g} 秒",
                              "detail": "同一句容易被识别两次、连点两下",
                              "rule": name_of(rule), "rid": rid_of(rule),
                              "fix": {"kind": "cooldown", "rid": rid_of(rule), "value": 2}})
        # 6) 链接配置
        for rule in enabled:
            link = str(rule.get("link") or "").strip()
            if not link:
                continue
            link_fix = None
            try:
                idx = int(link) - 1
                selector = str(goods_selectors[idx] or "") if 0 <= idx < len(goods_selectors) else ""
            except (ValueError, TypeError):
                selector = ""
            if selector:
                link_fix = {"kind": "link", "link": link, "selector": selector}
            if link not in links:
                item = {"title": f"规则「{name_of(rule)}」用了 {link} 号链接",
                        "detail": "链接配置里没有这一号，只能按商品卡顺序兜底"
                                  + ("，可按页面第 " + link + " 个商品卡自动补上" if link_fix else ""),
                        "rule": name_of(rule), "rid": rid_of(rule)}
                if link_fix:
                    item["fix"] = link_fix
                warns.append(item)
            elif not str((links.get(link) or {}).get("selector") or "").strip():
                item = {"title": f"{link} 号链接没存位置",
                        "detail": "页面一改版就可能点到别的商品", "rule": name_of(rule), "rid": rid_of(rule)}
                if link_fix:
                    item["fix"] = link_fix
                warns.append(item)
        # 7) 模型
        model_dir = Path(__file__).resolve().parent.parent / "models"
        if not any(p.is_dir() for p in model_dir.glob("*")):
            errors.append({"title": "识别模型不在", "detail": f"{model_dir} 下没有模型目录", "rule": ""})
        # 8) 麦克风
        try:
            inputs = [str(d.get("name") or "") for d in audio.list_input_devices()]
        except Exception:
            inputs = []
        if not inputs:
            errors.append({"title": "没有可用麦克风", "detail": "系统里找不到输入设备", "rule": ""})
        # 9) 监听状态
        if not self.listening:
            warns.append({"title": "现在没在监听", "detail": "开播前记得点「开始监听」", "rule": "",
                          "fix": {"kind": "listen"}})
        # 10) 遥控器键是否在 SayAll 映射里（只看本来就是遥控器的那几个键）
        mapped = {v for v in self.REMOTE_TARGET_TO_KEY.values() if v}
        remote_like = {"enter", "up", "down", "left", "right", "volup", "voldown", "esc", "backspace"}
        for rule in enabled:
            for key in rule.get("keys") or []:
                low = str(key).lower()
                if str(rule.get("key_source") or "") == "remote" and low in remote_like and low not in mapped:
                    warns.append({"title": f"「{low}」不在遥控器映射里",
                                  "detail": f"规则「{name_of(rule)}」绑的这个键 SayAll 没映射，按下收不到", "rule": name_of(rule)})
        # 11) 页面按钮 / 商品卡
        if page.get("error"):
            warns.append({"title": "页面没检查成", "detail": page["error"], "rule": ""})
        else:
            goods = int(page.get("goods") or 0)
            for rule in enabled:
                action = rule.get("action") or {}
                if str(action.get("type") or "") not in ("page_click", "click", "web_click"):
                    continue
                first = str(action.get("value") or "").split("\n")[0]
                cands = [c.strip() for c in first.split("|")
                         if c.strip() and not c.strip().startswith(("css:", "#"))]
                if not cands:
                    continue
                hit = next((c for c in cands
                            if any(c.replace(" ", "") in b or b in c.replace(" ", "") for b in buttons)), None)
                if hit:
                    passes.append({"title": f"「{name_of(rule)}」的按钮在页面上", "detail": "找到：" + hit, "rule": name_of(rule)})
                else:
                    guess = guess_button(rule)
                    in_goods = any(c.replace(" ", "") in (g or "").replace(" ", "")
                                   for c in cands for g in (page.get("goodsTexts") or []))
                    item = {"title": f"「{name_of(rule)}」的按钮当前没渲染出来",
                            "detail": ("商品卡里有这几个字，按钮可能要 hover 才出现；"
                                       if in_goods else "页面上没看到「" + " / ".join(cands) + "」；") +
                                      "未开播时部分按钮是隐藏的，开播后第一句手动确认一次"
                                      + (f"；也可改用「{guess}」" if guess else ""),
                            "rule": name_of(rule), "rid": rid_of(rule)}
                    if guess:
                        item["fix"] = {"kind": "button", "rid": rid_of(rule), "button": guess}
                    warns.append(item)
            max_link = 0
            for rule in enabled:
                try:
                    max_link = max(max_link, int(str(rule.get("link") or "0")))
                except ValueError:
                    pass
            if max_link and goods < max_link:
                errors.append({"title": "商品卡数量不够",
                               "detail": f"规则用到 {max_link} 号链接，页面上只有 {goods} 个商品", "rule": ""})
            elif goods:
                passes.append({"title": f"页面有 {goods} 个商品卡", "detail": "链接号对得上", "rule": ""})
        return {
            "ok": not errors, "errors": errors, "warns": warns, "passes": passes,
            "page": {"url": page.get("url"), "goods": page.get("goods"),
                     "buttons": len(page.get("buttons") or [])},
            "rules": len(rules), "enabled": len(enabled),
        }

    @staticmethod
    def _fix_button_value(value: str, button: str) -> str:
        """把一条规则的第一步换成新按钮名，保留原有 css 兜底和 wait/after 标记。"""
        flag_re = re.compile(r"\s+\*(?=wait=|after=|optional)")
        out_lines = []
        for line in str(value or "").split("\n"):
            if not line.strip():
                out_lines.append(line)
                continue
            head, *flags = flag_re.split(line)
            parts = [p.strip() for p in head.split("|")]
            done = False
            for i, part in enumerate(parts):
                if part and not part.startswith(("css:", "#")):
                    parts[i] = button
                    done = True
                    break
            if not done:
                parts.insert(0, button)
            rebuilt = "|".join(p for p in parts if p)
            for flag in flags:
                rebuilt += " *" + flag.strip()
            out_lines.append(rebuilt)
        return "\n".join(out_lines)

    def preflight_fix(self, payload: dict | None = None):
        """一键修复：只动能安全自动改的项，其余原样留着等人决定。"""
        requested = [dict(f) for f in ((payload or {}).get("fixes") or []) if f]
        if not requested:
            found = self.preflight()
            requested = [dict(it["fix"]) for group in ("errors", "warns")
                         for it in (found.get(group) or []) if it.get("fix")]

        rules = [dict(r) for r in (self.cfg.get("rules") or [])]
        links = dict(self.cfg.get("links") or {})
        fixed, skipped = [], []

        def rule_by_id(rid: str):
            return next((r for r in rules if str(r.get("id") or r.get("name")) == str(rid)), None)

        for fix in requested:
            kind = str(fix.get("kind") or "")
            if kind == "link":
                number = str(fix.get("link") or "")
                selector = str(fix.get("selector") or "")
                if not number or not selector:
                    skipped.append({"title": f"{number} 号链接", "reason": "页面上没有对应的商品卡，先确认商品已上架"})
                    continue
                entry = dict(links.get(number) or {})
                entry["selector"] = selector
                entry.setdefault("text", "")
                links[number] = entry
                fixed.append({"title": f"补上 {number} 号链接的位置", "detail": selector})
            elif kind == "cooldown":
                rule = rule_by_id(str(fix.get("rid") or ""))
                if rule is None:
                    skipped.append({"title": "冷却", "reason": "找不到这条规则"})
                    continue
                rule["cooldown"] = float(fix.get("value") or 2)
                fixed.append({"title": f"「{rule.get('name')}」冷却改成 {rule['cooldown']:g} 秒"})
            elif kind == "button":
                rule = rule_by_id(str(fix.get("rid") or ""))
                button = str(fix.get("button") or "").strip()
                if rule is None or not button:
                    skipped.append({"title": "按钮", "reason": "找不到规则或没猜到合适的按钮"})
                    continue
                action = dict(rule.get("action") or {})
                action["value"] = self._fix_button_value(action.get("value") or "", button)
                if not action.get("type"):
                    action["type"] = "page_click"
                rule["action"] = action
                fixed.append({"title": f"「{rule.get('name')}」改成点「{button}」"})
            elif kind == "listen":
                try:
                    if not self.listening:
                        self.start()
                    fixed.append({"title": "已开始监听"})
                except Exception as e:
                    skipped.append({"title": "开始监听", "reason": str(e)[:80]})
            else:
                skipped.append({"title": kind or "未知项", "reason": "这类要手工改"})

        if fixed:
            self.save_config({"rules": rules, "links": links})
        return {"ok": True, "fixed": fixed, "skipped": skipped, "result": self.preflight()}

    def export_rules(self, save: bool = False):
        """导出规则给别人复用。只带规则本身，不带本机的设备、端口、Key。"""
        keep = ("name", "phrases", "keys", "key_source", "link", "match", "cooldown", "enabled", "action")
        rules = []
        for rule in self.cfg.get("rules", []) or []:
            item = {k: rule.get(k) for k in keep if k in rule}
            item.setdefault("phrases", [])
            rules.append(item)
        data = {
            "app": "拾音", "kind": "shiyin-rules", "version": 1,
            "exported_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "rules": rules,
            "links": self.cfg.get("links") or {},
        }
        if not save:
            return {"ok": True, "data": data}
        # 插件里点「导出」时直接落到下载文件夹，比浏览器下载更稳
        name = "拾音规则-" + time.strftime("%Y%m%d-%H%M") + ".json"
        folder = Path.home() / "Downloads"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            target = folder / name
            target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as e:
            return {"ok": False, "error": f"写入下载文件夹失败：{e}"}
        return {"ok": True, "data": data, "path": str(target), "name": name}

    def import_rules(self, payload: dict):
        """导入规则。merge：同名同链接覆盖、其余新增；replace：先用文件里的整体替换。"""
        incoming = payload.get("rules")
        if not isinstance(incoming, list) or not incoming:
            return {"ok": False, "error": "文件里没有规则"}
        mode = "replace" if str(payload.get("mode") or "") == "replace" else "merge"
        extra_links = payload.get("links") if isinstance(payload.get("links"), dict) else {}
        base = [] if mode == "replace" else [dict(r) for r in (self.cfg.get("rules") or [])]
        added = updated = skipped = 0
        for index, raw in enumerate(incoming):
            if not isinstance(raw, dict):
                skipped += 1
                continue
            name = str(raw.get("name") or "").strip()
            if not name:
                skipped += 1
                continue
            link = str(raw.get("link") or "").strip()
            action = raw.get("action") if isinstance(raw.get("action"), dict) else {}
            raw_keys = [str(k).strip().lower() for k in (raw.get("keys") or []) if str(k).strip()]
            raw_source = str(raw.get("key_source") or "").strip()
            if raw_source not in ("remote", "keyboard"):
                # 老规则没有来源字段：媒体键当遥控器，其余当键盘
                raw_source = "remote" if any(keys.looks_remote(k) for k in raw_keys) else ("keyboard" if raw_keys else "")
            item = {
                "id": "r" + str(int(time.time() * 1000)) + str(index),
                "name": name,
                "phrases": [str(p).strip() for p in (raw.get("phrases") or []) if str(p).strip()],
                "keys": raw_keys,
                "key_source": raw_source,
                "link": link,
                "match": str(raw.get("match") or "contains"),
                "cooldown": float(raw.get("cooldown") or 2),
                "enabled": raw.get("enabled", True) is not False,
                "action": {"type": str(action.get("type") or "page_click"),
                           "value": str(action.get("value") or "")},
            }
            hit = next((r for r in base if r.get("name") == name and str(r.get("link") or "") == link), None)
            if hit:
                item["id"] = hit.get("id") or item["id"]
                hit.update(item)
                updated += 1
            else:
                base.append(item)
                added += 1
        merged_links = {} if mode == "replace" else dict(self.cfg.get("links") or {})
        for key, value in extra_links.items():
            if isinstance(value, dict):
                merged_links[str(key)] = {**merged_links.get(str(key), {}), **value}
        self.save_config({"rules": base, "links": merged_links})
        self._log("rules", f"导入规则：新增 {added} 条、更新 {updated} 条、跳过 {skipped} 条")
        return {"ok": True, "added": added, "updated": updated, "skipped": skipped,
                "total": len(base), "mode": mode}

    def _handle_live_identity(self, cmd, payload):
        if cmd == "live_identity":
            fresh = time.monotonic() - self._live_context_seen < 40
            return {"ok": True, "current": self._live_context if fresh else {},
                    "bound": self.cfg.get("live_identity") or {}}
        source = payload.get("identity")
        if not isinstance(source, dict):
            return {"ok": False, "error": "缺少直播身份"}
        shop_id = str(source.get("shop_id") or "").strip()
        if shop_id and (not shop_id.isascii() or not shop_id.isdecimal() or len(shop_id) > 32):
            return {"ok": False, "error": "店铺 ID 应为 1–32 位数字"}
        platform = source.get("platform")
        role = source.get("role")
        identity = {"platform": platform if platform in ("抖音", "视频号", "其他") else "",
                    "role": role if role in ("达人", "商家", "机构", "平台", "其他") else "",
                    "shop_id": shop_id}
        if cmd == "report_live_identity":
            self._live_context = identity
            self._live_context_seen = time.monotonic()
        else:
            if not shop_id:
                return {"ok": False, "error": "请输入店铺 ID"}
            self.save_config({"live_identity": identity})
        return self._handle_live_identity("live_identity", {})

    def handle(self, payload: dict):
        cmd = payload.get("cmd")
        if cmd in ("live_identity", "report_live_identity", "bind_live_identity"):
            return self._handle_live_identity(cmd, payload)
        if isinstance(cmd, str) and cmd.startswith("review_"):
            return self._handle_review(cmd, payload)
        if cmd == "page_stats":
            return self._page_stats()
        if cmd == "live_stats":
            stats = dict(payload.get("stats") or {})
            stats["ts"] = time.time()
            self.live_stats = stats
            self.bus.publish({"type": "live_stats", "stats": stats})
            return {"ok": True, "stats": stats}
        if cmd == "link_states":
            states_raw = dict(payload.get("states") or {})
            states = {}
            for no, ent in states_raw.items():
                if not isinstance(ent, dict):
                    continue
                states[str(no)] = ent
            self.link_states = {"items": states, "ts": time.time()}
            self.bus.publish({"type": "link_states", "states": self.link_states})
            return {"ok": True, "count": len(states)}
        if cmd == "state":
            return self.state()
        if cmd == "speech_stats":
            return self._speech_snapshot()
        if cmd == "start":
            return self.start()
        if cmd == "stop":
            return self.stop()
        if cmd == "save":
            return self.save_config(payload.get("config") or {})
        if cmd == "bt_connect":
            return self.bt_connect(payload)
        if cmd == "voice_app":
            return self._voice_app(bool(payload.get("on")))
        if cmd == "remote_scan":
            return self.remote_scan()
        if cmd == "bt_pair":
            return self.bt_pair(payload)
        if cmd == "subwin":
            return subwin.toggle(payload.get("show"))
        if cmd == "type_text":
            return typein.type_text(str(payload.get("text") or ""),
                                    ime=str(payload.get("ime") or self.cfg.get("ime") or "auto"),
                                    ime_id=str(payload.get("ime_id") or (self.cfg.get("ui") or {}).get("ime_id") or ""))
        if cmd == "ime_list":
            try:
                return {"ok": True, "current": ime.current_ime(),
                        "imes": ime.list_imes(bool(payload.get("all")))}
            except Exception as e:
                return {"ok": False, "error": str(e), "imes": []}
        if cmd == "ime_select":
            try:
                return {"ok": True, **ime.select_ime(str(payload.get("id") or payload.get("name") or ""))}
            except Exception as e:
                return {"ok": False, "error": str(e)}
        if cmd == "audio_scan":
            return self.audio_scan()
        if cmd == "inject_ext":
            return self.inject_ext()
        if cmd == "preflight_fix":
            return self.preflight_fix(payload)
        if cmd == "preflight":
            return self.preflight()
        if cmd == "remote_panel":
            return self.remote_panel(include_devices=payload.get("include_devices") is not False)
        if cmd == "request_remote_access":
            if sys.platform != "darwin":
                return {"ok": False, "error": "输入监控授权仅适用于 macOS"}
            try:
                subprocess.Popen([str(config.app_dir() / "tools" / "remote-hid"), "--request-access"],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError:
                return {"ok": False, "error": "无法启动蓝牙按键接收器"}
            return {"ok": True}
        if cmd == "bind_key":
            return self.bind_key(payload)
        if cmd == "export_rules":
            return self.export_rules(bool(payload.get("save")))
        if cmd == "import_rules":
            return self.import_rules(payload)
        if cmd == "usb_scan":
            return usbdev.scan(self.cfg.get("ui") or {})
        if cmd == "app_list":
            return {"ok": True, "apps": [{"name": a["name"], "bundle": a["bundle"]}
                                          for a in actions.list_apps()]}
        if cmd == "pick_point":
            secs = payload.get("delay")
            try:
                pt = actions.pick_point(float(secs if secs is not None else 3.0))
            except Exception as e:
                return {"ok": False, "error": str(e)}
            if not pt:
                return {"ok": False, "error": "没抓到你点的位置"}
            return {"ok": True, "x": pt[0], "y": pt[1], "point": f"{pt[0]},{pt[1]}"}
        if cmd == "test_action":
            out = execute(payload.get("action") or {})
            self._log("test", f"测试动作 → {out}")
            return {"ok": True, "result": out}
        if cmd == "browser_status":
            return {"ok": True, **browser.status(int(self.cfg.get("cdp_port") or browser.DEFAULT_PORT))}
        if cmd == "diag_page":
            try:
                raw = embedded._eval(
                    "JSON.stringify({t:document.title,u:location.href,"
                    "b:(document.body?document.body.innerText:'').slice(0,600)})"
                )
                return {"ok": True, "info": embedded.info(),
                        "page": json.loads(raw) if isinstance(raw, str) else raw}
            except Exception as e:
                return {"ok": False, "error": str(e)}
        if cmd == "embedded_goto":
            url = payload.get("url") or embedded.HOME_URL
            embedded.show(url)
            return {"ok": True, **embedded.info()}
        if cmd == "embedded_open":
            url = payload.get("url") or embedded.HOME_URL
            # 先用本机最新 Chrome 打开（内核新、插件在），内嵌窗口只做兜底
            if browser.open_url(url):
                self._log("browser", "抖音后台已在 Chrome 打开")
                return {"ok": True, "via": "chrome", "url": url}
            embedded.show(url)
            return {"ok": True, "via": "webview", **embedded.info()}
        if cmd == "start_pick":
            self._picking = True
            self._pick_kind = "link" if payload.get("kind") == "link" else "step"
            self.bus.publish({"type": "picking", "on": True})
            self._log("pick", "进入页面上点选模式：去页面点一下目标按钮")
            return {"ok": True}
        if cmd == "stop_pick":
            self._picking = False
            self.bus.publish({"type": "picking", "on": False})
            return {"ok": True}
        if cmd == "record_pick":
            text = str(payload.get("text") or "").strip()
            selector = str(payload.get("selector") or "").strip()
            self.bus.publish({"type": "picked", "text": text, "selector": selector,
                              "ts": time.strftime("%H:%M:%S")})
            self._log("pick", f"页面上选中「{text or selector}」")
            self._picking = False
            return {"ok": True}
        if cmd == "ext_status":
            return {"ok": True, "seen_ago": round(time.time() - self._ext_seen, 1),
                    "queued": self.ext_q.qsize()}
        if cmd == "next_action":
            # 插件来取活；只要它还在轮询，就优先让它执行
            self._ext_seen = time.time()
            item = None
            wait_for_action = payload.get("wait_for_action") is True and payload.get("dequeue", True)
            if payload.get("dequeue", True):
                try:
                    item = self.ext_q.get(timeout=0.25) if wait_for_action else self.ext_q.get_nowait()
                except queue.Empty:
                    pass
            rules = self.cfg.get("rules", []) or []
            brief = []
            for r in rules:
                act = r.get("action") or {}
                brief.append({
                    "id": r.get("id") or r.get("name"),
                    "name": r.get("name") or "",
                    "type": act.get("type") if isinstance(act, dict) else "",
                    "link": r.get("link") or "",
                })
            return {"ok": True, "action": item, "waited": wait_for_action,
                    "text": self._last_text, "text_ts": self._last_text_ts,
                    "text_seq": self._text_seq, "hit": self._last_hit,
                    "speech_stats": self._speech_snapshot(),
                    "listening": self.listening,
                    "rules": brief, "rule_count": len(rules),
                    "picking": self._picking, "pick_kind": self._pick_kind}
        if cmd == "set_listening":
            if payload.get("on"):
                return self.start()
            return self.stop()
        if cmd == "action_result":
            msg = str(payload.get("result") or "")
            started = payload.get("started_at")
            if type(started) in (int, float) and 0 < started <= time.time():
                status = "failed"
                if payload.get("ok"):
                    status = "confirmed" if payload.get("verified") else "returned"
                self._remember_action(payload.get("name"), payload.get("phrase"), started, status, msg)
            self._log("error" if payload.get("ok") is False else "plugin",
                      f"插件执行「{payload.get('name')}」→ {msg}")
            self.bus.publish({"type": "action", "rule": payload.get("name"),
                              "phrase": payload.get("phrase") or "", "result": msg,
                              "cost": 0, "ts": time.strftime("%H:%M:%S")})
            return {"ok": True}
        if cmd == "run_rule":
            rid = payload.get("id") or payload.get("name")
            rule = next((r for r in self.cfg.get("rules", [])
                         if (r.get("id") or r.get("name")) == rid), None)
            if not rule:
                return {"ok": False, "error": "没有这条规则"}
            tab_id = payload.get("tab_id")
            if type(tab_id) is int and tab_id >= 0:
                rule = {**rule, "_tab_id": tab_id}
            self._action_q.put((rule, f"页面按钮:{rule.get('name')}"))
            return {"ok": True}
        if cmd == "overlay_inject":
            return {**inject_overlay(self.cfg.get("rules") or []), "info": embedded.info()}
        if cmd == "reload_ui":
            # 改完界面不用重启整个程序：让窗口重新加载一次页面即可
            try:
                if self.win is not None:
                    # 带时间戳重载，避免 WKWebView 用旧缓存渲染（改样式后看不到变化）
                    sep = "&" if "?" in self.ui_url else "?"
                    self.win.load_url(f"{self.ui_url}{sep}v={int(time.time()*1000)}")
                    return {"ok": True}
            except Exception as e:
                return {"ok": False, "err": str(e)}
            return {"ok": False, "err": "窗口还没准备好"}
        if cmd == "embedded_hide":
            return embedded.hide()
        if cmd == "embedded_info":
            return {"ok": True, **embedded.info()}
        if cmd == "embedded_goto":
            return embedded.goto(payload.get("url") or embedded.HOME_URL)
        if cmd == "embedded_eval":
            try:
                return {"ok": True, "result": embedded._eval(str(payload.get("js") or "1"))}
            except Exception as e:
                return {"ok": False, "error": str(e)[:120]}
        if cmd == "embedded_click":
            try:
                return embedded.click(payload.get("texts") or [],
                                      str(payload.get("selector") or ""),
                                      float(payload.get("timeout") or 6))
            except Exception as e:
                return {"ok": False, "error": str(e)[:120]}
        if cmd == "launch_browser":
            port = int(payload.get("port") or self.cfg.get("cdp_port") or browser.DEFAULT_PORT)
            try:
                msg = browser.launch(port, payload.get("url") or "")
            except Exception as e:
                return {"ok": False, "error": str(e)}
            self._log("info", msg)
            return {"ok": True, "result": msg, **browser.status(port)}
        if cmd == "capture_key":
            return self.capture_key(float(payload.get("timeout") or 8))
        if cmd == "open_sayall":
            if sys.platform != "darwin":
                return {"ok": False, "error": "此入口适用于 macOS 版 SayAll"}
            try:
                result = subprocess.run(
                    ["/usr/bin/open", "-b", "com.hd838a.RemoteMic"],
                    capture_output=True, timeout=5, check=False)
            except (OSError, subprocess.TimeoutExpired):
                return {"ok": False, "error": "无法打开 SayAll，请从应用程序中手动打开"}
            if result.returncode:
                return {"ok": False, "error": "无法打开 SayAll，请确认已安装"}
            return {"ok": True}
        if cmd == "test_llm":
            sample = payload.get("text") or "开始抽剪，把一号链接上一下"
            try:
                res = llm.analyze(sample, self.cfg.get("rules", []), self.cfg)
            except Exception as e:
                return {"ok": False, "error": str(e)}
            if res is None:
                return {"ok": False, "error": "AI 辅助未启用或没填 Key"}
            self._log("test", f"AI 测试「{sample}」→ {res}")
            return {"ok": True, "sample": sample, **res}
        if cmd == "quit":
            self.shutdown()
            threading.Thread(target=lambda: (time.sleep(0.4), __import__("os")._exit(0)),
                             daemon=True).start()
            return {"ok": True}
        return {"ok": False, "error": f"未知命令 {cmd}"}

    def _handle_review(self, cmd: str, payload: dict):
        if cmd == "review_status":
            return {"ok": True, "active": self.reviews.status(), "listening": self.listening}
        if cmd == "review_start":
            if not self.listening:
                return {"ok": False, "error": "请先开启语音监听，再开始记录本场直播。"}
            return {"ok": True, "active": self.reviews.start()}
        if cmd == "review_history":
            return {"ok": True, "sessions": self.reviews.history(), "ai_ready": llm.enabled(self.cfg)}
        if cmd == "review_phrases":
            rules = [{"id": r.get("id") or r.get("name"), "name": r.get("name"),
                      "phrases": r.get("phrases", []), "enabled": r.get("enabled", True),
                      "action_type": (r.get("action") or {}).get("type") if isinstance(r.get("action"), dict) else ""}
                     for r in self.cfg.get("rules", []) if r.get("id") or r.get("name")]
            return {"ok": True, "rules": rules, "suggestions": self.reviews.suggestions()}
        if cmd == "review_phrase_save":
            with self._cfg_lock:
                return self._save_review_phrase(payload)
        session_id = payload.get("id")
        if type(session_id) is not int or session_id < 1:
            return {"ok": False, "error": "缺少有效的直播场次。"}
        if cmd in ("review_metrics", "review_qianchuan"):
            metrics = payload.get("metrics")
            source = payload.get("source")
            if not isinstance(metrics, dict):
                return {"ok": False, "error": "流量指标格式有误。"}
            if cmd == "review_qianchuan":
                scope = payload.get("scope")
                if (not isinstance(scope, str) or len(scope) != 64 or
                        any(char not in "0123456789abcdef" for char in scope)):
                    return {"ok": False, "error": "未识别到千川报表口径。"}
                values = {k: v for k, v in metrics.items()
                          if k in PAID_METRICS and type(v) is int and 0 <= v <= 100_000_000_000}
                if not values:
                    return {"ok": False, "error": "当前页面没有可用的千川读数。"}
                error = self.reviews.add_qianchuan_metrics(session_id, scope, values)
                return {"ok": False, "error": error} if error else {"ok": True}
            if source not in ("page", "manual"):
                return {"ok": False, "error": "流量指标格式有误。"}
            values = {k: v for k, v in metrics.items()
                      if k in METRICS and type(v) is int and 0 <= v <= 1_000_000_000}
            paid = {k: v for k, v in metrics.items()
                    if source == "manual" and k in PAID_METRICS and type(v) is int and 0 <= v <= 100_000_000_000}
            if not values and not paid:
                return {"ok": False, "error": "请输入有效的流量读数。"}
            saved = bool(values) and self.reviews.add_metrics(session_id, values, source)
            if paid:
                saved = self.reviews.add_metrics(session_id, paid, "qianchuan_manual") or saved
            if not saved:
                return {"ok": False, "error": "这场直播已停止记录。"}
            return {"ok": True}
        if cmd == "review_finish":
            if not self.reviews.finish(session_id):
                return {"ok": False, "error": "找不到该场直播。"}
            return {"ok": True, "id": session_id}
        if cmd in ("review_report", "review_optimize"):
            report = self.reviews.report(session_id)
            if not report:
                return {"ok": False, "error": "指导文档尚未生成。"}
            if cmd == "review_optimize":
                try:
                    text = llm.optimize_review(report["report"], self.cfg)
                except RuntimeError as e:
                    return {"ok": False, "error": str(e)}
                self.reviews.save_ai(session_id, text)
                report["ai"] = text
            return {"ok": True, **report}
        return {"ok": False, "error": "未知的直播复盘操作。"}

    def _save_review_phrase(self, payload: dict):
        rules = self.cfg.get("rules", [])
        target = payload.get("rule_id")
        phrase = payload.get("phrase")
        if not isinstance(phrase, str) or len(phrase) > 160 or not normalize(phrase):
            return {"ok": False, "error": "请填写明确表达动作的话术。"}
        phrase = phrase.strip()
        normalized = normalize(phrase)
        chosen = next((r for r in rules if (r.get("id") or r.get("name")) == target), None)
        if chosen is None:
            return {"ok": False, "error": "请选择仍存在的动作规则。"}
        for rule in rules:
            if rule is chosen:
                continue
            for existing in rule.get("phrases", []):
                other = normalize(existing)
                if other and (normalized in other or other in normalized):
                    return {"ok": False, "error": f"这段话会与「{rule.get('name')}」的触发词重叠，请改成更明确的说法。"}
        if normalized not in {normalize(p) for p in chosen.get("phrases", [])}:
            updated = [{**r, "phrases": [*r.get("phrases", []), phrase]} if r is chosen else r for r in rules]
            self.save_config({"rules": updated})
        suggestion = payload.get("suggestion")
        if type(suggestion) is int:
            self.reviews.accept_suggestion(suggestion)
        return {"ok": True}


def _brand_dock():
    """把 Dock 上的『Python』换成拾音自己的名字和图标。

    用源码方式跑时，macOS 会按解释器显示图标和进程名，看起来像个野进程。
    这里在 GUI 起来之后把两者都改掉。
    """
    try:
        from AppKit import NSApplication, NSImage
        from Foundation import NSProcessInfo
        from PyObjCTools import AppHelper

        if threading.current_thread() is not threading.main_thread():
            AppHelper.callAfter(_brand_dock)
            return

        NSProcessInfo.processInfo().setProcessName_("拾音")
        icon = config.app_dir() / "assets" / "icon" / "拾音-霓虹.icns"
        if icon.exists():
            img = NSImage.alloc().initWithContentsOfFile_(str(icon))
            if img:
                NSApplication.sharedApplication().setApplicationIconImage_(img)
                log.info("Dock 图标已设置为 拾音")
    except Exception as e:
        log.warning("设置 Dock 图标失败：%s", e)


WINDOWS: dict = {}


def inject_overlay(rules):
    """把拾音的控制条注入当前内嵌页面。"""
    web = WINDOWS.get("web")
    if web is None:
        return {"ok": False, "error": "窗口未创建"}
    try:
        web.evaluate_js(overlay.build_js(rules or []))
        return {"ok": True}
    except Exception as e:
        log.warning("注入控制条失败：%s", e)
        return {"ok": False, "error": str(e)[:100]}


def _work_area():
    """返回可用桌面区域（不含任务栏）：left, top, width, height。"""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class RECT(ctypes.Structure):
            _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG),
                        ("right", wintypes.LONG), ("bottom", wintypes.LONG)]

        r = RECT()
        if ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(r), 0):
            return int(r.left), int(r.top), int(r.right - r.left), int(r.bottom - r.top)
        u = ctypes.windll.user32
        return 0, 0, int(u.GetSystemMetrics(0)), int(u.GetSystemMetrics(1))
    from AppKit import NSScreen
    f = NSScreen.mainScreen().visibleFrame()
    return 0, 0, float(f.size.width), float(f.size.height)


def arrange_windows():
    """把控制面板和抖音页面并排摆成左右两块，一屏同时可见。"""
    ui, web = WINDOWS.get("ui"), WINDOWS.get("web")
    if ui is None or web is None:
        return
    try:
        ox, oy, W, H = _work_area()
        W, H = float(W), float(H)
        top = 36.0
        h = H - top - 20
        left = min(980.0, W * 0.34)
        ui.resize(int(left), int(h))
        ui.move(int(ox + 16), int(oy + top))
        web.resize(int(W - left - 40), int(h))
        web.move(int(ox + left + 26), int(oy + top))
        log.info("窗口已并排：控制 %dx%d，页面 %dx%d", left, h, W - left - 40, h)
    except Exception as e:
        log.warning("窗口排列失败：%s", e)


def main():
    if sys.platform != "darwin":
        return run_app()

    import fcntl

    with (config.user_dir() / "instance.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log.info("拾音已在运行，忽略重复启动")
            return
        return run_app()


def run_app():
    # 后台服务已经在跑时，点一下只把界面开出来，不再起第二个进程（避免抢端口 + 反复弹窗）
    _port = int(os.environ.get("SHIYIN_PORT") or 53388)
    try:
        import socket
        _s = socket.create_connection(("127.0.0.1", _port), timeout=0.8)
        _s.close()
        subprocess.run(["open", f"http://127.0.0.1:{_port}/"])
        return
    except Exception:
        pass
    app = App()
    server = make_server(app.bus, app.handle, port=app.cfg.get("port") or 53388)
    # 按键监听常驻：没在录音时按下键盘，界面也能把对应的键点亮
    try:
        app.keyer.start()
    except Exception as e:
        log.warning("按键监听没起来：%s", e)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    url = f"http://127.0.0.1:{port}/"
    log.info("界面地址 %s", url)

    # 后台先把模型加载好，界面打开就能用
    def warmup():
        try:
            app.engine.load()
        except Exception as e:
            app._log("error", f"模型加载失败：{e}")

    threading.Thread(target=warmup, daemon=True).start()

    # 用户没点界面，就别自己弹窗：设 SHIYIN_HEADLESS=1 时只跑服务
    if os.environ.get("SHIYIN_HEADLESS") == "1":
        log.info("无界面模式：不自动开窗，需要时手动访问 %s", url)
        if os.environ.get("SHIYIN_OPEN_UI") == "1":
            # 只有用户自己点了「打开界面」才会走到这里
            try:
                subprocess.run(["open", url])
            except Exception:
                log.exception("打开界面失败")
        while True:
            time.sleep(1)

    show_in_browser = False
    if app.cfg.get("ui_in_browser", False):
        try:
            pages = browser.status(int(app.cfg.get("cdp_port") or browser.DEFAULT_PORT)).get("pages") or []
            already = any(page.get("url") == url for page in pages)
            show_in_browser = already or browser.open_url(url)
        except Exception:
            log.exception("在 Chrome 中打开主界面失败")
        if show_in_browser:
            app._log("browser", f"界面已在 Chrome 打开：{url}")
        else:
            app._log("browser", "没找到 Chrome，界面用内置窗口打开")
    window = webview.create_window(
        "拾音 · 本地语音指令",
        url=url,
        width=1180,
        height=820,
        min_size=(440, 520),
        background_color="#0e1116",
        hidden=show_in_browser,
    )
    app.win = window
    app.ui_url = url
    emb = None
    sub = None

    def _inject_overlay(*_args):
        inject_overlay(app.cfg.get("rules") or [])

    def _make_extra():
        """内嵌浏览器 + 字幕小窗。

        Windows 的 Edge 内核必须在 GUI 循环起来之后再建第二个窗口，
        提前建会报 "Main window failed to start"，evaluate_js 每次干等 20 秒。
        """
        nonlocal emb, sub
        # 拾音自带的浏览器窗口：登录一次就锁住账号，规则只在这里点按钮
        emb = webview.create_window(
            "拾音 · 抖音后台",
            url="about:blank",
            width=1280,
            height=860,
            hidden=True,
            background_color="#ffffff",
        )
        embedded.bind(emb)
        # 独立的实时字幕小窗：透明、无边框、置顶，不跟随主界面
        # Windows 的 Edge 内核同时开两个额外交付窗口会崩（ntdll 堆损坏），先只开内嵌浏览器
        if sys.platform == "win32":
            WINDOWS.update(ui=window, web=emb)
            try:
                emb.events.loaded += _inject_overlay
            except Exception as e:
                log.warning("绑定页面加载事件失败：%s", e)
            return
        sub = webview.create_window(
            "拾音 · 实时字幕",
            url=f"{url}ui/sub.html",
            width=780,
            height=140,
            x=570,
            y=24,
            frameless=True,
            easy_drag=True,
            on_top=True,
            transparent=(sys.platform == "darwin"),
            background_color="#000000",
            hidden=True,
        )
        subwin.bind(sub)
        WINDOWS.update(ui=window, web=emb, sub=sub)
        try:
            emb.events.loaded += _inject_overlay
        except Exception as e:
            log.warning("绑定页面加载事件失败：%s", e)

    if sys.platform != "win32":
        _make_extra()

    def _overlay_loop():
        """页面上的拾音按钮被点了，就在这里执行对应动作。"""
        while True:
            time.sleep(0.35)
            try:
                raw = emb.evaluate_js(overlay.POLL_JS)
            except Exception:
                continue
            if not raw:
                continue
            try:
                req = json.loads(raw) if isinstance(raw, str) else raw
            except Exception:
                continue
            rid = (req or {}).get("id")
            rule = next((r for r in app.cfg.get("rules", [])
                         if (r.get("id") or r.get("name")) == rid), None)
            if not rule:
                continue
            try:
                res = execute(self._with_link(rule))
            except Exception as e:
                res = f"失败：{e}"
            app._log("overlay", f"页面按钮「{rule.get('name')}」→ {res}")
            try:
                emb.evaluate_js(overlay.FEEDBACK % json.dumps(str(res), ensure_ascii=False))
            except Exception:
                pass

    def _start_gui():
        _brand_dock()
        if sys.platform == "win32":
            try:
                _make_extra()
            except Exception:
                log.exception("创建内嵌窗口失败")
    # 注：内嵌浮层轮询已停用（会卡住 webview 主线程）。页面按钮改由 Chrome 插件负责。
    try:
        # private_mode=False + storage_path：登录状态写盘，重启不用重新扫码
        store = config.user_dir() / "webview"
        store.mkdir(parents=True, exist_ok=True)
        webview.start(func=_start_gui, private_mode=False, storage_path=str(store))
    finally:
        app.shutdown()


if __name__ == "__main__":
    main()
