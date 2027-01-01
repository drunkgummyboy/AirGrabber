"""install.ps1 and app/uninstall.ps1 in Windows PowerShell 5.1: both parse, the installer's
shortcuts carry AirGrabber's AppUserModelID, the installer sets up winget when it is missing (found /
registered / downloaded / given up, with Get-Command, Add-AppxPackage and Invoke-WebRequest stubbed),
its failure window says and does what it should, it stores -NoProwlarr (AirGrabber brings its own Prowlarr), it installs and sets up qBittorrent
only when Windows has no torrent program (registry, winget and AirGrabber's own Python stubbed),
and the uninstaller removes this install's shortcuts (the Startup one with its `--tray` included)
and nobody else's.

The scripts' functions are loaded from their syntax trees, so their main bodies never run; the
shortcuts and downloads live in a temporary folder, and no window is shown (the tests run
PowerShell with -NonInteractive).
"""

from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from app.identity import APP_USER_MODEL_ID
from app.services.app_identity import first_argument
from app.services.powershell import NO_WINDOW, powershell_exe
from app.services.qbittorrent_setup import EXIT_CODES
from app.services.torrent_app import WINGET_COMMAND, command_executable
from app.vlc_lookup import find_engine
from app.models import QBittorrentSetupResult

PROJECT = Path(__file__).resolve().parents[1]
INSTALLER = PROJECT / "install.ps1"
UNINSTALLER = PROJECT / "app" / "uninstall.ps1"

# Defines the uninstaller's shortcut functions without running the uninstaller.
_LOAD_FUNCTIONS = """
$ErrorActionPreference = 'Stop'
$tokens = $null; $errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($env:AG_UNINSTALLER, [ref]$tokens, [ref]$errors)
$wanted = @('Normalize-Path', 'Test-SamePath', 'Get-FirstArgument', 'Remove-Shortcut')
$isFunction = { param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] }
foreach ($function in $ast.FindAll($isFunction, $false)) {
    if ($wanted -contains $function.Name) { . ([scriptblock]::Create($function.Extent.Text)) }
}
function Out-Base64([string]$Text) { [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($Text)) }
"""


def _load_installer(functions: Sequence[str], constants: Sequence[str] = ()) -> str:
    """PowerShell defining these install.ps1 functions and constants (by name, e.g. '$AppId') from
    its syntax tree ($env:AG_INSTALLER); the installer itself never runs."""
    return f"""
$ErrorActionPreference = 'Stop'
$tokens = $null; $errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($env:AG_INSTALLER, [ref]$tokens, [ref]$errors)
$wantedFunctions = @({", ".join(f"'{name}'" for name in functions)})
$wantedConstants = @({", ".join(f"'{name}'" for name in constants)})
foreach ($statement in $ast.EndBlock.Statements) {{
    $isConstant = $statement -is [System.Management.Automation.Language.AssignmentStatementAst] -and
        $wantedConstants -contains $statement.Left.Extent.Text
    $isFunction = $statement -is [System.Management.Automation.Language.FunctionDefinitionAst] -and
        $wantedFunctions -contains $statement.Name
    if ($isConstant -or $isFunction) {{ . ([scriptblock]::Create($statement.Extent.Text)) }}
}}
function Out-Base64([string]$Text) {{ [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($Text)) }}
"""


def _json_line(output: str) -> Any:
    """The value a script printed as 'JSON:' + base64 of UTF-8 JSON."""
    for line in output.splitlines():
        if line.startswith("JSON:"):
            return json.loads(base64.b64decode(line[5:]).decode())
    raise AssertionError(f"no JSON line in: {output}")


def _clean_environment() -> dict[str, str]:
    """This process's environment without PSModulePath, so Windows PowerShell builds its own, as on a
    user's PC. Started from PowerShell 7 (GitHub's test step), it would inherit 7's module folders,
    and Expand-Archive would load 7.7's Microsoft.PowerShell.Archive, which calls a .NET overload
    Windows PowerShell lacks ("Cannot find an overload for ExtractToDirectory ... 3")."""
    return {key: value for key, value in os.environ.items() if key.upper() != "PSMODULEPATH"}


