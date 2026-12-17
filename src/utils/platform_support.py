"""Which CLI commands need a Linux host, and the message when they don't have one."""

from __future__ import annotations

import os
import platform
from pathlib import Path
from typing import Final, Optional

# Commands that touch a donor or a capture. Live builds and `capture collect`
# use VFIO and mmiotrace, `check` and `tui` inspect VFIO, and offline builds
# and `capture validate`/`import` only accept a capture on the Linux host that
# collected it (it is bound to that host's /etc/machine-id). `version`,
# `donor-template` and `flash` run anywhere.
LINUX_ONLY_COMMANDS: Final[frozenset[str]] = frozenset(
    {"build", "capture", "check", "tui"}
)

# WSL leaves these behind even with a custom kernel whose release string
# doesn't say "microsoft". The environment variable doesn't survive sudo.
_WSL_MARKERS: tuple[Path, ...] = (
    Path("/proc/sys/fs/binfmt_misc/WSLInterop"),
    Path("/run/WSL"),
)


def _is_wsl() -> bool:
    if "microsoft" in platform.release().lower() or os.environ.get("WSL_DISTRO_NAME"):
        return True
    for marker in _WSL_MARKERS:
        try:
            if marker.exists():
                return True
        except OSError:  # unreadable on a hardened host: not evidence of WSL
            continue
    return False


def host_platform() -> str:
    """Name this host's OS the way users know it: Linux, WSL, Windows, macOS."""
    system = platform.system()
    if system == "Linux":
        # WSL has no VFIO.
        return "WSL" if _is_wsl() else "Linux"
    if system == "Darwin":
        return "macOS"
    if system == "Windows" or system.upper().startswith(("CYGWIN", "MSYS", "MINGW")):
        return "Windows"
    return system or "an unknown OS"


def unsupported_platform_message(command: Optional[str]) -> Optional[str]:
    """Return why *command* can't run on this host, or None when it can."""
    if command not in LINUX_ONLY_COMMANDS:
        return None
    host = host_platform()
    if host == "Linux":
        return None
    # "requires Linux" keeps exceptions.is_platform_error() matching this.
    return (
        f"PCILeechFWGenerator requires Linux and cannot run `{command}` on "
        f"{host}; run it on a Linux host, or in a Linux VM with the donor "
        "device passed through to it."
    )
