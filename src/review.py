"""在本机保存每场直播的讲解与流量，并生成指导文档。"""
from __future__ import annotations

from collections import defaultdict
from contextlib import closing, contextmanager
from datetime import datetime
import re
import sqlite3
import time


METRICS = {"online": "在线人数", "viewers": "累计观看人数", "entries": "累计进入人数"}
PAID_METRICS = {"ad_spend_fen": "消耗", "ad_impressions": "展示次数", "ad_clicks": "点击次数"}
PAID_SOURCES = {"qianchuan": "已关联千川报表", "qianchuan_manual": "手工补录"}
WINDOW = 300
_FILLERS = re.compile(r"^(?:(?:嗯+|啊+|呃+)[，、。\s]*|(?:然后|就是说)[，、\s]+)+")


def _stamp(seconds):
    seconds = int(max(0, seconds))
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02}"


def _wall_time(timestamp):
    return datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M:%S")


def _clean(text):
    text = re.sub(r"\s+", " ", text).strip()
    text = _FILLERS.sub("", text)
    return re.sub(r"([，。！？])\1+", r"\1", text).strip(" ，。")


def _markdown(text):
    return re.sub(r"([\\`*_{}\[\]<>#|])", r"\\\1", text)


def _points(rows, limit=4):
    candidates = []
    seen = set()
    for row in rows:
        cleaned = _clean(row["text"])
        key = re.sub(r"[^\w]", "", cleaned)
        if len(key) < 4 or key in seen:
            continue
        seen.add(key)
        candidates.append((row, cleaned))
    if len(candidates) <= limit:
        return candidates
    # 在时段内均匀取样，避免只整理前几句话。
    return [candidates[round(i * (len(candidates) - 1) / (limit - 1))] for i in range(limit)]


def _reading(metric, value, signed=False):
    if metric == "ad_spend_fen":
        prefix = "+" if signed and value >= 0 else ""
        return f"{prefix}{value / 100:,.2f} 元"
    return format(value, "+," if signed else ",")


def _paid_readings(readings, metric):
    first, last = readings[0], readings[-1]
    label = PAID_METRICS[metric]
    if len(readings) == 1:
        return f"{label} {_reading(metric, first['value'])}（单次读数）"
    amounts = f"{_reading(metric, first['value'])} → {_reading(metric, last['value'])}"
    if any(current["value"] < prior["value"] for prior, current in zip(readings, readings[1:])):
        return f"{label} {amounts}（出现回落或重置，未计算净增量）"
    change = _reading(metric, last["value"] - first["value"], signed=True)
    return f"{label} {amounts}（{change}）"


