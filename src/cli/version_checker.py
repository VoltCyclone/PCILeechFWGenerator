#!/usr/bin/env python3
"""Report cached release information and refresh it off the CLI's main thread."""

from __future__ import annotations

import atexit
import json
import os
import secrets
import shlex
import stat
import subprocess
import sys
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
REQUEST_TIMEOUT = 2.5
CACHE_NAME = "version_check.json"
LOCK_NAME = ".version_check.lock"
# The cache is only touched through these flags and dir_fd calls, which stop a
# root process from following a symlink planted in the user's cache path.
# Without them (Windows) there is no cache: no cached notice and no background
# refresh, rather than opening the files without that protection.
CACHE_SUPPORTED = (
    all(
        hasattr(os, flag)
        for flag in ("O_NOFOLLOW", "O_NONBLOCK", "O_DIRECTORY", "O_CLOEXEC")
    )
    and os.open in os.supports_dir_fd
)
_DIR_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0)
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


def interactive_output() -> bool:
    """Return whether both stdout and stderr are terminals.

    Logs go to stdout, so a notice must not land in piped command output.
    """
    try:
        return sys.stdout.isatty() and sys.stderr.isatty()
    except Exception:
        return False


def _git_checkout_root() -> Path | None:
    """Return the repo root for a git source checkout, else None."""
    from ..file_management.repo_manager import _PACKAGE_ROOT, _is_source_checkout

    if _is_source_checkout() and (_PACKAGE_ROOT.parent / ".git").exists():
        return _PACKAGE_ROOT.parent
    return None


def _newest_local_tag(root: Path) -> str | None:
    """Return the newest release tag in a checkout, read without running git.

    An editable install's metadata keeps the version from install time, so
    after ``git pull`` the tags are the better guide to what is checked out.
    """
    git_dir = root / ".git"
    if not git_dir.is_dir():  # worktrees and submodules use a .git file
        return None
    names = []
    tags = git_dir / "refs" / "tags"
    if tags.is_dir():
        names.extend(p.name for p in tags.iterdir())
    packed = git_dir / "packed-refs"
    if packed.is_file():
        for line in packed.read_text(encoding="utf-8").splitlines():
            ref = line.partition(" ")[2]
            if ref.startswith("refs/tags/"):
                names.append(ref[len("refs/tags/") :])
    versions = [p for p in map(_parse_version, names) if p and not p.is_prerelease]
    return str(max(versions)) if versions else None


def get_installed_version() -> str:
    """Return the installed version, or the newest tag of a git checkout."""
    try:
        installed = metadata.version(PACKAGE_NAME) or __version__
    except Exception:
        installed = __version__
    try:
        root = _git_checkout_root()
        tag = _newest_local_tag(root) if root is not None else None
        if tag is not None:
            current, tagged = _parse_version(installed), _parse_version(tag)
            if current is None or (tagged is not None and tagged > current):
                return tag
    except Exception:
        pass
    return installed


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


