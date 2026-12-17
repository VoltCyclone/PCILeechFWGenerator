"""Exercise the cached update notices through their CLI and TUI entry points."""

import io
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from threading import Event
from unittest.mock import Mock

import pcileech

from pcileechfwgenerator.cli import version_checker as checker

import pytest

BUILD_ARGS = ["build", "--board", "pcileech_35t325_x1"]


@pytest.fixture(autouse=True)
def notifier_env(tmp_path, monkeypatch):
    """Use an isolated cache and ensure any release requests are mocked."""
    for var in ("CI", "DO_NOT_TRACK", checker.DISABLE_UPDATE_CHECK_ENV):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.delenv(checker.VERSION_SOURCE_ENV, raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.setattr(checker, "CONTAINER_MARKERS", ())
    monkeypatch.setattr(checker.metadata, "version", lambda name: "0.24.6")
    monkeypatch.setattr(checker, "_git_checkout_root", lambda: None)
    monkeypatch.setattr(checker, "urlopen", Mock(side_effect=AssertionError))


@pytest.fixture
def write_cache(tmp_path):
    """Write the old cache schema, including its previously computed status."""
    path = tmp_path / "pcileechfwgenerator" / "version_check.json"

    def write(*, age=timedelta(), latest="0.24.9"):
        path.parent.mkdir(exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "last_check": (datetime.now() - age).isoformat(),
                    "latest_version": latest,
                    "current_version": "0.24.1",
                    "update_available": latest == "0.24.6",
                }
            ),
            encoding="utf-8",
        )
        return path

    return write


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        (
            {"repo_root": "/src/my repo"},
            "git -C '/src/my repo' pull --recurse-submodules",
        ),
        ({"tool": "pipx"}, "pipx upgrade pcileechfwgenerator"),
        ({"tool": "uv"}, "uv tool upgrade pcileechfwgenerator"),
        (
            {"installer": "uv"},
            "uv pip install --upgrade --python '/my venv/bin/python' "
            "pcileechfwgenerator",
        ),
        ({}, "'/my venv/bin/python' -m pip install --upgrade pcileechfwgenerator"),
        (
            {"needs_sudo": True},
            "sudo -E '/my venv/bin/python' -m pip install --upgrade "
            "pcileechfwgenerator",
        ),
        ({"installer": None}, checker.RELEASES_URL),
        ({"installer": "deb"}, checker.RELEASES_URL),
    ],
)
def test_upgrade_command(options, expected):
    """Select and quote the upgrade command for the active install type."""
    install = {"installer": "pip", "executable": "/my venv/bin/python"}
    assert checker.upgrade_command(**(install | options)) == expected


@pytest.fixture
def pip_install(tmp_path, monkeypatch):
    """Provide a pip-installed venv at tmp_path/venv, run as root via sudo."""
    from pcileechfwgenerator.file_management import repo_manager

    venv = tmp_path / "venv"
    venv.mkdir()
    monkeypatch.setattr(repo_manager, "_is_source_checkout", lambda: False)
    monkeypatch.setattr(checker.os, "geteuid", lambda: 0)
    monkeypatch.setenv("SUDO_UID", "1000")
    monkeypatch.setattr(checker.sys, "executable", str(venv / "bin" / "python"))
    monkeypatch.setattr(checker.sys, "prefix", str(venv))
    installer = Mock()
    installer.read_text.return_value = "pip\n"
    monkeypatch.setattr(checker.metadata, "distribution", Mock(return_value=installer))
    return venv


@pytest.mark.parametrize(("owner", "sudo"), [(0, True), (1000, False)])
def test_pip_advice_uses_sudo_only_for_a_root_owned_venv(
    pip_install, monkeypatch, owner, sudo
):
    """Use sudo only for a root-owned venv; it would leave root-owned files."""
    real_stat = Path.stat

    def stat(self, *args, **kwargs):
        result = real_stat(self, *args, **kwargs)
        return Mock(st_uid=owner) if self == pip_install else result

    monkeypatch.setattr(Path, "stat", stat)
    command = checker._get_upgrade_command()
    assert command.startswith("sudo -E ") is sudo
    assert command.endswith("-m pip install --upgrade pcileechfwgenerator")


