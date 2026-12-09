# 拾音 · 本地语音指令助手

对着电脑说中文口令 → **本机离线识别** → 命中关键词 → **自动操作直播中控台**（点按钮、按快捷键、敲文字、执行命令、响提示）。
也可以完全不说话，用**蓝牙遥控器**或**USB 小键盘**的实体按键触发同一套动作。

识别全程在本机完成，音频不上传，不需要装浏览器扩展，不需要装 Python。

---

## 一、快速上手

> clone 下来第一次用，先按「四、运行（源码）」里的**模型准备**下模型（约 230 MB，只需一次），不下载的话程序起不来。

1. 双击 `启动拾音.command`（首次会自动建环境装依赖，约 2 分钟），或者命令行 `bash tools/run.sh`。
2. 程序默认**不弹自带窗口**，只跑后台服务，地址是 `http://127.0.0.1:53388/`。
   想看界面就双击 / 执行 `tools/open.sh`，它会用浏览器打开这个页面；服务已经在跑时不会重复起第二个进程。
3. 界面右上角点「**浏览器：未连接 · 点我启动**」，程序会用一个独立 Chrome 窗口打开抖音直播后台（调试端口 9222，账号登一次就记住）。
4. 在这个独立 Chrome 里打开直播中控台，左下角变成「浏览器：已连接」。
5. 点「开始监听」，对着麦克风说「预热」，程序会自动点「预热」，等二次确认弹窗出现后再点「去预热」。

> 规则里的点击步骤按行写：一行一步，下一步等上一步出现。多候选用 `|` 分隔，比如 `去预热|确定|确认`。

---

## 二、三种输入设备

界面顶部可在 **遥控器 / 键盘 / 小键盘** 之间切换，左右是按键卡片，中间是实物图。

- **遥控器**：小米蓝牙语音遥控器（RC003），方向、确定、返回、主页、语音键。
- **键盘**：F1–F12、数字、回车、Esc，按到哪个键哪个键高亮。
- **小键盘**：定制直播中控键盘（Homertech，USB HID，VID `0x276d` / PID `0xffe3`）。
  - 底部会实时显示「USB 已接入 · Homertech · N/M 键已学」，没插上会提示未接入。
  - 键位数量和键面文字都能改，删减按键后中间的实物图会跟着变化。
  - 实物图与左右卡片同步滚动，拖动对话区时不会单独错位。

每颗按键都可以绑一条规则：按键触发与语音触发共用同一套动作和冷却，不会连点两次。

### 遥控器直连

1. macOS 蓝牙设置里连上遥控器，打开拾音的「遥控器对接」。
2. 提示无法读取蓝牙 HID 时，点「授权输入监控」，授权后重开程序。
3. 给实体按钮选规则，开启监听即可。

程序会**独占**这台遥控器：按键事件只进拾音，不再漏进系统，所以不会出现「光标自己跳格、浏览器自己开标签」。
方向键、确定、返回由程序转成电脑按键，系统里照常能用（指哪打哪）。
同一个键 250ms 内只认一次，遥控器偶尔自己连发也不会把动作刷爆。

### 遥控器语音：只在使用时开

界面右上角的「语音 · 关」这个按钮就是开关，点一下才启动 SayAll（`RemoteMic`），再点一下退出。
不点它，SayAll 就不会在后台跑，也就不会一直抢蓝牙、不会反复弹窗，更不会出现「在系统设置里忽略之后又自己连回来」。
用完记得关掉——它开着的时候会一直占着这台遥控器。

语音键（按住说话）：按下开始收音、松手出字。这条要求音频真的进了虚拟声卡——
遥控器语音走 BLE 上的 ATVV 协议，需要 SayAll 之类的工具把声音灌进 `MiRemoteV 2ch`，
然后在「输入设备」里选它。单纯按 HID 只能拿到「按下 / 松开」，拿不到音频。

---

## 三、能做什么

