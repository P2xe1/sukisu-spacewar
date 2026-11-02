# flash_and_test.ps1 - Controlled flash with automatic rollback
param(
    [string]$TargetImg = "c:\Users\SURFACELAPTOP STUDIO\Desktop\NOTHING PHONE\kernel_out\run_41406807858\boot_sukisu.img",
    [string]$RollbackImg = "c:\Users\SURFACELAPTOP STUDIO\Desktop\NOTHING PHONE\kernel_out\run_41323216886\boot_sukisu.img",
    [int]$BootTimeoutSec = 90
)

$fb = "c:\Users\SURFACELAPTOP STUDIO\Desktop\NOTHING PHONE\platform-tools\fastboot.exe"
$adb = "C:\Users\SURFACELAPTOP STUDIO\AppData\Local\Android\platform-tools\adb.exe"

function Log($msg) {
    Write-Host ("[{0}] {1}" -f (Get-Date -Format "HH:mm:ss"), $msg)
}

if (-not (Test-Path $TargetImg)) {
    Log "ERROR: Target image $TargetImg does not exist!"
    exit 1
}
if (-not (Test-Path $RollbackImg)) {
    Log "ERROR: Rollback image $RollbackImg does not exist!"
    exit 1
}

Log "1. Checking current ADB device status..."
$adbDevices = (& $adb devices) -join "`n"
Log $adbDevices
if ($adbDevices -notmatch '89207d86\s+device') {
    # Check if already in fastboot
    $fbDev = (& $fb devices) -join "`n"
    if ($fbDev -notmatch '89207d86\s+fastboot') {
        Log "ERROR: Device 89207d86 not found in ADB or Fastboot!"
        exit 1
    }
    Log "Device is already in Fastboot mode."
} else {
    Log "Rebooting to bootloader..."
    & $adb reboot bootloader
    Start-Sleep -Seconds 8
}

Log "2. Waiting for Fastboot mode..."
$foundFb = $false
$sw = [Diagnostics.Stopwatch]::StartNew()
while ($sw.Elapsed.TotalSeconds -lt 30) {
    $fbDev = (& $fb devices) -join "`n"
    if ($fbDev -match '89207d86\s+fastboot') {
        $foundFb = $true
        break
    }
    Start-Sleep -Seconds 2
}
if (-not $foundFb) {
    Log "ERROR: Failed to detect fastboot device!"
    exit 1
}

Log "Fastboot detected. Verifying active slot..."
$slotOutput = (& $fb getvar current-slot 2>&1) -join " "
Log $slotOutput
$targetSlot = "boot_b"
if ($slotOutput -match 'current-slot:\s*([ab])') {
    $curSlot = $matches[1]
    Log "Current active slot is '$curSlot'."
    if ($curSlot -ne 'b') {
        Log "WARNING: Active slot is $curSlot, setting targetSlot to boot_$curSlot"
        $targetSlot = "boot_$curSlot"
    }
}

Log "3. Flashing new kernel to $targetSlot ($TargetImg)..."
$flashRes = (& $fb flash $targetSlot $TargetImg 2>&1) -join "`n"
Log $flashRes
if ($flashRes -notmatch 'OKAY') {
    Log "ERROR: Fastboot flash failed!"
    exit 1
}

Log "4. Rebooting device..."
& $fb reboot | Out-Null

Log "5. Waiting for system boot (up to ${BootTimeoutSec}s)..."
$bootCompleted = $false
$bootSw = [Diagnostics.Stopwatch]::StartNew()
while ($bootSw.Elapsed.TotalSeconds -lt $BootTimeoutSec) {
    $fbCheck = (& $fb devices 2>&1) -join "`n"
    if ($fbCheck -match '89207d86\s+fastboot' -and $bootSw.Elapsed.TotalSeconds -gt 15) {
        Log "ALERT: Device dropped back to Fastboot! Boot failed."
        break
    }
    
    $prop = ((& $adb shell getprop sys.boot_completed 2>&1) -join '').Trim()
    if ($prop -eq "1") {
        $bootCompleted = $true
        break
    }
    Start-Sleep -Seconds 4
}

if ($bootCompleted) {
    Log "SUCCESS: System boot completed! sys.boot_completed=1 (took $([math]::Round($bootSw.Elapsed.TotalSeconds, 1))s)"
    
    $ver = ((& $adb shell cat /proc/version 2>&1) -join '').Trim()
    Log "Kernel version: $ver"
    
    Log "Running verification scripts..."
    & pwsh -File ".\tools\verify_after_flash.ps1"
    & pwsh -File ".\tools\verify_susfs.ps1"
    exit 0
} else {
    Log "BOOT FAILURE: Device did not boot within ${BootTimeoutSec}s or dropped to bootloader."
    Log "Executing automatic rollback to $RollbackImg..."
    
    # Check if fastboot is ready
    $fbCheck = (& $fb devices 2>&1) -join "`n"
    if ($fbCheck -notmatch '89207d86\s+fastboot') {
        Log "Waiting for fastboot..."
        Start-Sleep -Seconds 10
    }
    
    & $fb flash $targetSlot $RollbackImg
    & $fb reboot
    Log "Rollback flashed and device rebooted to known-good kernel."
    exit 2
}