@pytest.mark.parametrize("installer", ["pip\n", "uv\n"])
def test_root_owned_venv_from_a_plain_user_gets_sudo(
    pip_install, monkeypatch, installer
):
    """A non-root run against a root-owned venv still needs sudo, pip or uv."""
    monkeypatch.setattr(checker.os, "geteuid", lambda: 1000)
    monkeypatch.delenv("SUDO_UID", raising=False)
    checker.metadata.distribution.return_value.read_text.return_value = installer
    real_stat = Path.stat

    def stat(self, *args, **kwargs):
        result = real_stat(self, *args, **kwargs)
        return Mock(st_uid=0) if self == pip_install else result

    monkeypatch.setattr(Path, "stat", stat)
    assert checker._get_upgrade_command().startswith("sudo -E ")


@pytest.mark.parametrize(
    ("marker", "expected"),
    [
        ("pipx_metadata.json", "pipx upgrade pcileechfwgenerator"),
        ("uv-receipt.toml", "uv tool upgrade pcileechfwgenerator"),
    ],
)
def test_managed_app_installs_use_their_tool(pip_install, marker, expected):
    """Detect pipx and uv tool venvs from their own metadata files."""
    (pip_install / marker).write_text("", encoding="utf-8")
    assert checker._get_upgrade_command() == expected


@pytest.mark.parametrize(("has_git", "git_command"), [(True, True), (False, False)])
def test_source_checkout_advice(tmp_path, monkeypatch, has_git, git_command):
    """A git checkout pulls by path; an unpacked archive gets the releases page."""
    from pcileechfwgenerator.file_management import repo_manager

    root = tmp_path / "checkout"
    (root / "src").mkdir(parents=True)
    if has_git:
        (root / ".git").mkdir()
    monkeypatch.setattr(repo_manager, "_is_source_checkout", lambda: True)
    monkeypatch.setattr(repo_manager, "_PACKAGE_ROOT", root / "src")
    monkeypatch.setattr(
        checker, "_git_checkout_root", lambda: root if has_git else None
    )
    command = checker._get_upgrade_command()
    if git_command:
        assert command == f"git -C {root} pull --recurse-submodules"
    else:
        assert command == checker.RELEASES_URL


@pytest.mark.parametrize(
    ("current", "latest", "outdated"),
    [
        ("v0.24.6", "v0.24.9", True),
        ("0.24.6.dev3+checkout", "0.24.9", True),
        ("0.24.10.dev3", "0.24.10", True),
        ("0.24.9rc1", "0.24.9", True),
        ("0.24.9.post1.dev0+g71693f9", "0.24.9", False),
        ("0.24.10.dev3", "0.24.9", False),
        ("0.24.10+local", "0.24.10", False),
        ("0.24.10", "0.24.10+local", False),
        ("0.24.10", "0.24.10.post1", True),
        ("0.24.10", "0.25.0rc1", False),
        ("0.24.10", "0.25.0.dev4", False),
        ("unknown", "0.25.0", False),
        ("0.24.10", "invalid release", False),
    ],
)
def test_outdated_comparison(current, latest, outdated):
    """Offer newer final releases only; never pre-releases or local builds."""
    assert checker.is_newer_version(current, latest) is outdated


@pytest.mark.parametrize(
    ("name", "value", "suppressed"),
    [
        ("PCILEECH_DISABLE_UPDATE_CHECK", "0", True),
        ("PCILEECH_DISABLE_UPDATE_CHECK", "", False),
        ("DO_NOT_TRACK", "1", True),
        ("DO_NOT_TRACK", "0", False),
        ("CI", "", True),
        ("CI", "false", True),
    ],
)
def test_environment_suppression(monkeypatch, name, value, suppressed):
    """Apply the defined semantics for each environment variable."""
    monkeypatch.setenv(name, value)
    assert checker.updates_suppressed() is suppressed


