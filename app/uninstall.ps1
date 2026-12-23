<#
AirGrabber uninstaller (Windows PowerShell 5.1). Windows' "Installed apps" runs it through the
UninstallString that install.ps1 registers:

    powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "<install>\app\uninstall.ps1"

It removes the install folder it lives in (this file's parent's parent), this install's Start menu
(AirGrabber and MediaForge), desktop and Startup-folder (start with Windows) shortcuts, its Explorer right-click menu ("MediaForge",
only when it starts this install), its place in Explorer's "Open with" (AirGrabber player, likewise) and its "Installed apps" entry, and, when the user agrees, the
library and settings in %LOCALAPPDATA%\AirGrabber (or $env:AIRGRABBER_DATA_DIR). AirGrabber's own
Prowlarr (the prowlarr folder in it, a program AirGrabber fetched, not your data) always goes, and so does
its FlareSolverr (the flaresolverr folder, about 380 MB, only there when "More sites" was switched on).

-Quiet: no dialogs, and the library and settings are kept (testing and QuietUninstallString).

A folder without main.py, or with a tests folder (a development copy), is never removed.
No &&, ternaries or ?? operators (PowerShell 5.1).
#>
[CmdletBinding()]
param(
    [switch]$Quiet
)

$UninstallKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\AirGrabber'
$Title = 'Uninstall AirGrabber'
# The Explorer right-click menu (BASES in app/forge/context_menu.py), under HKEY_CURRENT_USER.
$MenuKeys = @(
    'HKCU:\Software\Classes\*\shell\MediaForge',
    'HKCU:\Software\Classes\Directory\shell\MediaForge'
)

# Explorer's "Open with" AirGrabber player (app/services/open_with.py), under HKEY_CURRENT_USER:
# the ProgID and its value in each video extension's OpenWithProgids (local_files.VIDEO_SUFFIXES).
$OpenWithProgId = 'AirGrabber.Video'
$OpenWithKey = 'HKCU:\Software\Classes\AirGrabber.Video'
$VideoSuffixes = @('.avi', '.flv', '.m2ts', '.m4v', '.mkv', '.mov', '.mp4', '.mpeg', '.mpg', '.ts', '.webm', '.wmv')

