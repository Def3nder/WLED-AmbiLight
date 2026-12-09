<#
.SYNOPSIS
    Prüft per adb auf dem TCL-Fernseher, welche Aufnahmewege das Bild sehen.

.DESCRIPTION
    Schritte (Parameter -Step):
      inventory  Gerätedaten, Chip, Android-Version, TV-Eingänge, Systemdienste
      shell      screencap und screenrecord (wie Android selbst aufnimmt) je Quelle
      app        Test-App installieren, alle vier Aufnahmemodi je Quelle durchlaufen
      all        alles nacheinander (Standard)
      watch      Test-App läuft -WatchSeconds lang; Quelle ist die App, die gerade vorn ist
                 (z. B. Netflix, Prime Video, Disney+). Man bedient den TV dabei selbst.

    Quellen bei shell/app: Startbildschirm, HDMI-Eingang, App-Video (YouTube-Link).
    Ergebnisse landen in results\<Zeitstempel>\ (Bilder, SurfaceFlinger-Dumps, summary.json).

.EXAMPLE
    .\tools\probe.ps1 -Tv 192.168.1.80

.EXAMPLE
    .\tools\probe.ps1 -Tv 192.168.1.80 -Step app -HdmiPort 2 -WledHost 192.168.1.50 -Leds 30,50,30,50
#>
param(
    [Parameter(Mandatory = $true)][string]$Tv,
    [ValidateSet('all', 'inventory', 'shell', 'app', 'watch')][string]$Step = 'all',
    # nur -Step watch: so lange läuft die Test-App, Quelle = App im Vordergrund
    [int]$WatchSeconds = 240,
    # HDMI-Anschluss, auf den umgeschaltet wird (über die TV-Input-Adresse des Fernsehers)
    [int]$HdmiPort = 1,
    # Alternativ per Tastencode umschalten: 243 = HDMI 1 … 246 = HDMI 4 (der TCL ignoriert das)
    [int]$HdmiKey = 0,
    # Tears of Steel (Blender Foundation, CC BY) – frei abspielbar, ohne DRM
    [string]$VideoUrl = 'https://www.youtube.com/watch?v=OHOpb2fS-cM',
    [int]$SecondsPerSource = 25,
    [string]$WledHost = '',
    # LEDs oben,rechts,unten,links – z. B. 30,50,30,50
    [string]$Leds = '',
    [string]$Adb = '',
    [string]$OutDir = ''
)

$ErrorActionPreference = 'Continue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Drawing

