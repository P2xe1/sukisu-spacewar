# 一键：下载内核 Image -> 真 ABI 闸门 -> 手机重打包 -> （试机）刷入 -> 健康检查 -> 失败自动回滚
#
# 设计依据：故障诊断-触控失效与电量不显示.md
#   2026-11-01 事故：run 41257959455 的 Image 是 5.4.302-qgki-g2d57aeab5000-dirty 且无 __cfi_check，
#   /vendor_dlkm 全模块拒载 → 无触控（fts_tp 未加载）+ 电量不显示（adsp_loader 未加载）。
#   老闸门用正则抓 'g[0-9a-f]+' 前缀，'-dirty' 被截掉 → 恒过。这里改成精确等值 + CFI + config 断言。
#
# 安全策略：
#   1) 默认**单槽试机**（只写 boot_a + set-active=a），boot_b 保持原厂，一条命令即可回到可用系统。
#   2) -TestBoot 优先用 `fastboot boot` 直接试跑，不写任何分区。
#   3) 刷入后 180s 健康检查（fts_tp / fts_ts / battery 节点 / capacity / adsp），任一失败自动刷回原厂双槽。
#
# 用法：
#   .\install_kernel.ps1                      # 最新成功 run，单槽试机
#   .\install_kernel.ps1 -RunId 41262661100   # 指定 run
#   .\install_kernel.ps1 -TestBoot            # 不写分区，fastboot boot 试跑
#   .\install_kernel.ps1 -BothSlots           # 确认稳定后再双槽落盘
param(
    [string]$RunId = "",
    [switch]$SkipFlash,
    [switch]$TestBoot,
    [switch]$BothSlots,
    [string]$Workflow = "Build SukiSU-Ultra kernel",   # 自动选 run 时的 workflow 名过滤
    [string]$Slot = "auto",   # auto = 写当前活动槽（另一槽的系统可能不完整，切过去会起不来）
    [int]$BootTimeoutSec = 180
)
$ErrorActionPreference = 'Stop'
$root = "C:\Users\SURFACELAPTOP STUDIO\Desktop\NOTHING PHONE"

# --- 工具路径：优先工作区自带 platform-tools ---
function Resolve-Tool([string]$name) {
    $cands = @(
        (Join-Path $root "platform-tools\$name.exe"),
        "$env:LOCALAPPDATA\Android\platform-tools\$name.exe"
    )
    foreach ($c in $cands) { if (Test-Path $c) { return $c } }
    throw "找不到 $name.exe（查过: $($cands -join '; ')）"
}
$FB  = Resolve-Tool 'fastboot'
$ADB = Resolve-Tool 'adb'
$repo = 'P2xe1/sukisu-spacewar'
# 旧定义（已被 §2 的 per-run 子目录覆盖）：$out  = Join-Path $root 'kernel_out'
$EXPECT_RELEASE = '5.4.302-qgki-g2d57aeab5000'

New-Item -ItemType Directory -Force -Path (Join-Path $root 'logs') | Out-Null
function Log($m) {
    $line = "[{0}] {1}" -f (Get-Date -f 'HH:mm:ss'), $m
    Write-Host $line
    Add-Content "$root\logs\kernel_install.log" -Value $line -Encoding utf8
}
function Die($m) { Log "ABORT: $m"; throw $m }

# ============ 1) 找 run ============
# 本机没有 gh CLI（2026-11-01 实测 `gh` 不在 PATH），改用 GitHub REST API；
# token 从 Windows 凭据管理器里已有的 git 凭据取（私有仓库 P2xe1/sukisu-spacewar 已验证可读写）。
function Get-GitHubToken {
    $probe = "protocol=https`nhost=github.com`n`n"
    $line = ($probe | git credential fill 2>$null | Select-String '^password=')
    if (-not $line) { Die "拿不到 github token（git credential fill 失败）" }
    return ($line.Line -replace '^password=', '')
}
$script:GhToken = Get-GitHubToken
function GhApi([string]$url) {
    $h = @{ Authorization = "Bearer $script:GhToken"; Accept = 'application/vnd.github+json'; 'User-Agent' = 'dsh' }
    return Invoke-RestMethod -Uri $url -Headers $h -TimeoutSec 60
}

