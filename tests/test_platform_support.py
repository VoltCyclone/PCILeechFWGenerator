"""Unsupported hosts get one clear refusal instead of a crash."""

import importlib.util
import io
import json
import logging
import os
import platform
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import pcileech
from pcileechfwgenerator.cli import version_checker as checker
from pcileechfwgenerator.exceptions import is_platform_error
from pcileechfwgenerator.host_collect import snapshot as snapshots
from pcileechfwgenerator.host_collect.snapshot import SnapshotError
from pcileechfwgenerator.utils import platform_support
from tests.test_snapshot_learning import learning_capture, read

SRC = Path(pcileech.__file__).resolve().parent / "src"
POSIX_ONLY_FLAGS = ("O_NOFOLLOW", "O_NONBLOCK", "O_DIRECTORY", "O_CLOEXEC")


@pytest.fixture(autouse=True)
def not_wsl(monkeypatch):
    """Keep a WSL dev box from reading as WSL unless a test says so."""
    monkeypatch.setattr(platform_support, "_WSL_MARKERS", ())
    monkeypatch.delenv("WSL_DISTRO_NAME", raising=False)


def as_host(monkeypatch, system, release="6.8.0-45-generic"):
    monkeypatch.setattr(platform, "system", lambda: system)
    monkeypatch.setattr(platform, "release", lambda: release)


@pytest.mark.parametrize(
    ("system", "release", "expected"),
    [
        ("Linux", "6.8.0-45-generic", "Linux"),
        ("Linux", "5.15.153.1-microsoft-standard-WSL2", "WSL"),
        ("Linux", "4.4.0-19041-Microsoft", "WSL"),
        ("Windows", "10", "Windows"),
        ("MSYS_NT-10.0-19045", "3.4.10", "Windows"),
        ("Darwin", "25.4.0", "macOS"),
        ("FreeBSD", "14.1-RELEASE", "FreeBSD"),
    ],
)
def test_host_platform_names(monkeypatch, system, release, expected):
    as_host(monkeypatch, system, release)
    assert platform_support.host_platform() == expected


def test_wsl_with_a_custom_kernel(monkeypatch, tmp_path):
    as_host(monkeypatch, "Linux", "6.6.72-custom")
    assert platform_support.host_platform() == "Linux"
    interop = tmp_path / "WSLInterop"
    interop.touch()
    monkeypatch.setattr(platform_support, "_WSL_MARKERS", (interop,))
    assert platform_support.host_platform() == "WSL"


def test_unreadable_wsl_marker_is_not_wsl(monkeypatch, tmp_path):
    """A hardened Linux host must still pass the gate."""

    class Unreadable(type(tmp_path)):
        def exists(self, *args, **kwargs):
            raise PermissionError(13, "Permission denied", str(self))

    found = tmp_path / "WSLInterop"
    found.touch()
    as_host(monkeypatch, "Linux", "6.8.0-45-generic")
    monkeypatch.setattr(
        platform_support, "_WSL_MARKERS", (Unreadable("/proc/sys/x/WSLInterop"),)
    )
    assert platform_support.host_platform() == "Linux"
    assert platform_support.unsupported_platform_message("capture") is None
    monkeypatch.setattr(
        platform_support,
        "_WSL_MARKERS",
        (Unreadable("/proc/sys/x/WSLInterop"), found),
    )
    assert platform_support.host_platform() == "WSL"


def test_wsl_from_the_environment(monkeypatch):
    as_host(monkeypatch, "Linux", "6.6.72-custom")
    monkeypatch.setenv("WSL_DISTRO_NAME", "Ubuntu")
    assert platform_support.host_platform() == "WSL"


@pytest.mark.parametrize("command", ["build", "capture", "check", "tui"])
@pytest.mark.parametrize(
    ("system", "release", "name"),
    [
        ("Windows", "10", "Windows"),
        ("Darwin", "25.4.0", "macOS"),
        ("Linux", "5.15.153.1-microsoft-standard-WSL2", "WSL"),
    ],
)
def test_linux_only_commands_refused_off_linux(
    monkeypatch, command, system, release, name
):
    as_host(monkeypatch, system, release)
    message = platform_support.unsupported_platform_message(command)
    assert message == (
        f"PCILeechFWGenerator requires Linux and cannot run `{command}` on "
        f"{name}; run it on a Linux host, or in a Linux VM with the donor "
        "device passed through to it."
    )
    assert is_platform_error(message)


@pytest.mark.parametrize("command", ["version", "donor-template", "flash", None])
def test_portable_commands_run_anywhere(monkeypatch, command):
    as_host(monkeypatch, "Windows", "10")
    assert platform_support.unsupported_platform_message(command) is None


@pytest.mark.parametrize("command", ["build", "capture", "check", "tui"])
def test_linux_runs_every_command(monkeypatch, command):
    as_host(monkeypatch, "Linux")
    assert platform_support.unsupported_platform_message(command) is None


