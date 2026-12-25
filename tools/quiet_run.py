"""Run a command where its windows can't reach the owner's screen (a test run's windows flashed there).

    python -m tools.quiet_run [--name NAME] -- COMMAND [ARGS…]

On Windows the command starts on a desktop of its own (CreateDesktopW; a separate surface that
nobody looks at, in the same window station), with no console window (CREATE_NO_WINDOW), so every
Tk / Compose / Swing window it makes, and every console a program it starts would have shown,
stays off the owner's desktop. Standard input, output and error are passed straight through, the
exit code is the command's, and the desktop is closed at the end (Windows removes it once its last
program has gone: a Gradle daemon that is left running keeps it a while longer). Ctrl+C ends the
command. NAME (default `AirGrabber-tests-<this process's id>`: one desktop per run, so two runs
never share a focus) is what the desktop is called. Elsewhere, or if Windows refuses the desktop
(a warning says so on standard error), the command just runs as it is.

ctypes only, its own `WinDLL` handles (never the shared `windll`); nothing here imports `app`.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Sequence

CREATE_NO_WINDOW = 0x08000000
STARTF_USESTDHANDLES = 0x00000100
GENERIC_ALL = 0x10000000
HANDLE_FLAG_INHERIT = 0x00000001
WAIT_TIMEOUT = 0x00000102
POLL_MS = 200  # how often Ctrl+C gets its turn while the command runs
STILL_RUNNING = 259
_STD_HANDLES = (-10, -11, -12)  # input, output, error
_INTERRUPTED = 130


class UsageError(Exception):
    """The command line has no command."""


def parse(argv: Sequence[str]) -> tuple[str | None, list[str]]:
    """(desktop name or None, the command): `--name NAME` may come first, `--` separates the command."""
    rest = list(argv)
    name: str | None = None
    while rest and rest[0] != "--":
        if rest[0] == "--name" and len(rest) > 1:
            name = rest[1]
            del rest[:2]
        else:
            break  # no `--`: everything left is the command
    if rest and rest[0] == "--":
        del rest[0]
    if not rest:
        raise UsageError("no command given")
    return name, rest


def command_line(command: Sequence[str]) -> str:
    """The command as one Windows command line; a bare program name is looked up on the PATH
    or, failing that, the current folder, so `gradlew.bat` and `python` both work."""
    return subprocess.list2cmdline([_program(command[0]), *command[1:]])


def _program(name: str) -> str:
    """The program's full path: the PATH's, else one in the current folder (a project's
    `gradlew.bat`; Windows is told not to search that folder by itself)."""
    found = shutil.which(name)
    if found:
        return os.path.abspath(found)  # a hit in the current folder comes back as ".\\name"
    for suffix in ("", ".exe", ".bat", ".cmd"):
        here = os.path.join(os.getcwd(), name + suffix)
        if os.path.isfile(here):
            return here
    return name


def run(command: Sequence[str], name: str | None = None) -> int:
    """The command's exit code, run on a desktop of its own where this can."""
    if sys.platform == "win32":
        code = _run_on_desktop(command, name or f"AirGrabber-tests-{os.getpid()}")
        if code is not None:
            return code
        sys.stderr.write("quiet_run: no desktop of its own here; running where windows may show\n")
    return subprocess.call(list(command))


def main(argv: Sequence[str] | None = None) -> int:
    try:
        name, command = parse(sys.argv[1:] if argv is None else argv)
    except UsageError:
        sys.stderr.write("usage: python -m tools.quiet_run [--name NAME] -- COMMAND [ARGS…]\n")
        return 2
    try:
        return run(command, name)
    except KeyboardInterrupt:
        return _INTERRUPTED