def test_flag_suppresses_cached_notice_and_refresh(write_cache):
    """Silence update activity when the opt-out flag is present."""
    write_cache()
    assert checker.updates_suppressed(skip=True)
    assert checker.get_cached_update(skip=True) is None
    assert checker.refresh_in_background(skip=True) is None


@pytest.mark.parametrize("marker_name", [".containerenv", ".dockerenv"])
def test_container_suppression(tmp_path, monkeypatch, marker_name):
    """Suppress notices and refreshes inside either kind of container."""
    marker = tmp_path / marker_name
    monkeypatch.setattr(checker, "CONTAINER_MARKERS", (marker,))
    assert not checker.updates_suppressed()
    marker.touch()
    assert checker.updates_suppressed()


def test_fresh_cache(write_cache, monkeypatch):
    """Read a known update without starting a fetch for a fresh cache."""
    write_cache()
    fetch = Mock()
    monkeypatch.setattr(checker, "fetch_latest_version", fetch)
    assert checker.get_cached_update() == ("0.24.9", "0.24.6")
    assert checker.refresh_in_background() is None
    fetch.assert_not_called()


def test_current_version_recomputed(write_cache):
    """Ignore update decisions recorded by a different installed version."""
    write_cache(latest="0.24.6")
    assert checker.get_cached_update() is None


@pytest.mark.parametrize("cache_state", ["missing", "stale", "corrupt", "unreadable"])
def test_refresh_cache(cache_state, write_cache, monkeypatch):
    """Fetch in a daemon thread and replace a stale or unusable cache."""
    if cache_state == "stale":
        write_cache(age=timedelta(hours=25))
        assert checker.get_cached_update() == ("0.24.9", "0.24.6")
    elif cache_state == "corrupt":
        write_cache().write_text("{invalid", encoding="utf-8")
        assert checker.get_cached_update() is None
    elif cache_state == "unreadable":
        path = write_cache()
        path.unlink()
        path.mkdir()
        assert checker.get_cached_update() is None
        path.rmdir()
    else:
        assert checker.get_cached_update() is None

    started, finish = Event(), Event()

    def fetch():
        started.set()
        assert finish.wait(3)
        return "0.25.0"

    monkeypatch.setattr(checker, "fetch_latest_version", fetch)
    worker = checker.refresh_in_background()
    assert worker is not None and worker.daemon
    try:
        assert started.wait(3)
        concurrent_worker = checker.refresh_in_background()
        assert concurrent_worker is not None
        concurrent_worker.join(3)
        assert not concurrent_worker.is_alive()
    finally:
        finish.set()
        worker.join(3)
    assert not worker.is_alive()
    assert checker.get_cached_update() == ("0.25.0", "0.24.6")
    assert checker.refresh_in_background() is None


@pytest.mark.parametrize("cache_exists", [True, False])
def test_failed_refresh_is_throttled(write_cache, monkeypatch, cache_exists):
    """Keep known releases and avoid retrying an outage on every invocation."""
    if cache_exists:
        write_cache(age=timedelta(days=2))
    monkeypatch.setattr(checker, "fetch_latest_version", Mock(return_value=None))
    worker = checker.refresh_in_background()
    assert worker is not None
    worker.join(3)
    assert not worker.is_alive()
    assert checker.refresh_in_background() is None
    checker.fetch_latest_version.assert_called_once_with()
    assert checker.get_cached_update() == (
        ("0.24.9", "0.24.6") if cache_exists else None
    )