def _paid_intervals(paid_history):
    intervals = set()
    for (source, metric), rows in paid_history.items():
        if source != "qianchuan" or metric not in ("ad_spend_fen", "ad_impressions"):
            continue
        for previous, current in zip(rows, rows[1:]):
            if (0 < current["at"] - previous["at"] <= 90 and
                    current["value"] > previous["value"]):
                intervals.add((previous["at"], current["at"]))
    merged = []
    for start, end in sorted(intervals):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def build_report(session, transcripts, samples):
    start, end = session["started"], session["ended"]
    duration = max(0, end - start)
    start_window = lambda t: int(max(0, t - start) // WINDOW)
    speech_windows = defaultdict(list)
    metric_windows = defaultdict(lambda: defaultdict(list))
    metric_history = defaultdict(list)
    paid_history = defaultdict(list)
    paid_windows = defaultdict(lambda: defaultdict(list))
    for row in transcripts:
        speech_windows[start_window(row["at"])].append(row)
    for row in samples:
        if row["metric"] in PAID_METRICS:
            key = (row["source"], row["metric"])
            paid_windows[start_window(row["at"])][key].append(row)
            paid_history[key].append(row)
            continue
        metric_windows[start_window(row["at"])][row["metric"]].append(row)
        metric_history[row["metric"]].append(row)

    out = [
        "# 直播讲解指导文档", "",
        f"- 开始时间：{_wall_time(start)}",
        f"- 结束时间：{_wall_time(end)}",
        f"- 记录时长：{_stamp(duration)}",
        f"- 已识别讲解：{len(transcripts)} 段",
        f"- 中控台流量记录：{sum(map(len, metric_history.values()))} 条指标读数",
        "", "## 流量概览", "",
    ]
    if not metric_history:
        out.append("本场没有可用的流量记录。下方话术建议根据讲解内容与时间生成。")
    for metric, rows in metric_history.items():
        first, last = rows[0], rows[-1]
        source = "、".join(sorted({"页面" if row["source"] == "page" else "手填" for row in rows}))
        change = f"，首末变化 {last['value'] - first['value']:+,}" if len(rows) > 1 else "，仅一条读数"
        peak = max(rows, key=lambda row: row["value"])
        out.append(f"- **{METRICS[metric]}**：{first['value']:,} → {last['value']:,}{change}，"
                   f"最高读数 {peak['value']:,}（{_stamp(peak['at'] - start)}），"
                   f"共 {len(rows)} 条（{source}）。")
    out += ["", "## 巨量千川投流", ""]
    if paid_history:
        out.append("以下是直播记录期间、所选千川报表的首末读数。请按千川页面的计划、日期和筛选口径解读。")
        for (source, metric), rows in paid_history.items():
            out.append(f"- **{PAID_SOURCES[source]}**：{_paid_readings(rows, metric)}，"
                       f"`{_stamp(rows[0]['at'] - start)}–{_stamp(rows[-1]['at'] - start)}`，{len(rows)} 条读数。")
        intervals = _paid_intervals(paid_history)
        if intervals:
            out += ["", "### 观察到消耗或展示增加的时段", "",
                    "时段依据相邻读数推算，可能受千川报表刷新延迟影响。"]
            out.extend(f"- `{_stamp(left - start)}–{_stamp(right - start)}`" for left, right in intervals)
        else:
            out.append("- 现有自动采样不足以估计投放变化时段。")
    else:
        out.append("本场没有千川读数。")
    out += ["", "## 分时段讲解与话术", "",
            "每 5 分钟归纳一次。流量变化按同一时段内已有读数计算，供回看对照。"
            "页面以万或亿显示的数值按显示精度折算。"]
    if not transcripts:
        out += ["", "本场没有识别到讲解内容。"]
    for index in sorted(speech_windows.keys() | metric_windows.keys() | paid_windows.keys()):
        rows = speech_windows[index]
        changes = []
        online_direction = 0
        for metric, readings in metric_windows[index].items():
            first, last = readings[0], readings[-1]
            if len(readings) == 1:
                changes.append(f"{METRICS[metric]} {first['value']:,}（单次）")
                continue
            delta = last["value"] - first["value"]
            changes.append(f"{METRICS[metric]} {first['value']:,} → {last['value']:,}（{delta:+,}）")
            if metric == "online":
                online_direction = delta
        window_end = min(duration, (index + 1) * WINDOW)
        out += ["", f"### {_stamp(index * WINDOW)}–{_stamp(window_end)}", "",
                "- 流量：" + ("；".join(changes) or "没有采样。")]
        if paid_windows[index]:
            out.extend(f"- 千川（{PAID_SOURCES[source]}）：{_paid_readings(readings, metric)}。"
                       for (source, metric), readings in paid_windows[index].items())
        if not rows:
            out.append("- 讲解：此时段没有可用转写。")
            continue
        points = _points(rows)
        if not points:
            out.append("- 讲解：此时段转写较短，可对照文末原始记录。")
            continue
        out.append("- 讲解要点（转写摘录）")
        for row, cleaned in points:
            out.append(f"  - `{_stamp(row['at'] - start)}` {_markdown(cleaned)}")
        sample = next((cleaned for _, cleaned in points if len(cleaned) >= 8), points[0][1])
        out += [f"- 建议口播：先说「{_markdown(sample)}」，再用一句话补上适用人群或使用场景，最后明确下一步。"]
        if online_direction > 0:
            out.append("- 节奏建议：在线人数上升时，补一句当前商品、核心卖点和入口，方便新进观众跟上。")
        elif online_direction < 0:
            out.append("- 节奏建议：回看本段的人数下降区间，下一场把结论和商品入口提前，缩短重复铺垫。")

    out += ["", "## 下场直播的执行顺序", "",
            "1. 开场先讲今天的主题和商品入口，再引入第一个卖点。",
            "2. 每个商品按「适合谁 → 解决什么 → 怎么选」讲一轮，价格和权益按当场页面确认。",
            "3. 新观众明显增多时简短重述商品与入口，人数下降时回看对应片段并调整节奏。",
            "", "## 带时间的原始转写", ""]
    out.extend(f"- `{_stamp(row['at'] - start)}` {_markdown(row['text'])}" for row in transcripts)
    return "\n".join(out) + "\n"


class LiveReview:
    def __init__(self, path):
        self.path = path
        with self._db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS sessions (
                    id INTEGER PRIMARY KEY, started REAL NOT NULL, ended REAL, report TEXT, ai TEXT
                );
                CREATE UNIQUE INDEX IF NOT EXISTS only_active ON sessions((1)) WHERE ended IS NULL;
                CREATE TABLE IF NOT EXISTS transcripts (
                    session INTEGER NOT NULL REFERENCES sessions(id), at REAL NOT NULL, text TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS samples (
                    session INTEGER NOT NULL REFERENCES sessions(id), at REAL NOT NULL,
                    metric TEXT NOT NULL, value INTEGER NOT NULL, source TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS transcript_session ON transcripts(session, at);
                CREATE INDEX IF NOT EXISTS sample_session ON samples(session, at);
                CREATE TABLE IF NOT EXISTS qianchuan_reports (
                    session INTEGER PRIMARY KEY REFERENCES sessions(id), scope TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS phrases (
                    id INTEGER PRIMARY KEY, session INTEGER NOT NULL REFERENCES sessions(id),
                    example TEXT NOT NULL, corrected TEXT NOT NULL, rule_id TEXT NOT NULL,
                    confidence REAL NOT NULL, accepted INTEGER NOT NULL DEFAULT 0,
                    UNIQUE(example, rule_id)
                );
                CREATE TABLE IF NOT EXISTS local_corrections (
                    heard TEXT PRIMARY KEY, corrected TEXT NOT NULL, rule_id TEXT NOT NULL
                );
            """)

    @contextmanager
    def _db(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            yield db

    def status(self):
        with self._db() as db:
            row = db.execute("SELECT id, started FROM sessions WHERE ended IS NULL").fetchone()
            return dict(row) if row else None

    def start(self):
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT OR IGNORE INTO sessions(started) VALUES(?)", (time.time(),))
            row = db.execute("SELECT id, started FROM sessions WHERE ended IS NULL").fetchone()
            return dict(row)

    def add_speech(self, text, duration):
        at = time.time()
        with self._db() as db:
            db.execute("""
                INSERT INTO transcripts(session, at, text)
                SELECT id, MAX(started, ? - ?), ? FROM sessions
                WHERE ended IS NULL AND started <= ?
            """, (at, duration, text, at))

    def add_metrics(self, session_id, metrics, source):
        at = time.time()
        with self._db() as db:
            cursor = db.executemany("""
                INSERT INTO samples(session, at, metric, value, source)
                SELECT id, ?, ?, ?, ? FROM sessions
                WHERE id = ? AND ended IS NULL
            """, ((at, metric, value, source, session_id) for metric, value in metrics.items()))
            return cursor.rowcount > 0

    def add_qianchuan_metrics(self, session_id, scope, metrics):
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            active = db.execute("SELECT 1 FROM sessions WHERE id = ? AND ended IS NULL",
                                (session_id,)).fetchone()
            if not active:
                return "这场直播已停止记录。"
            db.execute("INSERT OR IGNORE INTO qianchuan_reports(session, scope) VALUES(?, ?)", (session_id, scope))
            bound = db.execute("SELECT scope FROM qianchuan_reports WHERE session = ?", (session_id,)).fetchone()
            if bound["scope"] != scope:
                return "本场已关联另一口径的千川报表，请回到原计划和时间范围。"
            at = time.time()
            db.executemany("INSERT INTO samples(session, at, metric, value, source) VALUES(?, ?, ?, ?, 'qianchuan')",
                           ((session_id, at, metric, value) for metric, value in metrics.items()))
        return None

    def finish(self, session_id):
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
            if not row:
                return False
            if row["ended"] is None:
                ended = max(row["started"], time.time())
                speech = db.execute("SELECT * FROM transcripts WHERE session = ? ORDER BY at, rowid",
                                    (session_id,)).fetchall()
                samples = db.execute("SELECT * FROM samples WHERE session = ? ORDER BY at, rowid",
                                     (session_id,)).fetchall()
                report = build_report({**row, "ended": ended}, speech, samples)
                db.execute("UPDATE sessions SET ended = ?, report = ? WHERE id = ?",
                           (ended, report, session_id))
            return True

    def history(self):
        with self._db() as db:
            return [dict(row) for row in db.execute(
                "SELECT id, started, ended FROM sessions WHERE ended IS NOT NULL ORDER BY id DESC")]

    def report(self, session_id):
        with self._db() as db:
            row = db.execute("SELECT report, ai FROM sessions WHERE id = ? AND ended IS NOT NULL",
                             (session_id,)).fetchone()
            if row:
                return dict(row)
            return None

    def save_ai(self, session_id, text):
        with self._db() as db:
            db.execute("UPDATE sessions SET ai = ? WHERE id = ? AND ended IS NOT NULL", (text, session_id))

    def suggest_phrase(self, heard_at, example, corrected, rule_id, confidence):
        if not 2 <= len(example) <= 160:
            return
        with self._db() as db:
            db.execute("""
                INSERT OR IGNORE INTO phrases(session, example, corrected, rule_id, confidence)
                SELECT id, ?, ?, ?, ? FROM sessions
                WHERE started <= ? AND (ended IS NULL OR ended >= ?)
                ORDER BY id DESC LIMIT 1
            """, (example, corrected[:160], rule_id, confidence, heard_at, heard_at))

    def save_correction(self, heard, corrected, rule_id):
        with self._db() as db:
            db.execute("INSERT OR IGNORE INTO local_corrections VALUES (?, ?, ?)",
                       (heard, corrected, rule_id))

    def find_correction(self, heard):
        with self._db() as db:
            return db.execute("SELECT corrected, rule_id FROM local_corrections WHERE heard = ?",
                              (heard,)).fetchone()

    def suggestions(self):
        with self._db() as db:
            return [dict(row) for row in db.execute("""
                SELECT id, session, example, corrected, rule_id, confidence
                FROM phrases WHERE accepted = 0 ORDER BY id DESC LIMIT 100
            """)]

    def accept_suggestion(self, suggestion_id):
        with self._db() as db:
            db.execute("UPDATE phrases SET accepted = 1 WHERE id = ?", (suggestion_id,))
