"""内嵌浏览器：在拾音自己的窗口里打开抖音后台。

好处：
- 登录态存在拾音自己的容器里，登录一次就绑定账号，不用管外部 Chrome
- 只有一个页面，不存在"点在别的标签页上"
- 点击在页面内部派发完整鼠标事件序列（pointer/mouse/click），React 能接住
"""
import json
import time

_win = None
LOGIN_URL = "https://buyin.jinritemai.com/mpa/account/login?log_out=1&type=2"
HOME_URL = "https://buyin.jinritemai.com/dashboard/live/control"


def bind(win):
    global _win
    _win = win


def available():
    return _win is not None


def show(url: str = "", reload: bool = False):
    """显示内嵌浏览器窗口，可选跳转地址。"""
    if _win is None:
        return {"ok": False, "error": "内嵌浏览器未创建"}
    try:
        if url:
            _win.load_url(url)
        elif reload:
            _win.load_url(HOME_URL)
        _win.show()
        try:
            _win.restore()
        except Exception:
            pass
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "error": str(e)[:120]}


def hide():
    if _win is None:
        return {"ok": False}
    try:
        _win.hide()
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "error": str(e)[:120]}


def _eval(js: str):
    if _win is None:
        raise RuntimeError("内嵌浏览器未创建")
    raw = _win.evaluate_js(js)
    if raw is None:
        return {}
    if isinstance(raw, dict):
        return raw
    try:
        return json.loads(str(raw))
    except Exception:
        return {"ok": False, "raw": str(raw)[:120]}


def info():
    if _win is None:
        return {"open": False, "ready": False}
    try:
        r = _eval("JSON.stringify({t:document.title||'',u:location.href||''})")
        return {"open": True, "ready": True, "title": r.get("t", ""), "url": r.get("u", "")}
    except Exception as e:
        return {"open": True, "ready": False, "error": str(e)[:80]}


_FIND_JS = """
(function(){
  var texts = %(texts)s, sel = %(sel)s;
  var el = null;
  if (sel) {
    try { el = document.querySelector(sel); } catch(e){}
  } else {
    var all = document.querySelectorAll('body *');
    for (var i=0;i<all.length;i++){
      var n = all[i];
      var t = (n.innerText || '').trim();
      if (!t || t.length > 24) continue;
      if (texts.indexOf(t) < 0) continue;
      var b = n.getBoundingClientRect();
      if (b.width < 2 || b.height < 2) continue;
      var st = window.getComputedStyle(n);
      if (st.visibility === 'hidden' || st.display === 'none' || st.opacity === '0') continue;
      el = n; break;
    }
  }
  if (!el) { window.__sy = null; return JSON.stringify({ok:false}); }
  window.__sy = el;
  var r = el.getBoundingClientRect();
  return JSON.stringify({ok:true, label:(el.innerText||'').trim().slice(0,20),
                         x:Math.round(r.left+r.width/2), y:Math.round(r.top+r.height/2),
                         tag:el.tagName});
})()
"""

_HOVER_JS = """
(function(){
  var el = window.__sy; if(!el) return 0;
  var b = el.getBoundingClientRect();
  var o = {bubbles:true, cancelable:true, view:window,
           clientX:b.left+b.width/2, clientY:b.top+b.height/2};
  ['pointerover','pointerenter','mouseover','mouseenter','mousemove'].forEach(function(t){
    var C = (t.indexOf('pointer')===0 && window.PointerEvent) ? PointerEvent : MouseEvent;
    el.dispatchEvent(new C(t,o));
  });
  return 1;
})()
"""

_CLICK_JS = """
(function(){
  var el = window.__sy; if(!el) return 0;
  var b = el.getBoundingClientRect();
  var o = {bubbles:true, cancelable:true, view:window,
           clientX:b.left+b.width/2, clientY:b.top+b.height/2,
           button:0, buttons:1};
  ['pointerdown','mousedown','pointerup','mouseup'].forEach(function(t){
    var C = (t.indexOf('pointer')===0 && window.PointerEvent) ? PointerEvent : MouseEvent;
    el.dispatchEvent(new C(t,o));
  });
  el.dispatchEvent(new MouseEvent('click', {bubbles:true, cancelable:true, view:window,
    clientX:b.left+b.width/2, clientY:b.top+b.height/2, button:0, buttons:0}));
  return 1;
})()
"""