function Normalize-Path([string]$Path) {
    return [IO.Path]::GetFullPath($Path).TrimEnd('\')
}

function Test-SamePath([string]$A, [string]$B) {
    if (-not $A -or -not $B) { return $false }
    try {
        return [string]::Equals((Normalize-Path $A), (Normalize-Path $B), [StringComparison]::OrdinalIgnoreCase)
    } catch {
        return $false
    }
}

function Show-Dialog([string]$Text, [string]$Buttons = 'OK', [string]$Icon = 'Information', [string]$Default = 'Button1') {
    # Returns the button pressed ('Yes', 'No', 'Retry', ...); in -Quiet only writes the text.
    Write-Host $Text
    if ($Quiet) { return 'None' }
    $owner = New-Object System.Windows.Forms.Form
    $owner.TopMost = $true  # the uninstaller runs with a hidden window; keep dialogs in front
    try {
        $result = [System.Windows.Forms.MessageBox]::Show($owner, $Text, $Title,
            [System.Windows.Forms.MessageBoxButtons]$Buttons,
            [System.Windows.Forms.MessageBoxIcon]$Icon,
            [System.Windows.Forms.MessageBoxDefaultButton]$Default)
        return $result.ToString()
    } finally {
        $owner.Dispose()
    }
}

function Get-AppProcesses([string]$MainPy) {
    $found = @()
    $all = @(Get-CimInstance -ClassName Win32_Process -Filter "Name = 'python.exe' OR Name = 'pythonw.exe'" -ErrorAction SilentlyContinue)
    foreach ($process in $all) {
        $line = $process.CommandLine
        if ($line -and $line.IndexOf($MainPy, [StringComparison]::OrdinalIgnoreCase) -ge 0) {
            $found += $process
        }
    }
    return $found
}

function Close-App([string]$MainPy) {
    # $true once no AirGrabber from this folder is running; $false when the user gives up.
    while ($true) {
        $running = @(Get-AppProcesses $MainPy)
        if ($running.Count -eq 0) { return $true }
        foreach ($item in $running) {
            $process = Get-Process -Id $item.ProcessId -ErrorAction SilentlyContinue
            if ($process) { $null = $process.CloseMainWindow() }
        }
        $deadline = (Get-Date).AddSeconds(15)
        while ((Get-Date) -lt $deadline -and @(Get-AppProcesses $MainPy).Count -gt 0) {
            Start-Sleep -Milliseconds 500
        }
        if (@(Get-AppProcesses $MainPy).Count -eq 0) { return $true }
        if ($Quiet) {
            Write-Host 'AirGrabber is still running, so it was not removed. Close it and try again.'
            return $false
        }
        $answer = Show-Dialog 'AirGrabber is still open. Close AirGrabber first, then press Retry.' 'RetryCancel' 'Warning'
        if ($answer -ne 'Retry') { return $false }
    }
}

function Get-FirstArgument([string]$Arguments) {
    # The text inside the first pair of quotes ('"<install>\main.py" --tray' gives
    # '<install>\main.py'), else the whole trimmed text. As first_argument in
    # app/services/app_identity.py.
    if (-not $Arguments) { return '' }
    $text = $Arguments.Trim()
    if (-not $text.StartsWith('"')) { return $text }
    $end = $text.IndexOf('"', 1)
    if ($end -lt 0) { return $text.Substring(1) }
    return $text.Substring(1, $end - 1)
}

function Remove-OwnProwlarr([string]$DataDir) {
    # AirGrabber's own Prowlarr (app\services\builtin_prowlarr.py): a program fetched into
    # <data>\prowlarr, so it goes whatever is chosen about the library and settings. It ends with
    # AirGrabber; one that is somehow still running is stopped first, or its files can't go.
    $folder = Join-Path $DataDir 'prowlarr'
    if (-not (Test-Path -LiteralPath $folder)) { return }
    $prefix = $folder.TrimEnd('\') + '\'
    foreach ($process in @(Get-Process -ErrorAction SilentlyContinue)) {
        $path = $null
        try { $path = $process.Path } catch { $path = $null }
        if ($path -and $path.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) {
            Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue
        }
    }
    Start-Sleep -Milliseconds 500
    Remove-Item -LiteralPath $folder -Recurse -Force -ErrorAction SilentlyContinue
}

function Remove-OwnFlareSolverr([string]$DataDir) {
    # AirGrabber's own FlareSolverr (app\services\builtin_flaresolverr.py, only there once "More sites" was
    # switched on): a program fetched into <data>\flaresolverr with its own Chrome, so it goes whatever is
    # chosen about the library. It ends with AirGrabber; one still running (Chrome too) is stopped first.
    $folder = Join-Path $DataDir 'flaresolverr'
    if (-not (Test-Path -LiteralPath $folder)) { return }
    $prefix = $folder.TrimEnd('\') + '\'
    foreach ($process in @(Get-Process -ErrorAction SilentlyContinue)) {
        $path = $null
        try { $path = $process.Path } catch { $path = $null }
        if ($path -and $path.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) {
            Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue
        }
    }
    Start-Sleep -Milliseconds 500
    Remove-Item -LiteralPath $folder -Recurse -Force -ErrorAction SilentlyContinue
}

function Remove-Shortcut([string]$Path, [string]$MainPy) {
    # Only removes a shortcut that starts this install (never one for another copy), whatever
    # options follow main.py (the Startup shortcut adds --tray).
    if (-not (Test-Path -LiteralPath $Path)) { return }
    try {
        $shell = New-Object -ComObject WScript.Shell
        $arguments = $shell.CreateShortcut($Path).Arguments
    } catch {
        return
    }
    if (-not $arguments) { return }
    if (Test-SamePath (Get-FirstArgument $arguments) $MainPy) {
        Remove-Item -LiteralPath $Path -Force -ErrorAction SilentlyContinue
    }
}

function Test-MenuOwned([string]$Command, [string]$MainPy) {
    # Whether a right-click menu command starts this install: its quoted main.py, letter case
    # aside (as starts_copy in app/forge/context_menu.py).
    if (-not $Command -or -not $MainPy) { return $false }
    return ($Command.IndexOf('"' + $MainPy + '"', [StringComparison]::OrdinalIgnoreCase) -ge 0)
}

function Get-MenuCommand([string]$Base) {
    # The command line of the first entry under a menu key; '' when there is none.
    $shellKey = $Base + '\shell'
    if (-not (Test-Path -LiteralPath $shellKey)) { return '' }
    $first = @(Get-ChildItem -LiteralPath $shellKey -ErrorAction SilentlyContinue | Sort-Object PSChildName | Select-Object -First 1)
    if ($first.Count -eq 0) { return '' }
    try {
        return [string](Get-ItemProperty -LiteralPath ($first[0].PSPath + '\command') -ErrorAction Stop).'(default)'
    } catch {
        return ''
    }
}

function Remove-MenuKey([string]$Base) {
    Remove-Item -LiteralPath $Base -Recurse -Force -ErrorAction SilentlyContinue
}

function Remove-Menu([string]$MainPy, [string[]]$Keys) {
    # Removes each right-click menu key whose first command starts this install; one that starts
    # another copy, or the old MediaForge, stays. Done here, not through Python, so it also works
    # when Python has been removed already.
    foreach ($base in $Keys) {
        if (Test-MenuOwned (Get-MenuCommand $base) $MainPy) { Remove-MenuKey $base }
    }
}

function Remove-OpenWith([string]$MainPy) {
    # Only when its command starts this install (a development copy's, or another install's, stays).
    $command = ''
    try {
        $command = [string](Get-ItemProperty -LiteralPath ($OpenWithKey + '\shell\open\command') -ErrorAction Stop).'(default)'
    } catch {
        $command = ''
    }
    if (-not (Test-MenuOwned $command $MainPy)) { return }
    Remove-Item -LiteralPath $OpenWithKey -Recurse -Force -ErrorAction SilentlyContinue
    foreach ($suffix in $VideoSuffixes) {
        $key = 'HKCU:\Software\Classes\' + $suffix + '\OpenWithProgids'
        Remove-ItemProperty -LiteralPath $key -Name $OpenWithProgId -ErrorAction SilentlyContinue
    }
}

function Remove-DesktopApp([string]$InstallDir) {
    # Stage 5's desktop app (<install>\desktop\AirGrabber.exe): closed, so its folder can go, and
    # HKCU\Software\AirGrabber's DesktopApp / ServerStart removed when they are this install's.
    $exe = Join-Path $InstallDir 'desktop\AirGrabber.exe'
    foreach ($process in @(Get-Process -Name 'AirGrabber' -ErrorAction SilentlyContinue)) {
        $path = ''
        try { $path = [string]$process.Path } catch { $path = '' }
        if ($path -and ((Normalize-Path $path) -eq (Normalize-Path $exe))) {
            Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue
        }
    }
    $key = 'HKCU:\Software\AirGrabber'
    $value = ''
    try {
        $value = [string](Get-ItemProperty -LiteralPath $key -ErrorAction Stop).DesktopApp
    } catch {
        $value = ''
    }
    if ($value -and ((Normalize-Path $value) -eq (Normalize-Path $exe))) {
        Remove-ItemProperty -LiteralPath $key -Name 'DesktopApp' -ErrorAction SilentlyContinue
        Remove-ItemProperty -LiteralPath $key -Name 'ServerStart' -ErrorAction SilentlyContinue
    }
    # With the old window chosen DesktopApp is gone but ServerStart stays: removed when it starts
    # this install's main.py.
    $start = ''
    try {
        $start = [string](Get-ItemProperty -LiteralPath $key -ErrorAction Stop).ServerStart
    } catch {
        $start = ''
    }
    $main = (Join-Path $InstallDir 'main.py').ToLowerInvariant()
    if ($start -and $start.ToLowerInvariant().Contains($main)) {
        Remove-ItemProperty -LiteralPath $key -Name 'ServerStart' -ErrorAction SilentlyContinue
    }
}

function Uninstall-AirGrabber {
    $ErrorActionPreference = 'Stop'
    if (-not $Quiet) { Add-Type -AssemblyName System.Windows.Forms }

    $installDir = Normalize-Path (Split-Path -Parent $PSScriptRoot)
    $mainPy = Join-Path $installDir 'main.py'
    if (-not (Test-Path -LiteralPath $mainPy -PathType Leaf)) {
        $null = Show-Dialog "This does not look like an AirGrabber installation, so nothing was removed:`n$installDir" 'OK' 'Warning'
        return
    }
    if (Test-Path -LiteralPath (Join-Path $installDir 'nightwatch.edition')) {
        # The owner's test copy (app/identity.py): its shortcuts and data are not the real one's.
        $null = Show-Dialog "This is the AirGrabber test copy, so nothing was removed. Delete its folder yourself:`n$installDir" 'OK' 'Warning'
        return
    }
    if (Test-Path -LiteralPath (Join-Path $installDir 'tests')) {
        $null = Show-Dialog "This is a development copy of AirGrabber, so nothing was removed:`n$installDir" 'OK' 'Warning'
        return
    }

    if (-not $Quiet) {
        $answer = Show-Dialog 'Uninstall AirGrabber?' 'YesNo' 'Question'
        if ($answer -ne 'Yes') { return }
    }

    if (-not (Close-App $mainPy)) { return }

    $dataDir = $env:AIRGRABBER_DATA_DIR
    if (-not $dataDir) { $dataDir = Join-Path $env:LOCALAPPDATA 'AirGrabber' }
    $removeData = $false
    if (-not $Quiet) {
        $answer = Show-Dialog "Also delete your library and settings? Your followed shows, download history and settings will be gone." 'YesNo' 'Question' 'Button2'
        $removeData = ($answer -eq 'Yes')
    }

    Remove-OwnProwlarr $dataDir
    Remove-OwnFlareSolverr $dataDir

    # Leave the folder before deleting it.
    Set-Location -LiteralPath ([IO.Path]::GetTempPath())
    [Environment]::CurrentDirectory = [IO.Path]::GetTempPath()

    Remove-Shortcut (Join-Path ([Environment]::GetFolderPath('Programs')) 'AirGrabber.lnk') $mainPy
    Remove-Shortcut (Join-Path ([Environment]::GetFolderPath('Desktop')) 'AirGrabber.lnk') $mainPy
    # Start with Windows (app/services/startup.py): "<install>\main.py" --tray
    Remove-Shortcut (Join-Path ([Environment]::GetFolderPath('Startup')) 'AirGrabber.lnk') $mainPy
    # MediaForge (D8): "<install>\main.py" --forge; the old MediaForge's own MediaForge.lnk stays.
    Remove-Shortcut (Join-Path ([Environment]::GetFolderPath('Programs')) 'MediaForge.lnk') $mainPy
    Remove-Menu $mainPy $MenuKeys
    Remove-OpenWith $mainPy
    Remove-DesktopApp $installDir

    Remove-Item -LiteralPath $installDir -Recurse -Force -ErrorAction SilentlyContinue
    $leftOver = Test-Path -LiteralPath $installDir

    if (Test-Path -LiteralPath $UninstallKey) {
        $location = (Get-ItemProperty -LiteralPath $UninstallKey -ErrorAction SilentlyContinue).InstallLocation
        if (Test-SamePath $location $installDir) {
            Remove-Item -LiteralPath $UninstallKey -Recurse -Force
        }
    }

    $dataLeftOver = $false
    if ($removeData -and (Test-Path -LiteralPath $dataDir)) {
        Remove-Item -LiteralPath $dataDir -Recurse -Force -ErrorAction SilentlyContinue
        $dataLeftOver = Test-Path -LiteralPath $dataDir
    }

    $message = 'AirGrabber was removed. Python and any helper programs (like Prowlarr or qBittorrent) are still installed; you can remove them under Installed apps.'
    if ($leftOver) {
        $message += "`n`nSome files could not be removed. You can delete this folder yourself:`n$installDir"
    }
    if ($dataLeftOver) {
        $message += "`n`nSome of your library and settings could not be removed. You can delete this folder yourself:`n$dataDir"
    }
    if ($Quiet) {
        Write-Host $message
    } else {
        $null = Show-Dialog $message 'OK' 'Information'
    }
}

try {
    Uninstall-AirGrabber
} catch {
    $null = Show-Dialog "AirGrabber could not be uninstalled: $($_.Exception.Message)" 'OK' 'Error'
}
