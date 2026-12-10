# 拾音 Windows 打包脚本：在华为本上执行一次，产出 dist\拾音\拾音.exe
# 用法（PowerShell，在项目根目录）：
#   powershell -ExecutionPolicy Bypass -File tools\build_windows.ps1

$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)

Write-Host "== 1/4 检查 Python"
$py = "py -3.12"
try { Invoke-Expression "$py --version" | Out-Null } catch { $py = "python" }
Invoke-Expression "$py --version"

Write-Host "== 2/4 创建虚拟环境并安装依赖"
if (-not (Test-Path ".venv\Scripts\python.exe")) {
    Invoke-Expression "$py -m venv .venv"
}
& ".\.venv\Scripts\python.exe" -m pip install --upgrade pip -q
& ".\.venv\Scripts\pip.exe" install -q sherpa-onnx sounddevice numpy pywebview pyaudiowpatch pyinstaller

Write-Host "== 3/4 打包"
& ".\.venv\Scripts\pyinstaller.exe" --noconfirm build\shiyin.spec

Write-Host "== 4/4 生成桌面快捷方式"
$exe = Join-Path (Get-Location) "dist\拾音\拾音.exe"
if (-not (Test-Path $exe)) { throw "没有生成 exe，见上面打包日志" }
$desk = [Environment]::GetFolderPath("Desktop")
$lnk = Join-Path $desk "拾音.lnk"
$ws = New-Object -ComObject WScript.Shell
$s = $ws.CreateShortcut($lnk)
$s.TargetPath = $exe
$s.WorkingDirectory = (Split-Path -Parent $exe)
$s.IconLocation = $exe
$s.Description = "拾音 · 本地语音指令"
$s.Save()
Write-Host "完成：$lnk"
