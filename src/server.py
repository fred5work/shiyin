"""本地 HTTP + SSE 服务：给界面推送实时事件，接收界面命令。只用标准库，零额外依赖。"""
from __future__ import annotations

import json
import queue
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from config import app_dir


class EventBus:
    def __init__(self):
        self._clients: list[queue.Queue] = []
        self._lock = threading.Lock()

    def subscribe(self) -> queue.Queue:
        q = queue.Queue(maxsize=200)
        with self._lock:
            self._clients.append(q)
        return q

    def unsubscribe(self, q: queue.Queue):
        with self._lock:
            if q in self._clients:
                self._clients.remove(q)

    def publish(self, event: dict):
        data = "data: " + json.dumps(event, ensure_ascii=False) + "\n\n"
        with self._lock:
            dead = []
            for q in self._clients:
                try:
                    q.put_nowait(data)
                except queue.Full:
                    dead.append(q)
            for q in dead:
                self._clients.remove(q)


def make_server(bus: EventBus, handle_command, port: int = 0) -> ThreadingHTTPServer:
    ui_root = app_dir() / "ui"

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        # ---- 静态资源 ----
        def do_GET(self):
            path = self.path.split("?")[0]
            if path == "/events":
                return self._sse()
            if path in ("/", "/index.html"):
                return self._file(ui_root / "index.html", "text/html; charset=utf-8")
            if path.startswith("/ui/"):
                name = path[4:]
                if "/" in name or ".." in name:
                    return self._json(404, {"error": "not found"})
                ctype = "text/plain"
                if name.endswith(".html"):
                    ctype = "text/html; charset=utf-8"
                elif name.endswith(".js"):
                    ctype = "application/javascript; charset=utf-8"
                elif name.endswith(".css"):
                    ctype = "text/css; charset=utf-8"
                elif name.endswith(".png"):
                    ctype = "image/png"
                return self._file(ui_root / name, ctype)
            return self._json(404, {"error": "not found"})

        def _file(self, p, ctype):
            try:
                body = p.read_bytes()
            except Exception:
                return self._json(404, {"error": "missing file"})
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code, obj):
            body = json.dumps(obj, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            # 浏览器插件从页面里跨域来取，必须放行
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_OPTIONS(self):
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            origin = self.headers.get("Origin", "")
            headers = "Content-Type"
            if re.fullmatch(r"chrome-extension://[a-p]{32}", origin):
                headers += ", X-Shiyin-Review"
            self.send_header("Access-Control-Allow-Headers", headers)
            self.send_header("Access-Control-Max-Age", "86400")
            self.end_headers()

        # ---- SSE ----
        def _sse(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            q = bus.subscribe()
            try:
                self.wfile.write(b": connected\n\n")
                self.wfile.flush()
                while True:
                    try:
                        item = q.get(timeout=20)
                    except queue.Empty:
                        self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
                        continue
                    self.wfile.write(item.encode("utf-8"))
                    self.wfile.flush()
            except Exception:
                pass
            finally:
                bus.unsubscribe(q)

        # ---- 命令 ----
        def do_POST(self):
            if self.path.split("?")[0] != "/api/cmd":
                return self._json(404, {"error": "not found"})
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(payload, dict):
                    raise ValueError("expected a JSON object")
            except Exception as e:
                return self._json(400, {"error": f"bad request: {e}"})
            cmd = payload.get("cmd")
            if cmd in ("live_identity", "report_live_identity", "bind_live_identity"):
                origin = self.headers.get("Origin", "")
                local = origin in ("", f"http://127.0.0.1:{self.server.server_port}")
                extension = bool(re.fullmatch(r"chrome-extension://[a-p]{32}", origin))
                if not (local or extension):
                    return self._json(403, {"ok": False, "error": "请从拾音或直播页面设置直播身份"})
            if cmd in ("open_sayall", "request_remote_access") and self.headers.get("Origin") != f"http://127.0.0.1:{self.server.server_port}":
                return self._json(403, {"ok": False, "error": "请在拾音主界面执行此操作"})
            if isinstance(cmd, str) and cmd.startswith("review_"):
                origin = self.headers.get("Origin", "")
                local = not origin or origin == f"http://127.0.0.1:{self.server.server_port}"
                extension = bool(re.fullmatch(r"chrome-extension://[a-p]{32}", origin))
                allowed = local or (extension and cmd in {
                    "review_status", "review_start", "review_finish", "review_metrics", "review_qianchuan",
                })
                if self.headers.get("X-Shiyin-Review") != "1" or not allowed:
                    return self._json(403, {"ok": False, "error": "请在拾音中打开直播复盘。"})
            try:
                result = handle_command(payload)
                return self._json(200, result or {"ok": True})
            except Exception as e:
                return self._json(500, {"error": str(e)})

    # 尽量绑固定端口，界面地址才不会每次重启都变；被占用就往后找
    if port:
        for p in range(port, port + 20):
            try:
                srv = ThreadingHTTPServer(("127.0.0.1", p), Handler)
                break
            except OSError:
                continue
        else:
            srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    else:
        srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    srv.daemon_threads = True
    return srv
