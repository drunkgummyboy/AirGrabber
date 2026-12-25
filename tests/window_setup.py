"""The tests' window side (tests/__init__.py imports it where the window's packages are there; the
Docker image's server has none of them, docker/requirements-server.txt, and runs the suite without
the tests that need them, tools/server_tests.py)."""

from __future__ import annotations

import tkinter as tk
from typing import Any

import customtkinter as ctk

from app.forge.ui import file_drops
from app.ui import borderless, media_player


class InertNative:
    """Borderless windows' Win32 / DWM side, doing nothing."""

    def attach(self, window_id: int, *, dark: bool) -> bool:
        return True

    def start_drag(self, window_id: int) -> None:
        pass

    def set_dark(self, window_id: int, dark: bool) -> None:
        pass

    def hold_shape(self, window_id: int, shape: Any) -> None:
        pass


borderless.set_native(InertNative())
file_drops.set_native(file_drops.InertNative())


async def _refuse_media_player(*_args: Any, **_kwargs: Any) -> Any:
    raise AssertionError("tests must never start AirGrabber's player: give MediaPlayerHost a starter")


media_player.start_player_process = _refuse_media_player



REAL_ICONBITMAP = tk.Wm.wm_iconbitmap


def _iconbitmap_unread(self: tk.Wm, bitmap: str | None = None, default: str | None = None) -> Any:
    """`wm iconbitmap` that never reads an .ico file: windows keep Tk's own icon in tests."""
    if bitmap is None and default is None:
        return REAL_ICONBITMAP(self)  # type: ignore[no-untyped-call]  # asking which one it is
    return ""


tk.Wm.wm_iconbitmap = tk.Wm.iconbitmap = _iconbitmap_unread  # type: ignore[method-assign]


def forget_root(root: tk.Tk) -> None:
    """Drop a destroyed root and every window of its interpreter from customtkinter's
    class-wide tables, so they (and the interpreter) can be freed."""
    interp = root.tk
    tracker = ctk.ScalingTracker
    for table in (tracker.window_widgets_dict, tracker.window_dpi_scaling_dict):
        for window in [window for window in table if window.tk is interp]:
            del table[window]
    apps: list[Any] = ctk.AppearanceModeTracker.app_list
    apps[:] = [app for app in apps if app.tk is not interp]


_tk_destroy = tk.Tk.destroy


def _destroy_and_forget(self: tk.Tk) -> None:
    """Tk's destroy, then `forget_root` (also when it failed); CTk's destroy() calls it too."""
    try:
        _tk_destroy(self)
    finally:
        forget_root(self)


tk.Tk.destroy = _destroy_and_forget  # type: ignore[method-assign]