@pytest.fixture
def cli(monkeypatch):
    """Run pcileech.main() with everything after the gate tripwired."""
    error = Mock()
    monkeypatch.setattr(pcileech, "setup_logging", Mock())
    monkeypatch.setattr(pcileech, "_configure_telemetry", Mock())
    monkeypatch.setattr(pcileech, "log_error_safe", error)
    for name in (
        "check_and_install_requirements",
        "_startup_update_notice",
        "check_sudo",
        "check_vfio_requirements",
        "handle_build",
        "handle_capture",
        "handle_check",
        "handle_tui",
    ):
        monkeypatch.setattr(
            pcileech, name, Mock(side_effect=AssertionError(f"{name} ran"))
        )

    def run(*argv):
        monkeypatch.setattr(sys, "argv", ["pcileech", *argv])
        return pcileech.main()

    run.error = error
    return run


@pytest.mark.parametrize(
    "argv",
    [
        ["build", "--bdf", "0000:03:00.0", "--board", "pcileech_35t484_x1"],
        [
            "build",
            "--from-capture",
            "capture",
            "--board",
            "pcileech_35t484_x1",
            "--templates-only",
        ],
        ["capture", "collect", "--bdf", "0000:03:00.0", "--output", "out"],
        ["capture", "validate", "--input", "capture"],
        ["check"],
        ["tui"],
    ],
)
def test_main_refuses_before_requirements_or_update_check(monkeypatch, cli, argv):
    as_host(monkeypatch, "Windows", "10")
    assert cli(*argv) == 1
    cli.error.assert_called_once()
    kwargs = cli.error.call_args.kwargs
    assert kwargs["prefix"] == "MAIN"
    assert f"cannot run `{argv[0]}` on Windows" in kwargs["reason"]


def test_refusal_survives_a_legacy_windows_code_page(monkeypatch):
    """Redirected Windows output is cp1252, which can't encode the separators."""
    as_host(monkeypatch, "Windows", "10")
    monkeypatch.setattr(
        pcileech, "check_and_install_requirements", Mock(side_effect=AssertionError)
    )
    code, output = run_on_cp1252(monkeypatch, "check")
    assert code == 1
    assert "requires Linux and cannot run `check` on Windows" in output


@pytest.mark.parametrize(
    ("argv0", "command"),
    [
        ("/venv/Scripts/pcileech-tui.exe", "tui"),
        ("PCILEECH-BUILD.EXE", "build"),
        ("pcileech-generate.exe", "build"),
        ("/venv/bin/pcileech-build", "build"),
        ("pcileech", None),
        ("pcileech.exe", None),
    ],
)
def test_alias_command_handles_windows_launchers(argv0, command):
    assert pcileech._alias_command(argv0) == command


@pytest.mark.parametrize(
    ("argv0", "command"),
    [("C:/venv/Scripts/pcileech-tui.exe", "tui"), ("PCILEECH-TUI.EXE", "tui")],
)
def test_windows_alias_launchers_reach_the_gate(monkeypatch, cli, argv0, command):
    as_host(monkeypatch, "Windows", "10")
    monkeypatch.setattr(sys, "argv", [argv0])
    assert pcileech.main() == 1
    assert f"cannot run `{command}` on Windows" in cli.error.call_args.kwargs["reason"]


@pytest.mark.parametrize(
    ("argv0", "argv", "expected"),
    [
        ("pcileech-build", [], ["build"]),
        (
            "pcileech-build",
            ["--verbose", "--bdf", "0000:03:00.0"],
            ["--verbose", "build", "--bdf", "0000:03:00.0"],
        ),
        ("pcileech-build.exe", ["build", "--bdf", "x"], ["build", "--bdf", "x"]),
        ("pcileech-tui", ["--profile", "30"], ["tui", "--profile", "30"]),
        ("pcileech-generate", ["--output", "tui"], ["build", "--output", "tui"]),
        ("pcileech", ["--bdf", "x"], ["--bdf", "x"]),
    ],
)
def test_alias_subcommand_inserted_before_parsing(argv0, argv, expected):
    parser = pcileech.create_parser()
    assert pcileech._argv_with_alias(parser, argv0, argv) == expected


def test_alias_with_options_parses_and_reaches_the_gate(monkeypatch, cli):
    as_host(monkeypatch, "Windows", "10")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "pcileech-build.exe",
            "--bdf",
            "0000:03:00.0",
            "--board",
            "pcileech_35t484_x1",
        ],
    )
    assert pcileech.main() == 1
    assert "cannot run `build` on Windows" in cli.error.call_args.kwargs["reason"]


