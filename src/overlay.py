"""在抖音页面顶层叠一条拾音控制条，实现"同一个界面看页面 + 点按钮"。"""
import json

TPL = r"""
(function(){
  if (window.__syBarReady) { if (window.__syRefresh) window.__syRefresh(%(rules)s); return 'ok'; }
  window.__syBarReady = true;
  var rules = %(rules)s;

  var bar = document.createElement('div');
  bar.id = '__syBar';
  bar.setAttribute('data-sy', '1');
  var css = [
    'position:fixed','right:18px','bottom:22px','z-index:2147483647',
    'display:flex','align-items:center','gap:8px','padding:9px 12px',
    'border-radius:16px','background:rgba(16,19,26,.88)',
    '-webkit-backdrop-filter:blur(18px)','backdrop-filter:blur(18px)',
    'box-shadow:0 10px 30px rgba(0,0,0,.45),inset 0 1px 0 rgba(255,255,255,.08)',
    'border:1px solid rgba(255,255,255,.10)','font:500 13px/1 -apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif',
    'color:#e8edf6','user-select:none','font-family:-apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif'
  ].join(';');
  bar.style.cssText = css;

  var dot = document.createElement('span');
  dot.style.cssText = 'width:8px;height:8px;border-radius:50%;background:#25f4ee;box-shadow:0 0 10px #25f4ee;flex:none';
  bar.appendChild(dot);

  var logo = document.createElement('span');
  logo.textContent = '拾音';
  logo.style.cssText = 'font-weight:700;letter-spacing:.5px;color:#fff;margin-right:2px';
  bar.appendChild(logo);

  var wrap = document.createElement('span');
  wrap.id = '__syBtns';
  wrap.style.cssText = 'display:flex;gap:6px';
  bar.appendChild(wrap);

  var reset = document.createElement('span');
  reset.textContent = '—';
  reset.style.cssText = 'margin-left:4px;padding:5px 8px;border-radius:8px;cursor:pointer;color:#8b97ab;background:rgba(255,255,255,.06)';
  reset.onclick = function(){
    var b = document.getElementById('__syBar');
    bar.style.display = 'none';
    var mini = document.createElement('div');
    mini.id = '__syMini';
    mini.textContent = '拾音';
    mini.style.cssText = 'position:fixed;right:0;top:210px;z-index:2147483647;padding:12px 7px;border-radius:12px 0 0 12px;'
      + 'background:rgba(16,19,26,.9);color:#25f4ee;font:700 12px -apple-system,sans-serif;cursor:pointer;'
      + 'box-shadow:0 8px 20px rgba(0,0,0,.4)';
    mini.onclick = function(){ mini.remove(); bar.style.display = 'flex'; };
    document.body.appendChild(mini);
  };
  bar.appendChild(reset);

  function paint(list){
    wrap.innerHTML = '';
    (list||[]).forEach(function(it, i){
      var b = document.createElement('button');
      b.textContent = it.name;
      b.style.cssText = 'padding:6px 11px;border-radius:9px;border:1px solid rgba(255,255,255,.14);'
        + 'background:linear-gradient(180deg,rgba(255,255,255,.10),rgba(255,255,255,.04));'
        + 'color:#e8edf6;font-size:12.5px;font-weight:600;cursor:pointer;transition:all .15s';
      b.onmouseenter = function(){ b.style.background = 'rgba(37,244,238,.18)'; b.style.borderColor = 'rgba(37,244,238,.5)'; };
      b.onmouseleave = function(){ b.style.background = 'linear-gradient(180deg,rgba(255,255,255,.10),rgba(255,255,255,.04))'; b.style.borderColor = 'rgba(255,255,255,.14)'; };
      b.onclick = function(){
        window.__syCmd = {id: it.id, name: it.name, ts: Date.now()};
        var old = b.textContent;
        b.textContent = '已发送';
        b.style.background = 'rgba(37,244,238,.35)';
        setTimeout(function(){ b.textContent = old; b.style.background = 'linear-gradient(180deg,rgba(255,255,255,.10),rgba(255,255,255,.04))'; }, 900);
      };
      wrap.appendChild(b);
    });
  }
  window.__syRefresh = paint;
  window.__syResult = function(txt){
    dot.style.background = '#fe2c55';
    dot.style.boxShadow = '0 0 10px #fe2c55';
    setTimeout(function(){ dot.style.background = '#25f4ee'; dot.style.boxShadow = '0 0 10px #25f4ee'; }, 1200);
  };
  paint(rules);

  function mount(){
    if (!document.body) return setTimeout(mount, 300);
    document.body.appendChild(bar);
  }
  mount();
  return 'ok';
})()
"""


def build_js(rules):
    items = [
        {"id": r.get("id") or r.get("name"), "name": (r.get("name") or "?")[:5]}
        for r in (rules or [])
        if (r.get("action") or {}).get("type") in ("page_click", "click", "web_click")
    ]
    return TPL.replace("%(rules)s", json.dumps(items, ensure_ascii=False))


POLL_JS = (
    "(function(){var c=window.__syCmd;if(!c)return '';window.__syCmd=null;"
    "return JSON.stringify(c)})()"
)

FEEDBACK = "window.__syResult && window.__syResult(%s)"