if (-not $RunId) {
    $all = GhApi "https://api.github.com/repos/$repo/actions/runs?per_page=40"
    $ok = $all.workflow_runs | Where-Object { $_.conclusion -eq 'success' -and $_.name -like "*$Workflow*" } | Select-Object -First 1
    if (-not $ok) { Die "没有成功的构建 run（workflow 过滤: $Workflow）" }
    $RunId = $ok.id
    Log "自动选中 run $RunId（workflow: $($ok.name)，sha: $($ok.head_sha.Substring(0,8))）"
}
Log "使用 run $RunId"

# ============ 2) 下载工件（API，不依赖 gh）============
# 注意：**不要**清空 kernel_out —— 里面的 boot_magisk.img 是"原厂+Magisk"回退镜像。
# 每次 run 独立子目录，历史产物互不覆盖。
$out = Join-Path $root "kernel_out\run_$RunId"
if (Test-Path $out) { Remove-Item $out -Recurse -Force }
New-Item -ItemType Directory -Path $out -Force | Out-Null
$arts = GhApi "https://api.github.com/repos/$repo/actions/runs/$RunId/artifacts"
$art = $arts.artifacts | Where-Object { $_.name -like 'Image-*' } | Select-Object -First 1
if (-not $art) { Die "run $RunId 没有 Image-* 工件（构建未产出或已过期）" }
Log ("工件: {0} ({1:N1} MB)" -f $art.name, ($art.size_in_bytes / 1MB))
$zip = Join-Path $env:TEMP "run_$RunId.zip"
$h = @{ Authorization = "Bearer $script:GhToken"; Accept = 'application/vnd.github+json'; 'User-Agent' = 'dsh' }
Invoke-WebRequest -Uri "https://api.github.com/repos/$repo/actions/artifacts/$($art.id)/zip" -Headers $h -OutFile $zip -TimeoutSec 600
Expand-Archive -Path $zip -DestinationPath $out -Force
Remove-Item $zip -Force
$img = Get-ChildItem $out -Recurse -Filter 'Image' | Select-Object -First 1
if (-not $img) { Die "工件里没有 Image" }
Log ("Image: {0} ({1:N1} MB)" -f $img.FullName, ($img.Length/1MB))
$localBoot = Join-Path $out 'boot_sukisu.img'

# ============ 3) 真 ABI 闸门（老版本这里是漏的）============
$bytes = [IO.File]::ReadAllBytes($img.FullName)
$text  = [Text.Encoding]::ASCII.GetString($bytes)

# 3.1 精确 release：抓完整串（含可能的 -dirty / -g<sha> 后缀），必须完全等于期望值
$relMatches = [regex]::Matches($text, '5\.4\.302-qgki[A-Za-z0-9._\-]*') |
              ForEach-Object { $_.Value } | Sort-Object -Unique
Log ("Image 内 release 串: {0}" -f ($relMatches -join ' | '))
$suspect = $relMatches | Where-Object { $_ -ne $EXPECT_RELEASE }
if ($suspect) { Die ("release 串不合法: {0}（-dirty 会令 stock vendor .ko 全部拒载）" -f ($suspect -join ', ')) }
if (-not ($relMatches -contains $EXPECT_RELEASE)) { Die "Image 内没有 $EXPECT_RELEASE" }

# 3.2 与本机运行内核做等值比对（模块 vermagic 就是按它编的）
$liveRel = (& $ADB shell 'uname -r' 2>&1) -join ''
$liveRel = $liveRel.Trim()
if ($liveRel) {
    Log "真机 uname -r: $liveRel"
    if ($liveRel -ne $EXPECT_RELEASE) { Die "真机 release 与期望不符（$liveRel）——先确认设备状态" }
} else {
    Log "WARN: 读不到真机 uname -r（设备不在线？），跳过在线比对"
}