def test_linux_alias_with_options_dispatches_build(monkeypatch, cli):
    as_host(monkeypatch, "Linux")
    monkeypatch.setattr(pcileech, "_startup_update_notice", Mock(return_value=None))
    monkeypatch.setattr(pcileech, "check_sudo", lambda: True)
    monkeypatch.setattr(pcileech, "check_vfio_requirements", lambda: True)
    build = Mock(return_value=0)
    monkeypatch.setattr(pcileech, "handle_build", build)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "/venv/bin/pcileech-build",
            "--skip-requirements-check",
            "--bdf",
            "0000:03:00.0",
            "--board",
            "pcileech_35t484_x1",
        ],
    )
    assert pcileech.main() == 0
    assert build.call_args.args[0].bdf == "0000:03:00.0"


def run_on_cp1252(monkeypatch, *argv):
    """Run main() with stdout as a redirected Windows console; return the text."""
    raw = io.BytesIO()
    stdout = io.TextIOWrapper(raw, encoding="cp1252")
    monkeypatch.setattr(sys, "stdout", stdout)
    monkeypatch.setattr(sys, "argv", ["pcileech", "--no-report-errors", *argv])
    monkeypatch.setattr(pcileech, "_configure_telemetry", Mock())
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    try:
        code = pcileech.main()
        stdout.flush()
    finally:
        root.handlers[:] = handlers
        root.setLevel(level)
    return code, raw.getvalue().decode("cp1252")


def test_version_output_survives_a_legacy_windows_code_page(monkeypatch):
    as_host(monkeypatch, "Windows", "10")
    code, output = run_on_cp1252(
        monkeypatch, "--skip-requirements-check", "--skip-version-check", "version"
    )
    assert code == 0
    assert "Package version" in output


def test_utf8_output_is_left_strict(monkeypatch):
    stdout = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
    monkeypatch.setattr(sys, "stdout", stdout)
    pcileech._tolerate_unencodable_output()
    assert stdout.errors == "strict"


def test_main_still_runs_version_off_linux(monkeypatch, cli):
    as_host(monkeypatch, "Darwin", "25.4.0")
    monkeypatch.setattr(pcileech, "_startup_update_notice", Mock(return_value=None))
    version = Mock(return_value=0)
    monkeypatch.setattr(pcileech, "handle_version", version)
    assert cli("--skip-requirements-check", "version") == 0
    version.assert_called_once()
    cli.error.assert_not_called()


def test_tui_handler_refuses_off_linux(monkeypatch):
    as_host(monkeypatch, "Windows", "10")
    error = Mock()
    monkeypatch.setattr(pcileech, "log_error_safe", error)
    monkeypatch.setattr(pcileech, "safe_import_with_fallback", Mock())
    assert pcileech.handle_tui(SimpleNamespace()) == 1
    assert "cannot run `tui` on Windows" in error.call_args.kwargs["reason"]


def without_attrs(module, *names):
    """A stand-in for *module* that lacks *names*, as on Windows."""
    proxy = SimpleNamespace(
        **{k: getattr(module, k) for k in dir(module) if not k.startswith("__")}
    )
    for name in names:
        delattr(proxy, name)
    return proxy


def fresh_copy(monkeypatch, dotted):
    """Execute a private copy of a package module, leaving the real one alone."""
    package, _, leaf = dotted.rpartition(".")
    relative = Path(*dotted.split(".")[1:]).with_suffix(".py")
    spec = importlib.util.spec_from_file_location(
        f"{package}._platform_copy_{leaf}", SRC / relative
    )
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module


def test_version_checker_imports_without_posix_flags(monkeypatch):
    for name in POSIX_ONLY_FLAGS:
        monkeypatch.delattr(os, name, raising=False)
    module = fresh_copy(monkeypatch, "pcileechfwgenerator.cli.version_checker")
    assert module.CACHE_SUPPORTED is False
    assert module._DIR_FLAGS == os.O_RDONLY


