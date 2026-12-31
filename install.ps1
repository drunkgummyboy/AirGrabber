<#
AirGrabber installer for Windows 10/11. Open Windows PowerShell (Start, type powershell) and run:

    irm is.gd/airgrabber | iex

(is.gd/airgrabber is a short link to https://raw.githubusercontent.com/drunkgummyboy/AirGrabber/main/install.ps1)

(Not via the Run dialog: security software blocks download commands started from Win+R, because
scam pages ask people to paste them there.)

Sets up winget (Windows' app installer) when it is missing, installs Python 3.13 when no
Python 3.13+ is found, downloads AirGrabber into %LOCALAPPDATA%\Programs\AirGrabber, installs its
packages, adds Start menu and desktop shortcuts, registers it under Windows' "Installed apps"
(current user; uninstaller: app\uninstall.ps1) and starts it. Running it again reinstalls the latest
version. Your library and settings live in %LOCALAPPDATA%\AirGrabber and are never touched.

The Microsoft Store's Python is skipped: it writes AppData into a private copy of its own, so
qBittorrent couldn't find the downloads AirGrabber handed it. A library it kept there is brought
over once, when %LOCALAPPDATA%\AirGrabber has none yet.

MediaForge (the file renamer inside AirGrabber) gets a Start menu shortcut of its own (a
MediaForge.lnk of another program, like the old MediaForge, is left alone), and a new install
turns on its Explorer right-click menu for files and folders.

When Windows has no program for magnet links and .torrent files yet, it installs qBittorrent (the
free program AirGrabber downloads with; Windows may ask for permission) and sets it up for
AirGrabber, so downloads start without a pop-up for each one: -NoQBittorrent skips that. A torrent
program that is already there is left alone, and a failed qBittorrent install doesn't stop the
AirGrabber install (AirGrabber offers qBittorrent again when it starts).

When no 64-bit VLC is installed, it installs VLC (the free video program AirGrabber's own player
runs on; Windows may ask for permission) the same way: -NoVLC skips that. It looks where the
player looks (Program Files, then Program Files (x86): a libvlc.dll built for 64 bits), so a VLC
that is only 32-bit counts as missing, and a failed VLC install is only a line. The uninstaller
never removes VLC.

Prowlarr (more torrent sites) comes with AirGrabber now: it fetches its own copy after it starts
and runs it quietly in the background, so nothing is asked or installed here. A Prowlarr that is
already installed is used instead. -NoProwlarr keeps AirGrabber from bringing one (-Prowlarr does
nothing any more). When the install fails, a window says so as well as the console.

-Beta takes the beta branch's files instead of the release's (when there is no beta yet, the release's) and has AirGrabber
store the choice (main.py --update-channel beta), so it keeps following the beta; without it nothing about that choice changes.
The command to paste is in README.md ("Release or beta").

Written for Windows PowerShell 5.1 (what a new PC has): no &&, ternaries or ?? operators. ASCII only,
so a copy run with -File (no BOM) reads the same.
#>
[CmdletBinding()]
param(
    [string]$InstallDir = (Join-Path $env:LOCALAPPDATA 'Programs\AirGrabber'),
    [string]$Archive,      # install from this .zip instead of downloading it (testing)
    [switch]$NoShortcuts,
    [switch]$NoLaunch,
    [switch]$Prowlarr,
    [switch]$NoProwlarr,
    [switch]$NoQBittorrent,
    [switch]$NoVLC,
    [switch]$Beta          # the beta branch's files, and the choice stored (docs/companion/2026-12-31-release-and-beta-contract.md)
)

$Repo = 'drunkgummyboy/AirGrabber'
$Branch = 'main'
$ArchiveUrl = "https://codeload.github.com/$Repo/zip/refs/heads/$Branch"
$BetaArchiveUrl = "https://codeload.github.com/$Repo/zip/refs/heads/beta"
$AppEntries = @('main.py', 'requirements.txt', 'app')  # keep in step with app/services/updates.py
$IconPath = 'app\assets\airgrabber.ico'                # keep in step with app/ui/branding.py
$AppId = 'drunkgummyboy.AirGrabber'                    # keep in step with app/identity.py (APP_USER_MODEL_ID)
$AppIdHelper = 'app\shortcut_app_id.cs'                # also app/services/powershell.py (SHORTCUT_HELPER)
$ForgeAppId = 'drunkgummyboy.AirGrabber.MediaForge'    # keep in step with app/forge/shortcut.py (APP_USER_MODEL_ID)
$ForgeIconPath = 'app\assets\forge\MediaForge.ico'     # keep in step with app/forge/shortcut.py (ICON_PATH)
$PythonFallback = '3.13.15'                            # python.org build used when winget can't
$UninstallKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\AirGrabber'
# winget for PCs without it: App Installer (which brings winget.exe) from winget's own release, plus
# the frameworks that release lists in DesktopAppInstaller_Dependencies.json and ships in
# DesktopAppInstaller_Dependencies.zip (v1.29: VCLibs 14.00, VCLibs UWPDesktop, Windows App Runtime
# 1.8; no UI.Xaml any more). Pinned, so the two downloads always belong together.
$WingetRelease = 'https://github.com/microsoft/winget-cli/releases/download/v1.29.380'
$AppInstallerFamily = 'Microsoft.DesktopAppInstaller_8wekyb3d8bbwe'

function Write-Step([string]$Message) {
    Write-Host "==> $Message" -ForegroundColor Cyan
}

function Add-WindowsAppsToPath {
    # winget.exe is an app alias in %LOCALAPPDATA%\Microsoft\WindowsApps, which a fresh session's
    # PATH may not have yet.
    $apps = Join-Path $env:LOCALAPPDATA 'Microsoft\WindowsApps'
    $path = [string]$env:PATH
    foreach ($entry in $path.Split(';')) {
        if ($entry.Trim().TrimEnd('\') -eq $apps) { return }
    }
    if ($path) { $env:PATH = $path.TrimEnd(';') + ';' + $apps } else { $env:PATH = $apps }
}

function Test-Winget {
    return [bool](Get-Command winget.exe -ErrorAction SilentlyContinue)
}

function Wait-Winget([int]$Seconds) {
    # $true once winget.exe can be found; Windows may add the alias a moment after an install.
    for ($second = 0; $second -lt $Seconds; $second++) {
        if (Test-Winget) { return $true }
        Start-Sleep -Seconds 1
    }
    return (Test-Winget)
}

function Get-WingetArchitecture {
    # winget's frameworks come per processor: arm64 on an ARM PC, else x64.
    if ($env:PROCESSOR_ARCHITECTURE -eq 'ARM64' -or $env:PROCESSOR_ARCHITEW6432 -eq 'ARM64') { return 'arm64' }
    return 'x64'
}

function Install-WingetFromGitHub {
    # Downloads App Installer and its frameworks from winget's release ($WingetRelease) and adds the
    # frameworks for this PC's processor, then App Installer. Throws when App Installer could not be
    # added. The downloads are removed either way.
    $arch = Get-WingetArchitecture
    $work = Join-Path ([IO.Path]::GetTempPath()) ('airgrabber-winget-' + [guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $work | Out-Null
    try {
        Write-Host '    Downloading it from Microsoft (about 300 MB, so this can take a few minutes).'
        $frameworksZip = Join-Path $work 'DesktopAppInstaller_Dependencies.zip'
        $bundle = Join-Path $work "$AppInstallerFamily.msixbundle"
        Invoke-WebRequest -Uri "$WingetRelease/DesktopAppInstaller_Dependencies.zip" -OutFile $frameworksZip -UseBasicParsing
        Invoke-WebRequest -Uri "$WingetRelease/$AppInstallerFamily.msixbundle" -OutFile $bundle -UseBasicParsing
        $unpacked = Join-Path $work 'dependencies'
        Expand-Archive -LiteralPath $frameworksZip -DestinationPath $unpacked -Force
        # By name: both VCLibs come before the Windows App Runtime.
        $frameworks = @(Get-ChildItem -LiteralPath (Join-Path $unpacked $arch) -Filter '*.appx' | Sort-Object Name)
        if ($frameworks.Count -eq 0) { throw "winget's download has no frameworks for $arch." }
        foreach ($framework in $frameworks) {
            try {
                $null = Add-AppxPackage -Path $framework.FullName
            } catch {
                # Mostly "a higher version is already installed", which App Installer can use too.
                Write-Verbose ('Framework ' + $framework.Name + ' not added: ' + $_.Exception.Message)
            }
        }
        $null = Add-AppxPackage -Path $bundle
    } finally {
        Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
    }
}

function Initialize-Winget {
    # Makes sure winget is there (it installs Python and qBittorrent): registers the App
    # Installer that comes with Windows but may not be set up yet (common on a new Windows 11), else
    # downloads it from Microsoft. Never fails the install: without winget, Python comes from
    # python.org and AirGrabber offers qBittorrent again. Returns
    # 'found', 'registered', 'downloaded' or 'failed'.
    $ErrorActionPreference = 'Stop'  # every failure below lands in a catch
    try {
        Add-WindowsAppsToPath
    } catch {
        Write-Verbose ('WindowsApps not added to PATH: ' + $_.Exception.Message)
    }
    if (Test-Winget) { return 'found' }

    Write-Step "Getting Windows' app installer (winget)..."
    $registered = $false
    try {
        $null = Add-AppxPackage -RegisterByFamilyName -MainPackage $AppInstallerFamily
        $registered = $true
    } catch {
        Write-Verbose ('App Installer not registered: ' + $_.Exception.Message)
    }
    $wait = 0
    if ($registered) { $wait = 5 }
    if (Wait-Winget $wait) { return 'registered' }

    try {
        $null = Install-WingetFromGitHub
        if (Wait-Winget 10) { return 'downloaded' }
    } catch {
        Write-Verbose ('winget not downloaded: ' + $_.Exception.Message)
    }
    Write-Host "Couldn't add winget; continuing without it." -ForegroundColor Yellow
    return 'failed'
}

function Test-Python([string]$Exe, [switch]$Tested) {
    # The real interpreter path when $Exe is Python 3.13+ with tkinter (with -Tested: exactly
    # 3.13, the version AirGrabber is tested on), else $null. Never the Microsoft Store's Python
    # (it lives under WindowsApps): its AppData writes are private to it, so other programs (like
    # qBittorrent opening a download's .torrent) can't find them.
    if (-not $Exe -or -not (Test-Path -LiteralPath $Exe)) { return $null }
    # In Windows PowerShell 5.1, stderr from a redirected native command is a terminating error
    # under 'Stop'; a Python without tkinter must just be skipped.
    $ErrorActionPreference = 'Continue'
    $wanted = 'sys.version_info[:2] == (3, 13)'
    if (-not $Tested) { $wanted = 'sys.version_info >= (3, 13)' }
    $wanted += ' and ''windowsapps'' not in sys.prefix.lower()'
    # The path travels as hex of its UTF-8 bytes: Python and Windows PowerShell 5.1 use different
    # code pages for a pipe, which garbled user folders like "Juergen" spelt with an umlaut.
    $probe = "import sys, tkinter; print(sys.executable.encode('utf-8').hex()) if $wanted else sys.exit(1)"
    $real = & $Exe -c $probe 2>$null
    if ($LASTEXITCODE -ne 0 -or -not $real) { return $null }
    $hex = ([string]($real | Select-Object -Last 1)).Trim()
    if ($hex.Length -eq 0 -or ($hex.Length % 2) -ne 0) { return $null }
    $bytes = New-Object byte[] ($hex.Length / 2)
    for ($i = 0; $i -lt $bytes.Length; $i++) {
        $bytes[$i] = [Convert]::ToByte($hex.Substring($i * 2, 2), 16)
    }
    return [Text.Encoding]::UTF8.GetString($bytes)
}

function Find-Python {
    $ErrorActionPreference = 'Continue'  # see Test-Python
    $candidates = New-Object System.Collections.Generic.List[string]
    $launcher = Get-Command py.exe -ErrorAction SilentlyContinue
    if ($launcher) {
        # "py -0p" lists every registered install: " -V:3.13 *   C:\...\python.exe"
        foreach ($line in (& $launcher.Source -0p 2>$null)) {
            if ($line -match '([A-Za-z]:\\.+?python\.exe)\s*$') { $candidates.Add($Matches[1]) }
        }
    }
    foreach ($root in @((Join-Path $env:LOCALAPPDATA 'Programs\Python'), $env:ProgramFiles)) {
        if ($root -and (Test-Path -LiteralPath $root)) {
            Get-ChildItem -LiteralPath $root -Directory -Filter 'Python3*' -ErrorAction SilentlyContinue |
                Sort-Object Name -Descending |
                ForEach-Object { $candidates.Add((Join-Path $_.FullName 'python.exe')) }
        }
    }
    foreach ($command in @(Get-Command python.exe -All -ErrorAction SilentlyContinue)) {
        $candidates.Add($command.Source)
    }
    # Prefer the tested Python 3.13; a newer one is only used when 3.13 isn't there.
    foreach ($candidate in $candidates) {
        $python = Test-Python $candidate -Tested
        if ($python) { return $python }
    }
    foreach ($candidate in $candidates) {
        $python = Test-Python $candidate
        if ($python) { return $python }
    }
    return $null
}

function Install-Python {
    Write-Step 'Installing Python, which AirGrabber runs on (only needed once; this can take a few minutes)'
    $winget = Get-Command winget.exe -ErrorAction SilentlyContinue
    if ($winget) {
        # Out-Host: winget's output must not become part of this function's return value.
        & $winget.Source install --id Python.Python.3.13 --exact --source winget --scope user --silent `
            --accept-package-agreements --accept-source-agreements | Out-Host
        $python = Find-Python
        if ($python) { return $python }
        Write-Host 'That did not work; trying another way to install Python.' -ForegroundColor Yellow
    }
    $url = "https://www.python.org/ftp/python/$PythonFallback/python-$PythonFallback-amd64.exe"
    $setup = Join-Path ([IO.Path]::GetTempPath()) "python-$PythonFallback-amd64.exe"
    Invoke-WebRequest -Uri $url -OutFile $setup -UseBasicParsing
    try {
        $process = Start-Process -FilePath $setup -Wait -PassThru -ArgumentList @(
            '/quiet', 'InstallAllUsers=0', 'PrependPath=1', 'Include_launcher=1', 'Include_test=0'
        )
        if ($process.ExitCode -ne 0) { throw "Python could not be installed (error code $($process.ExitCode))." }
    } finally {
        Remove-Item -LiteralPath $setup -Force -ErrorAction SilentlyContinue
    }
    $python = Find-Python
    if (-not $python) { throw 'Python was installed, but cannot be found yet. Please run the install command again.' }
    return $python
}

function Copy-StoreData([string]$Local) {
    # The Microsoft Store's Python kept AirGrabber's data in its private copy of AppData
    # (Packages\PythonSoftwareFoundation.Python.*\LocalCache\Local\AirGrabber); the normal Python
    # reads the real folder. Bring the newest such library over, only while the real folder has
    # none. $true when it did.
    $real = Join-Path $Local 'AirGrabber'
    if (Test-Path -LiteralPath (Join-Path $real 'airgrabber.db')) { return $false }
    $packages = Join-Path $Local 'Packages'
    if (-not (Test-Path -LiteralPath $packages)) { return $false }
    $found = @(
        Get-ChildItem -LiteralPath $packages -Directory -Filter 'PythonSoftwareFoundation.Python.*' -ErrorAction SilentlyContinue |
            ForEach-Object { Join-Path $_.FullName 'LocalCache\Local\AirGrabber' } |
            Where-Object { Test-Path -LiteralPath (Join-Path $_ 'airgrabber.db') } |
            Sort-Object { (Get-Item -LiteralPath (Join-Path $_ 'airgrabber.db')).LastWriteTime } -Descending
    )
    if ($found.Count -eq 0) { return $false }
    $null = New-Item -ItemType Directory -Force -Path $real
    # A database goes over with its own -wal / -shm only: one that is left in the real folder
    # (a start of the normal Python that never finished) is put aside, never mixed with the copy
    # (the app does the same at its start: app/db_guard.py).
    $stamp = Get-Date -Format 'yyyyMMdd'
    foreach ($left in @(Get-ChildItem -LiteralPath $real -Recurse -Force -File -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -match '\.db-(wal|shm)$' })) {
        Rename-Item -LiteralPath $left.FullName -NewName ($left.Name + '.stray-' + $stamp) -Force
    }
    foreach ($item in @(Get-ChildItem -LiteralPath $found[0] -Force)) {
        Copy-Item -LiteralPath $item.FullName -Destination (Join-Path $real $item.Name) -Recurse -Force
    }
    return $true
}

function Get-AppArchive([string]$Path) {
    # The release's files (the main branch); with -Beta the beta branch's, and the release's when there is none yet.
    if ($Beta) {
        try {
            Invoke-WebRequest -Uri $BetaArchiveUrl -OutFile $Path -UseBasicParsing
            return
        } catch {
            Write-Host '    There is no beta version to download yet, so the release is installed.' -ForegroundColor Yellow
            Remove-Item -LiteralPath $Path -Force -ErrorAction SilentlyContinue
        }
    }
    Invoke-WebRequest -Uri $ArchiveUrl -OutFile $Path -UseBasicParsing
}

function Install-App {
    $work = Join-Path ([IO.Path]::GetTempPath()) ('airgrabber-' + [guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $work | Out-Null
    try {
        if ($Archive) {
            $zip = (Resolve-Path -LiteralPath $Archive).Path
        } else {
            Write-Step 'Downloading AirGrabber'
            $zip = Join-Path $work 'airgrabber.zip'
            Get-AppArchive $zip
        }
        $unpacked = Join-Path $work 'unpacked'
        Expand-Archive -LiteralPath $zip -DestinationPath $unpacked -Force
        $source = @(Get-ChildItem -LiteralPath $unpacked -Directory)
        if ($source.Count -ne 1) { throw 'The download looks damaged. Please try again.' }
        foreach ($entry in $AppEntries) {
            if (-not (Test-Path -LiteralPath (Join-Path $source[0].FullName $entry))) {
                throw "The download is incomplete ($entry is missing). Please try again."
            }
        }
        Write-Step 'Copying AirGrabber to your computer'
        New-Item -ItemType Directory -Path $InstallDir -Force | Out-Null
        foreach ($entry in $AppEntries) {
            $target = Join-Path $InstallDir $entry
            if (Test-Path -LiteralPath $target) { Remove-Item -LiteralPath $target -Recurse -Force }
            Copy-Item -LiteralPath (Join-Path $source[0].FullName $entry) -Destination $target -Recurse
        }
    } finally {
        Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
    }
}

function New-Shortcut([string]$Path, [string]$PythonW) {
    $shell = New-Object -ComObject WScript.Shell
    $link = $shell.CreateShortcut($Path)
    $link.TargetPath = $PythonW
    $link.Arguments = '"' + (Join-Path $InstallDir 'main.py') + '"'
    $link.WorkingDirectory = $InstallDir
    $link.IconLocation = (Join-Path $InstallDir $IconPath) + ',0'
    $link.Description = 'Track your shows. Grab your movies.'
    $link.Save()
    Set-ShortcutAppId $Path
}

function New-ForgeShortcut([string]$Path, [string]$PythonW) {
    # MediaForge's Start-menu shortcut (D8): "<install>\main.py" --forge opens MediaForge's page,
    # with MediaForge's icon and its own AppUserModelID
    # (app/forge/shortcut.py). A MediaForge.lnk that starts another program (the old MediaForge's)
    # is left alone; AirGrabber makes this one itself once that has gone.
    $mainPy = Join-Path $InstallDir 'main.py'
    $shell = New-Object -ComObject WScript.Shell
    if (Test-Path -LiteralPath $Path) {
        $existing = ''
        try { $existing = [string]$shell.CreateShortcut($Path).Arguments } catch { $existing = '' }
        if ($existing.IndexOf('"' + $mainPy + '"', [StringComparison]::OrdinalIgnoreCase) -lt 0) { return }
    }
    $link = $shell.CreateShortcut($Path)
    $link.TargetPath = $PythonW
    $link.Arguments = '"' + $mainPy + '" --forge'
    $link.WorkingDirectory = $InstallDir
    $link.IconLocation = (Join-Path $InstallDir $ForgeIconPath) + ',0'
    $link.Description = 'Rename and organise video files'
    $link.Save()
    # Set-ShortcutAppId writes $AppId: here MediaForge's (a local of this function, which it sees).
    $AppId = $ForgeAppId
    Set-ShortcutAppId $Path
}

function Add-Shortcuts([string]$PythonW, [string]$Programs, [string]$Desktop) {
    # AirGrabber in the Start menu and on the desktop; MediaForge in the Start menu only.
    New-Shortcut (Join-Path $Programs 'AirGrabber.lnk') $PythonW
    New-Shortcut (Join-Path $Desktop 'AirGrabber.lnk') $PythonW
    New-ForgeShortcut (Join-Path $Programs 'MediaForge.lnk') $PythonW
}

function Set-ShortcutAppId([string]$Path) {
    # AirGrabber's AppUserModelID (app/identity.py) on the shortcut: Windows takes a notification's
    # name and icon from the Start-menu shortcut that has it, and taskbar pins group by it.
    # The C# helper comes with the app just installed, compiled once per run. Optional: without
    # it the shortcut still works (and AirGrabber adds the ID to its Start-menu shortcut itself).
    try {
        if (-not ('AirGrabber.ShortcutAppId' -as [type])) {
            $helper = (Resolve-Path -LiteralPath (Join-Path $InstallDir $AppIdHelper)).ProviderPath
            Add-Type -TypeDefinition ([IO.File]::ReadAllText($helper))
        }
        [AirGrabber.ShortcutAppId]::Set($Path, $AppId)
    } catch {
        Write-Verbose ('No AppUserModelID on ' + $Path + ': ' + $_.Exception.Message)
    }
}

function Register-Uninstaller {
    # The "Installed apps" entry (current user, so no administrator permission needed).
    # The app may later refresh DisplayVersion itself after a self-update, so keep the key path
    # and value names stable.
    $root = (Resolve-Path -LiteralPath $InstallDir).Path.TrimEnd('\')
    $version = ''
    $init = Join-Path $root 'app\__init__.py'
    if (Test-Path -LiteralPath $init) {
        $match = Select-String -LiteralPath $init -Pattern '^__version__\s*=\s*[''"]([^''"]+)[''"]' |
            Select-Object -First 1
        if ($match) { $version = $match.Matches[0].Groups[1].Value }
    }
    $bytes = (Get-ChildItem -LiteralPath $root -Recurse -File -Force -ErrorAction SilentlyContinue |
        Measure-Object -Property Length -Sum).Sum
    if (-not $bytes) { $bytes = 0 }
    $sizeKb = [int][Math]::Ceiling($bytes / 1KB)
    $uninstall = 'powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "' +
        (Join-Path $root 'app\uninstall.ps1') + '"'

    if (-not (Test-Path -LiteralPath $UninstallKey)) { New-Item -Path $UninstallKey -Force | Out-Null }
    $strings = [ordered]@{
        DisplayName          = 'AirGrabber'
        DisplayVersion       = $version
        Publisher            = 'drunkgummyboy'
        DisplayIcon          = (Join-Path $root $IconPath)
        InstallLocation      = $root
        URLInfoAbout         = "https://github.com/$Repo"
        UninstallString      = $uninstall
        QuietUninstallString = $uninstall + ' -Quiet'
    }
    foreach ($name in $strings.Keys) {
        New-ItemProperty -LiteralPath $UninstallKey -Name $name -Value $strings[$name] -PropertyType String -Force | Out-Null
    }
    $dwords = [ordered]@{ NoModify = 1; NoRepair = 1; EstimatedSize = $sizeKb }
    foreach ($name in $dwords.Keys) {
        New-ItemProperty -LiteralPath $UninstallKey -Name $name -Value $dwords[$name] -PropertyType DWord -Force | Out-Null
    }
}

function Initialize-SetupWindow {
    # $true when this PowerShell can show a window: a user's desktop, not started with
    # -NonInteractive, and Windows Forms loaded. Also makes the process DPI-aware (before its first
    # window) so the windows are sharp at 150 %; if that fails they still work, only blurry.
    $ErrorActionPreference = 'Stop'
    try {
        if (-not [Environment]::UserInteractive) { return $false }
        foreach ($argument in [Environment]::GetCommandLineArgs()) {
            $name = ([string]$argument).TrimStart('-', '/').ToLowerInvariant()
            if ($name.Length -ge 4 -and 'noninteractive'.StartsWith($name)) { return $false }  # -noni...
        }
        Add-Type -AssemblyName System.Windows.Forms, System.Drawing
    } catch {
        return $false
    }
    try {
        if (-not ('AirGrabberSetup.NativeMethods' -as [type])) {
            Add-Type -Namespace AirGrabberSetup -Name NativeMethods -MemberDefinition (
                '[DllImport("user32.dll")] public static extern bool SetProcessDPIAware();' +
                '[DllImport("dwmapi.dll")] public static extern int DwmSetWindowAttribute(' +
                'IntPtr hwnd, int attribute, ref int value, int size);')
        }
        $null = [AirGrabberSetup.NativeMethods]::SetProcessDPIAware()
    } catch {
        Write-Verbose ('Setup windows may look blurry: ' + $_.Exception.Message)
    }
    try { [Windows.Forms.Application]::EnableVisualStyles() } catch { }
    return $true
}

function Set-DarkTitleBar($Handle) {
    # Windows 10/11 dark title bar, as AirGrabber's own windows have (app/bootstrap.py). Optional.
    try {
        $on = 1
        foreach ($attribute in @(20, 19)) {  # DWMWA_USE_IMMERSIVE_DARK_MODE (19 before Windows 10 20H1)
            if ([AirGrabberSetup.NativeMethods]::DwmSetWindowAttribute($Handle, $attribute, [ref]$on, 4) -eq 0) { return }
        }
    } catch {
        Write-Verbose ('No dark title bar: ' + $_.Exception.Message)
    }
}

function New-SetupDialog {
    # An AirGrabber setup window in the app's dark style, not shown yet: a heading, paragraphs, an
    # optional small selectable details line, and buttons at the bottom right. $Buttons, left to
    # right: hashtables with Text, Result (a DialogResult name) and optionally Primary. Enter presses
    # the $AcceptResult button, Escape the $CancelResult one. Sizes are for 100 % (96 DPI); Windows
    # Forms scales them to the screen (AutoScaleMode Dpi).
    param(
        [string]$Heading,
        [string[]]$Paragraphs,
        [string]$Details = '',
        [object[]]$Buttons,
        [string]$AcceptResult,
        [string]$CancelResult
    )
    $background = [Drawing.ColorTranslator]::FromHtml('#161616')  # app/ui/theme.py BG
    $accent = [Drawing.ColorTranslator]::FromHtml('#4E6A85')      # ACCENT / EDGE
    $accentHover = [Drawing.ColorTranslator]::FromHtml('#427839') # ACCENT_HOVER
    $surface = [Drawing.ColorTranslator]::FromHtml('#242424')     # SURFACE (outlined button hover)
    $muted = [Drawing.ColorTranslator]::FromHtml('#A4B2C6')       # TEXT_MUTED
    $faint = [Drawing.ColorTranslator]::FromHtml('#8A8A8A')

    $form = New-Object Windows.Forms.Form
    $form.SuspendLayout()
    $form.AutoScaleDimensions = New-Object Drawing.SizeF(96, 96)
    $form.AutoScaleMode = [Windows.Forms.AutoScaleMode]::Dpi
    $form.Text = 'AirGrabber setup'
    $form.BackColor = $background
    $form.ForeColor = [Drawing.Color]::White
    $form.Font = New-Object Drawing.Font('Segoe UI', 10.5)
    $form.FormBorderStyle = [Windows.Forms.FormBorderStyle]::FixedDialog
    $form.MaximizeBox = $false
    $form.MinimizeBox = $false
    $form.StartPosition = [Windows.Forms.FormStartPosition]::CenterScreen
    $form.TopMost = $true  # above the PowerShell window
    $form.AutoSize = $true
    $form.AutoSizeMode = [Windows.Forms.AutoSizeMode]::GrowAndShrink
    $form.Padding = New-Object Windows.Forms.Padding(30, 26, 30, 24)

    # One 420-wide column (480 minus the padding); each row as tall as its text. 10 between the
    # blocks of text, 22 above the buttons.
    $table = New-Object Windows.Forms.TableLayoutPanel
    $table.ColumnCount = 1
    [void]$table.ColumnStyles.Add((New-Object Windows.Forms.ColumnStyle([Windows.Forms.SizeType]::Absolute, 420)))
    $table.AutoSize = $true
    $table.AutoSizeMode = [Windows.Forms.AutoSizeMode]::GrowAndShrink
    $table.Dock = [Windows.Forms.DockStyle]::Fill
    $table.Margin = New-Object Windows.Forms.Padding(0)
    $table.BackColor = $background
    $rows = New-Object System.Collections.Generic.List[object]

    $title = New-Object Windows.Forms.Label
    $title.Text = $Heading
    $title.Font = New-Object Drawing.Font('Segoe UI Semibold', 14)
    $title.Margin = New-Object Windows.Forms.Padding(0, 0, 0, 10)
    $rows.Add($title)
    foreach ($paragraph in $Paragraphs) {
        $label = New-Object Windows.Forms.Label
        $label.Text = $paragraph
        $label.ForeColor = $muted
        $label.Margin = New-Object Windows.Forms.Padding(0, 0, 0, 10)
        $rows.Add($label)
    }
    foreach ($label in $rows) {
        $label.AutoSize = $true  # with Dock Fill in the fixed-width column: wraps
        $label.Dock = [Windows.Forms.DockStyle]::Fill
        $label.UseMnemonic = $false  # an '&' is just text
    }
    $detailsBox = $null
    if ($Details) {
        # A borderless read-only text box: looks like a line of text, but can be selected and copied.
        $detailsBox = New-Object Windows.Forms.TextBox
        $detailsBox.Text = $Details
        $detailsBox.Font = New-Object Drawing.Font('Segoe UI', 9)
        $detailsBox.ForeColor = $faint
        $detailsBox.BackColor = $background
        $detailsBox.BorderStyle = [Windows.Forms.BorderStyle]::None
        $detailsBox.ReadOnly = $true
        $detailsBox.Multiline = $true
        $detailsBox.WordWrap = $true
        $detailsBox.TabStop = $false
        $detailsBox.Dock = [Windows.Forms.DockStyle]::Fill
        $detailsBox.Margin = New-Object Windows.Forms.Padding(0, 0, 0, 10)
        $rows.Add($detailsBox)
    }

    $buttonRow = New-Object Windows.Forms.FlowLayoutPanel
    $buttonRow.AutoSize = $true
    $buttonRow.AutoSizeMode = [Windows.Forms.AutoSizeMode]::GrowAndShrink
    $buttonRow.WrapContents = $false
    $buttonRow.Anchor = [Windows.Forms.AnchorStyles]::Right
    $buttonRow.Margin = New-Object Windows.Forms.Padding(0, 12, 0, 0)
    $first = $true
    foreach ($spec in $Buttons) {
        $button = New-Object Windows.Forms.Button
        $button.Text = $spec.Text
        $button.DialogResult = [Windows.Forms.DialogResult]$spec.Result
        $button.Size = New-Object Drawing.Size(120, 36)
        $button.FlatStyle = [Windows.Forms.FlatStyle]::Flat
        $button.UseVisualStyleBackColor = $false
        $button.ForeColor = [Drawing.Color]::White
        if ($spec.Primary) {
            $button.BackColor = $accent
            $button.FlatAppearance.BorderSize = 0
            $button.FlatAppearance.MouseOverBackColor = $accentHover
            $button.FlatAppearance.MouseDownBackColor = $accentHover
        } else {
            $button.BackColor = $background
            $button.FlatAppearance.BorderColor = $accent
            $button.FlatAppearance.BorderSize = 1
            $button.FlatAppearance.MouseOverBackColor = $surface
            $button.FlatAppearance.MouseDownBackColor = $surface
        }
        $left = 12
        if ($first) { $left = 0 }
        $button.Margin = New-Object Windows.Forms.Padding($left, 0, 0, 0)
        $first = $false
        $buttonRow.Controls.Add($button)
        if ($spec.Result -eq $AcceptResult) { $form.AcceptButton = $button }
        if ($spec.Result -eq $CancelResult) { $form.CancelButton = $button }
    }
    $rows.Add($buttonRow)

    $table.RowCount = $rows.Count
    for ($row = 0; $row -lt $rows.Count; $row++) {
        [void]$table.RowStyles.Add((New-Object Windows.Forms.RowStyle([Windows.Forms.SizeType]::AutoSize)))
        $table.Controls.Add($rows[$row], 0, $row)
    }
    $form.Controls.Add($table)

    # Event handlers must not throw: an error there would end up in a Windows Forms error box.
    $form.Add_HandleCreated({
        param($sender, $eventArgs)
        Set-DarkTitleBar $sender.Handle
    })
    $form.Add_Shown({
        param($sender, $eventArgs)
        try {
            $sender.Activate()
            if ($sender.AcceptButton) { $sender.ActiveControl = [Windows.Forms.Control]$sender.AcceptButton }
        } catch {
            Write-Verbose ('Setup window not activated: ' + $_.Exception.Message)
        }
    })
    $form.ResumeLayout($false)  # scales everything to the screen's DPI
    $form.PerformLayout()

    if ($detailsBox) {
        # As many lines as the text box wraps the details into (at most 6, then it scrolls).
        $null = $detailsBox.Handle
        $lines = $detailsBox.GetLineFromCharIndex($detailsBox.TextLength) + 1
        if ($lines -gt 6) {
            $lines = 6
            $detailsBox.ScrollBars = [Windows.Forms.ScrollBars]::Vertical
        }
        $detailsBox.Height = $lines * $detailsBox.Font.Height + 2
        $form.PerformLayout()
    }
    return $form
}

function Get-FailureText([Exception]$Exception) {
    # The failure window's explanation: a download or network error (anywhere in the exception's
    # chain), or anything else.
    $current = $Exception
    while ($current) {
        $type = $current.GetType().FullName
        if (@('System.Net.WebException', 'System.Net.Sockets.SocketException', 'System.Net.Http.HttpRequestException') -contains $type) {
            return 'Downloading failed. Check your internet connection and run the install command again.'
        }
        $current = $current.InnerException
    }
    return 'Something went wrong. Run the install command again; if it keeps failing, send the details below to whoever helped you set this up.'
}

function New-FailureDialog([Exception]$Exception) {
    return New-SetupDialog -Heading "AirGrabber couldn't be installed" -Paragraphs @(Get-FailureText $Exception) `
        -Details ('Details: ' + $Exception.Message) -Buttons @(
            @{ Text = 'Close'; Result = 'OK'; Primary = $true }
        ) -AcceptResult 'OK' -CancelResult 'OK'
}

function Show-FailureDialog([Exception]$Exception) {
    # $true when the failure window was shown (and closed), $false when no window could be shown.
    if (-not (Initialize-SetupWindow)) { return $false }
    $form = $null
    try {
        $form = New-FailureDialog $Exception
        $null = $form.ShowDialog()
        return $true
    } catch {
        Write-Verbose ('No failure window: ' + $_.Exception.Message)
        return $false
    } finally {
        if ($form) { $form.Dispose() }
    }
}

function Set-UpdateChannelChoice([string]$Python) {
    # -Beta: AirGrabber stores that this copy follows the beta (main.py --update-channel beta, app/update_channel.py: exit code
    # 0 = stored). Without -Beta nothing is read or written: a copy that chose the beta keeps it. Never fails the install.
    $ErrorActionPreference = 'Continue'  # see Test-Python
    if (-not $Beta) { return }
    $code = 1
    try {
        & $Python (Join-Path $InstallDir 'main.py') --update-channel beta 2>$null | Out-Host
        $code = $LASTEXITCODE
    } catch {
        $code = 1
    }
    if ($code -ne 0) {
        Write-Host '    AirGrabber could not note that you chose the beta, so it follows the release until you choose it in Settings.' -ForegroundColor Yellow
    }
}

function Set-ProwlarrChoice([string]$Python) {
    # AirGrabber brings its own Prowlarr (more torrent sites; app/services/builtin_prowlarr.py): it
    # fetches it by itself after it starts, so nothing is asked or installed here. -NoProwlarr is
    # kept: it is stored (main.py --builtin-prowlarr off) so the app doesn't bring one. -Prowlarr
    # does nothing now (it only keeps older one-line commands working). Never fails the install.
    $ErrorActionPreference = 'Continue'  # see Test-Python
    if (-not $NoProwlarr) { return }
    $code = 1
    try {
        & $Python (Join-Path $InstallDir 'main.py') --builtin-prowlarr off 2>$null | Out-Host
        $code = $LASTEXITCODE
    } catch {
        $code = 1
    }
    if ($code -ne 0) {
        Write-Host '    AirGrabber could not note that it should not bring Prowlarr, so it may fetch it after it starts.' -ForegroundColor Yellow
    }
}

function Get-RegistryString([string]$Path, [string]$Name) {
    # A registry string value ('' = the key's default value), trimmed; $null when it isn't there.
    # $Path like 'HKCU:\Software\...' or 'Registry::HKEY_CLASSES_ROOT\...' (5.1 has no HKCR: drive).
    try {
        $key = Get-Item -LiteralPath $Path -ErrorAction Stop
        $value = $key.GetValue($Name)
        if ($value -is [string] -and $value.Trim()) { return $value.Trim() }
    } catch {
        Write-Verbose ('No registry value at ' + $Path + ': ' + $_.Exception.Message)
    }
    return $null
}

function Get-OpenCommandExe([string]$Command) {
    # The program in a shell open command such as '"C:\...\qbittorrent.exe" "%1"'; keep in step
    # with app/services/torrent_app.py (command_executable).
    $text = [Environment]::ExpandEnvironmentVariables($Command)
    if ($text -match '^\s*"([^"]+)"') { return $Matches[1].Trim() }
    if ($text -match '^\s*(.+?\.exe)(?=\s|$)') { return $Matches[1].Trim() }
    $parts = @($text.Trim() -split '\s+')
    if ($parts.Count -gt 0 -and $parts[0]) { return $parts[0] }
    return $null
}

function Find-TorrentApp {
    # The program Windows opens magnet links (else .torrent files) with, when it exists; $null when
    # there is none. The same lookups as app/services/torrent_app.py (find_torrent_app).
    $classes = 'Registry::HKEY_CLASSES_ROOT'
    $open = 'shell\open\command'
    $commands = New-Object System.Collections.Generic.List[string]
    $progId = Get-RegistryString 'HKCU:\Software\Microsoft\Windows\Shell\Associations\UrlAssociations\magnet\UserChoice' 'ProgId'
    if ($progId) { $commands.Add((Get-RegistryString "$classes\$progId\$open" '')) }
    $commands.Add((Get-RegistryString "HKCU:\Software\Classes\magnet\$open" ''))
    $commands.Add((Get-RegistryString "$classes\magnet\$open" ''))
    $progId = Get-RegistryString 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\.torrent\UserChoice' 'ProgId'
    if ($progId) { $commands.Add((Get-RegistryString "$classes\$progId\$open" '')) }
    $progId = Get-RegistryString "$classes\.torrent" ''
    if ($progId) { $commands.Add((Get-RegistryString "$classes\$progId\$open" '')) }
    foreach ($command in $commands) {
        if (-not $command) { continue }
        $exe = Get-OpenCommandExe $command
        try {
            if ($exe -and (Test-Path -LiteralPath $exe -PathType Leaf)) { return $exe }
        } catch {
            Write-Verbose ('Not a usable program path: ' + $exe)
        }
    }
    return $null
}

function Get-QBittorrentPlan([bool]$HasTorrentApp, [bool]$Declined) {
    # What to do about qBittorrent: 'skip' (-NoQBittorrent), 'present' (Windows already opens
    # torrents with a program, which is left alone) or 'install'.
    if ($Declined) { return 'skip' }
    if ($HasTorrentApp) { return 'present' }
    return 'install'
}

function Install-QBittorrentIfNeeded([string]$Python) {
    # qBittorrent, the free program AirGrabber downloads with, when Windows has no program for
    # magnet links and .torrent files: installed with winget (the same command as
    # app/services/torrent_app.py WINGET_COMMAND), then set up for AirGrabber by AirGrabber itself
    # (main.py --setup-qbittorrent: no "Add new torrent" pop-up for each download; exit code 0 =
    # done, 3 = qBittorrent was running). Never fails the AirGrabber install: AirGrabber's welcome
    # offers qBittorrent again, and Settings sets it up.
    $ErrorActionPreference = 'Continue'  # see Test-Python
    $app = $null
    try { $app = Find-TorrentApp } catch { $app = $null }
    $plan = Get-QBittorrentPlan ([bool]$app) $NoQBittorrent.IsPresent
    if ($plan -eq 'skip') { return }
    if ($plan -eq 'present') {
        Write-Host '    A torrent program is already installed; AirGrabber uses it.'
        return
    }

    Write-Step 'Installing qBittorrent, the free program AirGrabber downloads with (Windows may ask for permission)'
    $installed = $false
    $winget = Get-Command winget.exe -ErrorAction SilentlyContinue
    if ($winget) {
        try {
            & $winget.Source install --id qBittorrent.qBittorrent --exact --source winget --silent `
                --accept-package-agreements --accept-source-agreements | Out-Host
            $installed = ($LASTEXITCODE -eq 0)
        } catch {
            $installed = $false
        }
        if (-not $installed) {
            # E.g. qBittorrent was there already but not set for torrents: winget had nothing to do.
            try { $installed = [bool](Find-TorrentApp) } catch { $installed = $false }
        }
    }
    if (-not $installed) {
        Write-Host "qBittorrent couldn't be installed automatically. AirGrabber offers it again when it starts." -ForegroundColor Yellow
        return
    }

    $code = 1
    try {
        & $Python (Join-Path $InstallDir 'main.py') --setup-qbittorrent 2>$null | Out-Host
        $code = $LASTEXITCODE
    } catch {
        $code = 1
    }
    if ($code -eq 0) {
        Write-Host '    qBittorrent is installed and ready: downloads start without a pop-up.'
    } elseif ($code -eq 3) {
        Write-Host '    qBittorrent is installed. Close qBittorrent, then set it up in AirGrabber (Settings, Torrent program).' -ForegroundColor Yellow
    } else {
        Write-Host '    qBittorrent is installed. Set it up in AirGrabber (Settings, Torrent program).' -ForegroundColor Yellow
    }
}

function Test-X64Library([string]$Path) {
    # $true when the file is a PE file built for x64: the machine field of its header, read from
    # the first 4096 bytes like app/vlc_lookup.py pe_machine does.
    $head = New-Object byte[] 4096
    $stream = [IO.File]::OpenRead($Path)
    try { $count = $stream.Read($head, 0, $head.Length) } finally { $stream.Dispose() }
    if ($count -lt 64 -or $head[0] -ne 0x4D -or $head[1] -ne 0x5A) { return $false }
    $offset = [BitConverter]::ToInt32($head, 0x3C)
    if ($offset -lt 0 -or $offset + 6 -gt $count) { return $false }
    if ($head[$offset] -ne 0x50 -or $head[$offset + 1] -ne 0x45 -or $head[$offset + 2] -ne 0 -or $head[$offset + 3] -ne 0) {
        return $false
    }
    return ([BitConverter]::ToUInt16($head, $offset + 4) -eq 0x8664)
}

function Find-Vlc([string[]]$Roots) {
    # The folder of a VLC the player can use, or $null: <Program Files>\VideoLAN\VLC holding a
    # libvlc.dll built for 64 bits and VLC 3's libvlccore.dll beside it (app/vlc_lookup.py's
    # VLC_PLACES and _look, which the player runs; a VLC only on the PATH doesn't count, a 32-bit
    # one doesn't either). A 32-bit PowerShell sees Program Files as the x86 folder, so
    # ProgramW6432 (the real one) is asked too.
    if (-not $Roots) { $Roots = @($env:ProgramW6432, $env:ProgramFiles, ${env:ProgramFiles(x86)}) }
    $seen = @()
    foreach ($root in $Roots) {
        if (-not $root) { continue }
        $folder = Join-Path $root 'VideoLAN\VLC'
        if ($seen -contains $folder.ToLowerInvariant()) { continue }
        $seen += $folder.ToLowerInvariant()
        $library = Join-Path $folder 'libvlc.dll'
        $core = Join-Path $folder 'libvlccore.dll'
        try {
            if ((Test-Path -LiteralPath $library -PathType Leaf) -and (Test-Path -LiteralPath $core -PathType Leaf) -and
                (Test-X64Library $library)) {
                return $folder
            }
        } catch {
            # A file that doesn't read counts as not there, as in the player.
        }
    }
    return $null
}

function Get-VlcPlan([bool]$HasVlc, [bool]$Declined) {
    # What to do about VLC: 'skip' (-NoVLC), 'present' (a 64-bit VLC is there) or 'install'.
    if ($Declined) { return 'skip' }
    if ($HasVlc) { return 'present' }
    return 'install'
}

function Install-VlcIfNeeded {
    # VLC, the free video program AirGrabber's own player (Beam) runs on, when no 64-bit one is
    # installed: with winget like qBittorrent, the user's consent flags passed on, one Windows
    # permission prompt. Never fails the AirGrabber install: it only says so, and the player says
    # it needs VLC when asked to play. The uninstaller never touches VLC.
    $ErrorActionPreference = 'Continue'  # see Test-Python
    $folder = $null
    try { $folder = Find-Vlc } catch { $folder = $null }
    $plan = Get-VlcPlan ([bool]$folder) $NoVLC.IsPresent
    if ($plan -eq 'skip') { return }
    if ($plan -eq 'present') {
        Write-Host '    A 64-bit VLC is already installed; the player uses it.'
        return
    }

    Write-Step 'Installing VLC, the free video program the player runs on (Windows may ask for permission)'
    $winget = Get-Command winget.exe -ErrorAction SilentlyContinue
    if ($winget) {
        try {
            & $winget.Source install --id VideoLAN.VLC --exact --source winget --architecture x64 --silent `
                --accept-package-agreements --accept-source-agreements | Out-Host
        } catch {
            Write-Verbose ('VLC: winget failed: ' + $_.Exception.Message)
        }
    }
    # What counts is what the player finds, not winget's exit code (a 32-bit VLC that was there
    # makes winget do nothing, and it is still missing).
    $installed = $false
    try { $installed = [bool](Find-Vlc) } catch { $installed = $false }
    if ($installed) {
        Write-Host '    VLC is installed.'
    } else {
        Write-Host "VLC couldn't be installed automatically. Install it from videolan.org (64-bit) and the player works." -ForegroundColor Yellow
    }
}

function Enable-ForgeMenu([string]$Python) {
    # D8: a new install gets MediaForge's Explorer right-click menu for files and folders, turned
    # on by AirGrabber itself (main.py --forge-menu on, app/forge/context_menu.py: exit code 0 =
    # on, or another program's menu left alone). Never fails the install: it can be turned on in
    # AirGrabber's Settings.
    $ErrorActionPreference = 'Continue'  # see Test-Python
    Write-Step 'Adding MediaForge to the right-click menu of files and folders'
    $code = 1
    try {
        & $Python (Join-Path $InstallDir 'main.py') --forge-menu on 2>$null | Out-Host
        $code = $LASTEXITCODE
    } catch {
        $code = 1
    }
    if ($code -ne 0) {
        Write-Host "    MediaForge's right-click menu could not be turned on. You can turn it on in AirGrabber (Settings, MediaForge, Right-click menu)." -ForegroundColor Yellow
    }
}

function Install-VideoTools([string]$Python) {
    # The video tools (ffmpeg, ffprobe and yt-dlp, about 140 MB from their GitHub pages, each
    # checked against its published checksum) for MediaForge's trailers and the phone's copies,
    # fetched by AirGrabber itself (main.py --fetch-tools, app/services/media_tools.py: exit code
    # 0 = there). Never fails the install: AirGrabber tries again by itself after it starts.
    $ErrorActionPreference = 'Continue'  # see Test-Python
    Write-Step 'Getting the video tools (ffmpeg, about 140 MB, so this can take a few minutes)'
    $code = 1
    try {
        & $Python (Join-Path $InstallDir 'main.py') --fetch-tools 2>$null | Out-Host
        $code = $LASTEXITCODE
    } catch {
        $code = 1
    }
    if ($code -ne 0) {
        Write-Host "    The video tools could not be downloaded now. AirGrabber gets them by itself after it starts." -ForegroundColor Yellow
    }
}

function Install-DesktopApp([string]$Python) {
    # Stage 5: the AirGrabber app this release names (app\desktop_release.json), fetched by
    # AirGrabber itself (main.py --fetch-desktop, app/services/desktop_app.py: exit code 0 = there),
    # checked against its checksum, put in desktop\. Nothing while no release names one. Never
    # fails the install: AirGrabber fetches it again by itself after it starts.
    $ErrorActionPreference = 'Continue'  # see Test-Python
    if (-not (Test-Path -LiteralPath (Join-Path $InstallDir 'app\desktop_release.json'))) { return }
    Write-Step 'Getting the AirGrabber app'
    $code = 1
    try {
        & $Python (Join-Path $InstallDir 'main.py') --fetch-desktop 2>$null | Out-Host
        $code = $LASTEXITCODE
    } catch {
        $code = 1
    }
    if ($code -ne 0) {
        Write-Host "    The AirGrabber app could not be downloaded now. AirGrabber gets it by itself after it starts." -ForegroundColor Yellow
    }
}

function Get-Requirements([string]$Path) {
    # requirements.txt's packages as pip takes them: those above a "# optional" comment line are
    # required, those below it optional (app/bootstrap.py reads the file the same way).
    $required = New-Object System.Collections.Generic.List[string]
    $optional = New-Object System.Collections.Generic.List[string]
    $isOptional = $false
    foreach ($raw in [IO.File]::ReadAllLines($Path)) {
        $line = $raw.Trim()
        if ($line.StartsWith('#')) {
            if ($line.TrimStart('#').Trim().ToLowerInvariant().StartsWith('optional')) { $isOptional = $true }
            continue
        }
        $spec = $line.Split('#')[0].Trim()
        if (-not $spec -or $spec.StartsWith('-')) { continue }
        if ($isOptional) { $optional.Add($spec) } else { $required.Add($spec) }
    }
    return [pscustomobject]@{ Required = [string[]]$required.ToArray(); Optional = [string[]]$optional.ToArray() }
}

function Install-Requirements([string]$Python, [string]$Path) {
    # The required packages in one go (a failure stops the install), then each optional one on
    # its own: AirGrabber works without it and tries again when it starts.
    Write-Step 'Installing the parts AirGrabber needs (this can take a minute)'
    $wanted = Get-Requirements $Path
    # --no-warn-script-location: pip's "not on PATH" warnings are harmless but look alarming.
    $pip = @('-m', 'pip', 'install', '--disable-pip-version-check', '--no-input', '--quiet', '--no-warn-script-location')
    $arguments = [string[]]($pip + $wanted.Required)
    & $Python @arguments
    if ($LASTEXITCODE -ne 0) { throw 'Some parts AirGrabber needs could not be installed (see the messages above). Check your internet connection and try again.' }
    foreach ($spec in $wanted.Optional) {
        $arguments = [string[]]($pip + $spec)
        & $Python @arguments
        if ($LASTEXITCODE -ne 0) {
            $name = $spec
            if ($spec -match '^[A-Za-z0-9][A-Za-z0-9._-]*') { $name = $Matches[0] }
            Write-Host ('    The optional part ' + $name + ' could not be installed. AirGrabber works without it and tries again later.') -ForegroundColor Yellow
        }
    }
}

function Install-AirGrabber {
    $ErrorActionPreference = 'Stop'
    $ProgressPreference = 'SilentlyContinue'  # Invoke-WebRequest crawls with a progress bar in 5.1
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

    # winget installs Python, qBittorrent and VLC below; each has a fallback without it.
    $null = Initialize-Winget

    Write-Step 'Checking for Python'
    $python = Find-Python
    if ($python) { Write-Host '    Python is already installed.' } else { $python = Install-Python }
    try {
        if (Copy-StoreData $env:LOCALAPPDATA) {
            Write-Host '    Brought your library and settings over from the Microsoft Store Python.'
        }
    } catch {
        Write-Host '    Your library from the Microsoft Store Python could not be brought over.' -ForegroundColor Yellow
    }

    # A new install (no AirGrabber in the folder yet) also gets MediaForge's right-click menu (D8).
    $newInstall = -not (Test-Path -LiteralPath (Join-Path $InstallDir 'main.py'))
    Install-App

    Install-Requirements $python (Join-Path $InstallDir 'requirements.txt')

    Install-QBittorrentIfNeeded $python
    Install-VlcIfNeeded
    Set-UpdateChannelChoice $python
    Set-ProwlarrChoice $python
    Install-VideoTools $python
    Install-DesktopApp $python

    $pythonw = Join-Path (Split-Path -Parent $python) 'pythonw.exe'
    if (-not (Test-Path -LiteralPath $pythonw)) { $pythonw = $python }
    if (-not $NoShortcuts) {
        Write-Step 'Adding AirGrabber to the Start menu and your desktop'
        Add-Shortcuts $pythonw ([Environment]::GetFolderPath('Programs')) ([Environment]::GetFolderPath('Desktop'))
    }
    if ($newInstall) { Enable-ForgeMenu $python }

    Write-Step 'Adding AirGrabber to Installed apps in Windows Settings'
    try {
        Register-Uninstaller
    } catch {
        # AirGrabber itself works; only the Settings entry is missing.
        Write-Host '    AirGrabber could not be added to Installed apps, but it is installed and works.' -ForegroundColor Yellow
    }

    Write-Host ''
    if ($NoShortcuts) {
        Write-Host 'AirGrabber is ready.' -ForegroundColor Green
    } else {
        Write-Host "AirGrabber is ready. You'll find it in the Start menu and on your desktop." -ForegroundColor Green
    }
    Write-Host 'It updates itself.'
    if (-not $NoLaunch) {
        Start-Process -FilePath $pythonw -ArgumentList ('"' + (Join-Path $InstallDir 'main.py') + '"') -WorkingDirectory $InstallDir
    }
}

# No `exit` anywhere: under `irm | iex` it would close the user's PowerShell window.
try {
    Install-AirGrabber
} catch {
    $failure = $_.Exception
    Write-Host ''
    Write-Host "Installation failed: $($failure.Message)" -ForegroundColor Red
    # A window says so too. Without one, keep the console window open so the message can be read (a
    # non-interactive host throws instead).
    $shown = $false
    try { $shown = Show-FailureDialog $failure } catch { $shown = $false }
    if (-not $shown) {
        try { $null = Read-Host 'Press Enter to close' } catch { }
    }
}
