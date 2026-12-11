#!/usr/bin/env python3
"""Report cached release information and refresh it off the CLI's main thread."""

from __future__ import annotations

import json
import os
import shlex
import sys
import tempfile
import threading
from datetime import datetime, timedelta
from importlib import metadata
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.request import Request, urlopen

from ..__version__ import __version__
from ..log_config import get_logger
from ..string_utils import log_info_safe, log_warning_safe, safe_format

if TYPE_CHECKING:
    from packaging.version import Version

logger = get_logger(__name__)

PACKAGE_NAME = "pcileechfwgenerator"
PYPI_API_URL = "https://pypi.org/pypi/pcileechfwgenerator/json"
GITHUB_API_URL = (
    "https://api.github.com/repos/voltcyclone/PCILeechFWGenerator/releases/latest"
)
RELEASES_URL = "https://github.com/VoltCyclone/PCILeechFWGenerator/releases/latest"
VERSION_SOURCE_ENV = "PCILEECH_VERSION_SOURCE"
DISABLE_UPDATE_CHECK_ENV = "PCILEECH_DISABLE_UPDATE_CHECK"
USER_AGENT = "pcileechfwgenerator-version-check/1"
CHECK_INTERVAL = timedelta(hours=24)
CONTAINER_MARKERS = (Path("/run/.containerenv"), Path("/.dockerenv"))


def updates_suppressed(*, skip: bool = False) -> bool:
    """Apply the shared CLI, environment, and container opt-outs."""
    try:
        return (
            skip
            or bool(os.environ.get(DISABLE_UPDATE_CHECK_ENV))
            or os.environ.get("DO_NOT_TRACK") == "1"
            or "CI" in os.environ
            or any(marker.exists() for marker in CONTAINER_MARKERS)
        )
    except Exception:
        return True


def stderr_is_tty() -> bool:
    """Return whether stderr is attached to a terminal."""
    try:
        return sys.stderr.isatty()
    except Exception:
        return False


def get_installed_version() -> str:
    """Return the distribution version, falling back to source metadata."""
    try:
        return metadata.version(PACKAGE_NAME) or __version__
    except Exception:
        return __version__


def _parse_version(version: str) -> Version | None:
    try:
        from packaging.version import Version

        return Version(version)
    except Exception:
        return None


def parse_version(version_str: str) -> tuple[int, ...]:
    """Return the first three release components for legacy callers."""
    parsed = _parse_version(version_str)
    release = parsed.release if parsed is not None else ()
    return (release + (0, 0, 0))[:3]


def is_newer_version(current: str, latest: str) -> bool:
    """Return whether *latest* is a newer final release than *current* (PEP 440).

    Pre-releases and local builds are never offered. Source checkouts built
    after a tag carry a newer ``.postN.devM`` version, so they aren't flagged.
    """
    local, remote = _parse_version(current), _parse_version(latest)
    return (
        local is not None
        and remote is not None
        and not remote.is_prerelease
        and remote.local is None
        and local < remote
    )


def _stable_version(value: str) -> str | None:
    parsed = _parse_version(value)
    return str(parsed) if parsed is not None and not parsed.is_prerelease else None


def _cache_path() -> Path:
    cache_home = os.environ.get("XDG_CACHE_HOME")
    cache_dir = Path(cache_home) if cache_home else Path.home() / ".cache"
    return cache_dir / PACKAGE_NAME / "version_check.json"


def _read_cache(path: Path) -> tuple[datetime, str | None] | None:
    try:
        # is_file() rules out FIFOs and devices, which could block the read.
        if not path.is_file():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        checked_at = datetime.fromisoformat(data["last_check"])
        latest = data["latest_version"]
        if latest is None:
            return checked_at, None
        stable = _stable_version(latest)
        return (checked_at, stable) if stable is not None else None
    except Exception:
        return None


def _cache_is_fresh(cached: tuple[datetime, str | None] | None) -> bool:
    if cached is None:
        return False
    checked_at, _ = cached
    return timedelta(0) <= datetime.now(checked_at.tzinfo) - checked_at < CHECK_INTERVAL


def _write_cache(path: Path, latest: str | None) -> None:
    from ..telemetry import _give_to_sudo_user

    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, delete=False
        ) as handle:
            tmp_path = Path(handle.name)
            _give_to_sudo_user([tmp_path])
            json.dump(
                {"last_check": datetime.now().isoformat(), "latest_version": latest},
                handle,
            )
        tmp_path.replace(path)
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _release_json(url: str) -> dict:
    request = Request(url, headers={"User-Agent": USER_AGENT})
    with urlopen(request, timeout=3) as response:
        return json.load(response)