@pytest.fixture
def no_cache(tmp_path, monkeypatch):
    """A valid, fresh cache file that an unsupported host must not read."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    for var in ("CI", "DO_NOT_TRACK", checker.DISABLE_UPDATE_CHECK_ENV):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(checker, "CONTAINER_MARKERS", ())
    path = checker._cache_path()
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps({"last_check": "2999-01-01T00:00:00", "latest_version": "9.9.9"})
    )
    monkeypatch.setattr(checker, "CACHE_SUPPORTED", False)
    return path


def test_unsupported_host_skips_the_cache(monkeypatch, no_cache):
    thread = Mock(side_effect=AssertionError("refresh started"))
    monkeypatch.setattr(checker.threading, "Thread", thread)
    monkeypatch.setattr(checker, "_open_cache_dir", thread)
    assert checker._load_cache(no_cache) is None
    assert checker.get_cached_update() is None
    assert checker.refresh_in_background() is None
    checker._refresh_cache(no_cache)
    thread.assert_not_called()


@pytest.mark.parametrize(
    ("latest", "notice"), [("0.24.12", "prompt"), ("0.24.6", "up to date")]
)
def test_version_command_asks_pypi_directly_without_a_cache(
    monkeypatch, no_cache, latest, notice
):
    monkeypatch.setattr(checker, "fetch_latest_version", lambda: latest)
    monkeypatch.setattr(checker, "get_installed_version", lambda: "0.24.6")
    monkeypatch.setattr(
        checker, "refresh_in_background", Mock(side_effect=AssertionError)
    )
    prompt, info = Mock(), Mock()
    monkeypatch.setattr(checker, "prompt_for_update", prompt)
    monkeypatch.setattr(checker, "log_info_safe", info)
    checker.report_update_status()
    if notice == "prompt":
        prompt.assert_called_once_with("0.24.12", "0.24.6")
        info.assert_not_called()
    else:
        prompt.assert_not_called()
        assert info.call_args.args[1].startswith("Up to date")


def test_uncached_check_honours_the_wait(monkeypatch, no_cache):
    release = __import__("threading").Event()
    monkeypatch.setattr(checker, "fetch_latest_version", lambda: release.wait(5))
    monkeypatch.setattr(checker, "get_installed_version", lambda: "0.24.6")
    info = Mock()
    monkeypatch.setattr(checker, "log_info_safe", info)
    try:
        checker.report_update_status(wait=0.05)
    finally:
        release.set()
    assert info.call_args.args[1].startswith("Could not check PyPI")


def test_windows_upgrade_command_uses_windows_quoting(monkeypatch):
    fake = without_attrs(os, "geteuid")
    fake.name = "nt"
    monkeypatch.setattr(checker, "os", fake)
    command = checker.upgrade_command(
        executable=r"C:\Program Files\Python312\python.exe", installer="pip"
    )
    assert command == (
        '"C:\\Program Files\\Python312\\python.exe" -m pip install --upgrade '
        "pcileechfwgenerator"
    )


@pytest.mark.parametrize(
    ("command", "labelled"),
    [
        ('"C:\\Program Files\\Python312\\python.exe" -m pip install x', True),
        ("C:\\venv\\Scripts\\python.exe -m pip install x", False),
    ],
)
def test_quoted_windows_upgrade_command_is_labelled(monkeypatch, command, labelled):
    fake = without_attrs(os)
    fake.name = "nt"
    monkeypatch.setattr(checker, "os", fake)
    monkeypatch.setattr(checker, "_get_upgrade_command", lambda: command)
    notice = checker.format_update_notice("0.24.12", "0.24.6")
    assert notice.endswith(
        f"Upgrade with {command} (cmd.exe syntax)."
        if labelled
        else f"Upgrade with {command}."
    )


def test_upgrade_command_without_geteuid(monkeypatch):
    monkeypatch.setattr(checker, "os", without_attrs(os, "geteuid"))
    monkeypatch.setattr(checker, "_git_checkout_root", lambda: None)
    monkeypatch.setattr(
        "pcileechfwgenerator.file_management.repo_manager._is_source_checkout",
        lambda: False,
    )
    monkeypatch.setattr(
        checker.metadata,
        "distribution",
        lambda name: SimpleNamespace(read_text=lambda file: "pip"),
    )
    assert "sudo" not in checker._get_upgrade_command()


def test_learning_file_refused_without_nofollow(tmp_path, monkeypatch):
    learning_capture(tmp_path)
    opened = Mock(side_effect=AssertionError("opened without O_NOFOLLOW"))
    fake = without_attrs(os, "O_NOFOLLOW", "O_NONBLOCK")
    fake.open = opened
    monkeypatch.setattr(snapshots, "os", fake)
    with pytest.raises(SnapshotError, match="cannot be opened safely"):
        read(tmp_path)
    opened.assert_not_called()


def test_learning_file_read_without_nonblock(tmp_path, monkeypatch):
    learning = learning_capture(tmp_path)
    monkeypatch.setattr(snapshots, "os", without_attrs(os, "O_NONBLOCK"))
    assert read(tmp_path).learning == learning


@pytest.mark.parametrize(
    "dotted",
    [
        "pcileechfwgenerator.cli.vfio_handler",
        "pcileechfwgenerator.cli.vfio_helpers",
        "pcileechfwgenerator.device_clone.pcileech_context",
    ],
)
def test_vfio_modules_import_without_fcntl(monkeypatch, dotted):
    monkeypatch.setitem(sys.modules, "fcntl", None)
    assert fresh_copy(monkeypatch, dotted).fcntl is None


def test_vivado_utils_imports_on_windows(monkeypatch):
    as_host(monkeypatch, "Windows", "10")
    module = fresh_copy(monkeypatch, "pcileechfwgenerator.vivado_handling.vivado_utils")
    assert module.DEFAULT_BASES == []