- **实时字幕**：说一句出一句，带识别耗时与语音时长；命中词黄色高亮，右上角标记。
- **独立字幕小窗**：无底色、无投影、绿字、置顶、可拖，命中关键词转蓝，适合直播时叠在屏幕上。
- **一句话多口令**：一句「开始抽奖，把一号链接上一下」按顺序触发多条规则。
- **规则全可编辑**：关键词、动作、冷却、绑定按键、启停，改完即时生效，存成 JSON 可手改。
- **动作类型**：页面点击（支持多步、多候选、等待出现）、快捷键、输入文字、执行命令、提示音。
- **声音来源可选**：内建麦克风，或任意输入设备；Windows 支持系统声音回环。
- **自带排错**：默认设备是没信号的虚拟声卡时会主动提示换设备；端口被占用、多实例、权限缺失都有明确提示。

---

## 四、运行（源码）

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python src/app.py          # 正常模式（自带窗口）
bash tools/run.sh                     # 无界面模式，只跑服务
bash tools/open.sh                    # 打开浏览器界面（服务没跑时会先起来）
```

### 模型准备（首次运行必做，约 230 MB）

语音识别模型有 228 MB，超过 Git 仓库单文件限制，所以**不进仓库**，clone 下来要自己下一次（全部来自 sherpa-onnx 官方发布页，纯本地推理，不外传音频）：

```bash
cd /Users/Fred/shiyin                 # 项目根目录
mkdir -p models/sense-voice models/vad

# 1) SenseVoice 识别模型（中/英/日/韩/粤，离线）—— 包约 1 GB，解压后只取 int8 精度的两个文件
curl -L -O https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17.tar.bz2
tar -xjf sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17.tar.bz2
cp sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/model.int8.onnx models/sense-voice/
cp sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/tokens.txt models/sense-voice/
rm -rf sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17 sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17.tar.bz2

# 2) 静音检测（VAD），约 340 KB
curl -L -o models/vad/silero_vad.onnx \
  https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx
```

下完确认三个文件在位：

```bash
ls -lh models/sense-voice/model.int8.onnx models/sense-voice/tokens.txt models/vad/silero_vad.onnx
```

正常情况下大小是 228M / 312K / 340K 左右。国内直连 GitHub 可能很慢，先挂代理再下。

### 打包

```bash
pyinstaller build/shiyin.spec --noconfirm
```

产物在 `dist/拾音/`，整目录拷走即可，双击 `拾音.app` / `拾音.exe`。

---

## 五、目录

| 路径 | 说明 |
| --- | --- |
| `src/app.py` | 主程序：采集、识别、规则、动作、窗口、全部 API |
| `src/audio.py` | 麦克风采集、设备枚举与分类、Windows 系统回环 |
| `src/engine.py` | Silero VAD 断句 + SenseVoice 离线识别 |
| `src/rules.py` | 关键词归一化、冷却、同句去重、一句多口令 |
| `src/actions.py` | 页面点击 / 快捷键 / 文字 / 命令 / 提示音 |
| `src/keys.py` | 全局按键监听、数字小键盘键码表 |
| `src/remote_hid.py` | 蓝牙遥控器按键接收（启动 `tools/remote-hid`） |
| `src/usbdev.py` | USB 小键盘接入检测（VID/PID + 名称兜底） |
| `src/browser.py` | 用调试端口启动 / 复用独立 Chrome |
| `src/embedded.py` | 界面里的抖音后台窗口 |
| `src/overlay.py` | 页面内悬浮字幕注入 |
| `src/subwin.py` | 独立置顶字幕小窗 |
| `src/ime.py` / `src/typein.py` | 输入法选择、往输入框打字 |
| `src/llm.py` | 可选的大模型润色 / 纠错 |
| `src/review.py` | 直播复盘数据 |
| `src/server.py` | 本地 HTTP + SSE，给界面推事件 |
| `src/config.py` | 配置与规则读写 |
| `src/voicegate.py` | 遥控器虚拟声卡自动切源（预留，未启用） |
| `ui/index.html` | 全部主界面（单文件，无外部依赖） |
| `ui/sub.html` | 字幕小窗 |
| `ui/review.html` / `review.js` | 复盘页 |
| `tools/remote-hid` | 遥控器 HID 接收器（Swift 编译产物） |
| `tools/btctl` | 蓝牙扫描 / 配对 / 连接 |
| `tools/run.sh` | 无界面启动 |
| `tools/open.sh` | 打开界面 |
| `extension/` | 可选 Chrome 扩展（注入后台页面） |
| `models/` | SenseVoice int8 + Silero VAD（**不在仓库内**，按「四、模型准备」自行下载） |
| `build/` | PyInstaller 配置与自检脚本 |

Swift 工具重新编译：

```bash
xcrun swiftc -O tools/remote-hid.swift -o tools/remote-hid
xcrun swiftc -O tools/btctl.swift -o tools/btctl
```

---

## 六、规则格式

```json
{
  "rules": [
    {
      "id": "r1",
      "name": "开价",
      "phrases": ["开价", "开拍卖", "开拍"],
      "keys": ["f7"],
      "match": "contains",
      "cooldown": 2.0,
      "enabled": true,
      "action": { "type": "page_click", "value": "开价" }
    }
  ]
}
```

- `phrases`：任一说中即触发；匹配忽略标点空格，长词优先。
- `keys`：绑定的实体按键（`f7`、`up`、`ok` 等），按一下等同说一遍。
- `action.type`：`page_click`（页面点击，`value` 一行一步、`|` 多候选）、`hotkey`、`text`、`command`、`beep`。
- `cooldown`：同条规则两次触发的最小间隔（秒）；同一句话 4 秒内不重复处理。

---

## 七、配置与日志

- macOS：`~/Library/Application Support/Shiyin/config.json`
- Windows：`%APPDATA%\Shiyin\config.json`
- 日志：同目录 `app.log`（行为记录）、项目根 `launch.log`（启动与崩溃回溯）

常用字段：`input_device`（声卡序号）、`source`（`mic` / `loopback`）、`ime`、`port`、
`ui.key_device`（`remote`/`keyboard`/`keypad`）、`ui.pad_slots`（小键盘键数）、
`ui.keypad_vid` / `ui.keypad_pid`（小键盘识别）、`ui.sub_color`、`ui.sub_size`。

---

## 八、常见问题

- **界面反复弹出来**：说明后台在崩溃重启。程序默认无界面（`SHIYIN_HEADLESS=1`）不会再弹；
  用 `tools/open.sh` 手动打开，服务已在跑时不会重复启动。
- **报「端口被占用」**：已经有实例在跑，先 `ps -eo pid,args | grep src/app.py` 确认，
  多开时 `pkill -9 -f "tools/run.sh"; pkill -9 -f "src/app.py"` 清干净再启一个。
- **遥控器按键没反应**：先看「遥控器对接」是否显示已连接；没权限点「授权输入监控」；
  被 SayAll 之类的程序占着时会退回共享模式，日志里会有提示。
- **说口令有字但没动作**：看「浏览器」是否已连接，且后台是在拾音启动的那个 Chrome 里打开的。
- **字幕窗不打字**：检查辅助功能权限；输入法要在界面里选定。
- **自带窗口打不开 / 一开就退**：这是 pywebview 与 HID 独占的老冲突，用无界面模式 + 浏览器界面最稳。

## 九、已知限制

- 识别是整句离线识别（VAD 断句后出字），有 0.3–1 秒等待，不是逐字流式。
- Windows 系统声音回环依赖 `pyaudiowpatch`，只在 Windows 生效。
- 首次启动加载模型约 0.5–2 秒（Apple 芯片实测 0.6 秒）。
- macOS 模拟按键、往输入框打字需要「辅助功能」授权；读遥控器需要「输入监控」授权。
- 遥控器语音键的音频依赖虚拟声卡推流，纯 HID 只能拿到按下 / 松开。