@pytest.fixture
def as_root_via_sudo(monkeypatch):
    """Pretend to be root via sudo; record fchown instead of doing it."""

    def run(sudo_uid=None):
        import os

        monkeypatch.setenv(
            "SUDO_UID", str(os.getuid() if sudo_uid is None else sudo_uid)
        )
        monkeypatch.setenv("SUDO_GID", str(os.getgid()))
        monkeypatch.setattr(checker.os, "geteuid", lambda: 0)
        fchown = Mock()
        monkeypatch.setattr(checker.os, "fchown", fchown)
        return fchown

    return run


def test_sudo_cache_ownership(tmp_path, monkeypatch, as_root_via_sudo):
    """Hand each directory root creates, and the cache file, to the sudo user."""
    import os

    cache_home = tmp_path / "user-cache"
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache_home))
    fchown = as_root_via_sudo()
    monkeypatch.setattr(checker, "fetch_latest_version", lambda: "0.24.9")

    worker = checker.refresh_in_background()
    assert worker is not None
    worker.join(3)
    assert not worker.is_alive()
    assert checker.get_cached_update() == ("0.24.9", "0.24.6")
    # cache_home and pcileechfwgenerator/ were created, then the temp file.
    assert fchown.call_count == 3
    assert {c.args[1:] for c in fchown.call_args_list} == {(os.getuid(), os.getgid())}
    project_cache = cache_home / "pcileechfwgenerator"
    assert sorted(p.name for p in project_cache.iterdir()) == [
        ".version_check.lock",
        "version_check.json",
    ]


@pytest.mark.parametrize("precreate", [False, True])
def test_root_refuses_a_cache_dir_the_sudo_user_does_not_own(
    tmp_path, monkeypatch, as_root_via_sudo, precreate
):
    """Root never creates or writes in a directory the sudo user doesn't own.

    This covers a symlink to a root-owned place, or XDG_CACHE_HOME pointed
    at one: the check is on the opened directory, not the path.
    """
    import os

    cache_home = tmp_path / "elsewhere"
    if precreate:
        (cache_home / "pcileechfwgenerator").mkdir(parents=True)
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache_home))
    as_root_via_sudo(sudo_uid=os.getuid() + 1)
    fetch = Mock(return_value="0.24.9")
    monkeypatch.setattr(checker, "fetch_latest_version", fetch)
    checker._refresh_cache(checker._cache_path())
    fetch.assert_not_called()
    assert precreate == cache_home.exists()
    assert not (cache_home / "pcileechfwgenerator" / "version_check.json").exists()


@pytest.mark.parametrize(
    ("override", "pypi_version", "urls", "expected"),
    [
        (None, "0.24.9", [checker.PYPI_API_URL], "0.24.9"),
        (None, None, [checker.PYPI_API_URL], None),
        ("auto", None, [checker.PYPI_API_URL, checker.GITHUB_API_URL], "0.25.0"),
        ("auto", "0.26.0rc1", [checker.PYPI_API_URL, checker.GITHUB_API_URL], "0.25.0"),
        ("github", "0.24.9", [checker.GITHUB_API_URL], "0.25.0"),
        ("pypi", None, [checker.PYPI_API_URL], None),
    ],
)
def test_release_source_order(monkeypatch, override, pypi_version, urls, expected):
    """Use PyPI by default; GitHub only on request. Send the generic UA."""
    if override is not None:
        monkeypatch.setenv(checker.VERSION_SOURCE_ENV, override)
    requests = []

    def urlopen(request, *, timeout):
        requests.append(request.full_url)
        assert request.get_header("User-agent") == "pcileechfwgenerator-version-check/1"
        assert timeout == checker.REQUEST_TIMEOUT
        if request.full_url == checker.PYPI_API_URL:
            if pypi_version is None:
                raise OSError("PyPI unavailable")
            payload = {"info": {"version": pypi_version}}
        else:
            payload = {"tag_name": "v0.25.0"}
        return io.BytesIO(json.dumps(payload).encode())

    monkeypatch.setattr(checker, "urlopen", urlopen)
    assert checker.fetch_latest_version() == expected
    assert requests == urls


