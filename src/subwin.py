"""独立的实时字幕小窗：不属于主界面、不属于浏览器页面，一直浮在直播画面上。

- 无边框、透明底、置顶，可以直接拖动
- 字默认绿色，命中关键词整句转蓝（配色可在主界面「Aa」里改）
- 和页面内的插件字幕是两套独立显示，互不影响
"""
_win = None
_visible = False


def bind(win):
    global _win
    _win = win


def available():
    return _win is not None


def show():
    global _visible
    if _win is None:
        return {"ok": False, "error": "字幕窗口还没创建"}
    try:
        _win.show()
        _visible = True
        return {"ok": True, "visible": True}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def hide():
    global _visible
    if _win is None:
        return {"ok": False, "error": "字幕窗口还没创建"}
    try:
        _win.hide()
        _visible = False
        return {"ok": True, "visible": False}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def toggle(on=None):
    want = (not _visible) if on is None else bool(on)
    return show() if want else hide()


def info():
    return {"created": _win is not None, "visible": _visible}