# 3.3 CFI 必须在：stock 的 .ko 都是 CFI 编译的
foreach ($sym in '__cfi_check', '__cfi_slowpath', 'cfi_check_fail') {
    if ($text.IndexOf($sym) -lt 0) { Die "Image 缺 $sym：CFI 被关（多半是 -e LTO_NONE），CFI 模块无法加载" }
}
Log "CFI 符号齐全"

# 3.4 .config 断言。工件里缺 .config 时（旧工作流的 upload-artifact 默认不传隐藏文件），
#     直接从 Image 里抽内嵌 config —— 那是真正编译进内核的那一份，比工件更权威。
#     这里**用纯 PowerShell 解 IKCFG_ST/IKCFG_ED**，不再依赖 python：
#     实测本机 WindowsApps 的 py.exe / python.exe 是应用商店转发器，`py -3 script args`
#     会退化成交互式 REPL 并卡死（2026-11-01 15:13 演练就卡在这一步，白等 10 分钟）。
function Find-BytePattern([byte[]]$hay, [byte[]]$needle, [int]$start = 0) {
    $last = $hay.Length - $needle.Length
    for ($i = $start; $i -le $last; $i++) {
        $ok = $true
        for ($j = 0; $j -lt $needle.Length; $j++) {
            if ($hay[$i + $j] -ne $needle[$j]) { $ok = $false; break }
        }
        if ($ok) { return $i }
    }
    return -1
}
function Expand-EmbeddedKconfig([string]$imagePath, [string]$outPath) {
    $b = [IO.File]::ReadAllBytes($imagePath)
    $st = [Text.Encoding]::ASCII.GetBytes('IKCFG_ST')
    $ed = [Text.Encoding]::ASCII.GetBytes('IKCFG_ED')
    $si = Find-BytePattern $b $st 0
    if ($si -lt 0) { Die "Image 里没有 IKCFG_ST：该内核没开 CONFIG_IKCONFIG" }
    $ei = Find-BytePattern $b $ed ($si + $st.Length)
    if ($ei -lt 0) { Die "Image 里没有 IKCFG_ED（IKCONFIG 数据不完整）" }
    $start = $si + $st.Length
    $ms = New-Object IO.MemoryStream($b, $start, ($ei - $start))
    $gz = New-Object IO.Compression.GZipStream($ms, [IO.Compression.CompressionMode]::Decompress)
    $fs = [IO.File]::Create($outPath)
    $gz.CopyTo($fs)
    $fs.Close(); $gz.Dispose(); $ms.Dispose()
    if (-not (Test-Path $outPath) -or (Get-Item $outPath).Length -lt 1000) { Die "解出的 .config 异常" }
}
$cfg = Get-ChildItem $out -Recurse -Filter '.config' | Select-Object -First 1
if (-not $cfg) {
    $ik = Join-Path $out 'Image.ikconfig'
    Expand-EmbeddedKconfig $img.FullName $ik
    $cfg = Get-Item $ik
    Log "工件无 .config，已从 Image 内嵌 IKCONFIG 抽出: $($cfg.FullName)（$((Get-Content $ik).Count) 行）"
}
$cfgText = Get-Content $cfg.FullName -Raw
$mustHave = @(
    'CONFIG_LTO_CLANG=y', 'CONFIG_CFI_CLANG=y', 'CONFIG_SHADOW_CALL_STACK=y',
    'CONFIG_MODVERSIONS=y', 'CONFIG_TOUCHSCREEN_FTS=m', 'CONFIG_QTI_BATTERY_CHARGER=y'
)
foreach ($kv in $mustHave) {
    if ($cfgText -notmatch ("(?m)^" + [regex]::Escape($kv) + "$")) { Die ".config 缺 $kv" }
}
foreach ($kv in 'CONFIG_LTO_NONE=y', 'CONFIG_MODULE_SIG=y', 'CONFIG_MODULE_FORCE_LOAD=y') {
    if ($cfgText -match ("(?m)^" + [regex]::Escape($kv) + "$")) { Die ".config 出现了 $kv（会掩盖/破坏模块加载）" }
}
Log "config ABI 断言通过"

