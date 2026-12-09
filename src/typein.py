"""把识别到的一整句文字送进当前焦点输入框（豆包输入法 / 微信输入法 / 任何 App）。

做法是「写剪贴板 + 模拟 ⌘V」，而不是 CGEvent 逐字注入：
- 输入法（尤其带候选框的中文输入法）对 Unicode 注入的接受度不稳定，
  走系统粘贴等于人工按了一次 ⌘V，任何输入框都认。
- 不需要知道焦点在哪，也不改用户的键盘布局。
"""
import subprocess
import time

try:
    import ime as ime_mod
except Exception:  # pragma: no cover
    ime_mod = None

try:
    import Quartz
except Exception:  # pragma: no cover
    Quartz = None

V_KEYCODE = 9  # macOS 的 V

# 不同输入法吃字速度不一样：微信输入法候选框起得慢，豆包会先抢焦点再落字
IME_TARGETS = {
    "auto": ("当前输入框", 0.05, 0.35),
    "doubao": ("豆包输入法", 0.10, 0.45),
    "wechat": ("微信输入法", 0.14, 0.55),
    "pinyin": ("系统拼音", 0.05, 0.35),
}


def _paste_shortcut():
    """模拟一次 ⌘V。"""
    if Quartz is None:
        return False
    src = Quartz.CGEventSourceCreate(Quartz.kCGEventSourceStateHIDSystemState)
    for down in (True, False):
        ev = Quartz.CGEventCreateKeyboardEvent(src, V_KEYCODE, down)
        Quartz.CGEventSetFlags(ev, Quartz.kCGEventFlagMaskCommand)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)
        time.sleep(0.02)
    return True


def _set_clipboard(text: str):
    try:
        subprocess.run(["pbcopy"], input=text.encode("utf-8"), timeout=5, check=True)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def type_text(text: str, restore_clipboard: bool = True, ime: str = "auto", ime_id: str = ""):
    """把 text 粘贴进当前焦点处。

    ime_id 是系统输入源 ID（例如微信输入法 com.tencent.inputmethod.wetype.pinyin）：
    传了就真的先把当前输入法切成它，再粘贴，这样落字的候选框、联想都是这款输入法自己的。
    返回 {ok, method, target, ime, switched?, error?}
    """
    text = (text or "").strip()
    target, settle, hold = IME_TARGETS.get(str(ime or "auto"), IME_TARGETS["auto"])
    switched = None
    if ime_id and ime_mod is not None:
        try:
            res = ime_mod.select_ime(ime_id)
            switched = res.get("name")
            target = switched or target
            settle = max(settle, 0.12)   # 刚切过去，输入法要重新接管候选框
        except Exception as e:
            return {"ok": False, "error": f"切换输入法失败：{e}"}
    if not text:
        return {"ok": False, "error": "没有内容可发"}
    if Quartz is None:
        return {"ok": False, "error": "缺少 pyobjc（Quartz）"}
    old = ""
    if restore_clipboard:
        try:
            old = subprocess.run(["pbpaste"], capture_output=True, text=True,
                                 timeout=5).stdout or ""
        except (OSError, subprocess.SubprocessError):
            old = ""
    if not _set_clipboard(text):
        return {"ok": False, "error": "写剪贴板失败"}
    time.sleep(settle)   # 给输入法一点时间接管焦点，避免第一条候选被吃掉
    if not _paste_shortcut():
        return {"ok": False, "error": "模拟粘贴失败（检查「辅助功能」权限）"}
    if restore_clipboard and old:
        # 稍等一下再还原，避免粘贴还没读走剪贴板
        def _restore():
            time.sleep(hold)
            try:
                subprocess.run(["pbcopy"], input=old.encode("utf-8"), timeout=5)
            except (OSError, subprocess.SubprocessError):
                pass
        import threading
        threading.Thread(target=_restore, daemon=True).start()
    out = {"ok": True, "method": "clipboard+cmdV", "target": target, "ime": str(ime or "auto")}
    if switched:
        out["switched"] = switched
    return out
