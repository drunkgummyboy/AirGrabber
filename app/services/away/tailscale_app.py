"""The last-resort way of going away from home: Tailscale's own signed app (the owner, 2026-12-09).

Only when Windows refuses to start AirGrabber's own helper (Smart App Control: `blocked`) does the
card offer it, and only on the person's click:

- install the app with winget (one Windows permission prompt, as with qBittorrent; the same exit
  codes, `torrent_app.install_problem`), after which the person signs in *there*;
- once the app runs, its 100.x address is this PC's address (`addresses`: `tailscale ip`), which
  hello's `hosts` and the pairing code list as usual (phones come in straight to the phone server,
  which already answers 100.64/10);
- a scoped Windows Firewall rule for the phone port from 100.64.0.0/10 only (`allow_ports`), made by
  a button, where Windows asks first (an elevated PowerShell: the permission prompt).

AirGrabber never turns off or weakens Smart App Control, Defender or any other protection, and
never tells anyone to. Nothing here is run by tests (fakes for every seam). Logs give outcomes
and exit codes only: never an address, a path or the app's output.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import logging
import os
import shutil
import subprocess
import sys
from collections.abc import Awaitable, Callable, Iterable
from pathlib import Path

from app import identity
from app.i18n import N_, t
from app.models import QBittorrentInstallResult as Result
from app.services.phone.proxy_line import is_tailnet_address
from app.services.torrent_app import install_problem

log = logging.getLogger(__name__)

WINGET_COMMAND = (
    "install",
    "--id",
    "Tailscale.Tailscale",
    "--exact",
    "--source",
    "winget",
    "--silent",
    "--accept-package-agreements",
    "--accept-source-agreements",
)
# Named after the edition: the test copy's rule is never the real AirGrabber's (app/identity.py).
RULE_NAME = f"{identity.NAMES.folder} phone connection (Tailscale only)"
TAILNET_RANGE = "100.64.0.0/10"
TAILNET_RANGE_V6 = "fd7a:115c:a1e0::/48"
ADAPTER = "Tailscale"  # the name Tailscale's app gives its network adapter
CLI_TIMEOUT_S = 8.0
WINGET_TIMEOUT_S = 1200.0
RULE_TIMEOUT_S = 180.0
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

PROBLEM_TEXTS = {
    Result.NO_WINGET: N_(
        "Windows' app installer (winget) isn't available here. Install Tailscale from "
        "tailscale.com/download instead, then come back."
    ),
    Result.OFFLINE: N_("The download didn't work. Check your internet connection and try again."),
    Result.DECLINED: N_("You answered No to Windows' question, so nothing was installed."),
    Result.BUSY: N_("Windows is busy installing something else. Try again in a minute."),
    Result.NO_SPACE: N_("There isn't enough free space on this PC to install Tailscale."),
    Result.BLOCKED: N_("This PC's rules don't allow installing Tailscale from here."),
    Result.RESTART: N_("Windows needs a restart before Tailscale can be installed."),
}
INSTALL_FAILED_TEXT = N_("Tailscale couldn't be installed. Try again, or install it from tailscale.com/download.")
RULE_STAYS_TEXT = N_(
    "The firewall rule is still there. You can remove it in Windows Firewall: it is called "
    "“AirGrabber phone connection (Tailscale only)”."
)
RULE_FAILED_TEXT = N_("The firewall rule wasn't made. Windows asks for permission first, so choose Yes.")

# (arguments, timeout seconds) → (exit code, output) or None when it couldn't be started / timed out.
type Runner = Callable[[list[str], float], Awaitable[tuple[int, str] | None]]


async def run_process(args: list[str], timeout: float) -> tuple[int, str] | None:
    """A subprocess of the loop with its output; None when it won't start or takes too long."""
    try:
        process = await asyncio.create_subprocess_exec(
            *args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            creationflags=_NO_WINDOW,
        )
    except OSError:
        return None
    try:
        out, _ = await asyncio.wait_for(process.communicate(), timeout)
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError, OSError):
            process.kill()
        return None
    except asyncio.CancelledError:
        with contextlib.suppress(ProcessLookupError, OSError):
            process.kill()
        raise
    return (process.returncode if process.returncode is not None else -1), out.decode(
        "utf-8", "replace"
    )


def find_tailscale() -> str | None:
    """tailscale.exe of Tailscale's app (Program Files), else one on the PATH."""
    if sys.platform != "win32":
        return None
    for variable in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)"):
        base = os.environ.get(variable)
        if base and (path := Path(base) / "Tailscale" / "tailscale.exe").is_file():
            return str(path)
    return shutil.which("tailscale")