def _run_on_desktop(command: Sequence[str], name: str) -> int | None:
    """None when no desktop could be made or the command not started on it."""
    import ctypes
    import msvcrt
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32 = ctypes.WinDLL("user32", use_last_error=True)

    class StartupInfo(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("lpReserved", wintypes.LPWSTR),
            ("lpDesktop", wintypes.LPWSTR),
            ("lpTitle", wintypes.LPWSTR),
            ("dwX", wintypes.DWORD),
            ("dwY", wintypes.DWORD),
            ("dwXSize", wintypes.DWORD),
            ("dwYSize", wintypes.DWORD),
            ("dwXCountChars", wintypes.DWORD),
            ("dwYCountChars", wintypes.DWORD),
            ("dwFillAttribute", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("wShowWindow", wintypes.WORD),
            ("cbReserved2", wintypes.WORD),
            ("lpReserved2", ctypes.c_void_p),
            ("hStdInput", wintypes.HANDLE),
            ("hStdOutput", wintypes.HANDLE),
            ("hStdError", wintypes.HANDLE),
        ]

    class ProcessInformation(ctypes.Structure):
        _fields_ = [
            ("hProcess", wintypes.HANDLE),
            ("hThread", wintypes.HANDLE),
            ("dwProcessId", wintypes.DWORD),
            ("dwThreadId", wintypes.DWORD),
        ]

    user32.CreateDesktopW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
    ]
    user32.CreateDesktopW.restype = wintypes.HANDLE
    user32.CloseDesktop.argtypes = [wintypes.HANDLE]
    user32.CloseDesktop.restype = wintypes.BOOL
    kernel32.GetStdHandle.argtypes = [wintypes.DWORD]
    kernel32.GetStdHandle.restype = wintypes.HANDLE
    kernel32.SetHandleInformation.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD]
    kernel32.SetHandleInformation.restype = wintypes.BOOL
    kernel32.CreateProcessW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPWSTR,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.BOOL,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.LPCWSTR,
        ctypes.POINTER(StartupInfo),
        ctypes.POINTER(ProcessInformation),
    ]
    kernel32.CreateProcessW.restype = wintypes.BOOL
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel32.TerminateProcess.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    desktop = user32.CreateDesktopW(name, None, None, 0, GENERIC_ALL, None)
    if not desktop:
        return None
    nul = open(os.devnull, "r+b", buffering=0)  # stands in for a standard handle this process lacks
    try:
        invalid = ctypes.c_void_p(-1).value  # INVALID_HANDLE_VALUE
        standard: list[int] = []
        for which in _STD_HANDLES:
            handle = kernel32.GetStdHandle(which)
            ok = handle not in (None, 0, invalid) and kernel32.SetHandleInformation(
                handle, HANDLE_FLAG_INHERIT, HANDLE_FLAG_INHERIT
            )
            if ok:
                standard.append(int(handle))
            else:
                spare = msvcrt.get_osfhandle(nul.fileno())
                kernel32.SetHandleInformation(spare, HANDLE_FLAG_INHERIT, HANDLE_FLAG_INHERIT)
                standard.append(spare)

        info = StartupInfo()
        info.cb = ctypes.sizeof(StartupInfo)
        info.lpDesktop = f"WinSta0\\{name}"
        info.dwFlags = STARTF_USESTDHANDLES
        info.hStdInput, info.hStdOutput, info.hStdError = standard
        process = ProcessInformation()
        line = ctypes.create_unicode_buffer(command_line(command))
        sys.stdout.flush()
        sys.stderr.flush()
        started = kernel32.CreateProcessW(
            None, line, None, None, True, CREATE_NO_WINDOW, None, None, ctypes.byref(info), ctypes.byref(process)
        )
        if not started:
            error = ctypes.get_last_error()
            sys.stderr.write(f"quiet_run: could not start the command (Windows error {error})\n")
            return 127
        try:
            try:
                while kernel32.WaitForSingleObject(process.hProcess, POLL_MS) == WAIT_TIMEOUT:
                    pass
            except KeyboardInterrupt:
                kernel32.TerminateProcess(process.hProcess, _INTERRUPTED)
                kernel32.WaitForSingleObject(process.hProcess, 5000)
                raise
            code = wintypes.DWORD(STILL_RUNNING)
            kernel32.GetExitCodeProcess(process.hProcess, ctypes.byref(code))
            return int(code.value)
        finally:
            kernel32.CloseHandle(process.hThread)
            kernel32.CloseHandle(process.hProcess)
    finally:
        nul.close()
        user32.CloseDesktop(desktop)


if __name__ == "__main__":
    sys.exit(main())