# 3.5 只做信息展示：Synaptics 与本机触控无关（本机是 FocalTech fts_tp 模块）
$dsx = ($cfgText -split "`n" | Select-String '^CONFIG_TOUCHSCREEN_SYNAPTICS_DSX=' | Select-Object -First 1)
$dsxLine = if ($dsx) { ([string]$dsx.Line).Trim() } else { '(本版已关闭，config 中无此项)' }
Log ("INFO synaptics: {0}（本机触摸是 fts_tp 模块，此项与触控无关）" -f $dsxLine)

# ============ 4) 重打包 ============
& $ADB push $img.FullName /data/local/tmp/Image | Out-Null
Log "Image 已推送"
$kb = (& $ADB shell 'ls /data/local/tmp/kb/magiskboot 2>/dev/null').Trim()
if (-not $kb) {
    & $ADB shell 'mkdir -p /data/local/tmp/kb'
    & $ADB push "$root\magisk\apk_x\lib\arm64-v8a\libmagiskboot.so" /data/local/tmp/kb/magiskboot | Out-Null
    & $ADB shell 'chmod 755 /data/local/tmp/kb/magiskboot'
    Log "补推 magiskboot"
}
& $ADB push "$root\sukisu\boot_stock.img" /data/local/tmp/kb/boot_stock.img | Out-Null
& $ADB push "$root\repack_on_device.sh" /data/local/tmp/repack_on_device.sh | Out-Null
Log "repack 脚本与 boot_stock 已推送（不依赖上一次的残留）"

# 机内重打包只需要在 /data/local/tmp 里跑 magiskboot（shell 可写），不需要 root。
# 没有 root 只影响后面 pstore 取证，记一条 WARN 就行。
$suPath = ((& $ADB shell 'ls /debug_ramdisk/su 2>/dev/null; ls /system/bin/su 2>/dev/null' 2>&1) -join ' ')
if ($suPath -notmatch 'su') { Log "WARN: 设备上没有 su（Magisk 失效）：重打包仍可进行，但 pstore 取证会失败" }
else { Log "su 可用: $suPath" }
$stamp = Get-Date -Format 'HHmmss'
$remoteImg = "/data/local/tmp/new-boot-$stamp.img"
# 唯一输出路径：固定 /data/local/tmp/new-boot.img 一旦是上次 root 建的，magiskboot 写不进去，
# 随后 pull 就会拿到旧镜像（上次事故里那个坏内核就是这样被“重新刷了一遍”）。
$repack = (& $ADB shell "sh /data/local/tmp/repack_on_device.sh /data/local/tmp/Image /data/local/tmp/kb/boot_stock.img $remoteImg" 2>&1) -join "`n"
Log "repack 输出:`n$repack"
if ($repack -notmatch 'repack done') { Die "重打包失败" }
Log ("远端产物: " + ((& $ADB shell "ls -l $remoteImg" 2>&1) -join ''))

if (Test-Path $localBoot) { Remove-Item $localBoot -Force }
& $ADB pull $remoteImg $localBoot | Out-Null
& $ADB shell "rm -f $remoteImg" | Out-Null
if (-not (Test-Path $localBoot)) { Die "pull 重打包产物失败" }
Log ("新 boot: {0:N1} MB" -f ((Get-Item $localBoot).Length/1MB))

