# Compile lanos_irrigation for both boards and upload each build to the right Arduino.
#
# COM numbers change whenever cables are replugged, so each board is identified by
# asking it which cups it reports (#CAL lines) - never by port number. Uploading
# board 1's build to board 2 would swap cup numbers AND relay pins.
#
#   powershell -ExecutionPolicy Bypass -File deploy_firmware.ps1

$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$cli  = "$env:LOCALAPPDATA\Programs\Arduino IDE\resources\app\lib\backend\resources\arduino-cli.exe"
$task = 'LANOS Dashboard'

# 1. compile both, and make sure the .hex files are actually new (a cut-off compile
#    leaves the old build in place and the upload silently sends stale firmware)
$started = Get-Date
foreach ($b in 1, 2) {
    $null = & $cli compile --fqbn arduino:avr:uno --build-property "compiler.cpp.extra_flags=-DBOARD_ID=$b" `
            --output-dir "$here\build\lanos_b$b" (Join-Path $here 'lanos_irrigation') 2>&1
    if ($LASTEXITCODE -ne 0) { throw "compile for board $b failed" }
    $hex = Get-Item "$here\build\lanos_b$b\lanos_irrigation.ino.hex"
    if ($hex.LastWriteTime -lt $started) { throw "board $b build is stale ($($hex.LastWriteTime))" }
    "compiled board $b"
}

# 2. free the COM ports
Disable-ScheduledTask $task | Out-Null
Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'lanos_windows' } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -Confirm:$false }
Start-Sleep 2

try {
    # 3. identify each Arduino by the cups it reports
    $ports = Get-PnpDevice -PresentOnly | Where-Object { $_.FriendlyName -match 'Arduino.*\((COM\d+)\)' } |
             ForEach-Object { $Matches[1] }
    $map = @{}
    foreach ($p in $ports) {
        $sp = New-Object System.IO.Ports.SerialPort $p, 9600
        $sp.ReadTimeout = 500
        $sp.DtrEnable = $true            # like the Arduino tools: DTR resets the board, which
        $sp.Open()                       # then prints its #CAL lines while booting
        $text = ''
        for ($k = 0; $k -lt 8 -and $text -notmatch '#CAL,\d+,'; $k++) {
            Start-Sleep 1
            if ($k -eq 3) { $sp.Write("GETCAL`n") }   # in case it didn't reset
            $text += $sp.ReadExisting()
        }
        $sp.Close()
        $cups = [regex]::Matches($text, '#CAL,(\d+),') | ForEach-Object { [int]$_.Groups[1].Value } | Sort-Object -Unique
        if (-not $cups) { throw "$p did not report any cups - is it a LANOS board?" }
        $board = if (($cups | Measure-Object -Maximum).Maximum -le 6) { 1 } else { 2 }
        if ($map.ContainsKey($board)) { throw "two Arduinos both report board $board" }
        $map[$board] = $p
        "$p = board $board (cups $($cups -join ','))"
    }
    if ($map.Count -ne 2) { throw "expected 2 boards, found $($map.Count)" }

    # 4. upload
    foreach ($b in 1, 2) {
        # the uploader prints harmless "not in sync, retrying" warnings on stderr - don't let
        # $ErrorActionPreference=Stop treat those as failure; judge by the exit code only
        $ErrorActionPreference = 'Continue'
        & $cli upload -p $map[$b] --fqbn arduino:avr:uno --input-dir "$here\build\lanos_b$b" *> $null
        $code = $LASTEXITCODE
        $ErrorActionPreference = 'Stop'
        if ($code -ne 0) { throw "upload to board $b ($($map[$b])) failed" }
        "uploaded board $b -> $($map[$b])"
    }
}
finally {
    # 5. always bring the dashboard back
    Enable-ScheduledTask $task | Out-Null
    Start-ScheduledTask $task
    "dashboard restarted"
}