@pytest.fixture
def main_notices(write_cache, monkeypatch):
    """Stub dispatch prerequisites and capture the notifier log calls."""
    write_cache()
    monkeypatch.setattr(pcileech, "_configure_telemetry", Mock())
    monkeypatch.setattr(pcileech, "setup_logging", Mock())
    monkeypatch.setattr(pcileech, "unsupported_platform_message", lambda command: None)
    monkeypatch.setattr(pcileech, "check_sudo", lambda: True)
    monkeypatch.setattr(pcileech, "check_vfio_requirements", lambda: True)
    monkeypatch.setattr(checker, "_get_upgrade_command", lambda: "upgrade-command")
    monkeypatch.setattr(checker, "refresh_in_background", Mock())
    info, warning = Mock(), Mock()
    monkeypatch.setattr(checker, "log_info_safe", info)
    monkeypatch.setattr(checker, "log_warning_safe", warning)
    return info, warning


@pytest.mark.parametrize("tty", [True, False])
@pytest.mark.parametrize("code", [0, 7])
def test_cli_dispatch_notices(monkeypatch, main_notices, tty, code):
    """Show startup notices on a TTY and build failures on either stream type."""
    info, warning = main_notices
    monkeypatch.setattr(sys.stderr, "isatty", lambda: tty)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: tty)
    monkeypatch.setattr(
        sys, "argv", ["pcileech", "--skip-requirements-check", *BUILD_ARGS]
    )
    monkeypatch.setattr(pcileech, "handle_build", Mock(return_value=code))
    assert pcileech.main() == code
    checker.refresh_in_background.assert_called_once_with()
    assert info.call_count == int(tty)
    assert warning.call_count == int(bool(code))
    if tty:
        assert info.call_args.kwargs["prefix"] == "VERSION"
        assert "0.24.9 is available" in info.call_args.kwargs["notice"]
    if code:
        assert warning.call_args.kwargs["prefix"] == "VERSION"
        assert "before reporting it" in warning.call_args.kwargs["notice"]


@pytest.mark.parametrize(
    "command",
    [["capture", "validate", "--input", "."], ["flash", "file.bit"], ["check"]],
)
def test_cli_failure_routing(monkeypatch, main_notices, command):
    """Log failures for all relevant routed handlers."""
    _, warning = main_notices
    monkeypatch.setattr(sys.stderr, "isatty", lambda: False)
    monkeypatch.setattr(
        sys, "argv", ["pcileech", "--skip-requirements-check", *command]
    )
    monkeypatch.setattr(pcileech, f"handle_{command[0]}", Mock(return_value=13))
    assert pcileech.main() == 13
    warning.assert_called_once()


def test_cli_preserves_handler_exception(monkeypatch, main_notices):
    """Keep the original exception after logging a failure notice."""
    _, warning = main_notices
    error = RuntimeError("broken build")
    monkeypatch.setattr(sys.stderr, "isatty", lambda: False)
    monkeypatch.setattr(
        sys, "argv", ["pcileech", "--skip-requirements-check", *BUILD_ARGS]
    )
    monkeypatch.setattr(pcileech, "handle_build", Mock(side_effect=error))
    with pytest.raises(RuntimeError) as caught:
        pcileech.main()
    assert caught.value is error
    warning.assert_called_once()


@pytest.mark.parametrize(
    "arguments",
    [
        ["--skip-version-check", *BUILD_ARGS],
        [*BUILD_ARGS, "--skip-version-check"],
        ["capture", "--skip-version-check", "validate", "--input", "."],
        ["capture", "validate", "--input", ".", "--skip-version-check"],
    ],
)
def test_cli_skip_version_check(monkeypatch, main_notices, arguments):
    """Apply the flag before or after a command and its nested action."""
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(
        sys, "argv", ["pcileech", "--skip-requirements-check", *arguments]
    )
    monkeypatch.setattr(pcileech, "handle_build", Mock(return_value=7))
    monkeypatch.setattr(pcileech, "handle_capture", Mock(return_value=7))
    assert pcileech.main() == 7
    for log in main_notices:
        log.assert_not_called()
    checker.refresh_in_background.assert_not_called()


