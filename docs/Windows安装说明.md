# 拾音 · Windows 版安装说明

## 一、最简单的用法（源码版）

1. 安装 Python 3.10 以上版本：https://www.python.org/downloads/windows/ ，安装时勾选 **Add python.exe to PATH**。
2. 把整个 `拾音` 文件夹解压出来（路径里最好别有空格）。
3. 双击 **启动拾音.bat**。首次会自动创建虚拟环境并装依赖（联网，约 1~3 分钟），装完自动打开界面。
4. 以后每次双击 `启动拾音.bat` 即可。

## 二、打包成 exe（可选，双击就能开）

在项目根目录打开 PowerShell，执行：

```powershell
powershell -ExecutionPolicy Bypass -File tools\build_windows.ps1
```

脚本会装依赖、用 PyInstaller 打包，产出 `dist\拾音\拾音.exe`，并在桌面创建「拾音」快捷方式。之后可以把 `dist\拾音` 整个文件夹拷到别的 Windows 电脑直接用。

## 三、系统要求

- Windows 10 / 11（64 位）
- WebView2 运行时：Win11 自带；Win10 若打不开界面，装一下 https://developer.microsoft.com/microsoft-edge/webview2/
- 第一次打开麦克风时，Windows 会问是否允许，点允许

## 四、Windows 和 macOS 版的差别

| 项目 | macOS | Windows |
| --- | --- | --- |
| 全局按键监听 | 需在「辅助功能」里授权 | 不需要授权，直接可用 |
| 小米遥控器语音键 | 走 IOKit 设备级监听 | 作为键盘事件进来，由通用钩子接住 |
| SayAll 联动 | 有「打开 SayAll」入口 | 无（该入口仅 macOS） |
| 窗口并排 | 用 NSScreen 取可用区域 | 用工作区 API，效果一致 |
| 实时字幕小窗 | 透明背景 | 半透明深色背景（Win 端不支持真透明） |

## 五、出问题了怎么查

日志在 `%APPDATA%\Shiyin\` 目录下，配置是 `config.json`，可直接文本编辑。
