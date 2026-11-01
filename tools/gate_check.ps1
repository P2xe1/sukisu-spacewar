# 离线 ABI 闸门：给定一个内核 Image（和可选的 .config）判断它能不能刷进 spacewar。
# 判据来自 2026-11-01 的真实事故（run 41257959455）：
#   1) release 必须逐字节等于 stock 的 5.4.302-qgki-g2d57aeab5000（带 -dirty 会让 /vendor_dlkm 全模块拒载）
#   2) CFI 符号必须在（stock 的 .ko 都是 CFI 编译的）
#   3) .config 关键项必须与 stock 同档，且不得开 MODULE_SIG / MODULE_FORCE_LOAD / LTO_NONE
#
# 用法：
#   .\tools\gate_check.ps1 -Image .\kernel_out\Image-sukisu-spacewar\arch\arm64\boot\Image -Config .\kernel_out\.config
#   .\tools\gate_check.ps1 -Image .\diag\stock_kernel.bin -Config .\diag\stock_config.txt   # 反例对照
#   退出码 0 = 可刷；1 = 有阻断项
param(
    [Parameter(Mandatory = $true)][string]$Image,
    [string]$Config,
    [string]$ExpectedRelease = '5.4.302-qgki-g2d57aeab5000'
)

$fail = New-Object System.Collections.Generic.List[string]
$warn = New-Object System.Collections.Generic.List[string]

if (-not (Test-Path $Image)) { Write-Error "Image 不存在: $Image"; exit 1 }
$bytes = [IO.File]::ReadAllBytes((Resolve-Path $Image))
$text = [Text.Encoding]::ASCII.GetString($bytes)
Write-Host ("Image : {0}  ({1:N1} MB)" -f (Resolve-Path $Image), ($bytes.Length / 1MB))

# ---- 1) release 精确等值 ----
$rels = [regex]::Matches($text, '5\.4\.302-qgki[A-Za-z0-9._\-]*') |
        ForEach-Object { $_.Value } | Sort-Object -Unique
Write-Host ("release 串: {0}" -f (($rels | ForEach-Object { if ($_ -eq $ExpectedRelease) { "$_(OK)" } else { "$_(BAD)" } }) -join '  |  '))
if ($rels -contains $ExpectedRelease) { Write-Host "  [PASS] release == $ExpectedRelease" }
else { $fail.Add("Image 里没有精确的 $ExpectedRelease") }
foreach ($r in $rels) {
    if ($r -ne $ExpectedRelease) { $fail.Add("release 串异常: '$r'  -> stock vendor .ko 会以 -ENOEXEC 拒载") }
}

# ---- 2) CFI ----
foreach ($sym in '__cfi_check', '__cfi_slowpath', 'cfi_check_fail') {
    if ($text.IndexOf($sym) -ge 0) { Write-Host "  [PASS] 存在 $sym" }
    else { $fail.Add("缺 $sym：CFI 被关（多半是 -e LTO_NONE），CFI 编译的 stock .ko 无法加载") }
}

# ---- 3) 可选 .config ----
if ($Config) {
    if (-not (Test-Path $Config)) { $fail.Add(".config 不存在: $Config") }
    else {
        $cfg = Get-Content $Config -Raw
        $must = @(
            'CONFIG_LTO_CLANG=y', 'CONFIG_CFI_CLANG=y', 'CONFIG_SHADOW_CALL_STACK=y',
            'CONFIG_MODVERSIONS=y', 'CONFIG_TOUCHSCREEN_FTS=m', 'CONFIG_QTI_BATTERY_CHARGER=y'
        )
        foreach ($kv in $must) {
            if ($cfg -match ("(?m)^" + [regex]::Escape($kv) + "$")) { Write-Host "  [PASS] $kv" }
            else { $fail.Add(".config 缺 $kv") }
        }
        foreach ($kv in 'CONFIG_LTO_NONE=y', 'CONFIG_MODULE_SIG=y', 'CONFIG_MODULE_FORCE_LOAD=y') {
            if ($cfg -match ("(?m)^" + [regex]::Escape($kv) + "$")) { $fail.Add(".config 出现 $kv") }
            else { Write-Host "  [PASS] 未出现 $kv" }
        }
    }
} else {
    $warn.Add("未提供 -Config：只校验了 release 与 CFI")
}

Write-Host ''
if ($warn.Count) { $warn | ForEach-Object { Write-Host "WARN: $_" -ForegroundColor Yellow } }
if ($fail.Count) {
    Write-Host "==== 不可刷（$($fail.Count) 项阻断）====" -ForegroundColor Red
    $fail | ForEach-Object { Write-Host "  x $_" -ForegroundColor Red }
    exit 1
}
Write-Host "==== 全项通过：可以刷 ====" -ForegroundColor Green
exit 0