@pytest.mark.parametrize("tty", [True, False])
def test_version_command_shows_cached_status_once(monkeypatch, main_notices, tty):
    """Show the explicit version status even when stderr is piped."""
    info, warning = main_notices
    monkeypatch.setattr(sys.stderr, "isatty", lambda: tty)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: tty)
    monkeypatch.setattr(
        sys, "argv", ["pcileech", "--skip-requirements-check", "version"]
    )
    assert pcileech.main() == 0
    info.assert_called_once()
    warning.assert_not_called()
    checker.refresh_in_background.assert_called_once()


@pytest.mark.parametrize("skip", [False, True])
def test_tui_update_notice(monkeypatch, main_notices, skip):
    """Show a cached notice in Textual and honor the shared opt-outs."""
    from pcileechfwgenerator.tui import main as tui_main

    if skip:
        monkeypatch.setenv(checker.DISABLE_UPDATE_CHECK_ENV, "1")
    app = Mock()
    monkeypatch.setattr(tui_main.asyncio, "create_task", Mock())
    tui_main.PCILeechTUI.on_mount(app)
    app.call_after_refresh.assert_called_once_with(app._initialize_app)
    if skip:
        app.notify.assert_not_called()
        checker.refresh_in_background.assert_not_called()
    else:
        app.notify.assert_called_once()
        assert app.notify.call_args.kwargs == {
            "severity": "warning",
            "timeout": 10,
            "markup": False,
        }
        assert "0.24.9 is available" in app.notify.call_args.args[0]
        checker.refresh_in_background.assert_called_once_with()


def test_tui_flag_propagates_to_app_and_children(monkeypatch, main_notices):
    """Apply the session opt-out while the TUI and its build subprocess run."""
    from pcileechfwgenerator.tui import main as tui_main

    def run():
        assert checker.updates_suppressed()

    monkeypatch.setattr(pcileech, "safe_import_with_fallback", Mock())
    monkeypatch.setattr(tui_main, "PCILeechTUI", lambda: Mock(run=run))
    args = pcileech.create_parser().parse_args(["tui", "--skip-version-check"])
    assert not checker.updates_suppressed()
    assert pcileech.handle_tui(args) == 0
    assert not checker.updates_suppressed()


def test_version_status_waits_for_stale_refresh(write_cache, monkeypatch):
    """`pcileech version` waits briefly so its short run still refreshes."""
    path = write_cache(age=timedelta(days=2), latest="0.24.6")
    monkeypatch.setattr(checker, "fetch_latest_version", lambda: "0.24.9")
    monkeypatch.setattr(checker, "_get_upgrade_command", lambda: "upgrade-command")
    info = Mock()
    monkeypatch.setattr(checker, "log_info_safe", info)
    checker.report_update_status()
    assert json.loads(path.read_text())["latest_version"] == "0.24.9"
    assert "0.24.9 is available" in info.call_args.kwargs["notice"]


@pytest.mark.parametrize(
    ("latest", "age", "expected"),
    [
        ("0.24.6", timedelta(), "Up to date"),
        # A stale cache whose refresh fails must not claim "Up to date".
        ("0.24.6", timedelta(days=2), "Could not check"),
        (None, timedelta(), "Could not check"),
    ],
)
def test_version_status_without_update(write_cache, monkeypatch, latest, age, expected):
    """Say plainly when the install is current or the check failed."""
    if latest is not None:
        write_cache(latest=latest, age=age)
    monkeypatch.setattr(checker, "fetch_latest_version", lambda: None)
    info = Mock()
    monkeypatch.setattr(checker, "log_info_safe", info)
    checker.report_update_status()
    assert expected in info.call_args.args[1]


