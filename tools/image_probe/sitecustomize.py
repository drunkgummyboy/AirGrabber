"""Imported by every Python in the container tools/image_check.py starts (PYTHONPATH): says it in the
container's log when anything tries to import a window's package. The image has none, and an import
that fails inside a `try` would otherwise never be seen."""

from __future__ import annotations

import sys
from collections.abc import Sequence
from types import ModuleType

PACKAGES = frozenset({"tkinter", "_tkinter", "customtkinter", "async_tkinter_loop", "pystray", "webview"})
SAID = "image check: a window's package was asked for:"


class _Watch:
    def find_spec(
        self, fullname: str, path: Sequence[str] | None = None, target: ModuleType | None = None
    ) -> None:
        if fullname.split(".")[0] in PACKAGES:
            print(SAID, fullname, file=sys.stderr, flush=True)
        return None  # the import goes on as it would


sys.meta_path.insert(0, _Watch())
