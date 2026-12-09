"""口令规则：归一化、最长匹配、冷却、同句去重。"""
from __future__ import annotations

import re
import threading
import time

_NORM_RE = re.compile(r"[^\w\u4e00-\u9fff]")  # 去掉标点、空格、符号
_HOLD_PREFIXES = ("别", "不", "不要", "不用", "不能", "无需", "不需要", "禁止", "不是要",
                  "先等等再", "等会再", "等一下再", "别急着", "先别急着", "不要说", "别说")
_LINK_NUMBER = r"[0-9一二两三四五六七八九十]+"
_LINK_MENTION = re.compile(rf"({_LINK_NUMBER})号(?:链接|商品)|(?:链接|商品)({_LINK_NUMBER})号?")
_CHINESE_DIGITS = dict(zip("一二三四五六七八九", range(1, 10)), 两=2)


def normalize(text: str) -> str:
    return _NORM_RE.sub("", text or "").lower()


def price_intent(rule):
    name = normalize(rule.get("name") or "")
    if name in ("开价", "打开价格", "展示价格"):
        return "open"
    if name in ("关价", "关闭价格", "隐藏价格"):
        return "close"
    if name == "预热" and any(re.search(r"关价|关掉价格|关闭价格|价格(?:关|隐藏)|下车", phrase)
                            for phrase in rule.get("phrases", [])):
        return "close"
    return None


def _link_number(value):
    if value.isdecimal() and len(value) <= 6:
        return int(value)
    if "十" not in value:
        return _CHINESE_DIGITS.get(value)
    tens, _, ones = value.partition("十")
    prefix = _CHINESE_DIGITS.get(tens, 1 if not tens else 0)
    suffix = _CHINESE_DIGITS.get(ones, 0)
    return prefix * 10 + suffix if prefix and (not ones or suffix) else None


def matches_price_link(rule, text):
    if not price_intent(rule):
        return True
    mentioned = {_link_number(first or second) for first, second in _LINK_MENTION.findall(normalize(text))}
    bound = _link_number(str(rule.get("link") or ""))
    return not mentioned or (bound is not None and mentioned == {bound})


def normalize_with_map(text: str):
    """归一化文本，同时记住每个字在原文里的位置，用来判断否定词是否紧邻。"""
    out, where = [], []
    for index, ch in enumerate(text or ""):
        if _NORM_RE.match(ch):
            continue
        out.append(ch.lower())
        where.append(index)
    return "".join(out), where


def _contains_intent(text: str, phrase: str, raw: str = "", where=None):
    offset = text.find(phrase)
    while offset != -1:
        start = where[offset] if where and offset < len(where) else offset
        preceding = (raw or text)[max(0, start - 8):start]
        # 否定词必须紧贴短语才算数：「不开价」不触发，
        # 但「不，开价」「不要，开价」中间有停顿，是真的要开价。
        if preceding.rstrip("，,、。.!！?？;；:： \t") != preceding:
            return True
        if not preceding.endswith(_HOLD_PREFIXES):
            return True
        offset = text.find(phrase, offset + len(phrase))
    return False


class RuleMatcher:
    def __init__(self, rules: list[dict], dedupe_seconds: float = 4.0):
        self.dedupe_seconds = dedupe_seconds
        self._last_fired: dict[str, float] = {}
        self._fire_lock = threading.Lock()
        self._last_sentence = ("", 0.0)
        self.set_rules(rules)

    def set_rules(self, rules: list[dict]):
        self.rules = []
        self.key_map: dict[str, dict] = {}
        for r in rules or []:
            if not r.get("enabled", True):
                continue
            for phrase in r.get("phrases", []):
                p = normalize(phrase)
                if p:
                    self.rules.append({**r, "_phrase": p, "_phrase_text": phrase})
            # 按键触发：和语音共用同一条规则、同一份冷却
            for key in r.get("keys", []) or []:
                k = str(key).strip().lower()
                if k:
                    self.key_map[k] = r
        # 关键词越长越优先，避免「抽奖」抢走「开始抽奖」
        self.rules.sort(key=lambda x: len(x["_phrase"]), reverse=True)

    def match_key(self, name: str, gesture: str = "single"):
        """按键触发：返回 (rule, 键名) 或 None（含冷却判断）。

        绑定项可以写成 `enter`（= 单击）或 `enter:double` / `enter:long`。
        单击先查 `enter:single`，没有再落回老写法 `enter`，旧配置不用改。
        """
        key = (name or "").strip().lower()
        gesture = (gesture or "single").strip().lower()
        # 蓝牙直连的键名带 remote: 前缀，SayAll 映射的没有。两种写法都要能命中，
        # 这样以前按 SayAll 绑的 up/down 在切到蓝牙直连后不用重新绑。
        bases = [key]
        if key.startswith("remote:"):
            bases.append(key[len("remote:"):])
        # SayAll 把中键叫 enter，蓝牙直连叫 ok，物理上是同一个键
        alias = {"enter": "ok", "ok": "enter", "returnkey": "ok"}
        for base in list(bases):
            alt = alias.get(base.removeprefix("remote:"))
            if alt:
                bases.append("remote:" + alt if base.startswith("remote:") else alt)
        for base in bases:
            for probe in (f"{base}:{gesture}", base if gesture == "single" else None):
                if not probe:
                    continue
                rule = self.key_map.get(probe)
                if rule:
                    rid = rule.get("id") or rule.get("name") or probe
                    return (rule, probe) if self.claim(rule, rid) else None
        return None

    def claim(self, rule, key):
        """语音、键盘和 AI 触发共用同一个冷却时间。"""
        now = time.monotonic()
        cool = float(rule.get("cooldown", 2.0))
        with self._fire_lock:
            if now - self._last_fired.get(key, -1e9) < cool:
                return False
            self._last_fired[key] = now
        return True

    def match(self, text: str):
        """返回 (rule, 命中短语) 或 None。"""
        all_hits = self.match_all(text)
        return all_hits[0] if all_hits else None

    def match_all(self, text: str):
        """一句话里可能包含多个口令，全部返回：[(rule, 短语), ...]。"""
        norm, where = normalize_with_map(text)
        if not norm:
            return []
        now = time.time()
        last_text, last_at = self._last_sentence
        # 只压 0.6 秒内的瞬时重复（识别服务偶尔把同一段音频连推两次）。
        # 以前这里是 4 秒整句去重，主播 4 秒内再说一遍同一句会被完全静默丢弃，
        # 表现就是「明明说了关键词却没反应」。真正防连点交给每条规则的 cooldown。
        if norm == last_text and now - last_at < 0.6:
            return []
        self._last_sentence = (norm, now)

        raw = text or ""
        out, seen = [], set()
        for r in self.rules:
            key = r.get("id") or r.get("name") or r["_phrase"]
            if key in seen:
                continue
            if _contains_intent(norm, r["_phrase"], raw, where):
                if not matches_price_link(r, raw):
                    status = "link_mismatch"
                else:
                    status = "hit" if self.claim(r, key) else "cooldown"
                seen.add(key)
                out.append((r, r["_phrase_text"], status))
        return out

    def highlight(self, text: str):
        """找出文本中命中的短语，用于界面高亮。"""
        norm, where = normalize_with_map(text)
        hits = []
        for r in self.rules:
            if _contains_intent(norm, r["_phrase"], text or "", where):
                hits.append(r["_phrase_text"])
        return sorted(set(hits), key=len, reverse=True)

    def has_held_keyword(self, text: str):
        norm, where = normalize_with_map(text)
        return any(r["_phrase"] in norm and not _contains_intent(norm, r["_phrase"], text or "", where)
                   for r in self.rules)
