# Quest USB 隧道：用 adb reverse 把 PC 的端口映射到头显的 localhost
#
# 好处：
#   * 完全绕开 Wi-Fi / 防火墙 / 自签证书
#   * Chromium 把 http://localhost 当作「可信来源」，无需任何证书告警，
#     isSecureContext = true，WebXR 可以正常使用
#
# 前置（只需做一次）：
#   1. 头显开启开发者模式（Meta Horizon App → 设置 → 开发者模式）
#   2. USB 连电脑，头显里弹出「允许 USB 调试？」→ 允许
#
# 用法：  pwsh -File start_tunnel.ps1

$ErrorActionPreference = 'Stop'
$adb = 'E:\project\tools\platform-tools\adb.exe'

if (-not (Test-Path $adb)) {
    Write-Host "找不到 adb: $adb" -ForegroundColor Red
    exit 1
}

Write-Host "== 1. 检查设备 ==" -ForegroundColor Cyan
& $adb devices -l
$devices = (& $adb devices) | Select-Object -Skip 1 | Where-Object { $_ -match '\tdevice$' }
if (-not $devices) {
    Write-Host @"

没有检测到已授权设备。请检查：
  * USB 线是否连着（数据线，不是纯充电线）
  * 头显里是否点了「允许 USB 调试」
  * 开发者模式是否已开启
  * Windows 是否弹过驱动提示（首次接入）
如果头显显示「unauthorized」，在头显里确认授权即可。
"@ -ForegroundColor Yellow
    exit 2
}

Write-Host "`n== 2. 建立反向隧道 ==" -ForegroundColor Cyan
foreach ($port in 8443, 8080, 39535) {
    & $adb reverse "tcp:$port" "tcp:$port" | Out-Null
}
& $adb reverse --list

Write-Host @"

== 3. 在 Quest 浏览器里打开 ==

  https://localhost:8443/     <- 正式（TLS，但 localhost 免告警）
  http://localhost:8080/      <- 诊断（明文）

推荐先用 https://localhost:8443/

注意：拔掉 USB 或 adb 断开后隧道失效，需要重新执行本脚本。
"@ -ForegroundColor Green