def find(texts, selector: str = "", timeout: float = 8.0):
    """在页面里等一个按钮出现。"""
    if _win is None:
        return {"ok": False, "error": "内嵌浏览器未打开"}
    js = _FIND_JS % {
        "texts": json.dumps(list(texts or []), ensure_ascii=False),
        "sel": json.dumps(selector or "", ensure_ascii=False),
    }
    end = time.time() + max(0.5, timeout)
    last = {}
    while time.time() < end:
        try:
            r = _eval(js)
        except Exception as e:
            return {"ok": False, "error": str(e)[:80]}
        if r.get("ok"):
            return r
        last = r
        time.sleep(0.3)
    return {"ok": False, "error": "not-found", "last": last}


def click(texts=None, selector: str = "", timeout: float = 8.0, hover_first: bool = True):
    """找到按钮并派发完整点击事件。"""
    r = find(texts, selector, timeout)
    if not r.get("ok"):
        return r
    try:
        if hover_first:
            _win.evaluate_js(_HOVER_JS)
            time.sleep(0.22)
        _win.evaluate_js(_CLICK_JS)
        return {"ok": True, "label": r.get("label"), "how": "embedded"}
    except Exception as e:
        return {"ok": False, "error": str(e)[:80], "label": r.get("label")}


def run_steps(steps, log=None):
    """执行多步点击，返回可读结果。steps 结构同 browser.parse_steps。"""
    notes = []
    for i, st in enumerate(steps, 1):
        texts = st.get("candidates") or ([st["text"]] if st.get("text") else [])
        selector = st.get("selector") or ""
        wait = float(st.get("wait") or 8.0)
        after = float(st.get("after") or 0.0)
        want = st.get("text") or selector
        r = click(texts, selector, wait)
        if not r.get("ok"):
            if st.get("optional"):
                notes.append(f"{i}.{want}(跳过)")
                continue
            raise RuntimeError(f"第 {i} 步「{want}」失败：{r.get('error')}")
        notes.append(f"{i}.{r.get('label') or want}")
        if log:
            log(f"内嵌浏览器点击「{r.get('label') or want}」")
        if after:
            time.sleep(after)
    return " → ".join(notes)


def goto(url: str):
    if _win is None:
        return {"ok": False, "error": "内嵌浏览器未创建"}
    try:
        _win.load_url(url)
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "error": str(e)[:120]}

STATS_JS = r"""
(function(){
  var out={live:{},links:{}};
  var t=document.body?document.body.innerText:'';
  function num(m){ if(!m) return null; var v=parseFloat(String(m).replace(/[¥￥,\s]/g,'')); return isNaN(v)?null:v; }
  var gmv=t.match(/累计成交金额[^0-9¥￥]{0,10}[¥￥]?\s*([\d,]+(?:\.\d+)?)/);
  var cnt=t.match(/成交件数[^0-9]{0,8}([\d,]+)/);
  var onl=t.match(/在线人数[^0-9]{0,8}([\d,]+)/);
  if(gmv){ out.live.gmv_fen=Math.round(num(gmv[1])*100); }
  if(cnt){ out.live.items=Math.round(num(cnt[1])); }
  if(onl){ out.live.online=Math.round(num(onl[1])); }
  var rows=[].slice.call(document.querySelectorAll('[class*="goodsItem-"]'))
    .filter(function(el){ return el.getBoundingClientRect().height>80; });
  rows.forEach(function(row,i){
    var txt=row.innerText||'';
    var pm=txt.match(/[¥￥]\s*([\d,]+\.?\d*)/);
    var no=row.getAttribute('data-link-number')||String(i+1);
    var hasOpen=/开价/.test(txt), hasReprice=/改价/.test(txt);
    if(!no||out.links[no]) return;
    out.links[no]={no:String(no), price:pm?num(pm[1]):null,
      opened: hasReprice&&!hasOpen,
      on: !/下架|已失效/.test(txt)};
  });
  return JSON.stringify(out);
})()
"""