def rule_script(ports: Iterable[int]) -> str:
    """The PowerShell that makes the rule: inbound TCP on the phone port(s) from the tailnet's
    addresses only (replacing an earlier one of ours)."""
    port_list = ",".join(str(int(port)) for port in sorted(set(ports)))
    return (
        "$ErrorActionPreference = 'Stop'\n"
        f"Get-NetFirewallRule -DisplayName '{RULE_NAME}' -ErrorAction SilentlyContinue "
        "| Remove-NetFirewallRule\n"
        f"New-NetFirewallRule -DisplayName '{RULE_NAME}' -Direction Inbound -Action Allow "
        f"-Protocol TCP -LocalPort {port_list} -InterfaceAlias '{ADAPTER}' "
        f"-RemoteAddress {TAILNET_RANGE},{TAILNET_RANGE_V6} -Profile Any "
        "| Out-Null\n"
    )


def remove_script() -> str:
    """The PowerShell that takes our rule away again."""
    return (
        "$ErrorActionPreference = 'Stop'\n"
        f"Get-NetFirewallRule -DisplayName '{RULE_NAME}' -ErrorAction SilentlyContinue "
        "| Remove-NetFirewallRule\n"
    )


def _encoded(script: str) -> str:
    return base64.b64encode(script.encode("utf-16-le")).decode("ascii")


def elevated_command(script: str) -> list[str]:
    """PowerShell that runs `script` in another, elevated PowerShell: Windows' permission prompt
    comes first, and its exit code (1223 when the prompt is answered No) comes back."""
    outer = (
        "try { $p = Start-Process -FilePath powershell.exe -Verb RunAs -Wait -PassThru "
        f"-WindowStyle Hidden -ArgumentList '-NoProfile','-NonInteractive','-EncodedCommand','{_encoded(script)}'; "
        "exit $p.ExitCode } catch { exit 1223 }"
    )
    return ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", _encoded(outer)]


class TailscaleApp:
    """Tailscale's own app on this PC; every seam can be replaced (tests: fakes, never winget)."""

    def __init__(
        self,
        *,
        find: Callable[[], str | None] = find_tailscale,
        run: Runner = run_process,
        winget: Callable[[], str | None] = lambda: shutil.which("winget"),
        platform: str = sys.platform,
    ) -> None:
        self._find = find
        self._run = run
        self._winget = winget
        self._platform = platform

    def possible(self) -> bool:
        """The fallback is a Windows thing."""
        return self._platform == "win32"

    def installed(self) -> bool:
        return self._find() is not None

    async def addresses(self) -> tuple[str, ...]:
        """The app's own tailnet addresses (IPv4 first); empty when it isn't there, isn't signed
        in or doesn't answer."""
        exe = self._find()
        if exe is None:
            return ()
        answer = await self._run([exe, "ip"], CLI_TIMEOUT_S)
        if answer is None or answer[0] != 0:
            return ()
        found = [line.strip() for line in answer[1].splitlines() if is_tailnet_address(line.strip())]
        return tuple(sorted(found, key=lambda ip: ":" in ip))

    async def install(self) -> str | None:
        """Install the app with winget (Windows shows its permission prompt). None when it is
        there now, else a plain sentence about why not."""
        if self.installed():
            return None
        winget = self._winget()
        if winget is None:
            log.info("Away from home: Tailscale's app wasn't installed (no winget)")
            return t(PROBLEM_TEXTS[Result.NO_WINGET])
        answer = await self._run([winget, *WINGET_COMMAND], WINGET_TIMEOUT_S)
        if answer is None:
            log.info("Away from home: winget didn't finish")
            return t(INSTALL_FAILED_TEXT)
        code = answer[0]
        problem = install_problem(code)
        if problem is not None:
            log.info("Away from home: winget exit code %s", code)
            return t(PROBLEM_TEXTS.get(problem, INSTALL_FAILED_TEXT))
        if not self.installed():
            log.info("Away from home: winget finished but the app isn't there")
            return t(INSTALL_FAILED_TEXT)
        log.info("Away from home: Tailscale's app is installed")
        return None

    async def allow_ports(self, ports: Iterable[int]) -> str | None:
        """Make the scoped firewall rule (Windows asks first). None when it was made, else a
        plain sentence."""
        answer = await self._run(elevated_command(rule_script(ports)), RULE_TIMEOUT_S)
        if answer is None or answer[0] != 0:
            log.info("Away from home: the firewall rule wasn't made (exit %s)", answer[0] if answer else "none")
            return t(RULE_FAILED_TEXT)
        log.info("Away from home: the firewall rule is made")
        return None

    async def remove_rule(self) -> str | None:
        """Take the rule away again (Windows asks first). None when it is gone, else a plain
        sentence."""
        answer = await self._run(elevated_command(remove_script()), RULE_TIMEOUT_S)
        if answer is None or answer[0] != 0:
            log.info(
                "Away from home: the firewall rule stays (exit %s)", answer[0] if answer else "none"
            )
            return t(RULE_STAYS_TEXT)
        log.info("Away from home: the firewall rule is removed")
        return None
