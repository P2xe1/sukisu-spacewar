# SUSFS 验收：内核侧是否真的通（reboot ABI 分派是否工作）
# 用法: .\tools\verify_susfs.ps1 [-SpoofTest]
param(
    [switch]$SpoofTest = $true
)
$ErrorActionPreference = 'Continue'
$root = "C:\Users\SURFACELAPTOP STUDIO\Desktop\NOTHING PHONE"
$adb = "C:\Users\SURFACELAPTOP STUDIO\AppData\Local\Android\platform-tools\adb.exe"
if (-not (Test-Path $adb)) { $adb = Join-Path $root "platform-tools\adb.exe" }

function Say($m) { Write-Host ("[{0}] {1}" -f (Get-Date -f 'HH:mm:ss'), $m) }
function Su($c)  { ((& $adb shell "su -c '$c'" 2>&1) -join "`n").Trim() }

Say "uname: $(Su 'uname -r')"
Say "boot: $((& $adb shell getprop sys.boot_completed 2>&1) -join '')"
Say "su 域: $(Su 'cat /proc/self/attr/current')"

Say "===== 1) 四个只读查询（走 reboot(0xDEADBEEF,0xFAFAFAFA) 分派）====="
Say "status        : $(Su '/data/adb/ksud susfs status')"
Say "version       : $(Su '/data/adb/ksud susfs version')"
Say "implementation: $(Su '/data/adb/ksud susfs implementation')"
Say "variant       : $(Su '/data/adb/ksud susfs variant')"
Say "features      : $(Su '/data/adb/ksud susfs features')"

Say "===== 2) 内核日志里应有分派器打点 ====="
Say (Su 'dmesg | grep -iE "susfs|KSU_SUSFS" | tail -20')

if ($SpoofTest) {
    Say "===== 3) 写命令端到端验证：set-uname ====="
    $before = (& $adb shell 'uname -r' 2>&1) -join ''
    Say "改之前 uname -r: $($before.Trim())"
    Say (Su '/data/adb/ksud susfs set-uname "4.19.157-SUSFS-TEST" "KSU-SUSFS-TEST"')
    Start-Sleep -Seconds 1
    $after = (& $adb shell 'uname -r' 2>&1) -join ''
    Say "改之后 uname -r: $($after.Trim())  （非 root 进程也生效 = spoof_uname 命中）"
    if ($after.Trim() -like "*SUSFS-TEST*") { Say "✅ set-uname 端到端通过" } else { Say "❌ set-uname 没生效（看上面 dmesg）" }
    Say "恢复：$(Su "/data/adb/ksud susfs set-uname $($before.Trim()) stock")"

    Say "===== 4) 写命令端到端验证：add-sus-path ====="
    $testFile = "/data/local/tmp/susfs_hide_test"
    Su "touch $testFile && chmod 644 $testFile"
    $res = Su "/data/adb/ksud susfs add-sus-path $testFile"
    Say "add-sus-path 结果: $res"
    $lsRoot = Su "ls -l $testFile 2>&1"
    Say "root 视图: $lsRoot"
    Su "rm -f $testFile"
}

Say "===== 5) boot 链与模块健康（Zygisk Next / LSPosed）====="
Say (Su 'ls -l /data/adb/ksu/log/dmesg.log /data/adb/ksu/log/znctx 2>&1')
$znlsp = ((& $adb shell 'ps -A | grep -E "zn-|lspd" | wc -l' 2>&1) -join '').Trim()
Say "$znlsp 个 zn-/lspd 进程"
if ([int]$znlsp -ge 2) {
    Say "✅ Zygisk Next 与 LSPosed 活跃正常"
} else {
    Say "⚠️ zn-/lspd 进程少于 2，请检查模块运行状态"
}
Say "完成"