def _powershell(script: str, env: dict[str, str]) -> str:
    result = subprocess.run(
        [powershell_exe(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-Command", script],
        capture_output=True,
        text=True,
        env={**_clean_environment(), **env},
        timeout=120,
        creationflags=NO_WINDOW,
    )  # fmt: skip
    if result.returncode != 0 or result.stderr.strip():
        raise AssertionError(f"PowerShell failed ({result.returncode}): {result.stderr}")
    return result.stdout


@unittest.skipUnless(sys.platform == "win32", "Windows PowerShell is Windows-only")
class ParseTests(unittest.TestCase):
    def test_both_scripts_parse_in_powershell_5_1(self) -> None:
        script = """
$ErrorActionPreference = 'Stop'
'version ' + $PSVersionTable.PSVersion.Major
foreach ($path in @($env:AG_INSTALLER, $env:AG_UNINSTALLER)) {
    $errors = $null
    $tokens = [System.Management.Automation.PSParser]::Tokenize([IO.File]::ReadAllText($path), [ref]$errors)
    $exits = @($tokens | Where-Object { $_.Type -eq 'Keyword' -and $_.Content -eq 'exit' }).Count
    (Split-Path -Leaf $path) + ' errors ' + $errors.Count + ' exits ' + $exits
    foreach ($e in $errors) { '  ' + $e.Message + ' (line ' + $e.Token.StartLine + ')' }
}
"""
        output = _powershell(script, {"AG_INSTALLER": str(INSTALLER), "AG_UNINSTALLER": str(UNINSTALLER)})
        lines = output.splitlines()
        self.assertEqual(lines[0], "version 5")
        # No `exit` in either: under `irm | iex` it would close the user's PowerShell window.
        self.assertEqual(lines[1:], ["install.ps1 errors 0 exits 0", "uninstall.ps1 errors 0 exits 0"])

    def test_the_language_parser_accepts_both(self) -> None:
        # The full parser (what `irm | iex` runs through), on the files; nothing is executed.
        script = """
$ErrorActionPreference = 'Stop'
foreach ($path in @($env:AG_INSTALLER, $env:AG_UNINSTALLER)) {
    $tokens = $null; $errors = $null
    $null = [System.Management.Automation.Language.Parser]::ParseFile($path, [ref]$tokens, [ref]$errors)
    (Split-Path -Leaf $path) + ' ' + $errors.Count + ' ' + $PSVersionTable.PSVersion.Major
    foreach ($e in $errors) { '  ' + $e.Message + ' (line ' + $e.Extent.StartLineNumber + ')' }
}
"""
        output = _powershell(script, {"AG_INSTALLER": str(INSTALLER), "AG_UNINSTALLER": str(UNINSTALLER)})
        self.assertEqual(output.splitlines(), ["install.ps1 0 5", "uninstall.ps1 0 5"])

    def test_the_installer_is_ascii(self) -> None:
        # Windows PowerShell 5.1 reads a script file without a BOM in the ANSI code page.
        self.assertTrue(INSTALLER.read_bytes().isascii())

    def test_every_winget_install_uses_wingets_own_source(self) -> None:
        # Without it a failing Microsoft Store source (e.g. its certificate check) made winget
        # ask which source to use instead of installing Python / qBittorrent / VLC.
        text = INSTALLER.read_text(encoding="ascii")
        installs = [line for line in text.splitlines() if "$winget.Source install" in line]
        self.assertEqual(len(installs), 3)
        for line in installs:
            self.assertIn(" --exact --source winget ", line)


@unittest.skipUnless(sys.platform == "win32", "Windows PowerShell is Windows-only")
class InstallerShortcutTests(unittest.TestCase):
    def test_new_shortcut_carries_the_app_id(self) -> None:
        """install.ps1's New-Shortcut (Start menu and desktop), into a temporary folder."""
        # Its constants and two functions from the syntax tree; the installer itself never runs.
        script = """
$ErrorActionPreference = 'Stop'
$tokens = $null; $errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($env:AG_INSTALLER, [ref]$tokens, [ref]$errors)
foreach ($statement in $ast.EndBlock.Statements) {
    $isConstant = $statement -is [System.Management.Automation.Language.AssignmentStatementAst] -and
        @('$IconPath', '$AppId', '$AppIdHelper') -contains $statement.Left.Extent.Text
    $isFunction = $statement -is [System.Management.Automation.Language.FunctionDefinitionAst] -and
        @('New-Shortcut', 'Set-ShortcutAppId') -contains $statement.Name
    if ($isConstant -or $isFunction) { . ([scriptblock]::Create($statement.Extent.Text)) }
}
$InstallDir = $env:AG_PROJECT  # has app\\shortcut_app_id.cs, as an installed copy does
$link = Join-Path $env:AG_ROOT 'AirGrabber.lnk'
New-Shortcut $link (Join-Path $env:SystemRoot 'notepad.exe')
'ARGUMENTS ' + (New-Object -ComObject WScript.Shell).CreateShortcut($link).Arguments
'APP_ID ' + [AirGrabber.ShortcutAppId]::Get($link)
"""
        with tempfile.TemporaryDirectory() as temp:
            output = _powershell(
                script,
                {"AG_INSTALLER": str(INSTALLER), "AG_PROJECT": str(PROJECT), "AG_ROOT": temp},
            )
        self.assertEqual(
            output.splitlines(),
            [f'ARGUMENTS "{PROJECT}\\main.py"', f"APP_ID {APP_USER_MODEL_ID}"],
        )


# Add-Shortcuts into temporary Start-menu / desktop folders per scenario ($env:AG_SCENARIOS: an
# existing MediaForge.lnk's Arguments or none), then every .lnk there as JSON.
_FORGE_SHORTCUT_SCENARIOS = """
$InstallDir = $env:AG_PROJECT  # has app\\shortcut_app_id.cs, as an installed copy does
$shell = New-Object -ComObject WScript.Shell
$results = New-Object System.Collections.Generic.List[object]
foreach ($scenario in (ConvertFrom-Json $env:AG_SCENARIOS)) {
    $root = Join-Path $env:AG_ROOT $scenario.name
    $programs = Join-Path $root 'Programs'
    $desktop = Join-Path $root 'Desktop'
    $null = New-Item -ItemType Directory -Path $programs, $desktop
    if ($scenario.existing) {
        $old = $shell.CreateShortcut((Join-Path $programs 'MediaForge.lnk'))
        $old.TargetPath = Join-Path $env:SystemRoot 'notepad.exe'
        $old.Arguments = $scenario.existing
        $old.Save()
    }
    Add-Shortcuts (Join-Path $env:SystemRoot 'notepad.exe') $programs $desktop
    foreach ($file in @(Get-ChildItem -LiteralPath $root -Recurse -Filter '*.lnk' | Sort-Object FullName)) {
        $link = $shell.CreateShortcut($file.FullName)
        $id = ''
        try { $id = [AirGrabber.ShortcutAppId]::Get($file.FullName) } catch { $id = '' }
        $results.Add([pscustomobject]@{
            scenario = [string]$scenario.name
            file = (Split-Path -Leaf (Split-Path -Parent $file.FullName)) + '\\' + $file.Name
            arguments = [string]$link.Arguments
            icon = [string]$link.IconLocation
            description = [string]$link.Description
            app_id = [string]$id
        })
    }
}
'JSON:' + (Out-Base64 (ConvertTo-Json -InputObject $results.ToArray() -Compress))
"""


@unittest.skipUnless(sys.platform == "win32", "Windows PowerShell is Windows-only")
class InstallerForgeTests(unittest.TestCase):
    """D8: MediaForge's Start-menu shortcut beside AirGrabber's (never over another program's
    MediaForge.lnk) and, on a new install only, its right-click menu turned on by the app."""

    def test_shortcuts(self) -> None:
        from app.forge.shortcut import APP_USER_MODEL_ID as FORGE_ID, DESCRIPTION, ICON_PATH

        main_py = f"{PROJECT}\\main.py"
        old = r'"C:\Users\Alex\AppData\Local\Programs\MediaForge\main.py"'
        scenarios = [
            {"name": "fresh", "existing": None},
            {"name": "old_mediaforge", "existing": old},
            {"name": "ours_before", "existing": f'"{main_py.upper()}" --forge --stale'},
        ]
        with tempfile.TemporaryDirectory() as temp:
            output = _powershell(
                _load_installer(
                    ("New-Shortcut", "New-ForgeShortcut", "Add-Shortcuts", "Set-ShortcutAppId"),
                    ("$IconPath", "$AppId", "$AppIdHelper", "$ForgeAppId", "$ForgeIconPath"),
                )
                + _FORGE_SHORTCUT_SCENARIOS,
                {
                    "AG_INSTALLER": str(INSTALLER),
                    "AG_PROJECT": str(PROJECT),
                    "AG_ROOT": temp,
                    "AG_SCENARIOS": json.dumps(scenarios),
                },
            )
        links: dict[str, dict[str, dict[str, str]]] = {}
        for item in _json_line(output):
            links.setdefault(item["scenario"], {})[item["file"]] = item
        airgrabber = {"arguments": f'"{main_py}"', "app_id": APP_USER_MODEL_ID}
        forge = {
            "arguments": f'"{main_py}" --forge',
            "icon": f"{PROJECT}\\{ICON_PATH},0",
            "description": DESCRIPTION,
            "app_id": FORGE_ID,
        }

        def subset(item: dict[str, str], keys: dict[str, str]) -> dict[str, str]:
            return {key: item[key] for key in keys}

        for name in ("fresh", "ours_before"):
            with self.subTest(scenario=name):
                found = links[name]
                # MediaForge in the Start menu only; AirGrabber in both.
                self.assertEqual(
                    sorted(found), ["Desktop\\AirGrabber.lnk", "Programs\\AirGrabber.lnk", "Programs\\MediaForge.lnk"]
                )
                self.assertEqual(subset(found["Programs\\MediaForge.lnk"], forge), forge)
                for file in ("Desktop\\AirGrabber.lnk", "Programs\\AirGrabber.lnk"):
                    self.assertEqual(subset(found[file], airgrabber), airgrabber)
        # The old MediaForge's shortcut is left as it was.
        kept = links["old_mediaforge"]["Programs\\MediaForge.lnk"]
        self.assertEqual((kept["arguments"], kept["app_id"]), (old, ""))
        self.assertEqual(len(links["old_mediaforge"]), 3)

    def test_the_right_click_menu(self) -> None:
        script = _load_installer(("Write-Step", "Enable-ForgeMenu")) + """
$InstallDir = $env:AG_INSTALL_DIR
function Fake-Python { $global:AgLog.Add('python ' + ($args -join ' ')); $global:LASTEXITCODE = $global:AgCode }
$results = New-Object System.Collections.Generic.List[object]
foreach ($code in @(0, 1, 2)) {
    $global:AgCode = $code
    $global:AgLog = New-Object System.Collections.Generic.List[string]
    $records = @(Enable-ForgeMenu 'Fake-Python' 6>&1)
    $results.Add([pscustomobject]@{
        host = [string[]]@($records | Where-Object { $_ -is [System.Management.Automation.InformationRecord] } |
            ForEach-Object { [string]$_.MessageData })
        log = [string[]]$global:AgLog.ToArray()
    })
}
'JSON:' + (Out-Base64 (ConvertTo-Json -InputObject $results.ToArray() -Depth 4 -Compress))
"""
        results = _json_line(_powershell(script, {"AG_INSTALLER": str(INSTALLER), "AG_INSTALL_DIR": _INSTALL_DIR}))
        step = "==> Adding MediaForge to the right-click menu of files and folders"
        failed = (
            "    MediaForge's right-click menu could not be turned on. You can turn it on in AirGrabber "
            "(Settings, MediaForge, Right-click menu)."
        )
        for result in results:
            self.assertEqual(result["log"], [rf"python {_INSTALL_DIR}\main.py --forge-menu on"])
        self.assertEqual([result["host"] for result in results], [[step], [step, failed], [step, failed]])

    def test_the_uninstaller_knows_open_withs_keys(self) -> None:
        from app.services.local_files import VIDEO_SUFFIXES
        from app.services.open_with import PROG_ID, PROG_KEY

        source = UNINSTALLER.read_text(encoding="utf-8")
        suffixes = re.search(r"\$VideoSuffixes = @\(([^)]*)\)", source)
        assert suffixes is not None
        self.assertEqual(set(re.findall(r"'([^']+)'", suffixes.group(1))), set(VIDEO_SUFFIXES))
        self.assertIn(f"$OpenWithProgId = '{PROG_ID}'", source)
        self.assertIn(f"$OpenWithKey = 'HKCU:\\{PROG_KEY}'", source)
        self.assertIn("    Remove-OpenWith $mainPy\n", source)

    def test_only_a_new_install_turns_the_menu_on(self) -> None:
        source = INSTALLER.read_text(encoding="ascii")
        body = source[source.index("function Install-AirGrabber {") :]
        new = "    $newInstall = -not (Test-Path -LiteralPath (Join-Path $InstallDir 'main.py'))\n"
        self.assertIn(new, body)
        # Decided before the app is copied, used once its packages are there.
        self.assertLess(body.index(new), body.index("    Install-App\n"))
        self.assertLess(body.index("    Install-Requirements $python"), body.index("    if ($newInstall) { Enable-ForgeMenu $python }\n"))
        self.assertIn(
            "        Add-Shortcuts $pythonw ([Environment]::GetFolderPath('Programs')) "
            "([Environment]::GetFolderPath('Desktop'))\n",
            body,
        )
        # The menu is no shortcut: -NoShortcuts doesn't skip it.
        self.assertLess(body.index("    if (-not $NoShortcuts) {"), body.index("    if ($newInstall)"))
        self.assertNotIn("New-Shortcut (Join-Path", body)


# winget's DesktopAppInstaller_Dependencies.zip (v1.29.380): the frameworks per processor.
_FRAMEWORKS = (
    "Microsoft.VCLibs.140.00_14.0.33519.0_{arch}.appx",
    "Microsoft.VCLibs.140.00.UWPDesktop_14.0.33728.0_{arch}.appx",
    "Microsoft.WindowsAppRuntime.1.8_8000.616.304.0_{arch}.appx",
)
_WINGET_FUNCTIONS = (
    "Write-Step", "Add-WindowsAppsToPath", "Test-Winget", "Wait-Winget", "Get-WingetArchitecture",
    "Install-WingetFromGitHub", "Initialize-Winget",
)  # fmt: skip
_APP_INSTALLER = "Microsoft.DesktopAppInstaller_8wekyb3d8bbwe"
_RELEASE = "https://github.com/microsoft/winget-cli/releases/download/v1.29.380"
_GAVE_UP = "Couldn't add winget; continuing without it."

# Runs Initialize-Winget once per scenario ($env:AG_SCENARIOS) against stubs, never the real
# Get-Command / Add-AppxPackage / Invoke-WebRequest / Start-Sleep, and prints what happened as JSON.
_WINGET_SCENARIOS = """
function Get-Command { if ($global:AgWinget) { [pscustomobject]@{ Source = 'C:\\stub\\winget.exe' } } }
function Start-Sleep { }
function Add-AppxPackage {
    param([string]$Path, [switch]$RegisterByFamilyName, [string]$MainPackage)
    if ($RegisterByFamilyName) {
        $global:AgLog.Add('register ' + $MainPackage)
        if ($global:AgScenario.register -eq 'winget') { $global:AgWinget = $true; return }
        if ($global:AgScenario.register -eq 'old') { return }  # an App Installer without winget
        throw 'stub: App Installer is not on this PC'
    }
    if (-not (Test-Path -LiteralPath $Path)) { throw ('stub: no file ' + $Path) }
    $name = Split-Path -Leaf $Path
    $global:AgLog.Add('add ' + $name)
    if ($name -like '*.msixbundle') {
        if ($global:AgScenario.bundle -eq 'fail') { throw 'stub: App Installer could not be added' }
        $global:AgWinget = $true
        return
    }
    if ($name -like 'Microsoft.VCLibs.140.00_*') { throw 'stub: a higher version is already installed' }
}
function Invoke-WebRequest {
    param([string]$Uri, [string]$OutFile, [switch]$UseBasicParsing)
    $global:AgLog.Add('get ' + $Uri)
    if ($global:AgScenario.offline) { throw (New-Object System.Net.WebException 'stub: no internet') }
    if ($Uri -like '*.zip') {
        Copy-Item -LiteralPath $env:AG_DEPENDENCIES -Destination $OutFile
    } else {
        [IO.File]::WriteAllText($OutFile, 'stub bundle')
    }
}

$results = New-Object System.Collections.Generic.List[object]
foreach ($scenario in (ConvertFrom-Json $env:AG_SCENARIOS)) {
    $global:AgScenario = $scenario
    $global:AgWinget = [bool]$scenario.winget
    $global:AgLog = New-Object System.Collections.Generic.List[string]
    $env:LOCALAPPDATA = $env:AG_LOCALAPPDATA
    $env:PATH = $scenario.path
    $env:PROCESSOR_ARCHITECTURE = $scenario.arch
    Remove-Item Env:PROCESSOR_ARCHITEW6432 -ErrorAction SilentlyContinue
    # Write-Host goes to the information stream (6): host lines and output kept apart.
    $records = @(Initialize-Winget 6>&1)
    # [string[]]: Windows PowerShell's ConvertTo-Json fails on nested pipeline-made arrays.
    $results.Add([pscustomobject]@{
        name = [string]$scenario.name
        output = [string[]]@($records | Where-Object { $_ -isnot [System.Management.Automation.InformationRecord] } |
            ForEach-Object { [string]$_ })
        host = [string[]]@($records | Where-Object { $_ -is [System.Management.Automation.InformationRecord] } |
            ForEach-Object { [string]$_.MessageData })
        log = [string[]]$global:AgLog.ToArray()
        path = [string]$env:PATH
        leftovers = [string[]]@(Get-ChildItem -LiteralPath $env:AG_TEMP -Filter 'airgrabber-winget-*' |
            ForEach-Object { $_.Name })
    })
}
'JSON:' + (Out-Base64 (ConvertTo-Json -InputObject $results.ToArray() -Depth 4 -Compress))
"""


@unittest.skipUnless(sys.platform == "win32", "Windows PowerShell is Windows-only")
class InstallerVideoToolsTests(unittest.TestCase):
    """The video tools (ffmpeg, ffprobe, yt-dlp) come with the install: fetched by AirGrabber
    itself (main.py --fetch-tools, app/services/media_tools.py) once its packages are in; a
    failure says so and goes on (AirGrabber tries again after it starts)."""

    def test_fetched_by_the_app_and_a_failure_goes_on(self) -> None:
        script = _load_installer(("Write-Step", "Install-VideoTools")) + """
$InstallDir = $env:AG_INSTALL_DIR
function Fake-Python {
    $global:AgLog.Add('python ' + ($args -join ' '))
    if ($global:AgCode -eq 'throw') { throw 'no python' }
    $global:LASTEXITCODE = $global:AgCode
}
$results = New-Object System.Collections.Generic.List[object]
foreach ($code in @(0, 1, 'throw')) {
    $global:AgCode = $code
    $global:AgLog = New-Object System.Collections.Generic.List[string]
    $records = @(Install-VideoTools 'Fake-Python' 6>&1)
    $results.Add([pscustomobject]@{
        host = [string[]]@($records | Where-Object { $_ -is [System.Management.Automation.InformationRecord] } |
            ForEach-Object { [string]$_.MessageData })
        log = [string[]]$global:AgLog.ToArray()
    })
}
'JSON:' + (Out-Base64 (ConvertTo-Json -InputObject $results.ToArray() -Depth 4 -Compress))
"""
        results = _json_line(_powershell(script, {"AG_INSTALLER": str(INSTALLER), "AG_INSTALL_DIR": _INSTALL_DIR}))
        step = "==> Getting the video tools (ffmpeg, about 140 MB, so this can take a few minutes)"
        failed = (
            "    The video tools could not be downloaded now. AirGrabber gets them by itself after "
            "it starts."
        )
        for result in results:
            self.assertEqual(result["log"], [rf"python {_INSTALL_DIR}\main.py --fetch-tools"])
        self.assertEqual([result["host"] for result in results], [[step], [step, failed], [step, failed]])

    def test_every_install_fetches_them_once_the_packages_are_in(self) -> None:
        source = INSTALLER.read_text(encoding="ascii")
        body = source[source.index("function Install-AirGrabber {") :]
        call = "    Install-VideoTools $python\n"
        self.assertEqual(body.count(call), 1)  # not only a new install's: an update's too
        self.assertLess(body.index("    Install-Requirements $python"), body.index(call))
        self.assertLess(body.index(call), body.index("    if (-not $NoLaunch) {"))


@unittest.skipUnless(sys.platform == "win32", "Windows PowerShell is Windows-only")
class InstallerBetaTests(unittest.TestCase):
    """-Beta (docs/companion/2026-12-31-release-and-beta-contract.md §5): the beta branch's files (the release's when there
    is no beta yet) and the choice stored by AirGrabber itself (main.py --update-channel beta); without it nothing changes."""

    def _archive(self, beta: bool) -> Any:
        script = _load_installer(("Get-AppArchive",), ("$Repo", "$Branch", "$ArchiveUrl", "$BetaArchiveUrl")) + f"""
$Beta = [switch]::new({"$true" if beta else "$false"})
$global:Asked = New-Object System.Collections.Generic.List[string]
$global:BetaThere = $env:AG_BETA_THERE -eq '1'
function Invoke-WebRequest {{
    param([string]$Uri, [string]$OutFile, [switch]$UseBasicParsing)
    $global:Asked.Add($Uri)
    if ($Uri -like '*/beta' -and -not $global:BetaThere) {{ throw 'The remote server returned an error: (404) Not Found.' }}
    Set-Content -LiteralPath $OutFile -Value 'zip' -Encoding ASCII
}}
$target = Join-Path $env:AG_INSTALL_DIR 'airgrabber.zip'
$records = @(Get-AppArchive $target 6>&1)
$result = [pscustomobject]@{{
    asked = [string[]]$global:Asked.ToArray()
    host = [string[]]@($records | Where-Object {{ $_ -is [System.Management.Automation.InformationRecord] }} | ForEach-Object {{ [string]$_.MessageData }})
    there = (Test-Path -LiteralPath $target)
}}
'JSON:' + (Out-Base64 (ConvertTo-Json -InputObject $result -Depth 4 -Compress))
"""
        return script

    def _run(self, beta: bool, beta_there: bool) -> Any:
        with tempfile.TemporaryDirectory() as folder:
            env = {"AG_INSTALLER": str(INSTALLER), "AG_INSTALL_DIR": folder, "AG_BETA_THERE": "1" if beta_there else "0"}
            return _json_line(_powershell(self._archive(beta), env))

    def test_without_beta_the_releases_files(self) -> None:
        result = self._run(False, True)
        self.assertEqual(result["asked"], ["https://codeload.github.com/drunkgummyboy/AirGrabber/zip/refs/heads/main"])
        self.assertEqual((result["host"], result["there"]), ([], True))

    def test_beta_takes_the_beta_branch(self) -> None:
        result = self._run(True, True)
        self.assertEqual(result["asked"], ["https://codeload.github.com/drunkgummyboy/AirGrabber/zip/refs/heads/beta"])
        self.assertEqual((result["host"], result["there"]), ([], True))

    def test_no_beta_branch_yet_means_the_release_and_a_line(self) -> None:
        result = self._run(True, False)
        self.assertEqual(
            result["asked"],
            [
                "https://codeload.github.com/drunkgummyboy/AirGrabber/zip/refs/heads/beta",
                "https://codeload.github.com/drunkgummyboy/AirGrabber/zip/refs/heads/main",
            ],
        )
        self.assertEqual(result["host"], ["    There is no beta version to download yet, so the release is installed."])
        self.assertTrue(result["there"])

    def _store(self, beta: bool) -> Any:
        script = _load_installer(("Set-UpdateChannelChoice",)) + f"""
$InstallDir = $env:AG_INSTALL_DIR
$Beta = [switch]::new({"$true" if beta else "$false"})
function Fake-Python {{
    $global:AgLog.Add('python ' + ($args -join ' '))
    if ($global:AgCode -eq 'throw') {{ throw 'no python' }}
    $global:LASTEXITCODE = $global:AgCode
}}
$results = New-Object System.Collections.Generic.List[object]
foreach ($code in @(0, 1, 'throw')) {{
    $global:AgCode = $code
    $global:AgLog = New-Object System.Collections.Generic.List[string]
    $records = @(Set-UpdateChannelChoice 'Fake-Python' 6>&1)
    $results.Add([pscustomobject]@{{
        host = [string[]]@($records | Where-Object {{ $_ -is [System.Management.Automation.InformationRecord] }} |
            ForEach-Object {{ [string]$_.MessageData }})
        log = [string[]]$global:AgLog.ToArray()
    }})
}}
'JSON:' + (Out-Base64 (ConvertTo-Json -InputObject $results.ToArray() -Depth 4 -Compress))
"""
        return _json_line(_powershell(script, {"AG_INSTALLER": str(INSTALLER), "AG_INSTALL_DIR": _INSTALL_DIR}))

    def test_nothing_happens_without_beta(self) -> None:
        for result in self._store(False):
            self.assertEqual(result, {"host": [], "log": []})

    def test_beta_is_stored_by_the_app_and_a_failure_goes_on(self) -> None:
        results = self._store(True)
        failed = "    AirGrabber could not note that you chose the beta, so it follows the release until you choose it in Settings."
        for result in results:
            self.assertEqual(result["log"], [rf"python {_INSTALL_DIR}\main.py --update-channel beta"])
        self.assertEqual([result["host"] for result in results], [[], [failed], [failed]])

    def test_the_switch_the_order_and_the_rules(self) -> None:
        source = INSTALLER.read_text(encoding="ascii")
        self.assertIn("[switch]$Beta", source)
        body = source[source.index("function Install-AirGrabber {") :]
        call = "    Set-UpdateChannelChoice $python\n"
        self.assertEqual(body.count(call), 1)
        self.assertLess(body.index("    Install-App\n"), body.index(call))  # the files are in place
        self.assertLess(body.index(call), body.index("    Install-VideoTools $python"))
        self.assertIn("main.py --update-channel beta", source)
        self.assertNotIn("update-channel release", source)  # the installer never takes a choice away


@unittest.skipUnless(sys.platform == "win32", "Windows PowerShell is Windows-only")
class InstallerProwlarrTests(unittest.TestCase):
    """AirGrabber brings its own Prowlarr (app/services/builtin_prowlarr.py): the install asks
    nothing and installs nothing; only -NoProwlarr does something, it stores the choice
    (main.py --builtin-prowlarr off) and a failure goes on."""

    def _run(self, switch: bool) -> Any:
        script = _load_installer(("Set-ProwlarrChoice",)) + f"""
$InstallDir = $env:AG_INSTALL_DIR
$NoProwlarr = [switch]::new({"$true" if switch else "$false"})
function Fake-Python {{
    $global:AgLog.Add('python ' + ($args -join ' '))
    if ($global:AgCode -eq 'throw') {{ throw 'no python' }}
    $global:LASTEXITCODE = $global:AgCode
}}
$results = New-Object System.Collections.Generic.List[object]
foreach ($code in @(0, 1, 'throw')) {{
    $global:AgCode = $code
    $global:AgLog = New-Object System.Collections.Generic.List[string]
    $records = @(Set-ProwlarrChoice 'Fake-Python' 6>&1)
    $results.Add([pscustomobject]@{{
        host = [string[]]@($records | Where-Object {{ $_ -is [System.Management.Automation.InformationRecord] }} |
            ForEach-Object {{ [string]$_.MessageData }})
        log = [string[]]$global:AgLog.ToArray()
    }})
}}
'JSON:' + (Out-Base64 (ConvertTo-Json -InputObject $results.ToArray() -Depth 4 -Compress))
"""
        return _json_line(_powershell(script, {"AG_INSTALLER": str(INSTALLER), "AG_INSTALL_DIR": _INSTALL_DIR}))

    def test_nothing_happens_without_no_prowlarr(self) -> None:
        for result in self._run(False):
            self.assertEqual(result, {"host": [], "log": []})

    def test_no_prowlarr_is_stored_and_a_failure_goes_on(self) -> None:
        results = self._run(True)
        failed = (
            "    AirGrabber could not note that it should not bring Prowlarr, so it may fetch it "
            "after it starts."
        )
        for result in results:
            self.assertEqual(result["log"], [rf"python {_INSTALL_DIR}\main.py --builtin-prowlarr off"])
        self.assertEqual([result["host"] for result in results], [[], [failed], [failed]])

    def test_the_question_and_the_winget_install_are_gone(self) -> None:
        source = INSTALLER.read_text(encoding="ascii")
        self.assertNotIn("TeamProwlarr", source)
        self.assertNotIn("Show-ProwlarrDialog", source)
        self.assertIn("[switch]$Prowlarr,", source)  # older one-line commands still work
        self.assertIn("[switch]$NoProwlarr", source)
        body = source[source.index("function Install-AirGrabber {") :]
        self.assertEqual(body.count("    Set-ProwlarrChoice $python\n"), 1)


@unittest.skipUnless(sys.platform == "win32", "Windows PowerShell is Windows-only")
class InstallerWingetTests(unittest.TestCase):
    """Initialize-Winget: found, registered, downloaded from winget's release, or given up."""

    apps: str
    results: dict[str, dict[str, Any]]

    @classmethod
    def setUpClass(cls) -> None:
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        root = Path(temp.name)
        cls.apps = str(root / "LocalAppData" / "Microsoft" / "WindowsApps")
        dependencies = root / "DesktopAppInstaller_Dependencies.zip"
        with zipfile.ZipFile(dependencies, "w") as archive:
            for arch in ("arm64", "x64", "x86"):
                for framework in _FRAMEWORKS:
                    archive.writestr(f"{arch}/{framework.format(arch=arch)}", b"stub framework")
        downloads = root / "temp"
        downloads.mkdir()
        system = r"C:\Windows\System32"
        base = {"winget": False, "register": "fail", "offline": False, "bundle": "", "arch": "AMD64", "path": system}
        scenarios = [
            {**base, "name": "found", "winget": True},
            {**base, "name": "on_path", "winget": True, "path": f"{system};{cls.apps.upper()}\\"},
            {**base, "name": "registered", "register": "winget"},
            {**base, "name": "downloaded"},
            {**base, "name": "downloaded_arm64", "register": "old", "arch": "ARM64"},
            {**base, "name": "offline", "offline": True},
            {**base, "name": "bundle_refused", "bundle": "fail"},
        ]
        script = _load_installer(_WINGET_FUNCTIONS, ("$WingetRelease", "$AppInstallerFamily")) + _WINGET_SCENARIOS
        output = _powershell(
            script,
            {
                "AG_INSTALLER": str(INSTALLER),
                "AG_SCENARIOS": json.dumps(scenarios),
                "AG_DEPENDENCIES": str(dependencies),
                "AG_LOCALAPPDATA": str(root / "LocalAppData"),
                "AG_TEMP": str(downloads),
                "TEMP": str(downloads),
                "TMP": str(downloads),
            },
        )
        cls.results = {result["name"]: result for result in _json_line(output)}

    def _assert_downloaded(self, log: list[str], arch: str) -> None:
        self.assertEqual(
            log[:3],
            [
                f"register {_APP_INSTALLER}",
                f"get {_RELEASE}/DesktopAppInstaller_Dependencies.zip",
                f"get {_RELEASE}/{_APP_INSTALLER}.msixbundle",
            ],
        )
        # This processor's frameworks only, both VCLibs before the Windows App Runtime, App
        # Installer last. A framework that will not install (a newer one is there) stops nothing.
        frameworks = [f"add {name.format(arch=arch)}" for name in _FRAMEWORKS]
        self.assertCountEqual(log[3:5], frameworks[:2])
        self.assertEqual(log[5:], [frameworks[2], f"add {_APP_INSTALLER}.msixbundle"])

    def test_winget_found_needs_nothing(self) -> None:
        result = self.results["found"]
        self.assertEqual((result["output"], result["log"], result["host"]), (["found"], [], []))
        # The folder of winget's app alias is on PATH for this session.
        self.assertEqual(result["path"], rf"C:\Windows\System32;{self.apps}")

    def test_windows_apps_is_not_added_twice(self) -> None:
        result = self.results["on_path"]
        self.assertEqual(result["output"], ["found"])
        self.assertEqual(result["path"], rf"C:\Windows\System32;{self.apps.upper()}" + "\\")

    def test_registers_the_app_installer_windows_has(self) -> None:
        result = self.results["registered"]
        self.assertEqual(result["output"], ["registered"])
        self.assertEqual(result["log"], [f"register {_APP_INSTALLER}"])
        self.assertEqual(result["host"], ["==> Getting Windows' app installer (winget)..."])

    def test_downloads_it_when_windows_has_none(self) -> None:
        result = self.results["downloaded"]
        self.assertEqual(result["output"], ["downloaded"])
        self._assert_downloaded(result["log"], "x64")
        self.assertEqual(result["leftovers"], [])  # the downloads are removed
        self.assertNotIn(_GAVE_UP, result["host"])

    def test_arm_pcs_get_arm64_frameworks(self) -> None:
        # Registered, but that App Installer has no winget: downloaded after all.
        result = self.results["downloaded_arm64"]
        self.assertEqual(result["output"], ["downloaded"])
        self._assert_downloaded(result["log"], "arm64")

    def test_offline_carries_on_without_winget(self) -> None:
        result = self.results["offline"]
        self.assertEqual(result["output"], ["failed"])
        self.assertEqual(
            result["log"], [f"register {_APP_INSTALLER}", f"get {_RELEASE}/DesktopAppInstaller_Dependencies.zip"]
        )
        self.assertEqual(result["host"][-1], _GAVE_UP)
        self.assertEqual(result["leftovers"], [])

    def test_a_refused_app_installer_carries_on_without_winget(self) -> None:
        result = self.results["bundle_refused"]
        self.assertEqual(result["output"], ["failed"])
        self._assert_downloaded(result["log"], "x64")
        self.assertEqual(result["host"][-1], _GAVE_UP)
        self.assertEqual(result["leftovers"], [])

    def test_winget_comes_before_python(self) -> None:
        source = INSTALLER.read_text(encoding="ascii")
        body = source[source.index("function Install-AirGrabber {") :]
        self.assertLess(body.index("$null = Initialize-Winget"), body.index("Write-Step 'Checking for Python'"))


_DOWNLOAD_TEXT = "Downloading failed. Check your internet connection and run the install command again."
_OTHER_TEXT = (
    "Something went wrong. Run the install command again; if it keeps failing, send the details below "
    "to whoever helped you set this up."
)
_DIALOG_FUNCTIONS = (
    "Initialize-SetupWindow", "Set-DarkTitleBar", "New-SetupDialog", "Get-FailureText",
    "New-FailureDialog", "Show-FailureDialog",
)  # fmt: skip

# The failure window built, never shown; sizes back at 100 % whatever this PowerShell's DPI.
_DESCRIBE_WINDOWS = """
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
function Get-Html($color) { '#{0:X2}{1:X2}{2:X2}' -f $color.R, $color.G, $color.B }
function Get-Window($form) {
    $scale = $form.CurrentAutoScaleDimensions.Width / 96
    $table = $form.Controls[0]
    $buttons = @($table.Controls | Where-Object { $_ -is [Windows.Forms.FlowLayoutPanel] } |
        ForEach-Object { $_.Controls })
    [pscustomobject]@{
        title = $form.Text
        background = Get-Html $form.BackColor
        fixed = ($form.FormBorderStyle -eq 'FixedDialog') -and -not $form.MinimizeBox -and -not $form.MaximizeBox
        topMost = $form.TopMost
        autoScale = [string]$form.AutoScaleMode
        width = [int][Math]::Round($form.ClientSize.Width / $scale)
        texts = @($table.Controls | Where-Object { $_ -isnot [Windows.Forms.FlowLayoutPanel] } | ForEach-Object {
            $_.Text + ' | ' + $_.Font.Name + ' ' + $_.Font.SizeInPoints + ' | ' + (Get-Html $_.ForeColor)
        })
        readOnly = @($table.Controls | Where-Object { $_ -is [Windows.Forms.TextBox] } | ForEach-Object { $_.ReadOnly })
        buttons = @($buttons | ForEach-Object {
            $_.Text + ' | ' + $_.DialogResult + ' | ' + $_.FlatStyle + ' | ' + (Get-Html $_.BackColor) + ' | ' +
                (Get-Html $_.FlatAppearance.BorderColor) + ' ' + $_.FlatAppearance.BorderSize + ' | ' +
                [int][Math]::Round($_.Width / $scale) + 'x' + [int][Math]::Round($_.Height / $scale)
        })
        accept = $form.AcceptButton.Text
        cancel = $form.CancelButton.Text
    }
    $form.Dispose()
}
$windows = @(
    (Get-Window (New-FailureDialog (New-Object System.Net.WebException 'No internet & no luck')))
)
'JSON:' + (Out-Base64 (ConvertTo-Json -InputObject $windows -Depth 3 -Compress))
"""


@unittest.skipUnless(sys.platform == "win32", "Windows PowerShell is Windows-only")
class InstallerWindowTests(unittest.TestCase):
    """The failure report: its pure logic, the window's contents (built, never shown), and the
    fallback when no window can be shown."""

    def _run(self, script: str, env: dict[str, str] | None = None) -> Any:
        environment = {"AG_INSTALLER": str(INSTALLER), **(env or {})}
        return _json_line(_powershell(_load_installer(_DIALOG_FUNCTIONS) + script, environment))

    def test_failure_text_by_error(self) -> None:
        texts = self._run("""
Add-Type -AssemblyName System.Net.Http
$web = New-Object System.Net.WebException 'The remote name could not be resolved'
$errors = @(
    $web,
    (New-Object System.Management.Automation.RuntimeException 'Download stopped', $web),
    (New-Object System.Net.Sockets.SocketException 10060),
    (New-Object System.Net.Http.HttpRequestException 'An error occurred while sending the request.'),
    (New-Object System.Management.Automation.RuntimeException 'Python could not be installed (error code 1603).'),
    (New-Object System.IO.IOException 'The download looks damaged. Please try again.')
)
$texts = foreach ($exception in $errors) { Get-FailureText $exception }
'JSON:' + (Out-Base64 (ConvertTo-Json -InputObject @($texts) -Compress))
""")
        self.assertEqual(texts, [_DOWNLOAD_TEXT] * 4 + [_OTHER_TEXT] * 2)

    def test_no_window_means_the_console_fallback(self) -> None:
        # The tests' PowerShell runs with -NonInteractive: nothing may be shown or wait for a click.
        started = time.monotonic()
        result = self._run("""
$failure = Show-FailureDialog (New-Object System.Exception 'boom')
$result = [pscustomobject]@{
    ready = Initialize-SetupWindow
    failureShown = $failure
}
'JSON:' + (Out-Base64 (ConvertTo-Json -InputObject $result -Compress))
""")
        self.assertEqual(result, {"ready": False, "failureShown": False})
        self.assertLess(time.monotonic() - started, 60)

    def test_the_windows_say_what_they_should(self) -> None:
        (failure,) = self._run(_DESCRIBE_WINDOWS)
        common = {"title": "AirGrabber setup", "background": "#161616", "fixed": True, "topMost": True,
                  "autoScale": "Dpi", "width": 480}  # fmt: skip
        self.assertEqual(
            failure,
            {
                **common,
                "texts": [
                    "AirGrabber couldn't be installed | Segoe UI Semibold 14 | #FFFFFF",
                    f"{_DOWNLOAD_TEXT} | Segoe UI 10.5 | #A4B2C6",
                    "Details: No internet & no luck | Segoe UI 9 | #8A8A8A",
                ],
                "readOnly": [True],  # selectable, so the details can be copied
                "buttons": ["Close | OK | Flat | #4E6A85 | #000000 0 | 120x36"],
                "accept": "Close",
                "cancel": "Close",
            },
        )

    def test_the_failure_window_comes_before_the_console_prompt(self) -> None:
        source = INSTALLER.read_text(encoding="ascii")
        main = source[source.rindex("try {\n    Install-AirGrabber") :]
        self.assertIn("$shown = Show-FailureDialog $failure", main)
        self.assertIn("if (-not $shown) {\n        try { $null = Read-Host 'Press Enter to close' } catch { }", main)

_QBIT_FUNCTIONS = (
    "Write-Step", "Get-RegistryString", "Get-OpenCommandExe", "Find-TorrentApp", "Get-QBittorrentPlan",
    "Install-QBittorrentIfNeeded",
)  # fmt: skip
_CLASSES = "Registry::HKEY_CLASSES_ROOT"
_MAGNET_CHOICE = r"HKCU:\Software\Microsoft\Windows\Shell\Associations\UrlAssociations\magnet\UserChoice"
_TORRENT_CHOICE = r"HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\.torrent\UserChoice"
_INSTALL_DIR = r"C:\Users\Alex\AppData\Local\Programs\AirGrabber"
_QBIT_EXE = r"C:\Program Files\qBittorrent\qbittorrent.exe"

# Find-TorrentApp per scenario against a stubbed registry ("path|value name" -> string); the
# programs' files are real ones in a temporary folder.
_FIND_SCENARIOS = """
function Get-RegistryString([string]$Path, [string]$Name) {
    $property = $global:AgScenario.registry.PSObject.Properties[$Path + '|' + $Name]
    if ($property) { return [string]$property.Value }
    return $null
}
$results = New-Object System.Collections.Generic.List[object]
foreach ($scenario in (ConvertFrom-Json $env:AG_SCENARIOS)) {
    $global:AgScenario = $scenario
    $results.Add([pscustomobject]@{ name = [string]$scenario.name; found = [string](Find-TorrentApp) })
}
'JSON:' + (Out-Base64 (ConvertTo-Json -InputObject $results.ToArray() -Compress))
"""

# Install-QBittorrentIfNeeded per scenario: Find-TorrentApp answers in turn, winget and
# AirGrabber's Python are stub functions that log their arguments and set an exit code.
_INSTALL_SCENARIOS = """
function Find-TorrentApp {
    $answer = $null
    if ($global:AgFinds.Count -gt 0) { $answer = $global:AgFinds[0]; $global:AgFinds.RemoveAt(0) }
    if ($answer) { return $answer }
    return $null
}
function Get-Command { if ($global:AgScenario.winget -ne $null) { [pscustomobject]@{ Source = 'Fake-Winget' } } }
function Fake-Winget { $global:AgLog.Add('winget ' + ($args -join ' ')); $global:LASTEXITCODE = [int]$global:AgScenario.winget }
function Fake-Python { $global:AgLog.Add('python ' + ($args -join ' ')); $global:LASTEXITCODE = [int]$global:AgScenario.python }
$InstallDir = $env:AG_INSTALL_DIR
$results = New-Object System.Collections.Generic.List[object]
foreach ($scenario in (ConvertFrom-Json $env:AG_SCENARIOS)) {
    $global:AgScenario = $scenario
    $global:AgFinds = New-Object System.Collections.Generic.List[string]
    foreach ($answer in @($scenario.finds)) { $global:AgFinds.Add([string]$answer) }
    $global:AgLog = New-Object System.Collections.Generic.List[string]
    $NoQBittorrent = [switch][bool]$scenario.declined
    $records = @(Install-QBittorrentIfNeeded 'Fake-Python' 6>&1)
    $results.Add([pscustomobject]@{
        name = [string]$scenario.name
        host = [string[]]@($records | Where-Object { $_ -is [System.Management.Automation.InformationRecord] } |
            ForEach-Object { [string]$_.MessageData })
        log = [string[]]$global:AgLog.ToArray()
    })
}
'JSON:' + (Out-Base64 (ConvertTo-Json -InputObject $results.ToArray() -Depth 4 -Compress))
"""

_INSTALL_LINE = "==> Installing qBittorrent, the free program AirGrabber downloads with (Windows may ask for permission)"
_READY = "    qBittorrent is installed and ready: downloads start without a pop-up."
_NOT_INSTALLED = "qBittorrent couldn't be installed automatically. AirGrabber offers it again when it starts."


@unittest.skipUnless(sys.platform == "win32", "Windows PowerShell is Windows-only")
class InstallerQBittorrentTests(unittest.TestCase):
    """qBittorrent in the installer: only when Windows has no program for torrents, fully
    automatic (no question window), set up by AirGrabber's `--setup-qbittorrent`, never failing
    the AirGrabber install."""

    results: dict[str, dict[str, Any]]

    @classmethod
    def setUpClass(cls) -> None:
        base = {"finds": [], "winget": 0, "python": 0, "declined": False}
        scenarios = [
            {**base, "name": "installed"},
            {**base, "name": "present", "finds": [r"C:\Program Files\Deluge\deluge.exe"]},
            {**base, "name": "declined", "declined": True},
            {**base, "name": "running", "python": EXIT_CODES[QBittorrentSetupResult.RUNNING]},
            {**base, "name": "setup_failed", "python": EXIT_CODES[QBittorrentSetupResult.FAILED]},
            {**base, "name": "winget_failed", "winget": 1},
            {**base, "name": "no_winget", "winget": None},
            # qBittorrent was on the PC without the torrent links: winget has nothing to do.
            {**base, "name": "there_but_not_linked", "winget": -1978335189, "finds": ["", _QBIT_EXE]},
        ]
        output = _powershell(
            _load_installer(_QBIT_FUNCTIONS) + _INSTALL_SCENARIOS,
            {"AG_INSTALLER": str(INSTALLER), "AG_SCENARIOS": json.dumps(scenarios), "AG_INSTALL_DIR": _INSTALL_DIR},
        )
        cls.results = {result["name"]: result for result in _json_line(output)}

    def test_installs_and_sets_up_qbittorrent_without_asking(self) -> None:
        result = self.results["installed"]
        self.assertEqual(
            result["log"],
            [
                "winget " + " ".join(WINGET_COMMAND),  # the same command as the app's Install
                rf"python {_INSTALL_DIR}\main.py --setup-qbittorrent",
            ],
        )
        self.assertEqual(result["host"], [_INSTALL_LINE, _READY])

    def test_a_torrent_program_already_there_is_left_alone(self) -> None:
        result = self.results["present"]
        self.assertEqual(result["log"], [])
        self.assertEqual(result["host"], ["    A torrent program is already installed; AirGrabber uses it."])

    def test_no_qbittorrent_skips_it(self) -> None:
        self.assertEqual((self.results["declined"]["log"], self.results["declined"]["host"]), ([], []))

    def test_qbittorrent_running_or_a_failed_setup_is_said_plainly(self) -> None:
        running = self.results["running"]
        self.assertEqual(len(running["log"]), 2)
        self.assertEqual(
            running["host"][-1],
            "    qBittorrent is installed. Close qBittorrent, then set it up in AirGrabber (Settings, "
            "Torrent program).",
        )
        self.assertEqual(
            self.results["setup_failed"]["host"][-1],
            "    qBittorrent is installed. Set it up in AirGrabber (Settings, Torrent program).",
        )

    def test_a_failed_install_carries_on(self) -> None:
        failed = self.results["winget_failed"]
        self.assertEqual(failed["log"], ["winget " + " ".join(WINGET_COMMAND)])  # no setup
        self.assertEqual(failed["host"], [_INSTALL_LINE, _NOT_INSTALLED])
        no_winget = self.results["no_winget"]
        self.assertEqual((no_winget["log"], no_winget["host"]), ([], [_INSTALL_LINE, _NOT_INSTALLED]))

    def test_qbittorrent_there_already_is_set_up(self) -> None:
        result = self.results["there_but_not_linked"]
        self.assertEqual(result["log"][-1], rf"python {_INSTALL_DIR}\main.py --setup-qbittorrent")
        self.assertEqual(result["host"][-1], _READY)

    def test_plan(self) -> None:
        script = _load_installer(_QBIT_FUNCTIONS) + """
$plans = @()
foreach ($case in @(@($false, $false), @($true, $false), @($false, $true), @($true, $true))) {
    $plans += Get-QBittorrentPlan $case[0] $case[1]
}
'JSON:' + (Out-Base64 (ConvertTo-Json -InputObject $plans -Compress))
"""
        plans = _json_line(_powershell(script, {"AG_INSTALLER": str(INSTALLER)}))
        # (a torrent program found, -NoQBittorrent) -> plan
        self.assertEqual(plans, ["install", "present", "skip", "skip"])

    def test_it_runs_after_python_and_the_app_and_before_the_prowlarr_choice(self) -> None:
        source = INSTALLER.read_text(encoding="ascii")
        body = source[source.index("function Install-AirGrabber {") :]
        self.assertLess(body.index("    Install-App\n"), body.index("Install-QBittorrentIfNeeded $python"))
        self.assertLess(body.index("    Install-App\n"), body.index("    Install-Requirements $python"))
        self.assertLess(body.index("    Install-Requirements $python"), body.index("Install-QBittorrentIfNeeded"))
        self.assertLess(body.index("Install-QBittorrentIfNeeded"), body.index("Set-ProwlarrChoice $python"))
        self.assertIn("[switch]$NoQBittorrent", source)
        self.assertIn("-NoQBittorrent skips that", source)  # documented in the header

    def test_finds_the_torrent_program_like_the_app(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            qbit = Path(temp, "qBittorrent", "qbittorrent.exe")
            deluge = Path(temp, "Deluge", "deluge.exe")
            for exe in (qbit, deluge):
                exe.parent.mkdir()
                exe.write_bytes(b"stub")
            missing = Path(temp, "Gone", "utorrent.exe")
            magnet = rf"{_CLASSES}\magnet\shell\open\command|"
            scenarios = [
                {"name": "none", "registry": {}},
                {"name": "magnet", "registry": {magnet: f'"{qbit}" "%1"'}},
                {
                    "name": "user_choice_first",
                    "registry": {
                        f"{_MAGNET_CHOICE}|ProgId": "Deluge.Magnet",
                        rf"{_CLASSES}\Deluge.Magnet\shell\open\command|": f'"{deluge}" "%1"',
                        magnet: f'"{qbit}" "%1"',
                    },
                },
                {
                    "name": "missing_then_torrent_file",
                    "registry": {
                        magnet: f'"{missing}" "%1"',
                        rf"{_CLASSES}\.torrent|": "qBittorrent.File.Torrent",
                        rf"{_CLASSES}\qBittorrent.File.Torrent\shell\open\command|": f"{qbit} %1",
                    },
                },
                {
                    "name": "torrent_user_choice",
                    "registry": {
                        f"{_TORRENT_CHOICE}|ProgId": "Applications\\deluge.exe",
                        rf"{_CLASSES}\Applications\deluge.exe\shell\open\command|": f'"{deluge}" "%1"',
                    },
                },
                {"name": "only_missing", "registry": {magnet: f'"{missing}" "%1"'}},
            ]
            output = _powershell(
                _load_installer(_QBIT_FUNCTIONS) + _FIND_SCENARIOS,
                {"AG_INSTALLER": str(INSTALLER), "AG_SCENARIOS": json.dumps(scenarios)},
            )
            found = {result["name"]: result["found"] for result in _json_line(output)}
        self.assertEqual(
            found,
            {
                "none": "",
                "magnet": str(qbit),
                "user_choice_first": str(deluge),
                "missing_then_torrent_file": str(qbit),
                "torrent_user_choice": str(deluge),
                "only_missing": "",
            },
        )

    def test_reads_the_program_from_an_open_command_like_the_app(self) -> None:
        commands = [
            f'"{_QBIT_EXE}" "%1"',
            r"C:\Program Files\qBittorrent\qbittorrent.exe %1",
            r'%ProgramFiles%\Deluge\deluge.exe "%1"',
            r"C:\Tools\tixati.exe",
            "rundll32 url.dll,FileProtocolHandler %1",
        ]
        script = _load_installer(_QBIT_FUNCTIONS) + """
$exes = @(foreach ($command in (ConvertFrom-Json $env:AG_COMMANDS)) { [string](Get-OpenCommandExe $command) })
'JSON:' + (Out-Base64 (ConvertTo-Json -InputObject $exes -Compress))
"""
        exes = _json_line(_powershell(script, {"AG_INSTALLER": str(INSTALLER), "AG_COMMANDS": json.dumps(commands)}))
        self.assertEqual(exes, [command_executable(command) for command in commands])

    def test_reads_a_registry_string_or_nothing(self) -> None:
        # Read-only: a value every Windows has, and keys that don't exist.
        script = _load_installer(_QBIT_FUNCTIONS) + """
$values = @(
    [string](Get-RegistryString 'Registry::HKEY_CLASSES_ROOT\\.txt' ''),
    [string](Get-RegistryString 'Registry::HKEY_CLASSES_ROOT\\AirGrabber.NoSuchKey' ''),
    [string](Get-RegistryString 'HKCU:\\Software\\AirGrabber-NoSuchKey' 'ProgId')
)
'JSON:' + (Out-Base64 (ConvertTo-Json -InputObject $values -Compress))
"""
        txt, missing_class, missing_user = _json_line(_powershell(script, {"AG_INSTALLER": str(INSTALLER)}))
        self.assertTrue(txt)
        self.assertEqual((missing_class, missing_user), ("", ""))


# Install-Requirements per scenario: AirGrabber's Python is a stub function that logs its
# arguments and fails (exit code 1) for the packages the scenario names.
_VLC_FUNCTIONS = ("Write-Step", "Test-X64Library", "Find-Vlc", "Get-VlcPlan", "Install-VlcIfNeeded")
_VLC_COMMAND = (
    "winget install --id VideoLAN.VLC --exact --source winget --architecture x64 --silent "
    "--accept-package-agreements --accept-source-agreements"
)
_VLC_INSTALL_LINE = "==> Installing VLC, the free video program the player runs on (Windows may ask for permission)"
_VLC_DONE = "    VLC is installed."
_VLC_MISSING = "VLC couldn't be installed automatically. Install it from videolan.org (64-bit) and the player works."
_VLC_PRESENT = "    A 64-bit VLC is already installed; the player uses it."
_X64, _X86 = 0x8664, 0x014C

# Find-Vlc against temporary "Program Files" roots.
_FIND_VLC_SCENARIOS = """
$results = New-Object System.Collections.Generic.List[object]
foreach ($scenario in (ConvertFrom-Json $env:AG_SCENARIOS)) {
    $found = Find-Vlc @($scenario.roots)
    $results.Add([pscustomobject]@{ name = [string]$scenario.name; found = [string]$found })
}
'JSON:' + (Out-Base64 (ConvertTo-Json -InputObject $results.ToArray() -Compress))
"""

# Install-VlcIfNeeded per scenario: Find-Vlc answers in turn, winget is a stub that logs its arguments.
_VLC_INSTALL_SCENARIOS = """
function Find-Vlc {
    $answer = $null
    if ($global:AgFinds.Count -gt 0) { $answer = $global:AgFinds[0]; $global:AgFinds.RemoveAt(0) }
    if ($answer) { return $answer }
    return $null
}
function Get-Command { if ($global:AgScenario.winget -ne $null) { [pscustomobject]@{ Source = 'Fake-Winget' } } }
function Fake-Winget { $global:AgLog.Add('winget ' + ($args -join ' ')); $global:LASTEXITCODE = [int]$global:AgScenario.winget }
$results = New-Object System.Collections.Generic.List[object]
foreach ($scenario in (ConvertFrom-Json $env:AG_SCENARIOS)) {
    $global:AgScenario = $scenario
    $global:AgFinds = New-Object System.Collections.Generic.List[string]
    foreach ($answer in @($scenario.finds)) { $global:AgFinds.Add([string]$answer) }
    $global:AgLog = New-Object System.Collections.Generic.List[string]
    $NoVLC = [switch][bool]$scenario.declined
    $records = @(Install-VlcIfNeeded 6>&1)
    $results.Add([pscustomobject]@{
        name = [string]$scenario.name
        host = [string[]]@($records | Where-Object { $_ -is [System.Management.Automation.InformationRecord] } |
            ForEach-Object { [string]$_.MessageData })
        log = [string[]]$global:AgLog.ToArray()
    })
}
'JSON:' + (Out-Base64 (ConvertTo-Json -InputObject $results.ToArray() -Depth 4 -Compress))
"""


def _library(machine: int | None) -> bytes:
    """A stub libvlc.dll: a PE header for `machine` (None: not a PE file at all)."""
    if machine is None:
        return b"not a library"
    head = bytearray(512)
    head[0:2] = b"MZ"
    head[0x3C:0x40] = (0x80).to_bytes(4, "little")
    head[0x80:0x84] = b"PE\0\0"
    head[0x84:0x86] = machine.to_bytes(2, "little")
    return bytes(head)


@unittest.skipUnless(sys.platform == "win32", "Windows PowerShell is Windows-only")
class InstallerVlcTests(unittest.TestCase):
    """VLC in the installer: installed with winget (faked here, never a real one) only when no
    64-bit VLC is there, looked for where the player looks, skippable with -NoVLC, and a failure
    is only a line."""

    results: dict[str, dict[str, Any]]

    @classmethod
    def setUpClass(cls) -> None:
        folder = r"C:\Program Files\VideoLAN\VLC"
        base = {"finds": [], "winget": 0, "declined": False}
        scenarios = [
            {**base, "name": "installed", "finds": ["", folder]},
            {**base, "name": "present", "finds": [folder]},
            {**base, "name": "declined", "declined": True},
            {**base, "name": "winget_failed", "winget": 1, "finds": ["", ""]},
            {**base, "name": "no_winget", "winget": None, "finds": ["", ""]},
            # winget's own answer doesn't count, only what the player would find.
            {**base, "name": "failed_code_but_there", "winget": -1978335189, "finds": ["", folder]},
            {**base, "name": "said_ok_but_not_there", "finds": ["", ""]},
        ]
        output = _powershell(
            _load_installer(_VLC_FUNCTIONS) + _VLC_INSTALL_SCENARIOS,
            {"AG_INSTALLER": str(INSTALLER), "AG_SCENARIOS": json.dumps(scenarios)},
        )
        cls.results = {result["name"]: result for result in _json_line(output)}

    def test_installs_the_64_bit_vlc_when_it_is_missing(self) -> None:
        result = self.results["installed"]
        self.assertEqual(result["log"], [_VLC_COMMAND])
        self.assertEqual(result["host"], [_VLC_INSTALL_LINE, _VLC_DONE])

    def test_a_vlc_already_there_is_left_alone(self) -> None:
        result = self.results["present"]
        self.assertEqual((result["log"], result["host"]), ([], [_VLC_PRESENT]))

    def test_no_vlc_skips_it(self) -> None:
        self.assertEqual((self.results["declined"]["log"], self.results["declined"]["host"]), ([], []))

    def test_a_failure_is_only_a_line(self) -> None:
        failed = self.results["winget_failed"]
        self.assertEqual(failed["log"], [_VLC_COMMAND])
        self.assertEqual(failed["host"], [_VLC_INSTALL_LINE, _VLC_MISSING])
        no_winget = self.results["no_winget"]
        self.assertEqual((no_winget["log"], no_winget["host"]), ([], [_VLC_INSTALL_LINE, _VLC_MISSING]))
        self.assertEqual(self.results["said_ok_but_not_there"]["host"], [_VLC_INSTALL_LINE, _VLC_MISSING])

    def test_what_the_player_would_find_decides(self) -> None:
        self.assertEqual(self.results["failed_code_but_there"]["host"], [_VLC_INSTALL_LINE, _VLC_DONE])

    def test_the_command_asks_the_same_consents_and_the_64_bit_installer(self) -> None:
        # qBittorrent's command is the app's own (WINGET_COMMAND); VLC's asks for the same consents.
        self.assertIn("--architecture x64", _VLC_COMMAND)
        self.assertEqual(
            [part for part in WINGET_COMMAND if part.startswith("--accept")],
            [part for part in _VLC_COMMAND.split() if part.startswith("--accept")],
        )

    def test_plan(self) -> None:
        script = _load_installer(_VLC_FUNCTIONS) + """
$plans = @()
foreach ($case in @(@($false, $false), @($true, $false), @($false, $true), @($true, $true))) {
    $plans += Get-VlcPlan $case[0] $case[1]
}
'JSON:' + (Out-Base64 (ConvertTo-Json -InputObject $plans -Compress))
"""
        plans = _json_line(_powershell(script, {"AG_INSTALLER": str(INSTALLER)}))
        # (a 64-bit VLC found, -NoVLC) -> plan
        self.assertEqual(plans, ["install", "present", "skip", "skip"])

    def test_finds_vlc_where_the_player_looks(self) -> None:
        with tempfile.TemporaryDirectory() as temp:

            def root(name: str, machine: int | None, *, core: bool = True) -> str:
                folder = Path(temp, name, "VideoLAN", "VLC")
                folder.mkdir(parents=True)
                (folder / "libvlc.dll").write_bytes(_library(machine))
                if core:
                    (folder / "libvlccore.dll").write_bytes(b"core")
                return str(Path(temp, name))

            roots = {
                "x64": root("x64", _X64),
                "x86": root("x86", _X86),
                "no_core": root("no_core", _X64, core=False),
                "junk": root("junk", None),
                "empty": str(Path(temp, "empty")),
            }
            cases = [
                ("x64", [roots["x64"]]),
                ("only_32_bit", [roots["x86"]]),
                ("no_core", [roots["no_core"]]),
                ("not_a_library", [roots["junk"]]),
                ("nothing", [roots["empty"]]),
                ("32_bit_then_64_bit", [roots["x86"], roots["x64"]]),
                ("same_root_twice", [roots["x64"], roots["x64"]]),
            ]
            scenarios = [{"name": name, "roots": value} for name, value in cases]
            found = {
                result["name"]: result["found"]
                for result in _json_line(
                    _powershell(
                        _load_installer(_VLC_FUNCTIONS) + _FIND_VLC_SCENARIOS,
                        {"AG_INSTALLER": str(INSTALLER), "AG_SCENARIOS": json.dumps(scenarios)},
                    )
                )
            }
            self.assertEqual(
                found,
                {
                    "x64": str(Path(roots["x64"], "VideoLAN", "VLC")),
                    "only_32_bit": "",
                    "no_core": "",
                    "not_a_library": "",
                    "nothing": "",
                    "32_bit_then_64_bit": str(Path(roots["x64"], "VideoLAN", "VLC")),
                    "same_root_twice": str(Path(roots["x64"], "VideoLAN", "VLC")),
                },
            )
            # The installer and the player (app/vlc_lookup.py) answer alike for every case.
            for name, value in cases:
                environ = {"ProgramFiles": value[0], "ProgramFiles(x86)": value[-1]}
                with self.subTest(name):
                    engine = find_engine(environ, has_binding=lambda: True)
                    self.assertEqual(engine is not None, bool(found[name]), name)

    def test_it_runs_after_qbittorrent_and_before_the_prowlarr_choice(self) -> None:
        source = INSTALLER.read_text(encoding="ascii")
        body = source[source.index("function Install-AirGrabber {") :]
        self.assertLess(body.index("Install-QBittorrentIfNeeded $python"), body.index("    Install-VlcIfNeeded\n"))
        self.assertLess(body.index("    Install-VlcIfNeeded\n"), body.index("Set-ProwlarrChoice $python"))
        self.assertIn("[switch]$NoVLC", source)
        self.assertIn("-NoVLC skips that", source)  # documented in the header

    def test_the_uninstaller_never_removes_vlc(self) -> None:
        uninstaller = UNINSTALLER.read_text(encoding="utf-8").lower()
        self.assertNotIn("vlc", uninstaller)
        self.assertNotIn("videolan", uninstaller)


_REQUIREMENTS_SCENARIOS = """
function Fake-Python {
    $line = 'python ' + ($args -join ' ')
    $global:AgLog.Add($line)
    $global:LASTEXITCODE = 0
    foreach ($bad in @($global:AgScenario.fails)) { if ($bad -and $line.Contains($bad)) { $global:LASTEXITCODE = 1 } }
}
$results = New-Object System.Collections.Generic.List[object]
foreach ($scenario in (ConvertFrom-Json $env:AG_SCENARIOS)) {
    $global:AgScenario = $scenario
    $global:AgLog = New-Object System.Collections.Generic.List[string]
    $failed = ''
    $records = @()
    try { $records = @(Install-Requirements 'Fake-Python' $env:AG_REQUIREMENTS 6>&1) } catch { $failed = [string]$_.Exception.Message }
    $results.Add([pscustomobject]@{
        name = [string]$scenario.name
        host = [string[]]@($records | Where-Object { $_ -is [System.Management.Automation.InformationRecord] } |
            ForEach-Object { [string]$_.MessageData })
        log = [string[]]$global:AgLog.ToArray()
        failed = $failed
    })
}
'JSON:' + (Out-Base64 (ConvertTo-Json -InputObject $results.ToArray() -Depth 4 -Compress))
"""
_PIP = "python -m pip install --disable-pip-version-check --no-input --quiet --no-warn-script-location"


@unittest.skipUnless(sys.platform == "win32", "Windows PowerShell is Windows-only")
class InstallerRequirementsTests(unittest.TestCase):
    """The installer's packages: the required ones in one pip call that must succeed, then each
    optional one (below requirements.txt's "# optional" line) on its own, a failure only noted."""

    results: dict[str, dict[str, Any]]

    @classmethod
    def setUpClass(cls) -> None:
        with tempfile.TemporaryDirectory() as temp:
            requirements = Path(temp, "requirements.txt")
            requirements.write_text(
                "customtkinter>=5.2\nhttpx>=0.27  # http\n\n# optional: AirGrabber starts without these\n"
                "pywebview>=6.0\nother-pkg>=1.0\n",
                encoding="utf-8",
            )
            scenarios = [
                {"name": "fine", "fails": []},
                {"name": "optional_fails", "fails": ["pywebview"]},
                {"name": "required_fails", "fails": ["httpx"]},
            ]
            output = _powershell(
                _load_installer(["Write-Step", "Get-Requirements", "Install-Requirements"]) + _REQUIREMENTS_SCENARIOS,
                {"AG_INSTALLER": str(INSTALLER), "AG_SCENARIOS": json.dumps(scenarios), "AG_REQUIREMENTS": str(requirements)},
            )
        cls.results = {result["name"]: result for result in _json_line(output)}

    def test_required_in_one_go_then_each_optional_one(self) -> None:
        result = self.results["fine"]
        self.assertEqual(
            result["log"],
            [f"{_PIP} customtkinter>=5.2 httpx>=0.27", f"{_PIP} pywebview>=6.0", f"{_PIP} other-pkg>=1.0"],
        )
        self.assertEqual(result["failed"], "")
        self.assertIn("Installing the parts AirGrabber needs (this can take a minute)", "\n".join(result["host"]))
        self.assertFalse(any("optional part" in line for line in result["host"]))

    def test_a_failed_optional_package_does_not_fail_the_install(self) -> None:
        result = self.results["optional_fails"]
        self.assertEqual(result["failed"], "")
        self.assertEqual(len(result["log"]), 3)  # the next optional one is still tried
        self.assertIn(
            "    The optional part pywebview could not be installed. AirGrabber works without it and tries again later.",
            result["host"],
        )
        self.assertFalse(any("other-pkg" in line for line in result["host"]))

    def test_a_failed_required_package_stops_the_install(self) -> None:
        result = self.results["required_fails"]
        self.assertTrue(result["failed"].startswith("Some parts AirGrabber needs could not be installed"))
        self.assertEqual(result["log"], [f"{_PIP} customtkinter>=5.2 httpx>=0.27"])

    def test_reads_the_project_file_like_the_app(self) -> None:
        from app.bootstrap import REQUIREMENTS_FILE, parse_requirements

        script = _load_installer(["Get-Requirements"]) + (
            "$wanted = Get-Requirements $env:AG_REQUIREMENTS\n"
            "'JSON:' + (Out-Base64 (ConvertTo-Json -InputObject @{ required = $wanted.Required; "
            "optional = $wanted.Optional } -Compress))\n"
        )
        wanted = _json_line(_powershell(script, {"AG_INSTALLER": str(INSTALLER), "AG_REQUIREMENTS": str(REQUIREMENTS_FILE)}))
        parsed = parse_requirements(REQUIREMENTS_FILE.read_text(encoding="utf-8"))
        self.assertEqual(wanted["required"], [r.spec for r in parsed if not r.optional])
        optional = wanted["optional"]
        self.assertEqual([optional] if isinstance(optional, str) else optional, [r.spec for r in parsed if r.optional])
        self.assertIn("pywebview>=6.0", [r.spec for r in parsed if r.optional])


@unittest.skipUnless(sys.platform == "win32", "Windows PowerShell is Windows-only")
class UninstallerShortcutTests(unittest.TestCase):
    def test_get_first_argument_matches_python(self) -> None:
        cases = [
            '"C:\\Air Grabber\\main.py"',
            '"C:\\Air Grabber\\main.py" --tray',
            '  "C:\\Air Grabber\\main.py"   --tray --more ',
            '"C:\\Air Grabber\\main.py',
            "C:\\AirGrabber\\main.py",
            "",
        ]
        script = _LOAD_FUNCTIONS + """
$cases = ConvertFrom-Json $env:AG_CASES
foreach ($case in $cases) { 'R:' + (Out-Base64 (Get-FirstArgument $case)) }
"""
        output = _powershell(
            script, {"AG_UNINSTALLER": str(UNINSTALLER), "AG_CASES": json.dumps(cases)}
        )
        results = [
            base64.b64decode(line[2:]).decode() for line in output.splitlines() if line.startswith("R:")
        ]
        self.assertEqual(results, [first_argument(case) for case in cases])

    def test_removes_only_this_installs_shortcuts(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            install = root / "Air Grabber"
            other = root / "Air Grabber 2"
            links = {
                "startup_tray.lnk": f'"{install}\\main.py" --tray',  # Start with Windows
                "start_menu.lnk": f'"{install}\\main.py"',
                "mediaforge.lnk": f'"{install}\\main.py" --forge',  # MediaForge's (D8)
                "old_mediaforge.lnk": f'"{root}\\MediaForge\\main.py"',  # the old MediaForge's
                "other_tray.lnk": f'"{other}\\main.py" --tray',
                "other.lnk": f'"{other}\\main.py"',
                "no_arguments.lnk": "",
            }
            script = _LOAD_FUNCTIONS + """
$shell = New-Object -ComObject WScript.Shell
$links = ConvertFrom-Json $env:AG_LINKS
foreach ($name in $links.PSObject.Properties.Name) {
    $link = $shell.CreateShortcut((Join-Path $env:AG_ROOT $name))
    $link.TargetPath = $env:SystemRoot + '\\notepad.exe'
    $link.Arguments = $links.$name
    $link.Save()
}
foreach ($name in $links.PSObject.Properties.Name) {
    Remove-Shortcut (Join-Path $env:AG_ROOT $name) (Join-Path $env:AG_INSTALL 'main.py')
}
"""
            _powershell(
                script,
                {
                    "AG_UNINSTALLER": str(UNINSTALLER),
                    "AG_ROOT": str(root),
                    "AG_INSTALL": str(install),
                    "AG_LINKS": json.dumps(links),
                },
            )
            left = sorted(path.name for path in root.glob("*.lnk"))
        self.assertEqual(left, ["no_arguments.lnk", "old_mediaforge.lnk", "other.lnk", "other_tray.lnk"])

    def test_the_startup_shortcut_is_removed(self) -> None:
        source = UNINSTALLER.read_text(encoding="utf-8")
        for folder, name in (
            ("Programs", "AirGrabber.lnk"),
            ("Desktop", "AirGrabber.lnk"),
            ("Startup", "AirGrabber.lnk"),
            ("Programs", "MediaForge.lnk"),  # D8
        ):
            with self.subTest(folder=folder, name=name):
                self.assertIn(
                    f"Remove-Shortcut (Join-Path ([Environment]::GetFolderPath('{folder}')) "
                    f"'{name}') $mainPy",
                    source,
                )


# Defines the uninstaller's right-click menu functions, with the registry parts stubbed: the
# first commands come from $env:AG_COMMANDS (key -> command) and removed keys are collected.
_LOAD_MENU_FUNCTIONS = """
$ErrorActionPreference = 'Stop'
$tokens = $null; $errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($env:AG_UNINSTALLER, [ref]$tokens, [ref]$errors)
$wanted = @('Test-MenuOwned', 'Remove-Menu')
$isFunction = { param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] }
foreach ($function in $ast.FindAll($isFunction, $false)) {
    if ($wanted -contains $function.Name) { . ([scriptblock]::Create($function.Extent.Text)) }
}
$commands = ConvertFrom-Json $env:AG_COMMANDS
$global:removed = @()
function Get-MenuCommand([string]$Base) { return [string]$commands.$Base }
function Remove-MenuKey([string]$Base) { $global:removed += $Base }
function Out-Base64([string]$Text) { [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($Text)) }
"""


@unittest.skipUnless(sys.platform == "win32", "Windows PowerShell is Windows-only")
class UninstallerMenuTests(unittest.TestCase):
    """The right-click menu (app/forge/context_menu.py): removed only when its first command
    starts this install. The registry itself is never touched (its parts are stubbed)."""

    MAIN = r"C:\Users\Jürgen Smit\AppData\Local\Programs\AirGrabber\main.py"
    PYTHONW = r"C:\Python313\pythonw.exe"

    def command(self, main_py: str, *, forge: bool = True) -> str:
        flag = " --forge" if forge else ""
        return f'"{self.PYTHONW}" "{main_py}"{flag} --confirm --preset "Auto" "%1"'

    def test_test_menu_owned_matches_python(self) -> None:
        from app.forge.context_menu import starts_copy

        cases = [
            self.command(self.MAIN),
            self.command(self.MAIN.upper()),
            self.command(self.MAIN.replace(r"AirGrabber\main", r"AirGrabber 2\main")),
            self.command(self.MAIN.replace("AirGrabber", "MediaForge"), forge=False),
            self.MAIN,  # unquoted: not a command this install wrote
            "",
        ]
        script = _LOAD_MENU_FUNCTIONS + """
$cases = ConvertFrom-Json $env:AG_CASES
foreach ($case in $cases) { 'R:' + [string](Test-MenuOwned $case $env:AG_MAIN) }
"""
        output = _powershell(
            script,
            {
                "AG_UNINSTALLER": str(UNINSTALLER),
                "AG_CASES": json.dumps(cases),
                "AG_COMMANDS": "{}",
                "AG_MAIN": self.MAIN,
            },
        )
        results = [line[2:] == "True" for line in output.splitlines() if line.startswith("R:")]
        self.assertEqual(results, [starts_copy(case, Path(self.MAIN)) for case in cases])
        self.assertEqual(results, [True, True, False, False, False, False])

    def test_removes_only_this_installs_menu_keys(self) -> None:
        commands = {
            "files": self.command(self.MAIN),
            "folders": self.command(self.MAIN),
            "other copy": self.command(self.MAIN.replace("Programs", "Other")),
            "old MediaForge": self.command(self.MAIN.replace("AirGrabber", "MediaForge"), forge=False),
            "empty": "",
        }
        script = _LOAD_MENU_FUNCTIONS + """
Remove-Menu $env:AG_MAIN @($commands.PSObject.Properties.Name)
'JSON:' + (Out-Base64 (ConvertTo-Json @($global:removed)))
"""
        output = _powershell(
            script,
            {
                "AG_UNINSTALLER": str(UNINSTALLER),
                "AG_COMMANDS": json.dumps(commands),
                "AG_MAIN": self.MAIN,
            },
        )
        self.assertEqual(_json_line(output), ["files", "folders"])

    def test_the_menu_keys_are_the_apps_and_removed_on_uninstall(self) -> None:
        from app.forge.context_menu import BASES

        source = UNINSTALLER.read_text(encoding="utf-8")
        for base in BASES:
            with self.subTest(base=base):
                self.assertIn(f"'HKCU:\\{base}'", source)
        self.assertIn("    Remove-Menu $mainPy $MenuKeys\n", source)
        # Only after the development-copy check and once AirGrabber has closed.
        self.assertLess(source.index("if (-not (Close-App $mainPy))"), source.index("Remove-Menu $mainPy"))


@unittest.skipUnless(sys.platform == "win32", "Windows PowerShell is Windows-only")
class UninstallerProwlarrTests(unittest.TestCase):
    """AirGrabber's own Prowlarr (<data>\\prowlarr) goes with the uninstall, whatever is chosen
    about the library; nothing else in the data folder is touched."""

    def test_removes_only_the_prowlarr_folder(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
            data = Path(temp)
            (data / "prowlarr" / "bin").mkdir(parents=True)
            (data / "prowlarr" / "bin" / "Prowlarr.dll").write_bytes(b"x")
            (data / "airgrabber.db").write_bytes(b"library")
            script = """
$ErrorActionPreference = 'Stop'
$tokens = $null; $errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($env:AG_UNINSTALLER, [ref]$tokens, [ref]$errors)
$isFunction = { param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] }
foreach ($function in $ast.FindAll($isFunction, $false)) {
    if ($function.Name -eq 'Remove-OwnProwlarr') { . ([scriptblock]::Create($function.Extent.Text)) }
}
Remove-OwnProwlarr $env:AG_DATA
Remove-OwnProwlarr $env:AG_DATA  # nothing there any more: still fine
'done'
"""
            output = _powershell(script, {"AG_UNINSTALLER": str(UNINSTALLER), "AG_DATA": str(data)})
            self.assertIn("done", output)
            self.assertFalse((data / "prowlarr").exists())
            self.assertEqual((data / "airgrabber.db").read_bytes(), b"library")

    def test_it_runs_whatever_is_chosen_about_the_library(self) -> None:
        source = UNINSTALLER.read_text(encoding="utf-8")
        self.assertEqual(source.count("    Remove-OwnProwlarr $dataDir\n"), 1)
        # After AirGrabber has closed, not inside the "delete my library" answer.
        self.assertLess(source.index("if (-not (Close-App $mainPy))"), source.index("Remove-OwnProwlarr $dataDir"))
        self.assertNotIn("if ($removeData) {" + chr(10) + "    Remove-OwnProwlarr", source)


@unittest.skipUnless(sys.platform == "win32", "Windows PowerShell is Windows-only")
class UninstallerFlareSolverrTests(unittest.TestCase):
    """AirGrabber's own FlareSolverr (<data>\\flaresolverr, ~380 MB) goes with the uninstall, whatever is chosen
    about the library; nothing else in the data folder is touched. install.ps1 does nothing for it."""

    def test_removes_only_the_flaresolverr_folder(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
            data = Path(temp)
            (data / "flaresolverr" / "app" / "_internal").mkdir(parents=True)
            (data / "flaresolverr" / "app" / "flaresolverr.exe").write_bytes(b"x")
            (data / "prowlarr").mkdir()
            (data / "airgrabber.db").write_bytes(b"library")
            script = """
$ErrorActionPreference = 'Stop'
$tokens = $null; $errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($env:AG_UNINSTALLER, [ref]$tokens, [ref]$errors)
$isFunction = { param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] }
foreach ($function in $ast.FindAll($isFunction, $false)) {
    if ($function.Name -eq 'Remove-OwnFlareSolverr') { . ([scriptblock]::Create($function.Extent.Text)) }
}
Remove-OwnFlareSolverr $env:AG_DATA
Remove-OwnFlareSolverr $env:AG_DATA  # nothing there any more: still fine
'done'
"""
            output = _powershell(script, {"AG_UNINSTALLER": str(UNINSTALLER), "AG_DATA": str(data)})
            self.assertIn("done", output)
            self.assertFalse((data / "flaresolverr").exists())
            self.assertTrue((data / "prowlarr").exists())
            self.assertEqual((data / "airgrabber.db").read_bytes(), b"library")

    def test_it_runs_whatever_is_chosen_about_the_library(self) -> None:
        source = UNINSTALLER.read_text(encoding="utf-8")
        self.assertEqual(source.count("    Remove-OwnFlareSolverr $dataDir\n"), 1)
        self.assertLess(source.index("if (-not (Close-App $mainPy))"), source.index("Remove-OwnFlareSolverr $dataDir"))

    def test_the_installer_does_nothing_for_it(self) -> None:
        self.assertNotIn("flaresolverr", INSTALLER.read_text(encoding="utf-8").casefold())


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(sys.platform == "win32", "Windows PowerShell is Windows-only")
class InstallerPythonTests(unittest.TestCase):
    def test_test_python_keeps_non_ascii_paths_intact(self) -> None:
        # Python printed its path in one code page and Windows PowerShell 5.1 read it in another,
        # so a user folder like "Jürgen Smit" came back garbled and the install stopped.
        with tempfile.TemporaryDirectory() as tmp:
            venv = Path(tmp) / "Jürgen Smit" / "venv"
            subprocess.run(
                [sys.executable, "-m", "venv", "--without-pip", str(venv)],
                check=True,
                creationflags=NO_WINDOW,
            )
            python = venv / "Scripts" / "python.exe"
            script = _load_installer(["Test-Python"]) + (
                "$found = Test-Python $env:AG_PYTHON -Tested\n"
                "if ($found -eq $env:AG_PYTHON) { 'SAME' } else { 'DIFF' }\n"
            )
            output = _powershell(script, {"AG_INSTALLER": str(INSTALLER), "AG_PYTHON": str(python)})
            self.assertEqual(output.strip().splitlines()[-1:], ["SAME"])

    def test_test_python_skips_the_microsoft_stores_python(self) -> None:
        # Its AppData writes are private to it: qBittorrent couldn't find the downloads AirGrabber
        # handed it. It is known by where it lives (WindowsApps), here a venv's prefix there.
        with tempfile.TemporaryDirectory() as tmp:
            venv = Path(tmp) / "WindowsApps" / "PythonSoftwareFoundation.Python.3.13_x64"
            subprocess.run(
                [sys.executable, "-m", "venv", "--without-pip", str(venv)],
                check=True,
                creationflags=NO_WINDOW,
            )
            python = venv / "Scripts" / "python.exe"
            script = _load_installer(["Test-Python"]) + (
                "$tested = Test-Python $env:AG_PYTHON -Tested\n"
                "$any = Test-Python $env:AG_PYTHON\n"
                "if ($tested -or $any) { 'FOUND' } else { 'SKIPPED' }\n"
            )
            output = _powershell(script, {"AG_INSTALLER": str(INSTALLER), "AG_PYTHON": str(python)})
            self.assertEqual(output.strip().splitlines()[-1:], ["SKIPPED"])

    def test_the_store_pythons_library_is_brought_over_once(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            local = Path(tmp)
            older = (
                local / "Packages" / "PythonSoftwareFoundation.Python.3.12_qbz5n2kfra8p0"
                / "LocalCache" / "Local" / "AirGrabber"
            )
            newer = (
                local / "Packages" / "PythonSoftwareFoundation.Python.3.13_qbz5n2kfra8p0"
                / "LocalCache" / "Local" / "AirGrabber"
            )
            for folder, text in ((older, b"old"), (newer, b"new")):
                (folder / "forge").mkdir(parents=True)
                (folder / "airgrabber.db").write_bytes(text)
                (folder / "forge" / "forge.db").write_bytes(text)
            os.utime(older / "airgrabber.db", (1_700_000_000, 1_700_000_000))
            (local / "AirGrabber" / "logs").mkdir(parents=True)  # a log, but no library yet
            script = _load_installer(["Copy-StoreData"]) + (
                "$first = Copy-StoreData $env:AG_LOCAL\n"
                "$second = Copy-StoreData $env:AG_LOCAL\n"
                "\"$first $second\"\n"
            )
            output = _powershell(script, {"AG_INSTALLER": str(INSTALLER), "AG_LOCAL": str(local)})
            self.assertEqual(output.strip().splitlines()[-1:], ["True False"])
            real = local / "AirGrabber"
            self.assertEqual((real / "airgrabber.db").read_bytes(), b"new")
            self.assertEqual((real / "forge" / "forge.db").read_bytes(), b"new")
            self.assertTrue((real / "logs").is_dir())

    def test_a_wal_left_in_the_real_folder_is_set_aside_not_mixed_with_the_copy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            local = Path(tmp)
            private = (
                local / "Packages" / "PythonSoftwareFoundation.Python.3.13_qbz5n2kfra8p0"
                / "LocalCache" / "Local" / "AirGrabber"
            )
            private.mkdir(parents=True)
            (private / "airgrabber.db").write_bytes(b"db")
            (private / "airgrabber.db-wal").write_bytes(b"its wal")
            real = local / "AirGrabber"
            real.mkdir()
            (real / "airgrabber.db-wal").write_bytes(b"stray wal")
            (real / "airgrabber.db-shm").write_bytes(b"stray shm")
            script = _load_installer(["Copy-StoreData"]) + "Copy-StoreData $env:AG_LOCAL\n"
            output = _powershell(script, {"AG_INSTALLER": str(INSTALLER), "AG_LOCAL": str(local)})
            self.assertEqual(output.strip().splitlines()[-1:], ["True"])
            self.assertEqual((real / "airgrabber.db").read_bytes(), b"db")
            self.assertEqual((real / "airgrabber.db-wal").read_bytes(), b"its wal")  # the copy's own
            self.assertFalse((real / "airgrabber.db-shm").exists())
            strays = sorted(path.name for path in real.glob("*.stray-*"))
            self.assertEqual(len(strays), 2)
            self.assertTrue(all(name.startswith("airgrabber.db-") for name in strays))

    def test_nothing_to_bring_over_without_the_store_python(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            script = _load_installer(["Copy-StoreData"]) + "Copy-StoreData $env:AG_LOCAL\n"
            output = _powershell(script, {"AG_INSTALLER": str(INSTALLER), "AG_LOCAL": tmp})
            self.assertEqual(output.strip().splitlines()[-1:], ["False"])
            self.assertFalse((Path(tmp) / "AirGrabber").exists())
