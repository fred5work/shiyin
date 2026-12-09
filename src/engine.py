"""识别引擎：Silero VAD 断句 + SenseVoice 离线识别，全程本机、不联网。"""
from __future__ import annotations

import queue
import re
import threading
import time
from typing import Callable, Optional

import numpy as np
import sherpa_onnx

from config import model_paths

_TAG_RE = re.compile(r"<[^>]*>")


def clean_text(text: str) -> str:
    text = _TAG_RE.sub("", text or "")
    return text.strip()


class Engine:
    def __init__(self, cfg: dict,
                 on_result: Optional[Callable[[str, float, float], None]] = None,
                 on_status: Optional[Callable[[str, str], None]] = None,
                 on_error: Optional[Callable[[str], None]] = None,
                 on_transcript: Optional[Callable[[str, float], None]] = None):
        self.cfg = cfg
        self.on_result = on_result
        self.on_status = on_status
        self.on_error = on_error
        self.on_transcript = on_transcript
        self._q: queue.Queue = queue.Queue(maxsize=60)
        self._thread: Optional[threading.Thread] = None
        self._running = False
        self.recognizer = None
        self.vad = None
        self.last_text = ""
        self.last_time = 0.0

    # ---------- 模型加载 ----------
    def load(self):
        started = time.time()
        self._status("loading", "正在加载识别模型…")
        paths = model_paths()
        for key, p in paths.items():
            if not p.exists():
                raise FileNotFoundError(f"缺少模型文件：{p}")

        rc = sherpa_onnx.OfflineRecognizerConfig()
        rc.model_config.sense_voice.model = str(paths["sense_voice"])
        rc.model_config.tokens = str(paths["tokens"])
        rc.model_config.num_threads = 2
        rc.model_config.provider = "cpu"
        self.recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
            model=str(paths["sense_voice"]),
            tokens=str(paths["tokens"]),
            num_threads=2,
            provider="cpu",
            language=self.cfg.get("language", "zh") or "zh",
            use_itn=bool(self.cfg.get("use_itn", True)),
            debug=False,
        )

        vc = sherpa_onnx.VadModelConfig()
        vc.silero_vad.model = str(paths["vad"])
        vc.silero_vad.threshold = float(self.cfg.get("vad_threshold", 0.5))
        vc.silero_vad.min_silence_duration = float(self.cfg.get("min_silence", 0.32))
        vc.silero_vad.min_speech_duration = float(self.cfg.get("min_speech", 0.2))
        vc.silero_vad.max_speech_duration = float(self.cfg.get("max_speech", 8.0))
        vc.sample_rate = 16000
        self.vad = sherpa_onnx.VoiceActivityDetector(vc, buffer_size_in_seconds=30)

        self._status("ready", f"模型就绪（{time.time() - started:.1f}s）")

    # ---------- 生命周期 ----------
    def start(self):
        if self.recognizer is None or self.vad is None:
            self.load()
        if self._thread and self._thread.is_alive():
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        self._status("listening", "正在监听…")

    def stop(self):
        self._running = False
        if self._thread:
            self._thread.join(timeout=3.0)
            self._thread = None
            if self.vad is not None:
                try:
                    self.vad.reset()
                except Exception:
                    pass
        self._status("stopped", "已停止")

    def feed(self, samples: np.ndarray):
        """采集线程调用，非阻塞。"""
        try:
            self._q.put_nowait(samples)
        except queue.Full:
            pass

    def idle(self) -> bool:
        return self._q.empty()

    # ---------- 主循环 ----------
    def _loop(self):
        while self._running:
            try:
                chunk = self._q.get(timeout=0.15)
            except queue.Empty:
                try:
                    if self.vad is not None:
                        self.vad.flush()
                        self._drain()
                except Exception:
                    pass
                continue
            try:
                self.vad.accept_waveform(chunk.astype(np.float32))
                self._drain()
            except Exception as e:
                self._error(f"识别异常：{e}")

        # 收尾：把缓冲区剩余语音识别完
        try:
            if self.vad is not None:
                self.vad.flush()
                self._drain()
        except Exception:
            pass

    def _drain(self):
        while not self.vad.empty():
            seg = self.vad.front
            samples = np.array(seg.samples, dtype=np.float32)
            self.vad.pop()
            self._recognize(samples)

    def _recognize(self, samples: np.ndarray):
        if samples.size < 16000 * 0.15:  # 短于 150ms 忽略
            return
        t0 = time.time()
        stream = self.recognizer.create_stream()
        stream.accept_waveform(16000, samples)
        self.recognizer.decode_stream(stream)
        text = clean_text(stream.result.text)
        if not text:
            return
        audio_len = samples.size / 16000.0
        if self.on_transcript:
            self.on_transcript(text, audio_len)
        now = time.time()
        dedupe = float(self.cfg.get("dedupe_seconds", 4.0))
        if text == self.last_text and (now - self.last_time) < dedupe:
            return
        self.last_text = text
        self.last_time = now
        dur = now - t0
        if self.on_result:
            self.on_result(text, dur, audio_len)

    # ---------- 回调 ----------
    def _status(self, state: str, message: str):
        if self.on_status:
            self.on_status(state, message)

    def _error(self, message: str):
        if self.on_error:
            self.on_error(message)