def fetch_latest_version_pypi() -> str | None:
    """Read the current stable release from the PyPI project metadata."""
    try:
        return _stable_version(_release_json(PYPI_API_URL)["info"]["version"])
    except Exception:
        return None


def fetch_latest_version_github() -> str | None:
    """Read the current stable release from the GitHub releases API."""
    try:
        data = _release_json(GITHUB_API_URL)
        if not data.get("prerelease"):
            return _stable_version(data["tag_name"])
    except Exception:
        pass
    return None


def fetch_latest_version() -> str | None:
    """Try PyPI then GitHub, unless a specific source was selected."""
    try:
        source = os.environ.get(VERSION_SOURCE_ENV, "auto").strip().lower()
        if source == "github":
            return fetch_latest_version_github()
        latest = fetch_latest_version_pypi()
        if latest is not None or source == "pypi":
            return latest
        return fetch_latest_version_github()
    except Exception:
        return None


def _refresh_cache(path: Path) -> None:
    try:
        import fcntl

        from ..telemetry import _give_to_sudo_user, _make_private_dirs

        if _root_for_sudo_user() and os.path.realpath(path.parent) != os.path.abspath(
            path.parent
        ):
            # Root must not create or write anything through a symlink in
            # the user's cache path. realpath also resolves missing parts.
            return
        _give_to_sudo_user(_make_private_dirs(path.parent))
        # Lock the directory so concurrent CLI processes share one refresh.
        fd = os.open(path.parent, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            cached = _read_cache(path)
            if not _cache_is_fresh(cached):
                latest = fetch_latest_version()
                # Throttle failed attempts too, retaining any known release.
                _write_cache(path, latest or (cached[1] if cached else None))
        finally:
            os.close(fd)
    except Exception:
        pass


def _root_for_sudo_user() -> bool:
    """Return whether this is root via sudo, inside the invoking user's HOME."""
    return os.geteuid() == 0 and bool(os.environ.get("SUDO_UID"))


def refresh_in_background(*, skip: bool = False) -> threading.Thread | None:
    """Start a daemon refresh if the daily cache is missing or stale."""
    try:
        if updates_suppressed(skip=skip):
            return None
        path = _cache_path()
        if _cache_is_fresh(_read_cache(path)):
            return None
        thread = threading.Thread(
            target=_refresh_cache,
            args=(path,),
            name="pcileech-version-check",
            daemon=True,
        )
        thread.start()
        return thread
    except Exception:
        return None


def _cached_versions() -> tuple[str, str] | None:
    cached = _read_cache(_cache_path())
    if cached is not None and cached[1] is not None:
        return cached[1], get_installed_version()
    return None


def get_cached_update(*, skip: bool = False) -> tuple[str, str] | None:
    """Return (latest, current) for a known update without a network request."""
    try:
        if not updates_suppressed(skip=skip):
            versions = _cached_versions()
            if versions is not None and is_newer_version(versions[1], versions[0]):
                return versions
    except Exception:
        pass
    return None


def upgrade_command(
    *,
    executable: str,
    installer: str | None,
    repo_root: str | None = None,
    tool: str | None = None,
    needs_sudo: bool = False,
) -> str:
    """Choose the upgrade command for this install.

    ``repo_root`` is set for a git source checkout, and ``tool`` is ``"pipx"``
    or ``"uv"`` for an app those tools manage.
    """
    try:
        if repo_root:
            return f"git -C {shlex.quote(repo_root)} pull --recurse-submodules"
        if tool == "pipx":
            return "pipx upgrade pcileechfwgenerator"
        if tool == "uv":
            return "uv tool upgrade pcileechfwgenerator"
        python = shlex.quote(executable)
        if installer == "uv":
            return f"uv pip install --upgrade --python {python} pcileechfwgenerator"
        if installer == "pip":
            sudo = "sudo -E " if needs_sudo else ""
            return f"{sudo}{python} -m pip install --upgrade pcileechfwgenerator"
    except Exception:
        pass
    return RELEASES_URL


def _get_upgrade_command() -> str:
    from ..file_management.repo_manager import _PACKAGE_ROOT, _is_source_checkout

    repo_root = None
    if _is_source_checkout():
        root = _PACKAGE_ROOT.parent
        if not (root / ".git").exists():
            return RELEASES_URL  # an unpacked archive: nothing to pull
        repo_root = str(root)
    prefix = Path(sys.prefix)
    tool = None
    if (prefix / "pipx_metadata.json").is_file():
        tool = "pipx"
    elif (prefix / "uv-receipt.toml").is_file():
        tool = "uv"
    try:
        installer = metadata.distribution(PACKAGE_NAME).read_text("INSTALLER")
    except Exception:
        installer = None
    try:
        # A venv the user owns is upgraded as the user; sudo would leave
        # root-owned files in it.
        needs_sudo = _root_for_sudo_user() and prefix.stat().st_uid == 0
    except OSError:
        needs_sudo = False
    return upgrade_command(
        executable=sys.executable,
        installer=installer.strip().lower() if installer else None,
        repo_root=repo_root,
        tool=tool,
        needs_sudo=needs_sudo,
    )


def format_update_notice(latest: str, current: str, *, failed: bool = False) -> str:
    """Build a short notice for CLI logs or the TUI."""
    try:
        command = _get_upgrade_command()
    except Exception:
        command = RELEASES_URL
    if failed:
        intro = "You are on {current} and {latest} is available."
        if command == RELEASES_URL:
            action = (
                "This error may already be fixed. See {command} and try the newer "
                "release before reporting it."
            )
        else:
            action = (
                "This error may already be fixed. Upgrade with {command} and try "
                "again before reporting it."
            )
    else:
        intro = "PCILeechFWGenerator {latest} is available (you have {current})."
        action = (
            "See {command}." if command == RELEASES_URL else "Upgrade with {command}."
        )
    return safe_format(
        intro + " " + action, latest=latest, current=current, command=command
    )


def prompt_for_update(
    latest_version: str, current_version: str | None = None, *, failed: bool = False
) -> None:
    """Log a cached version notice without affecting the caller."""
    try:
        notice = format_update_notice(
            latest_version, current_version or get_installed_version(), failed=failed
        )
        log_notice = log_warning_safe if failed else log_info_safe
        log_notice(logger, "{notice}", prefix="VERSION", notice=notice)
    except Exception:
        pass


def report_update_status(*, skip: bool = False, wait: float = 4.0) -> None:
    """Report whether a newer release exists, for the ``version`` command.

    The user asked, so wait briefly for a stale cache to refresh; the daemon
    thread would otherwise die when this short command exits.
    """
    try:
        if updates_suppressed(skip=skip):
            return
        thread = refresh_in_background(skip=skip)
        if thread is not None:
            thread.join(timeout=wait)
        versions = _cached_versions()
        if versions is None:
            log_info_safe(
                logger, "Could not check for a newer release.", prefix="VERSION"
            )
        elif is_newer_version(versions[1], versions[0]):
            prompt_for_update(*versions)
        else:
            log_info_safe(
                logger,
                "Up to date: the latest release is {latest} (you have {current}).",
                prefix="VERSION",
                latest=versions[0],
                current=versions[1],
            )
    except Exception:
        pass


def check_for_updates(force: bool = False) -> tuple[str, bool] | None:
    """Return the legacy (latest, outdated) result and request a daily refresh.

    The legacy force argument is accepted without bypassing the daily interval
    or waiting for the network.
    """
    try:
        if updates_suppressed():
            return None
        thread = refresh_in_background()
        if thread is not None and force:
            thread.join(timeout=4.0)
        versions = _cached_versions()
        if versions is not None:
            latest, current = versions
            return latest, is_newer_version(current, latest)
    except Exception:
        pass
    return None


def check_and_notify() -> None:
    """Show the cached notice on a terminal and schedule a daily refresh."""
    try:
        if stderr_is_tty():
            update = get_cached_update()
            if update is not None:
                prompt_for_update(*update)
        refresh_in_background()
    except Exception:
        pass


def add_version_args(parser, *, default=False, legacy=True) -> None:
    """Register the opt-out and, for the legacy CLI, an explicit check."""
    try:
        parser.add_argument(
            "--skip-version-check",
            action="store_true",
            default=default,
            help="Skip checking for newer versions",
        )
        if legacy:
            parser.add_argument(
                "--check-version",
                action="store_true",
                help="Show the cached update status and request a background check",
            )
    except Exception:
        pass
