"""Shared basics: where square_impact runs from, where it keeps user data, and terminal colour."""

import os
import sys


# Packaged as a one-file exe (PyInstaller), __file__ is a temp folder deleted
# on exit, so user data lives next to the exe instead.
FROZEN = getattr(sys, "frozen", False)
HERE = (os.path.dirname(sys.executable) if FROZEN
        else os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
WINDOWS, MACOS = os.name == "nt", sys.platform == "darwin"
EXE_NAME = "square_impact.exe" if WINDOWS else "square_impact"
ADB_NAME = "adb.exe" if WINDOWS else "adb"


def data_dir():
    """Per-user folder for the bundled adb and the update-check cache."""
    if WINDOWS:
        base = os.environ.get("LOCALAPPDATA") or HERE
    elif MACOS:
        base = os.path.expanduser("~/Library/Application Support")
    else:
        base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return os.path.join(base, "square_impact")


# Installed with Homebrew: the executable lives in Homebrew's Cellar, which
# Homebrew manages and replaces on every upgrade, so shots and settings live in
# the per-user data folder instead, and Homebrew does the updating.
HOMEBREW = FROZEN and not WINDOWS and f"{os.sep}Cellar{os.sep}" in os.path.realpath(sys.executable)


def scoop_install(exe):
    """True for an executable Scoop installed: Scoop puts each version in
    <scoop>/apps/square_impact/<version>, run through the `current` link to it,
    and writes its install record beside the program: scoop-install.json
    (install.json in older Scoop versions)."""
    folder = os.path.dirname(os.path.abspath(exe))
    parts = os.path.normcase(folder).split(os.sep)
    return (len(parts) >= 3 and parts[-3] == "apps" and parts[-2] == "square_impact"
            and any(os.path.isfile(os.path.join(folder, n)) for n in ("scoop-install.json", "install.json")))


# Installed with Scoop (Windows): every `scoop update` installs the new version
# in a folder of its own, so anything saved next to the old exe would be left
# behind. As with Homebrew, shots and settings live in the per-user data folder
# instead, and Scoop does the updating.
SCOOP = FROZEN and WINDOWS and scoop_install(sys.executable)
USER_DIR = data_dir() if HOMEBREW or SCOOP else HERE   # shots/ and square_impact.json


def colour_available():
    """True when stdout is a terminal that will show colour: not redirected, not
    NO_COLOR (https://no-color.org), not TERM=dumb, and on Windows a console
    that accepts escape-code processing (older consoles would print the codes
    as text)."""
    if not sys.stdout.isatty() or os.environ.get("NO_COLOR") or os.environ.get("TERM") == "dumb":
        return False
    if os.name != "nt":
        return True
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.windll.kernel32
        out, mode = k32.GetStdHandle(-11), wintypes.DWORD()   # STD_OUTPUT_HANDLE
        if not k32.GetConsoleMode(out, ctypes.byref(mode)):
            return False
        return bool(k32.SetConsoleMode(out, mode.value | 0x0004))   # ENABLE_VIRTUAL_TERMINAL_PROCESSING
    except (AttributeError, OSError):
        return False


def paint(code, s):
    """ANSI colour when the terminal shows it, plain text otherwise."""
    return f"\033[{code}m{s}\033[0m" if colour_available() else s