def test_broken_notifier_never_changes_the_result(monkeypatch, main_notices):
    """A notifier failure must not break dispatch or the exit code."""
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(
        sys, "argv", ["pcileech", "--skip-requirements-check", *BUILD_ARGS]
    )
    monkeypatch.setattr(pcileech, "handle_build", Mock(return_value=7))
    monkeypatch.setattr(checker, "get_cached_update", Mock(side_effect=OSError))
    assert pcileech.main() == 7


def test_failing_failure_notice_keeps_the_exit_code(monkeypatch, main_notices):
    """The failure notice itself raising must not replace the result."""
    monkeypatch.setattr(sys.stderr, "isatty", lambda: False)
    monkeypatch.setattr(
        sys, "argv", ["pcileech", "--skip-requirements-check", *BUILD_ARGS]
    )
    monkeypatch.setattr(pcileech, "handle_build", Mock(return_value=7))
    prompt = Mock(side_effect=OSError)
    monkeypatch.setattr(checker, "prompt_for_update", prompt)
    assert pcileech.main() == 7
    prompt.assert_called_once_with("0.24.9", "0.24.6", failed=True)


def test_cache_read_skips_non_files(tmp_path):
    """A FIFO (or any non-file) at the cache path must not block startup."""
    import os

    fifo = tmp_path / "pcileechfwgenerator" / "version_check.json"
    fifo.parent.mkdir()
    os.mkfifo(fifo)
    assert checker._read_cache(fifo) is None


def test_startup_notice_stays_out_of_piped_stdout(monkeypatch, main_notices):
    """Logs go to stdout, so a pipe there means no startup notice."""
    info, _ = main_notices
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: False)
    monkeypatch.setattr(
        sys, "argv", ["pcileech", "--skip-requirements-check", *BUILD_ARGS]
    )
    monkeypatch.setattr(pcileech, "handle_build", Mock(return_value=0))
    assert pcileech.main() == 0
    info.assert_not_called()


def test_cache_read_refuses_a_symlinked_file(tmp_path):
    """The cache file is opened with O_NOFOLLOW."""
    target = tmp_path / "real.json"
    target.write_text(
        json.dumps({"last_check": datetime.now().isoformat(), "latest_version": "9.9"}),
        encoding="utf-8",
    )
    link = tmp_path / "version_check.json"
    link.symlink_to(target)
    assert checker._read_cache(link) is None
    assert checker._read_cache(target) is not None


def test_failed_check_is_recorded(write_cache, monkeypatch):
    """A failed refresh keeps the known release but marks the check failed."""
    path = write_cache(age=timedelta(days=2))
    monkeypatch.setattr(checker, "fetch_latest_version", lambda: None)
    checker._refresh_cache(path)
    data = json.loads(path.read_text())
    assert data["latest_version"] == "0.24.9"
    assert data["ok"] is False


def test_checkout_version_comes_from_its_newest_tag(tmp_path, monkeypatch):
    """After git pull, an editable install's metadata is stale; tags aren't."""
    root = tmp_path / "checkout"
    tags = root / ".git" / "refs" / "tags"
    tags.mkdir(parents=True)
    for name in ("v0.24.6", "v0.24.10rc1"):
        (tags / name).write_text("0" * 40, encoding="utf-8")
    (root / ".git" / "packed-refs").write_text(
        "# pack-refs with: peeled\n" + "1" * 40 + " refs/tags/v0.24.9\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(checker, "_git_checkout_root", lambda: root)
    assert checker.get_installed_version() == "0.24.9"


def test_short_runs_wait_briefly_at_exit_for_the_refresh(monkeypatch):
    """A refresh started by a quick command gets a moment to save at exit."""
    register = Mock()
    monkeypatch.setattr(checker.atexit, "register", register)
    monkeypatch.setattr(checker, "_refresh_cache", lambda path: None)
    thread = checker.refresh_in_background()
    assert thread is not None
    register.assert_called_once_with(checker._finish_refresh, thread)
