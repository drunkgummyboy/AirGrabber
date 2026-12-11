"""A program AirGrabber starts that must end when AirGrabber does, however AirGrabber ends.

On Windows a job object with "kill on close" holds it: when AirGrabber's process goes away (a quit,
a crash, the updater or the uninstaller ending it) Windows closes the job and ends what is in it,
so nothing is left running in the background (Prowlarr, app/services/builtin_prowlarr.py). Away from
Windows nothing is done here: the Docker image ends all its processes together, and a start finds a
leftover through its pid file instead.

Best effort: a program that couldn't be put in the job still runs. Logs say only whether it worked.
"""

from __future__ import annotations

import ctypes
import logging
import sys
from ctypes import wintypes

log = logging.getLogger(__name__)

_KILL_ON_JOB_CLOSE = 0x2000
_EXTENDED_LIMIT_INFORMATION = 9
_PROCESS_SET_QUOTA = 0x0100
_PROCESS_TERMINATE = 0x0001


class _BasicLimit(ctypes.Structure):
    _fields_ = [  # noqa: RUF012
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _IoCounters(ctypes.Structure):
    _fields_ = [  # noqa: RUF012
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class _ExtendedLimit(ctypes.Structure):
    _fields_ = [  # noqa: RUF012
        ("BasicLimitInformation", _BasicLimit),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class EndWithUs:
    """One job: every program `add`ed ends when `close` is called or this process ends."""

    def __init__(self) -> None:
        self._job: int | None = None

    def add(self, pid: int) -> bool:
        """Put the process `pid` in the job. True when Windows holds it now; False when it
        couldn't be (or away from Windows). Never raises."""
        if sys.platform != "win32":
            return False
        try:
            return self._add(pid)
        except (OSError, ValueError, AttributeError) as exc:
            log.info("A program couldn't be tied to AirGrabber's process (%s)", type(exc).__name__)
            return False

    def close(self) -> None:
        """End what is in the job (the job's last handle closes). Never raises."""
        job, self._job = self._job, None
        if job is None or sys.platform != "win32":
            return
        try:
            _kernel32().CloseHandle(wintypes.HANDLE(job))
        except (OSError, ValueError, AttributeError):
            pass

    def _add(self, pid: int) -> bool:
        if sys.platform != "win32":  # also what mypy needs to know on the other systems
            return False
        kernel32 = _kernel32()
        if self._job is None:
            job = kernel32.CreateJobObjectW(None, None)
            if not job:
                return False
            info = _ExtendedLimit()
            info.BasicLimitInformation.LimitFlags = _KILL_ON_JOB_CLOSE
            if not kernel32.SetInformationJobObject(
                job, _EXTENDED_LIMIT_INFORMATION, ctypes.byref(info), ctypes.sizeof(info)
            ):
                kernel32.CloseHandle(job)
                return False
            self._job = int(job)
        process = kernel32.OpenProcess(_PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, pid)
        if not process:
            return False
        try:
            return bool(kernel32.AssignProcessToJobObject(wintypes.HANDLE(self._job), process))
        finally:
            kernel32.CloseHandle(process)


def _kernel32() -> ctypes.WinDLL:
    """kernel32 with the handle types spelled out (64-bit handles are not ints for ctypes)."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    kernel32.SetInformationJobObject.restype = wintypes.BOOL
    kernel32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    ]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    return kernel32