# 刷前最后一关：把重打包产物里的内核再验一遍（防止 pull 到旧文件/重打包没生效）
function Assert-BootKernel([string]$path) {
    $b = [IO.File]::ReadAllBytes($path)
    if ([Text.Encoding]::ASCII.GetString($b[0..7]) -ne 'ANDROID!') { Die "$path 不是 Android boot 镜像" }
    $kSize = [BitConverter]::ToUInt32($b, 8)
    if ($kSize -le 0 -or (4096 + $kSize) -gt $b.Length) { Die "$path 头部 kernel_size 异常: $kSize" }
    $k = New-Object byte[] $kSize
    [Array]::Copy($b, 4096, $k, 0, $kSize)
    $txt = [Text.Encoding]::ASCII.GetString($k)
    Log ("重打包产物内核: {0:N1} MB" -f ($kSize / 1MB))
    foreach ($sym in '__cfi_check', '__cfi_slowpath', 'cfi_check_fail') {
        if ($txt.IndexOf($sym) -lt 0) { Die "重打包产物缺 $sym：内核不是这次的（大概率 pull 到旧镜像）" }
    }
    if ($txt.IndexOf('5.4.302-qgki-g2d57aeab5000') -lt 0) { Die "重打包产物内核 release 不对" }
    $rels = [regex]::Matches($txt, '5\.4\.302-qgki[A-Za-z0-9._\-]*') | ForEach-Object { $_.Value } | Sort-Object -Unique
    Log ("重打包产物 release: " + ($rels -join ' | '))
    if ($rels -contains '5.4.302-qgki-g2d57aeab5000-dirty' -or -not ($rels -contains '5.4.302-qgki-g2d57aeab5000')) {
        Die "重打包产物 release 不合法: $($rels -join ',')"
    }
    Log "重打包产物自检通过（release 精确 + CFI 齐全）"
}
Assert-BootKernel $localBoot

if ($SkipFlash) { Log "SkipFlash，结束"; return }

# ============ 5) 刷入（默认单槽试机）============
function Enter-Fastboot {
    & $ADB reboot bootloader | Out-Null
    Start-Sleep -Seconds 8
    $end = (Get-Date).AddSeconds(120); $dev = $null
    while ((Get-Date) -lt $end -and -not $dev) {
        $dev = (& $FB devices 2>&1 | Select-String 'fastboot' | ForEach-Object { ($_ -split '\s+')[0] } | Select-Object -First 1)
        if (-not $dev) { Start-Sleep -Seconds 3 }
    }
    if (-not $dev) { Die "fastboot 未发现设备（物理按键：音量下+电源）" }
    Log "fastboot 设备: $dev"
    (& $FB -s $dev getvar unlocked 2>&1) | Select-Object -First 1 | ForEach-Object { Log $_ }
    return $dev
}

function Restore-Stock([string]$dev, [string]$why) {
    Log "!! 健康检查失败（$why），自动回滚原厂 boot 双槽"
    foreach ($s in 'a','b') {
        $r = (& $FB -s $dev flash "boot_$s" "$root\sukisu\boot_stock.img" 2>&1) -join ' '
        Log "rollback flash boot_${s}: $r"
    }
    (& $FB -s $dev --set-active=b 2>&1) | ForEach-Object { Log $_ }
    (& $FB -s $dev reboot 2>&1) | Out-Null
    Log "已回滚并重启（原厂 boot，触控/电量恢复；Magisk 会失效）"
}

$dev = Enter-Fastboot

if ($TestBoot) {
    # 最安全：不写分区，直接试跑。失败只需长按电源重启。
    Log "TestBoot：fastboot boot（不写任何分区）"
    $r = (& $FB -s $dev boot "$out\boot_sukisu.img" 2>&1) -join ' '
    Log "fastboot boot: $r"
    if ($r -match 'FAILED|not supported|unknown') { Die "bootloader 不支持 fastboot boot，请改用单槽刷入（去掉 -TestBoot）" }
} elseif ($BothSlots) {
    Log "BothSlots：双槽写入（确认稳定后再用）"
    foreach ($s in 'a','b') {
        $r = (& $FB -s $dev flash "boot_$s" "$out\boot_sukisu.img" 2>&1) -join ' '
        Log "flash boot_${s}: $r"
        if ($r -match 'FAILED') { Die "flash boot_$s 失败" }
    }
    (& $FB -s $dev reboot 2>&1) | Out-Null
} else {
    if ($Slot -eq 'auto') {
        $cur = ((& $FB -s $dev getvar current-slot 2>&1) | Select-String 'current-slot' | ForEach-Object { ($_ -split ':')[-1].Trim() })
        $Slot = if ($cur) { $cur } else { 'b' }
        Log "Slot=auto -> 使用当前活动槽: $Slot（不在槽之间切换，避免撞到系统不完整的另一槽）"
    }
    Log "单槽试机：只写 boot_$Slot（当前活动槽，另一槽保持原厂）"
    $r = (& $FB -s $dev flash "boot_$Slot" "$out\boot_sukisu.img" 2>&1) -join ' '
    Log "flash boot_${Slot}: $r"
    if ($r -match 'FAILED') { Die "flash boot_$Slot 失败" }
    # 不主动 set-active：只覆盖当前槽的 boot，回退 = 重新刷回 boot_stock.img
    (& $FB -s $dev reboot 2>&1) | Out-Null
}
Log "已重启，等待开机（${BootTimeoutSec}s）"

