# 刷后验证：root / Zygisk Next / LSPosed 三项终态
# 用法: .\tools\verify_after_flash.ps1 [-Password 132195] [-WaitSec 240]
param(
    [string]$Password = "132195",
    [int]$WaitSec = 240
)
$ErrorActionPreference = 'Continue'
$root = "C:\Users\SURFACELAPTOP STUDIO\Desktop\NOTHING PHONE"
$adb  = "C:\Users\SURFACELAPTOP STUDIO\AppData\Local\Android\platform-tools\adb.exe"
if (-not (Test-Path $adb)) { $adb = Join-Path $root "platform-tools\adb.exe" }

function Say($m) { Write-Host ("[{0}] {1}" -f (Get-Date -f 'HH:mm:ss'), $m) }
function Sh($c) { (& $adb shell $c 2>&1) -join "`n" }

Say "等待设备上线…"
$end = (Get-Date).AddSeconds($WaitSec)
do {
    Start-Sleep -Seconds 5
    $dev = (& $adb devices 2>&1 | Select-String '\sdevice$')
} while (-not $dev -and (Get-Date) -lt $end)
if (-not $dev) { Say "ABORT: 设备 ${WaitSec}s 内没上线（可能 bootloop，走 fastboot 回滚）"; exit 1 }
Say "设备在线"

Say "等 boot_completed=1 …"
$end = (Get-Date).AddSeconds($WaitSec)
do {
    Start-Sleep -Seconds 5
    $bc = (Sh "getprop sys.boot_completed").Trim()
} while ($bc -ne "1" -and (Get-Date) -lt $end)
if ($bc -ne "1") { Say "ABORT: boot_completed 一直不是 1"; exit 1 }
Say "boot_completed=1，uname: $((Sh 'uname -r').Trim())"

# 解锁（FBE：不解锁 /data 不挂，很多检查会误判）
Say "解锁…"
Sh "input keyevent KEYCODE_WAKEUP" | Out-Null
Sh "input swipe 540 1900 540 700 250" | Out-Null
Start-Sleep -Seconds 1
Sh "input text $Password" | Out-Null
Sh "input keyevent KEYCODE_ENTER" | Out-Null
Start-Sleep -Seconds 3
$ustate = (Sh "dumpsys user | grep -m1 -E 'State:'").Trim()
Say "user: $ustate"

Say "===== 1) 触控 / 电量（ABI 健康）====="
$fts = (Sh "getevent -pl 2>/dev/null | grep -c fts_ts").Trim()
$bat = (Sh "dumpsys battery | grep level").Trim()
Say "fts_ts 设备数: $fts    $bat"

Say "===== 2) root ====="
Say "su -c id: $((Sh 'su -c id').Trim())"
Say "su -c 上下文: $((Sh 'su -c "cat /proc/self/attr/current"').Trim())"
Say "ksud 进程: $((Sh 'ps -A | grep -c ksud').Trim())"

Say "===== 3) Zygisk Next / LSPosed ====="
$zn = Sh "ps -A | grep -E 'zn-|zygisk|lspd'"
if ([string]::IsNullOrWhiteSpace($zn)) { Say "!! 没有 zn-/zygisk/lspd 进程" } else { Say $zn }

Say "LSPosed 模块目录（shell 视角，SELinux 允许才有输出）: $((Sh 'ls /data/adb/modules/zygisk_lsposed 2>&1 | head -5'))"

Say "打开 LSPosed 管理器…"
Sh "am start -n org.lsposed.manager/.ui.activity.MainActivity" | Out-Null
Start-Sleep -Seconds 5
Sh "uiautomator dump /sdcard/ls.xml >/dev/null 2>&1" | Out-Null
$xml = Sh "cat /sdcard/ls.xml"
$texts = [regex]::Matches($xml, '<node[^>]*text="([^"]*)"') | ForEach-Object { $_.Groups[1].Value } | Where-Object { $_ } | Select-Object -Unique
Say ("LSPosed 界面文本: " + (($texts | Select-Object -First 12) -join " | "))
if ($texts -match '已激活|Activated') { Say "✅ LSPosed 已激活" }
elseif ($texts -match '未安装|Not installed') { Say "❌ LSPosed 仍显示未安装" }
else { Say "? LSPosed 状态未识别（看上面文本）" }

Say "打开 SukiSU 管理器…"
Sh "am start -n com.sukisu.ultra/.ui.diqxrcincehActivityAlias" | Out-Null
Start-Sleep -Seconds 4
Sh "uiautomator dump /sdcard/ks.xml >/dev/null 2>&1" | Out-Null
$kx = Sh "cat /sdcard/ks.xml"
$kt = [regex]::Matches($kx, '<node[^>]*text="([^"]*)"') | ForEach-Object { $_.Groups[1].Value } | Where-Object { $_ } | Select-Object -Unique
Say ("SukiSU 界面文本: " + (($kt | Select-Object -First 16) -join " | "))

Say "===== 4) 内核 boot 链日志（需要 root）====="
Say (Sh "su -c `"dmesg | grep -iE 'KSU_BOOT54|read_proxy|read_iter_proxy|post-fs-data|on_post_fs_data' | tail -30`"")
Say "完成"
