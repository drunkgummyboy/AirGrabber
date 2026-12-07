"""Tests of what is Windows by nature: drive letters and UNC shares, case-folded paths, Start-menu
shortcuts, the registry. The Docker image's server runs on Linux, where those paths are another
kind of name (`Path(r"D:\Done")` is one file name there), so on Linux they are skipped, not run
wrong. POSIX counterparts of the path rules come with the image's stage 2 (docs/docker)."""

from __future__ import annotations

import sys
import unittest

ON_WINDOWS = sys.platform == "win32"

# A test or class built on Windows paths or a Windows-only feature.
WINDOWS_ONLY = unittest.skipUnless(ON_WINDOWS, "Windows paths and features")