$Pkg = 'dev.ambilight.probe'
$Root = Split-Path -Parent $PSScriptRoot
if (-not $Adb) {
    $sdkAdb = Join-Path $env:LOCALAPPDATA 'Android\Sdk\platform-tools\adb.exe'
    if (Test-Path $sdkAdb) { $Adb = $sdkAdb } else { $Adb = 'adb' }
}
if (-not $OutDir) { $OutDir = Join-Path $Root ('results\' + (Get-Date -Format 'yyyyMMdd-HHmmss')) }
New-Item -ItemType Directory -Force $OutDir | Out-Null
if ($Tv -notmatch ':') { $Tv = "${Tv}:5555" }

function Invoke-TvAdb {
    & $Adb -s $Tv @args
}

function Save-TvAdb([string]$File) {
    $rest = $args
    & $Adb -s $Tv @rest | Out-File -Encoding utf8 (Join-Path $OutDir $File)
}

function Write-Section([string]$Text) {
    Write-Host ''
    Write-Host "== $Text" -ForegroundColor Cyan
}

function Measure-NonBlack([string]$Path) {
    # Anteil nicht schwarzer Pixel in Prozent, -1 wenn es kein Bild gibt
    if (-not (Test-Path $Path) -or (Get-Item $Path).Length -eq 0) { return -1 }
    try { $bmp = [System.Drawing.Bitmap]::FromFile($Path) } catch { return -1 }
    try {
        $n = 0; $nonBlack = 0
        for ($y = 0; $y -lt 36; $y++) {
            for ($x = 0; $x -lt 64; $x++) {
                $c = $bmp.GetPixel([int](($x + 0.5) * $bmp.Width / 64), [int](($y + 0.5) * $bmp.Height / 36))
                $l = (54 * $c.R + 183 * $c.G + 19 * $c.B) -shr 8
                if ($l -gt 24) { $nonBlack++ }
                $n++
            }
        }
        return [math]::Round(100.0 * $nonBlack / $n, 1)
    } finally { $bmp.Dispose() }
}

function Get-Verdict([double]$Pct) {
    if ($Pct -lt 0) { return 'KEIN BILD' }
    if ($Pct -lt 3) { return 'SCHWARZ' }
    return 'BILD SICHTBAR'
}

function Resolve-HdmiInputId([int]$Port) {
    # dumpsys tv_input: "TvInputHardwareInfo {id=15, type=9, ... hdmi_port=1, ...}" und "15: <inputId>"
    $dump = Invoke-TvAdb shell dumpsys tv_input
    $dev = $null
    foreach ($line in $dump) {
        if ($line -match "TvInputHardwareInfo \{id=(\d+), type=9,.*hdmi_port=$Port[,}]") { $dev = $Matches[1]; break }
    }
    if (-not $dev) { return $null }
    foreach ($line in $dump) {
        if ($line -match "^\s+$dev\s*:\s*(\S+/\S+)\s*$") { return $Matches[1] }
    }
    return $null
}

$script:HdmiInputId = $null

function Switch-Source([string]$Name) {
    switch ($Name) {
        'home' { Invoke-TvAdb shell input keyevent KEYCODE_HOME | Out-Null }
        'hdmi' {
            if ($HdmiKey -gt 0) {
                Invoke-TvAdb shell input keyevent $HdmiKey | Out-Null
            } else {
                if (-not $script:HdmiInputId) { $script:HdmiInputId = Resolve-HdmiInputId $HdmiPort }
                if (-not $script:HdmiInputId) {
                    Write-Host "HDMI $HdmiPort nicht in dumpsys tv_input gefunden – bitte -HdmiKey angeben." -ForegroundColor Yellow
                    return
                }
                $uri = 'content://android.media.tv/passthrough/' + ($script:HdmiInputId -replace '/', '%2F')
                Invoke-TvAdb shell "am start -a android.intent.action.VIEW -d '$uri'" | Out-Null
            }
        }
        'app' { Invoke-TvAdb shell "am start -a android.intent.action.VIEW -d '$VideoUrl'" | Out-Null }
    }
}

function Send-Probe([string[]]$Extras) {
    $cmd = "am broadcast -n $Pkg/.CommandReceiver " + ($Extras -join ' ')
    return (Invoke-TvAdb shell $cmd) -join ' '
}

$Sources = [ordered]@{ home = 'Startbildschirm'; hdmi = "HDMI-Eingang $HdmiPort"; app = 'App-Video (YouTube)' }

# --- Verbindung -------------------------------------------------------------
Write-Section "Verbinde mit $Tv"
$conn = (& $Adb connect $Tv) -join ' '
Write-Host $conn
$state = (& $Adb -s $Tv get-state) -join ''
if ($state -ne 'device') {
    Write-Host 'Keine Verbindung. Am TV: Entwickleroptionen > USB-Debugging bzw. Netzwerk-Debugging an,' -ForegroundColor Yellow
    Write-Host 'beim ersten Verbinden die Abfrage "USB-Debugging zulassen" auf dem TV bestätigen, dann erneut starten.' -ForegroundColor Yellow
    exit 1
}
Write-Host "Ergebnisse: $OutDir"

# --- Inventur ---------------------------------------------------------------
if ($Step -in 'all', 'inventory') {
    Write-Section 'Geräteinventur'
    $props = 'ro.product.manufacturer', 'ro.product.model', 'ro.product.device', 'ro.board.platform',
             'ro.hardware', 'ro.soc.manufacturer', 'ro.soc.model', 'ro.build.version.release',
             'ro.build.version.sdk', 'ro.build.version.incremental', 'ro.build.fingerprint',
             'debug.sf.enable_hwc_vds'
    $inv = foreach ($p in $props) {
        [pscustomobject]@{ Eigenschaft = $p; Wert = ((Invoke-TvAdb shell getprop $p) -join '').Trim() }
    }
    $inv | Format-Table -AutoSize | Out-String -Width 200 | Write-Host
    $inv | Export-Csv -NoTypeInformation -Encoding UTF8 (Join-Path $OutDir 'inventory.csv')
    Save-TvAdb 'getprop.txt' shell getprop
    Save-TvAdb 'tv_input.txt' shell dumpsys tv_input
    Save-TvAdb 'services.txt' shell service list
    Save-TvAdb 'packages.txt' shell pm list packages
    Save-TvAdb 'display.txt' shell dumpsys display
    Save-TvAdb 'media_projection.txt' shell dumpsys media_projection
    $vendor = Select-String -Path (Join-Path $OutDir 'services.txt') -Pattern 'tcl|mtk|mediatek|\bpq\b|capture|ambi' -AllMatches
    Write-Host "Hersteller-Dienste mit tcl/mtk/pq/capture im Namen: $(@($vendor).Count) (siehe services.txt)"
    $inputs = Select-String -Path (Join-Path $OutDir 'tv_input.txt') -Pattern 'HW\d+|hdmi' -AllMatches
    Write-Host "Zeilen zu HDMI-Eingängen in tv_input.txt: $(@($inputs).Count)"
}

# --- Shell-Aufnahme (screencap / screenrecord) ------------------------------
if ($Step -in 'all', 'shell') {
    Write-Section 'Aufnahme per screencap und screenrecord'
    Write-Host 'Bitte sicherstellen: Am HDMI-Eingang läuft ein farbiges Bild (kein Standby, kein Schwarzbild).'
    $ffmpeg = Get-Command ffmpeg -ErrorAction SilentlyContinue
    # TCL/MediaTek-screencap kennt -s 0 (OSD), 1 (Video), 2 (OSD+Video)
    $capVariants = [ordered]@{ 'screencap' = '' }
    if (((Invoke-TvAdb shell 'screencap -h 2>&1') -join ' ') -match '-s:') {
        $capVariants['screencap -s 1'] = '-s 1'
        $capVariants['screencap -s 2'] = '-s 2'
    }
    $rows = @()
    foreach ($src in $Sources.Keys) {
        Write-Host "-> $($Sources[$src])"
        Switch-Source $src
        Start-Sleep -Seconds 8

        $p1 = -1
        foreach ($variant in $capVariants.Keys) {
            $suffix = ($capVariants[$variant] -replace '[^0-9]', '')
            $png = Join-Path $OutDir "$src-screencap$suffix.png"
            Invoke-TvAdb shell "rm -f /sdcard/ambiprobe.png; screencap $($capVariants[$variant]) -p /sdcard/ambiprobe.png" | Out-Null
            Invoke-TvAdb pull -q /sdcard/ambiprobe.png $png | Out-Null
            $pv = Measure-NonBlack $png
            if ($variant -eq 'screencap') { $p1 = $pv }
            $rows += [pscustomobject]@{ Quelle = $src; Weg = $variant; NichtSchwarz = $pv; Ergebnis = (Get-Verdict $pv) }
        }

        $mp4 = Join-Path $OutDir "$src-screenrecord.mp4"
        Invoke-TvAdb shell screenrecord --size 512x288 --time-limit 4 /sdcard/ambiprobe.mp4 | Out-Null
        Invoke-TvAdb pull -q /sdcard/ambiprobe.mp4 $mp4 | Out-Null
        $p2 = -1
        if ($ffmpeg -and (Test-Path $mp4)) {
            $frame = Join-Path $OutDir "$src-screenrecord.png"
            # -update 1 überschreibt das Bild mit jedem Frame: übrig bleibt der letzte
            & $ffmpeg.Source -y -loglevel error -i $mp4 -update 1 $frame
            $p2 = Measure-NonBlack $frame
        }
        $rows += [pscustomobject]@{ Quelle = $src; Weg = 'screenrecord'; NichtSchwarz = $p2; Ergebnis = (Get-Verdict $p2) }

        $sf = "$src-surfaceflinger.txt"
        Save-TvAdb $sf shell dumpsys SurfaceFlinger
        $side = @(Select-String -Path (Join-Path $OutDir $sf) -Pattern 'SIDEBAND' -SimpleMatch).Count
        $secure = @(Select-String -Path (Join-Path $OutDir $sf) -Pattern 'isSecure=true|SECURE' -CaseSensitive).Count
        Write-Host "   screencap $p1 %, screenrecord $p2 %, SurfaceFlinger: $side x SIDEBAND, $secure x secure"
    }
    Invoke-TvAdb shell rm -f /sdcard/ambiprobe.png /sdcard/ambiprobe.mp4 | Out-Null
    if (-not $ffmpeg) { Write-Host 'Hinweis: ffmpeg nicht gefunden, screenrecord-Videos liegen nur als .mp4 vor.' -ForegroundColor Yellow }
    $rows | Format-Table -AutoSize | Out-String | Write-Host
    $rows | Export-Csv -NoTypeInformation -Encoding UTF8 (Join-Path $OutDir 'shell-results.csv')
}

# --- Test-App ---------------------------------------------------------------
function Start-ProbeApp {
    $apk = Join-Path $Root 'probe\build\outputs\apk\debug\probe-debug.apk'
    if (-not (Test-Path $apk)) {
        Write-Host "APK fehlt: $apk – erst bauen mit: .\gradlew.bat :probe:assembleDebug" -ForegroundColor Yellow
        return $false
    }
    Write-Host (Invoke-TvAdb install -r -g $apk)
    # Freigabe der Bildschirmaufnahme ohne Dialog (manche TCL-Firmwares zeigen keinen)
    Invoke-TvAdb shell appops set $Pkg PROJECT_MEDIA allow | Out-Null
    # TCL beendet sonst Apps im Hintergrund
    Invoke-TvAdb shell appops set $Pkg AUTO_START allow | Out-Null

    Send-Probe @('--es', 'cmd', 'reset') | Out-Null
    Switch-Source 'home'
    Start-Sleep -Seconds 3

    $start = "am start -n $Pkg/.MainActivity --es cmd start --es mode cycle --es label switching"
    if ($WledHost) { $start += " --es host $WledHost" }
    if ($Leds) { $start += " --es leds $Leds" }
    Invoke-TvAdb shell $start | Out-Null

    for ($i = 0; $i -lt 15; $i++) {
        Start-Sleep -Seconds 2
        if ((Send-Probe @('--es', 'cmd', 'status')) -match 'result=1') { return $true }
        if ($i -eq 2) { Write-Host 'Warte auf Freigabe – falls am TV ein Dialog zur Bildschirmaufnahme erscheint, bitte bestätigen.' -ForegroundColor Yellow }
    }
    Write-Host 'Die Test-App läuft nicht. Status:' -ForegroundColor Yellow
    Write-Host (Send-Probe @('--es', 'cmd', 'status'))
    Save-TvAdb 'logcat-app.txt' logcat -d -b main,crash -s AmbiProbe:V AndroidRuntime:E MediaProjection:V
    return $false
}

function Complete-ProbeApp {
    Send-Probe @('--es', 'label', 'switching') | Out-Null
    Send-Probe @('--es', 'cmd', 'stop') | Out-Null
    Start-Sleep -Seconds 2

    # eigener Absturzpuffer: das Hauptlog läuft auf MediaTek-TVs schnell über
    Save-TvAdb 'logcat-app.txt' logcat -d -b main,crash -s AmbiProbe:V AndroidRuntime:E
    Invoke-TvAdb pull -q "/sdcard/Android/data/$Pkg/files" $OutDir | Out-Null
    $summaryFile = Join-Path $OutDir 'files\summary.json'
    if (-not (Test-Path $summaryFile)) {
        Write-Host 'summary.json konnte nicht geladen werden (siehe logcat-app.txt).' -ForegroundColor Yellow
        return
    }
    $sum = Get-Content -Raw -Encoding UTF8 $summaryFile | ConvertFrom-Json
    $sum.results | Where-Object { $_.label -notin 'app-ui', 'switching' } |
        Select-Object @{ n = 'Quelle'; e = { $_.label } }, @{ n = 'Modus'; e = { $_.mode } },
                      @{ n = 'Sek'; e = { [math]::Round($_.activeSec) } }, @{ n = 'B/s'; e = { [math]::Round($_.fps, 1) } },
                      @{ n = 'Inhalt%'; e = { [math]::Round($_.maxNonBlack * 100) } }, @{ n = 'Ergebnis'; e = { $_.verdict } } |
        Format-Table -AutoSize | Out-String | Write-Host
    $errs = $sum.errors.PSObject.Properties
    if (@($errs).Count -gt 0) {
        Write-Host 'Fehler je Modus:' -ForegroundColor Yellow
        foreach ($e in $errs) { Write-Host "  $($e.Name): $($e.Value)" }
    }
    Write-Host "Vorschaubilder: $(Join-Path $OutDir 'files\thumbs')"
}

if ($Step -in 'all', 'app') {
    Write-Section 'Test-App: alle Aufnahmemodi je Quelle'
    if (-not (Start-ProbeApp)) { exit 1 }
    foreach ($src in $Sources.Keys) {
        Write-Host "-> $($Sources[$src]) ($SecondsPerSource s)"
        Send-Probe @('--es', 'label', 'switching') | Out-Null
        Switch-Source $src
        Start-Sleep -Seconds 4
        Send-Probe @('--es', 'label', $src) | Out-Null
        Start-Sleep -Seconds $SecondsPerSource
    }
    Complete-ProbeApp
    Switch-Source 'home'
}

# --- Beobachtung: Quelle = App im Vordergrund ----------------------------------
$AppLabels = @{
    'com.netflix.ninja'                    = 'netflix'
    'com.amazon.amazonvideo.livingroom'    = 'prime'
    'com.disney.disneyplus'                = 'disney'
    'com.google.android.youtube.tv'        = 'youtube'
    'com.plexapp.android'                  = 'plex'
    'com.zdf.android.mediathek'            = 'zdf'
    'de.swr.avp.ard.tv'                    = 'ard'
    'com.google.android.apps.tv.launcherx' = 'home'
    'com.tcl.tv'                           = 'tv'
    'dev.ambilight.probe'                  = 'app-ui'
}

function Get-ForegroundLabel {
    $line = (Invoke-TvAdb shell 'dumpsys activity activities | grep topResumedActivity') | Select-Object -First 1
    if ($line -notmatch 'u0 ([\w\.]+)/') { return @('', 'switching') }
    $pkg = $Matches[1]
    if ($AppLabels.ContainsKey($pkg)) { return @($pkg, $AppLabels[$pkg]) }
    return @($pkg, ($pkg -split '\.')[-1])
}

if ($Step -eq 'watch') {
    Write-Section "Beobachtung für $WatchSeconds s: die App im Vordergrund ist die Quelle"
    if (-not (Start-ProbeApp)) { exit 1 }
    Write-Host 'Jetzt am TV nacheinander in den Streaming-Apps je mindestens 45 s ein Video abspielen.' -ForegroundColor Green
    $t0 = Get-Date
    $end = $t0.AddSeconds($WatchSeconds)
    $label = ''
    $since = $t0
    $snaps = @{}
    while ((Get-Date) -lt $end) {
        $fg = Get-ForegroundLabel
        if ($fg[1] -ne $label) {
            $label = $fg[1]
            $since = Get-Date
            Send-Probe @('--es', 'label', $label) | Out-Null
            Write-Host ('[{0:mm\:ss}] {1} -> Quelle {2}' -f ((Get-Date) - $t0), $fg[0], $label)
        }
        $age = ((Get-Date) - $since).TotalSeconds
        foreach ($n in 1, 2) {
            $key = "$label-$n"
            if ($label -in 'app-ui', 'switching' -or $snaps.ContainsKey($key) -or $age -lt (15 + 30 * ($n - 1))) { continue }
            $snaps[$key] = $true
            # Momentaufnahme: SurfaceFlinger-Ebenen, Fensterflags, screencap
            Save-TvAdb "$key-surfaceflinger.txt" shell dumpsys SurfaceFlinger
            Save-TvAdb "$key-window.txt" shell "dumpsys window windows | grep -E 'Window #|mCurrentFocus|fl=|SECURE'"
            $png = Join-Path $OutDir "$key-screencap.png"
            Invoke-TvAdb shell 'rm -f /sdcard/ambiprobe.png; screencap -p /sdcard/ambiprobe.png' | Out-Null
            Invoke-TvAdb pull -q /sdcard/ambiprobe.png $png | Out-Null
            $p = Measure-NonBlack $png
            $sf = Join-Path $OutDir "$key-surfaceflinger.txt"
            $side = @(Select-String -Path $sf -Pattern 'composition type=SIDEBAND' -SimpleMatch).Count
            $secure = @(Select-String -Path $sf -Pattern 'isSecure=true' -SimpleMatch).Count
            $winSecure = @(Select-String -Path (Join-Path $OutDir "$key-window.txt") -Pattern 'SECURE' -SimpleMatch).Count
            Write-Host "   $key : screencap $p %, Sideband-Ebenen $side, sichere Ebenen $secure, FLAG_SECURE-Fenster $winSecure"
        }
        Start-Sleep -Seconds 2
    }
    Complete-ProbeApp
}

Write-Section 'Fertig'
Write-Host "Alle Dateien: $OutDir"
