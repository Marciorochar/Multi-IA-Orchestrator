"""Locate external programs without trusting the current or application folder.

Running a program by bare name on Windows searches the application folder and
the current folder before PATH, so a planted file could run instead.
"""
from __future__ import annotations

import os

# Stops cmd.exe and child processes from searching the current folder first.
NO_CWD_SEARCH = "NoDefaultCurrentDirectoryInExePath"
_WINDOWS_EXTENSIONS = (".com", ".exe", ".bat", ".cmd")


def find_tool(name: str) -> str | None:
    """Absolute path of name, searching only absolute PATH entries."""
    extensions = _WINDOWS_EXTENSIONS if os.name == "nt" else ("",)
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        folder = entry.strip().strip('"')
        # A drive is required: "\\tools" depends on the current drive.
        if not os.path.isabs(folder) or (
            os.name == "nt" and not os.path.splitdrive(folder)[0]
        ):
            continue
        for extension in extensions:
            candidate = os.path.join(folder, name + extension)
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return candidate
    return None


def git_executable() -> str:
    path = find_tool("git")
    if path is None:
        raise FileNotFoundError("git not found in PATH")
    return path


def system_tool(name: str) -> str:
    """A Windows utility from the real system folder, ignoring PATH and variables."""
    import ctypes

    buffer = ctypes.create_unicode_buffer(32768)
    if not ctypes.windll.kernel32.GetSystemDirectoryW(buffer, len(buffer)):
        raise FileNotFoundError("system folder not found")
    return os.path.join(buffer.value, f"{name}.exe")