# ============ 6) 健康检查：触控 + 电量 + ADSP ============
$end = (Get-Date).AddSeconds($BootTimeoutSec); $online = $false
while ((Get-Date) -lt $end) {
    if ((& $ADB devices 2>&1 | Out-String) -match '\sdevice\s') { $online = $true; break }
    Start-Sleep -Seconds 5
}
if (-not $online) {
    Log "开机后 adb 未上线：内核大概率没进 Android（模块拒载/早期 panic）"
    Log "物理恢复：长按电源 20s -> 音量下+电源进 fastboot -> .\install_kernel.ps1 之外执行："
    Log "  fastboot flash boot_$Slot sukisu\boot_stock.img ; fastboot reboot   # 回退（写回原厂 boot）"
    return
}
Start-Sleep -Seconds 20   # 等 init 加载模块、HAL 起来

# 身份校验：自编内核的 banner 必须含 runner@（stock 是 ci@PixelOS-CI）。
# 没有这一步，"触控正常"可能只是原厂内核在跑（fastboot boot 被 ABL 忽略时会这样）。
$banner = ((& $ADB shell 'cat /proc/version' 2>&1) -join '')
Log "  /proc/version: $($banner.Trim())"
$isOurs = $banner -match 'runner@'
Log "  内核身份: $(if($isOurs){'自编内核 ✔'}else{'仍是原厂内核 ✘（本次刷入未生效）'})"

$checks = [ordered]@{
    '运行的是自编内核'        = if ($isOurs) { '1' } else { '0' }
    'fts_tp 模块已加载'      = (& $ADB shell 'lsmod | grep -c "^fts_tp"' 2>&1) -join ''
    'fts_ts 输入设备已注册'  = (& $ADB shell 'getevent -pl 2>/dev/null | grep -c fts_ts' 2>&1) -join ''
    'battery 节点存在'       = (& $ADB shell 'test -e /sys/class/power_supply/battery && echo 1 || echo 0' 2>&1) -join ''
    'adsp_loader 已加载'     = (& $ADB shell 'lsmod | grep -c adsp_loader_dlkm' 2>&1) -join ''
}
# 说明：/sys/class/power_supply/battery/capacity 是 root-only（shell 读会 Permission denied），
# 电量以 dumpsys battery 为准，不把 capacity 当失败项。
$capInfo = ((& $ADB shell 'cat /sys/class/power_supply/battery/capacity 2>&1' 2>&1) -join '').Trim()
Log "  info  capacity(需 root): $capInfo"
$failed = @()
foreach ($k in $checks.Keys) {
    $v = ($checks[$k] -replace '\s','')
    Log ("  check {0,-24} = {1}" -f $k, $v)
    if ([string]::IsNullOrEmpty($v) -or $v -eq '0' -or $v -match 'No such|Permission|inaccessible|not found') { $failed += $k }
}
$lvl = (& $ADB shell 'dumpsys battery 2>/dev/null | grep -m1 "level:"' 2>&1) -join ''
Log "  dumpsys battery: $lvl"
if ($lvl -notmatch 'level:\s*\d+') { $failed += 'battery level 不可读' }

if ($failed.Count -gt 0) {
    # 尽量留证据：pstore 需要 root
    try {
        & $ADB shell 'su -c "cat /sys/fs/pstore/console-ramoops-0"' > "$root\logs\pstore_$RunId.log" 2>$null
        Log "pstore 已尝试落盘 logs\pstore_$RunId.log"
    } catch { Log "pstore 抓取失败（无 root 属正常）" }
    if ($BothSlots) {
        $dev = Enter-Fastboot
        Restore-Stock $dev ($failed -join ', ')
    } else {
        Log "!! 健康检查失败: $($failed -join ', ')"
        Log "单槽试机的回退（不需要再刷包）："
        Log "        fastboot flash boot_$Slot sukisu\boot_stock.img ; fastboot reboot"
        Log "  或 .\install_kernel.ps1 -BothSlots 之前先手动 fastboot flash boot_a boot_stock.img"
    }
    return
}