def _load_cache(path: Path) -> dict | None:
    """Read the cache file without blocking or following a symlink."""
    if not CACHE_SUPPORTED:
        return None
    try:
        # O_NONBLOCK so a FIFO can't block; fstat on the open file decides.
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC)
        with os.fdopen(fd, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                return None
            data = json.loads(handle.read(4096))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _read_cache(path: Path) -> tuple[datetime, str | None] | None:
    try:
        data = _load_cache(path)
        if data is None:
            return None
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


def _sudo_ids() -> tuple[int, int] | None:
    """Return the invoking user's (uid, gid) when running as root via sudo."""
    uid, gid = os.environ.get("SUDO_UID", ""), os.environ.get("SUDO_GID", "")
    if os.geteuid() == 0 and uid.isdigit() and gid.isdigit():
        return int(uid), int(gid)
    return None


def _open_cache_dir(directory: Path) -> int:
    """Open (creating as needed) the cache directory and return its fd.

    Under sudo, root works in the invoking user's HOME, so every directory it
    creates in, and the one it writes to, must be owned by that user. The
    checks use fstat on open descriptors, and every later step goes through
    the final descriptor, so swapping in a symlink can't redirect root.
    """
    ids = _sudo_ids()
    path = Path(os.path.abspath(directory))
    missing = []
    while not path.exists():
        missing.append(path.name)
        path = path.parent
    fd = os.open(path, _DIR_FLAGS)
    try:
        for name in reversed(missing):
            if ids is not None and os.fstat(fd).st_uid != ids[0]:
                raise PermissionError("cache parent is not owned by the sudo user")
            created = True
            try:
                os.mkdir(name, 0o700, dir_fd=fd)
            except FileExistsError:
                created = False
            child = os.open(name, _DIR_FLAGS | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
            if ids is not None and created:
                os.fchown(fd, *ids)
        if ids is not None and os.fstat(fd).st_uid != ids[0]:
            raise PermissionError("cache directory is not owned by the sudo user")
        return fd
    except BaseException:
        os.close(fd)
        raise


def _write_cache(dir_fd: int, latest: str | None, *, ok: bool = True) -> None:
    """Atomically replace the cache file inside the open cache directory."""
    tmp_name = f".{CACHE_NAME}.{secrets.token_hex(8)}"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open(tmp_name, flags, 0o600, dir_fd=dir_fd)
    try:
        ids = _sudo_ids()
        if ids is not None:
            os.fchown(fd, *ids)
        payload = {
            "last_check": datetime.now().isoformat(),
            "latest_version": latest,
            "ok": ok,  # False: the check failed and latest_version is older
        }
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            fd = -1
            json.dump(payload, handle)
        os.replace(tmp_name, CACHE_NAME, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
    except BaseException:
        if fd >= 0:
            os.close(fd)
        try:
            os.unlink(tmp_name, dir_fd=dir_fd)
        except OSError:
            pass
        raise


def _release_json(url: str) -> dict:
    request = Request(url, headers={"User-Agent": USER_AGENT})
    with urlopen(request, timeout=REQUEST_TIMEOUT) as response:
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
    """Ask PyPI, where the suggested upgrade commands install from.

    GitHub can show a release before PyPI has it (or if publishing failed),
    so it is used only when PCILEECH_VERSION_SOURCE asks for it.
    """
    try:
        source = os.environ.get(VERSION_SOURCE_ENV, "pypi").strip().lower()
        if source == "github":
            return fetch_latest_version_github()
        latest = fetch_latest_version_pypi()
        if latest is None and source == "auto":
            return fetch_latest_version_github()
        return latest
    except Exception:
        return None


def _refresh_cache(path: Path) -> None:
    if not CACHE_SUPPORTED:
        return
    try:
        import fcntl

        dir_fd = _open_cache_dir(path.parent)
        try:
            # A lock file, not the directory: NFS needs a writable fd for
            # an exclusive lock. Concurrent runs share one refresh.
            lock_flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC
            lock_fd = os.open(LOCK_NAME, lock_flags, 0o600, dir_fd=dir_fd)
            try:
                ids = _sudo_ids()
                if ids is not None and os.fstat(lock_fd).st_uid == 0:
                    os.fchown(lock_fd, *ids)
                fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                cached = _read_cache(path)
                if not _cache_is_fresh(cached):
                    latest = fetch_latest_version()
                    # Throttle failed attempts too, keeping any known release.
                    known = latest or (cached[1] if cached else None)
                    _write_cache(dir_fd, known, ok=latest is not None)
            finally:
                os.close(lock_fd)
        finally:
            os.close(dir_fd)
    except Exception:
        pass


def _finish_refresh(thread: threading.Thread) -> None:
    """At exit, give a running refresh a moment to save its result."""
    try:
        thread.join(timeout=1.5)
    except Exception:
        pass


def refresh_in_background(*, skip: bool = False) -> threading.Thread | None:
    """Start a daemon refresh if the daily cache is missing or stale."""
    try:
        if updates_suppressed(skip=skip) or not CACHE_SUPPORTED:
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
        # Short commands would otherwise exit before the result is saved.
        atexit.register(_finish_refresh, thread)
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
    # cmd.exe and PowerShell don't understand POSIX single quotes.
    quote = (
        (lambda arg: subprocess.list2cmdline([arg])) if os.name == "nt" else shlex.quote
    )
    try:
        if repo_root:
            return f"git -C {quote(repo_root)} pull --recurse-submodules"
        if tool == "pipx":
            return "pipx upgrade pcileechfwgenerator"
        if tool == "uv":
            return "uv tool upgrade pcileechfwgenerator"
        python = quote(executable)
        sudo = "sudo -E " if needs_sudo else ""
        if installer == "uv":
            return (
                f"{sudo}uv pip install --upgrade --python {python} "
                "pcileechfwgenerator"
            )
        if installer == "pip":
            return f"{sudo}{python} -m pip install --upgrade pcileechfwgenerator"
    except Exception:
        pass
    return RELEASES_URL


def _get_upgrade_command() -> str:
    from ..file_management.repo_manager import _is_source_checkout

    root = _git_checkout_root()
    if root is None and _is_source_checkout():
        return RELEASES_URL  # an unpacked archive: nothing to pull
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
        # Root-owned venvs need sudo; a user's own venv must not get it,
        # or the upgrade leaves root-owned files behind. Skip sudo for a
        # plain root login, where it may not even be installed.
        needs_sudo = (
            hasattr(os, "geteuid")
            and prefix.stat().st_uid == 0
            and (os.geteuid() != 0 or bool(os.environ.get("SUDO_UID")))
        )
    except OSError:
        needs_sudo = False
    return upgrade_command(
        executable=sys.executable,
        installer=installer.strip().lower() if installer else None,
        repo_root=str(root) if root is not None else None,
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
    if os.name == "nt" and command.startswith('"'):
        # PowerShell needs "& " before a quoted executable; cmd.exe rejects it.
        action = action.replace("{command}", "{command} (cmd.exe syntax)")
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
        if not CACHE_SUPPORTED:
            _report_uncached_status(wait)
            return
        thread = refresh_in_background(skip=skip)
        if thread is not None:
            thread.join(timeout=wait)
        path = _cache_path()
        data = _load_cache(path) or {}
        confirmed = (
            (thread is None or not thread.is_alive())
            and _cache_is_fresh(_read_cache(path))
            and data.get("ok", True) is not False
        )
        versions = _cached_versions()
        if versions is not None and is_newer_version(versions[1], versions[0]):
            prompt_for_update(*versions)
        elif versions is not None and confirmed:
            log_info_safe(
                logger,
                "Up to date: the latest release is {latest} (you have {current}).",
                prefix="VERSION",
                latest=versions[0],
                current=versions[1],
            )
        else:
            log_info_safe(
                logger,
                "Could not check PyPI for a newer release right now.",
                prefix="VERSION",
            )
    except Exception:
        pass


def _report_uncached_status(wait: float) -> None:
    """Ask PyPI directly where there is no cache; the user ran ``version``.

    The lookup runs on a daemon thread so a slow DNS lookup can't hold the
    command past *wait*: the socket timeout is not an overall deadline.
    """
    result: list[str | None] = []
    thread = threading.Thread(
        target=lambda: result.append(fetch_latest_version()),
        name="pcileech-version-check",
        daemon=True,
    )
    thread.start()
    thread.join(timeout=wait)
    latest, current = (result[0] if result else None), get_installed_version()
    if latest is None:
        log_info_safe(
            logger,
            "Could not check PyPI for a newer release right now.",
            prefix="VERSION",
        )
    elif is_newer_version(current, latest):
        prompt_for_update(latest, current)
    else:
        log_info_safe(
            logger,
            "Up to date: the latest release is {latest} (you have {current}).",
            prefix="VERSION",
            latest=latest,
            current=current,
        )


def check_for_updates(force: bool = False) -> tuple[str, bool] | None:
    """Return the legacy (latest, outdated) result and request a daily refresh.

    The daily interval still applies. With ``force`` (``--check-version``),
    wait up to four seconds for a stale cache to refresh.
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
        if interactive_output():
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
