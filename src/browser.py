"""网页按钮点击：走浏览器 DevTools 协议（CDP），不装扩展、不装驱动、不占鼠标。

原理：Chrome / Edge 用 --remote-debugging-port 启动后，本机开了一个调试口。
我们连上去，在页面里执行一小段 JS：按「文字」（可给多个候选说法）或「CSS 选择器」
找到元素，等它出现，然后派发真实的鼠标事件 + click()。

支持多步流程，用来处理二次确认弹窗，例如：
    开价 → 预热 → 「去预热 / 确定 / 确认」

因为点击发生在页面内部，浏览器被遮住、最小化也照样能点。
"""
from __future__ import annotations

import re

import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import websocket  # websocket-client

DEFAULT_PORT = 9222

_MAC_APPS = [
    ("Google Chrome", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
    ("Microsoft Edge", "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
    ("Chromium", "/Applications/Chromium.app/Contents/MacOS/Chromium"),
    ("Brave", "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser"),
]

_WIN_APPS = [
    ("Google Chrome", r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
    ("Google Chrome", r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
    ("Microsoft Edge", r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    ("Microsoft Edge", r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
]


# ---------------- 浏览器发现与启动 ----------------
def find_browser():
    apps = _MAC_APPS if sys.platform == "darwin" else _WIN_APPS
    for name, path in apps:
        if Path(path).exists():
            return name, path
    return None, None


def version():
    """本机 Chrome 的实际版本，界面用来确认「用的是最新那个」。"""
    name, path = find_browser()
    if not path:
        return ""
    try:
        out = subprocess.run([path, "--version"], capture_output=True, timeout=6, text=True)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    text = (out.stdout or out.stderr or "").strip()
    return text


def open_url(url: str) -> bool:
    """用本机最新 Chrome 打开一个地址（走日常配置，登录态和插件都在）。"""
    name, path = find_browser()
    if not path:
        return False
    if not name.lower().startswith("google chrome"):
        # 只有 Chrome 才有用户要的"最新内核 + 插件"，别的浏览器不当主入口
        pass
    try:
        if sys.platform == "darwin":
            subprocess.Popen(["/usr/bin/open", "-a", name, url],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            subprocess.Popen([path, url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except OSError:
        return False


def launch(port: int = DEFAULT_PORT, url: str = "", profile_dir: str | None = None) -> str:
    name, path = find_browser()
    if not path:
        raise RuntimeError("没有找到 Chrome / Edge，请先安装其中之一")
    if profile_dir is None:
        from config import user_dir
        profile_dir = str(user_dir() / "browser-profile")
    args = [path, f"--remote-debugging-port={port}", f"--user-data-dir={profile_dir}",
            "--no-first-run", "--no-default-browser-check"]
    # 注意：不要加 --load-extension / --disable-extensions-except。
    # 1) Chrome 137 起稳定版已移除 --load-extension；
    # 2) --disable-extensions-except 会把用户手动装好的"拾音页面助手"一起排除掉，
    #    表现就是页面控制条消失、插件像没装一样。扩展本身就记在这个调试 profile 里，正常启动即可。
    if url:
        args.append(url)
    subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return f"已启动 {name}（调试端口 {port}）"


# ---------------- 调试口通信 ----------------
def _http_json(port: int, path: str, timeout: float = 2.0):
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def list_pages(port: int = DEFAULT_PORT) -> list[dict]:
    try:
        targets = _http_json(port, "/json/list")
    except Exception:
        return []
    return [t for t in targets if t.get("type") == "page"]


def status(port: int = DEFAULT_PORT) -> dict:
    pages = list_pages(port)
    return {
        "port": port,
        "browser": find_browser()[0],
        "connected": bool(pages),
        "pages": [{"title": p.get("title", ""), "url": p.get("url", "")} for p in pages],
    }


def _evaluate(ws_url: str, expression: str, timeout: float = 4.0) -> dict:
    ws = websocket.create_connection(ws_url, timeout=timeout)
    try:
        ws.send(json.dumps({
            "id": 1, "method": "Runtime.evaluate",
            "params": {"expression": expression, "returnByValue": True,
                       "awaitPromise": True, "userGesture": True},
        }))
        deadline = time.time() + timeout
        while time.time() < deadline:
            raw = ws.recv()
            if not raw:
                break
            msg = json.loads(raw)
            if msg.get("id") == 1:
                if "error" in msg:
                    raise RuntimeError(str(msg["error"])[:200])
                return (msg.get("result", {}).get("result", {}) or {}).get("value") or {}
        raise RuntimeError("调试口没有返回结果")
    finally:
        try:
            ws.close()
        except Exception:
            pass


# ---------------- 页面内查找 + 点击 ----------------
_JS_TEMPLATE = r"""
(() => {
  const TEXTS = %(texts)s;          // 候选说法，按顺序优先
  const SELECTOR = %(selector)s;
  const norm = s => (s || '').replace(/[\s\u00a0]+/g, '').toLowerCase();

  // 收集文档 + 同源 iframe + shadow root（最多两层）
  const roots = [document];
  const walk = (root, depth) => {
    if (depth > 2) return;
    root.querySelectorAll('*').forEach(el => {
      if (el.shadowRoot) { roots.push(el.shadowRoot); walk(el.shadowRoot, depth + 1); }
      if (el.tagName === 'IFRAME') {
        try { const d = el.contentDocument; if (d) { roots.push(d); walk(d, depth + 1); } } catch (e) {}
      }
    });
  };
  walk(document, 1);

  const visible = el => {
    const r = el.getBoundingClientRect();
    const st = getComputedStyle(el);
    if (r.width < 1 || r.height < 1) return false;
    if (st.visibility === 'hidden' || st.display === 'none') return false;
    if (parseFloat(st.opacity || '1') <= 0.05) return false;
    if (el.disabled) return false;
    // 必须在视口内或可滚动到
    return true;
  };

  let el = null, matched = '';

  if (SELECTOR) {
    for (const r of roots) {
      const found = [...r.querySelectorAll(SELECTOR)].filter(visible);
      if (found.length) { el = found[0]; matched = SELECTOR; break; }
    }
  } else {
    for (const t of TEXTS) {
      const T = norm(t);
      if (!T) continue;
      const cands = [];
      for (const r of roots) {
        r.querySelectorAll('button, a, [role=button], [role=menuitem], input[type=button], input[type=submit], label, li, div, span')
          .forEach(e => { if (visible(e)) cands.push(e); });
      }
      const own = e => norm(e.innerText || e.value || e.getAttribute('aria-label') || e.getAttribute('title') || '');
      // 完全相等优先，其次最短的包含匹配（避免点到包裹容器）
      el = cands.find(e => own(e) === T);
      if (!el) {
        const hits = cands.filter(e => own(e).includes(T));
        hits.sort((a, b) => own(a).length - own(b).length);
        el = hits[0];
      }
      if (el) { matched = t; break; }
    }
  }

  if (!el) return { ok: false, reason: 'not-found', texts: TEXTS, selector: SELECTOR };

  const label = (el.innerText || el.value || el.getAttribute('aria-label') || '').trim().slice(0, 40);
  el.scrollIntoView({ block: 'center', inline: 'center' });
  if (el.focus) el.focus();

  const r = el.getBoundingClientRect();
  const x = Math.max(1, Math.min(window.innerWidth - 2, r.left + r.width / 2));
  const y = Math.max(1, Math.min(window.innerHeight - 2, r.top + r.height / 2));

  // 只返回坐标，真正的鼠标事件由 Python 侧通过 CDP 发，
  // 合成事件很多网站（React 下拉菜单）根本不认。
  return { ok: true, label: label, matched: matched, tag: el.tagName,
           x: x, y: y, w: r.width, h: r.height,
           url: location.href, title: document.title };
})()
"""


def _active_pages(port: int) -> list[dict]:
    """找出当前显示在最前面的标签页。

    多标签时如果挨个试，很容易点在你没看的那个页面上——看起来就是"点了没反应"。
    """
    pages = [p for p in list_pages(port)
             if not (p.get("url") or "").startswith(("chrome://", "devtools://"))]
    active = []
    for p in pages:
        ws_url = p.get("webSocketDebuggerUrl")
        if not ws_url:
            continue
        try:
            ws = websocket.create_connection(ws_url, timeout=1.2)
            try:
                ws.send(json.dumps({
                    "id": 1, "method": "Runtime.evaluate",
                    "params": {"expression": "document.visibilityState",
                               "returnByValue": True},
                }))
                deadline = time.time() + 1.2
                while time.time() < deadline:
                    raw = ws.recv()
                    if not raw:
                        break
                    msg = json.loads(raw)
                    if msg.get("id") != 1:
                        continue          # 先到的可能是事件消息，跳过
                    val = (msg.get("result", {})
                           .get("result", {}).get("value"))
                    if val == "visible":
                        active.append(p)
                    break
            finally:
                ws.close()
        except Exception:
            continue
    return active


def _native_click(ws_url: str, x: float, y: float, timeout: float = 4.0) -> None:
    """用 CDP 发真实鼠标事件。

    页面里的合成事件（dispatchEvent）骗得过简单按钮，骗不过用悬停/委托实现的菜单，
    所以这里直接让浏览器内核去点，效果和真手点一样。
    """
    ws = websocket.create_connection(ws_url, timeout=timeout)
    try:
        def send(i, params):
            ws.send(json.dumps({"id": i, "method": "Input.dispatchMouseEvent",
                                "params": params}))
        # 先移过去，让 hover 生效，菜单类控件需要这一步
        send(1, {"type": "mouseMoved", "x": x, "y": y, "button": "none"})
        time.sleep(0.15)
        send(2, {"type": "mousePressed", "x": x, "y": y, "button": "left",
                 "clickCount": 1, "buttons": 1})
        time.sleep(0.05)
        send(3, {"type": "mouseReleased", "x": x, "y": y, "button": "left",
                 "clickCount": 1, "buttons": 0})
        time.sleep(0.12)
    finally:
        try:
            ws.close()
        except Exception:
            pass


def _pick_pages(port: int, url_contains: str) -> list[dict]:
    pages = [p for p in list_pages(port)
             if not (p.get("url") or "").startswith(("chrome://", "devtools://"))]
    if url_contains:
        return [p for p in pages if url_contains in (p.get("url") or "")]
    # 没指定页面就只认当前激活的标签，避免点错页面
    return _active_pages(port) or pages


def _try_click_once(texts, selector, port, url_contains, timeout) -> dict:
    pages = _pick_pages(port, url_contains)
    if not pages:
        raise RuntimeError(f"没连上浏览器（端口 {port}）或没有匹配的标签页")
    expr = _JS_TEMPLATE % {
        "texts": json.dumps(texts or [], ensure_ascii=False),
        "selector": json.dumps(selector or "", ensure_ascii=False),
    }
    errors = []
    for page in pages:
        ws_url = page.get("webSocketDebuggerUrl")
        if not ws_url:
            continue
        try:
            res = _evaluate(ws_url, expr, timeout=timeout)
        except Exception as e:
            errors.append(f"{page.get('title', '')[:16]}: {e}")
            continue
        if res.get("ok"):
            x, y = res.get("x"), res.get("y")
            if x is not None and y is not None:
                try:
                    _native_click(ws_url, x, y)
                    res["how"] = "cdp"
                except Exception as e:
                    errors.append(f"{page.get('title', '')[:16]}: 真实点击失败 {e}")
                    continue
            return res
        errors.append(f"{page.get('title', '')[:16]}: {res.get('reason')}")
    raise RuntimeError("；".join(errors[:3]) or "找不到元素")


def click_step(text: str = "", candidates: list[str] | None = None, selector: str = "",
               port: int = DEFAULT_PORT, url_contains: str = "",
               wait_for: float = 6.0, poll: float = 0.35) -> dict:
    """等元素出现（最多 wait_for 秒）再点，返回结果。"""
    texts = [t for t in ([text] if text else []) + list(candidates or []) if t]
    deadline = time.time() + max(0.5, wait_for)
    last = None
    while time.time() < deadline:
        try:
            return _try_click_once(texts, selector, port, url_contains, timeout=4.0)
        except Exception as e:
            last = e
        time.sleep(poll)
    raise RuntimeError(str(last) if last else "元素没有出现")


def run_steps(steps: list[dict], port: int = DEFAULT_PORT, url_contains: str = "",
              default_wait: float = 6.0) -> str:
    """按顺序执行一组点击步骤；每步可写 text / candidates / selector / wait / after / optional。"""
    if not steps:
        raise RuntimeError("没有配置点击步骤")
    log = []
    for i, step in enumerate(steps, 1):
        if isinstance(step, str):
            step = {"text": step}
        label = step.get("text") or step.get("selector") or "?"
        try:
            res = click_step(
                text=step.get("text", ""),
                candidates=step.get("candidates") or [],
                selector=step.get("selector", ""),
                port=int(step.get("port") or port),
                url_contains=step.get("url_contains", url_contains),
                wait_for=float(step.get("wait", default_wait)),
            )
            log.append(f"{i}.{res.get('label') or label}")
        except Exception as e:
            if step.get("optional"):
                log.append(f"{i}.{label}(跳过)")
                continue
            raise RuntimeError(f"第 {i} 步「{label}」失败：{e}") from e
        time.sleep(float(step.get("after", 0.7)))
    return " → ".join(log)


def parse_steps(raw: str) -> list[dict]:
    """把界面里的多行文本解析成步骤。

    每行一个步骤，写法：
        预热                    点文字「预热」
        去预热|确定|确认         多个候选说法，谁先出现点谁
        #预热                   按 CSS 选择器点
        预热 *wait=10           自定义等待秒数 / *after=1.5 点完等多久 / *optional 找不到就跳过
    """
    steps = []
    for line in (raw or "").splitlines():
        line = line.strip()
        if not line or line.startswith("//"):
            continue
        opts = {}
        if " *" in line:
            line, _, tail = line.partition(" *")
            for part in tail.split():
                if "=" in part:
                    k, v = part.split("=", 1)
                    opts[k.strip()] = v.strip()
                else:
                    opts[part.strip()] = True
        step: dict = {}
        cands = [x.strip() for x in line.split("|") if x.strip()] if "|" in line else []
        if not cands:
            if line.startswith(("#", "css:")):
                step["selector"] = re.sub(r"^(#|css:)", "", line).strip()
            else:
                cands = [line]
        if cands:
            text_c = [c for c in cands if not c.startswith(("#", "css:"))]
            sel_c = [c for c in cands if c.startswith(("#", "css:"))]
            if text_c:
                step["text"] = text_c[0]
                if len(text_c) > 1:
                    step["candidates"] = text_c[1:]
            if sel_c:
                step["selector"] = re.sub(r"^(#|css:)", "", sel_c[0]).strip()
            if not text_c and not sel_c:
                step["text"] = cands[0]
        for k in ("wait", "after"):
            if k in opts:
                try:
                    step[k] = float(opts[k])
                except ValueError:
                    pass
        if "optional" in opts:
            step["optional"] = True
        if steps and (step.get("text") or step.get("selector")):
            prev = steps[-1]
            # 同一个按钮被反复点，会写出「开价」「css:xx|开价」这样的重复行：合并掉，
            # 但把 css 兜底并到保留下来的那一步上
            if prev.get("text") and prev.get("text") == step.get("text"):
                if step.get("selector") and not prev.get("selector"):
                    prev["selector"] = step["selector"]
                continue
            if (not step.get("text") and prev.get("selector")
                    and prev.get("selector") == step.get("selector") and not prev.get("candidates")):
                continue
        steps.append(step)
    return steps