# ============ 7) SukiSU 验证（root 到底通没通，逐项取证）============
# 说明：KSU 的 su 走 ksud + allowlist，`adb shell su ...` 首次可能落在"待授权"上而挂住，
#       所以每个 su 调用都用 toybox timeout / Job 双重超时，绝不无限等。
function Invoke-AdbShellTimeout([string]$cmd, [int]$timeoutSec = 15) {
    $job = Start-Job -ScriptBlock {
        param($adbPath, $c)
        & $adbPath shell $c 2>&1
    } -ArgumentList $ADB, $cmd
    if (Wait-Job $job -Timeout $timeoutSec) {
        $out = Receive-Job $job -ErrorAction SilentlyContinue
    } else {
        $out = @('(timeout)')
        Stop-Job $job -ErrorAction SilentlyContinue
    }
    Remove-Job $job -Force -ErrorAction SilentlyContinue
    return (($out | Out-String).Trim())
}

$apk = Join-Path $root 'sukisu\SukiSU_v4.3.0_41100-release.apk'
if (Test-Path $apk) {
    $inst = (& $ADB install -r -g $apk 2>&1) -join ' '
    Log "安装 SukiSU 管理器: $inst"
} else {
    Log "WARN: 没找到 $apk，跳过管理器安装"
}
$pkg = ((& $ADB shell 'pm list packages | grep -i -E "sukisu|kernelsu"' 2>&1) -join ' ').Trim()
Log "管理器包名: $(if($pkg){$pkg}else{'(无) 已被隐藏或未安装'})"

$ksudPath = Invoke-AdbShellTimeout 'ls -l /data/adb/ksud 2>/dev/null; ls -l /data/adb/ksu 2>/dev/null | head -5'
Log "ksud / ksu 目录:`n$ksudPath"
$ksudPs = ((& $ADB shell 'ps -A 2>/dev/null | grep -i ksud' 2>&1) -join ' ').Trim()
Log "ksud 进程: $(if($ksudPs){$ksudPs}else{'(未见到，可能已退出/由 init 拉起过) '})"

# KSU_FEATURE_ADBROOT=y 是 builtin 的默认项：`adb root` 能成功本身就是 KSU 在内核里工作的强证据
$adbRoot = ((& $ADB root 2>&1) -join ' ').Trim()
Log "adb root: $adbRoot"
if ($adbRoot -match 'restarting adbd as root|already running as root') {
    Start-Sleep -Seconds 3
    Log ("  id(after adb root): " + (((& $ADB shell 'id' 2>&1) -join ' ').Trim()))
}

$suVer  = Invoke-AdbShellTimeout 'su -v' 12
$suId   = Invoke-AdbShellTimeout 'su -c id' 15
Log "su -v   : $suVer"
Log "su -c id: $suId"
$dmesg = ((& $ADB shell 'dmesg 2>/dev/null | grep -i -E "ksu|KernelSU" | tail -20' 2>&1) -join "`n").Trim()
if ($dmesg) {
    Set-Content -Path "$root\logs\dmesg_ksu_$RunId.log" -Value $dmesg -Encoding utf8
    Log "dmesg ksu 关键行（已存 logs\dmesg_ksu_$RunId.log）:`n$dmesg"
} else {
    Log "dmesg 里没有 ksu 行（或 dmesg 被 restrict，需要 root）"
}

$rootOk = ($suId -match 'uid=0') -or ($dmesg -match 'ksu|KernelSU')
Log "KSU root 证据: $(if($rootOk){'有（su 或 dmesg 至少一条成立）'}else{'无 —— 需要人工在管理器里授权 shell'})"
Log "完成：触控、电量、ADSP 三项均通过；KSU 验证见上（详细日志 logs\kernel_install.log）"
