"""An output directory left unwritable (e.g. root-owned after a sudo run)."""

import os
import shlex
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from pcileechfwgenerator.exceptions import ConfigurationError
from pcileechfwgenerator.string_utils import safe_format
from pcileechfwgenerator.telemetry import scrub_message

import pcileech
from tests.snapshot_helpers import offline_fixture

_real_mkdir = Path.mkdir
_real_stat = Path.stat
_ROOT_NOTE = "(owned by root, probably from an earlier sudo run)"


def _deny_mkdir(monkeypatch, target):
    def mkdir(self, *args, **kwargs):
        if self == target:
            raise PermissionError(13, "Permission denied", str(self))
        return _real_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", mkdir)


def _owned_by_root(monkeypatch, target, euid=1000):
    def stat(self, *args, **kwargs):
        result = _real_stat(self, *args, **kwargs)
        if self == target:
            return SimpleNamespace(st_uid=0, st_mode=result.st_mode)
        return result

    monkeypatch.setattr(Path, "stat", stat)
    monkeypatch.setattr(pcileech.os, "geteuid", lambda: euid, raising=False)


def _capture(path):
    path.mkdir(parents=True)
    (path / "device_context.json").write_text("{}")
    return path


@pytest.fixture(autouse=True)
def logged(monkeypatch):
    """Collect the error lines the build prints, fully formatted."""
    lines = []

    def record(logger, template, prefix=None, **kwargs):
        lines.append(safe_format(template, **kwargs))

    monkeypatch.setattr(pcileech, "log_error_safe", record)
    return lines


def _fail(args):
    with pytest.raises(ConfigurationError) as raised:
        pcileech.ensure_output_directory(args)
    assert raised.value.__cause__ is None
    assert raised.value.__suppress_context__
    return str(raised.value)


def test_root_owned_capture_names_folder_and_fixes(tmp_path, monkeypatch, logged):
    capture = _capture(tmp_path / "capture")
    _deny_mkdir(monkeypatch, capture / "output")
    _owned_by_root(monkeypatch, capture)

    error = _fail(SimpleNamespace(datastore=str(capture)))

    (message,) = logged
    assert message.startswith(
        f"Cannot create the build output directory {capture / 'output'}: "
        f"{capture} is not writable by the current user {_ROOT_NOTE}. "
    )
    fixes = message.split("Fix it with one of:\n")[1].splitlines()
    # --output first; then only the capture folder itself, non-recursively.
    assert fixes == [
        "  - write the build somewhere you own with --output <directory>",
        f"  - take ownership: sudo chown $(id -u):$(id -g) {capture}",
    ]
    assert (
        scrub_message(error)
        == error
        == (
            f"The build output directory is not writable by you {_ROOT_NOTE}; "
            "see the fix above"
        )
    )


def test_root_owned_default_output_gets_no_chown(tmp_path, monkeypatch, logged):
    output = _capture(tmp_path / "capture") / "output"
    output.mkdir()
    monkeypatch.setattr(pcileech.os, "access", lambda path, mode: False)
    _owned_by_root(monkeypatch, output)

    _fail(SimpleNamespace(datastore=str(tmp_path / "capture")))

    (message,) = logged
    assert f"The build output directory {output} is not writable" in message
    # output/ may be shared or hold mounts: never a (recursive) chown of it.
    assert "chown" not in message
    assert "sudo" not in message.split("Fix it")[1]
    assert message.endswith("--output <directory>")


def test_own_read_only_folder_gets_chmod_not_chown(tmp_path, monkeypatch, logged):
    output = _capture(tmp_path / "capture") / "output"
    output.mkdir()
    monkeypatch.setattr(pcileech.os, "access", lambda path, mode: False)

    _fail(SimpleNamespace(datastore=str(tmp_path / "capture")))

    (message,) = logged
    assert f"chmod u+rwx {output}" in message
    assert "chown" not in message
    # Owned by the test user, so no root hint and no sudo re-run advice.
    assert "owned by root" not in message


def test_read_only_mount_only_suggests_another_output(tmp_path, monkeypatch, logged):
    capture = _capture(tmp_path / "capture")

    def mkdir(self, *args, **kwargs):
        raise OSError(pcileech.errno.EROFS, "Read-only file system", str(self))

    monkeypatch.setattr(Path, "mkdir", mkdir)
    _owned_by_root(monkeypatch, capture)

    error = _fail(SimpleNamespace(datastore=str(capture)))

    (message,) = logged
    assert f"{capture} is on a read-only file system. Fix it" in message
    assert "chown" not in message and "chmod" not in message
    assert "sudo" not in message
    assert "--output <directory>" in message
    assert error == (
        "The build output directory is on a read-only file system; " "see the fix above"
    )


def test_other_mkdir_errors_propagate(tmp_path, monkeypatch, logged):
    def mkdir(self, *args, **kwargs):
        raise OSError(pcileech.errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(Path, "mkdir", mkdir)

    with pytest.raises(OSError, match="No space"):
        pcileech.ensure_output_directory(SimpleNamespace(datastore=str(tmp_path)))
    assert logged == []


def test_explicit_output_at_the_default_path_gets_no_chown(
    tmp_path, monkeypatch, logged
):
    capture = _capture(tmp_path / "capture")
    output = capture / "output"
    output.mkdir()
    monkeypatch.setattr(pcileech.os, "access", lambda path, mode: False)
    _owned_by_root(monkeypatch, output)

    _fail(SimpleNamespace(output=str(output), datastore=str(capture)))

    (message,) = logged
    assert "chown" not in message


def test_explicit_output_never_asks_to_chown_the_capture(tmp_path, monkeypatch, logged):
    capture = _capture(tmp_path / "capture")
    _deny_mkdir(monkeypatch, capture / "fw")
    _owned_by_root(monkeypatch, capture)

    _fail(SimpleNamespace(output=str(capture / "fw"), datastore=str(capture)))

    (message,) = logged
    assert "chown" not in message


@pytest.mark.parametrize("explicit_output", ["outside", "inside", None])
def test_no_chown_outside_a_capture(tmp_path, monkeypatch, logged, explicit_output):
    # An explicit --output (even one inside the capture), and a --datastore
    # that holds no capture: none is known to belong only to this build.
    shared = tmp_path / "shared"
    if explicit_output == "inside":
        capture = _capture(tmp_path / "capture")
        shared = capture / "shared"
    shared.mkdir()
    if explicit_output:
        output = shared / "fw"
        capture = tmp_path / "capture"
        if not capture.exists():
            _capture(capture)
        args = SimpleNamespace(output=str(output), datastore=str(capture))
    else:
        output = shared / "output"
        args = SimpleNamespace(datastore=str(shared))
    _deny_mkdir(monkeypatch, output)
    _owned_by_root(monkeypatch, shared)

    _fail(args)

    (message,) = logged
    assert "sudo chown" not in message
    assert "--output <directory>" in message


def test_running_as_root_gets_no_sudo_hint(tmp_path, monkeypatch, logged):
    capture = _capture(tmp_path / "capture")
    _deny_mkdir(monkeypatch, capture / "output")
    _owned_by_root(monkeypatch, capture, euid=0)

    error = _fail(SimpleNamespace(datastore=str(capture)))

    assert "owned by root" not in error
    assert "owned by root" not in logged[0]


@pytest.mark.parametrize("name", ["Private Project", 'Alice\'s "Lab"'])
def test_paths_stay_local_and_are_shell_quoted(tmp_path, monkeypatch, logged, name):
    capture = _capture(tmp_path / name)
    _deny_mkdir(monkeypatch, capture / "output")

    error = _fail(SimpleNamespace(datastore=str(capture)))

    assert f"chmod u+rwx {shlex.quote(str(capture))}" in logged[0]
    assert str(tmp_path) not in error
    assert "Lab" not in error and "Project" not in error


def test_offline_build_reports_actionable_error(tmp_path, monkeypatch, logged):
    capture = tmp_path / "capture"
    offline_fixture(capture)
    _deny_mkdir(monkeypatch, capture / "output")
    _owned_by_root(monkeypatch, capture)
    reported = Mock()
    monkeypatch.setattr(pcileech, "_report_error", reported)
    monkeypatch.setattr(
        pcileech, "run_host_vivado", Mock(side_effect=AssertionError("vivado"))
    )
    args = pcileech.create_parser().parse_args(
        [
            "build",
            "--from-capture",
            str(capture),
            "--board",
            "pcileech_35t484_x1",
            "--templates-only",
            "--accept-offline-risk",
            "--local",
        ]
    )

    assert pcileech.handle_build(args) == 1

    assert any(f"sudo chown $(id -u):$(id -g) {capture}" in line for line in logged)
    (error,) = reported.call_args.args
    assert isinstance(error, ConfigurationError)
    # Telemetry gets the diagnosis without any of the user's paths.
    assert str(tmp_path) not in str(error)
    assert scrub_message(str(error)) == str(error)


def test_vivado_stage_refuses_unwritable_output(tmp_path, monkeypatch, logged):
    import pcileechfwgenerator.vivado_handling as vivado_handling

    output = tmp_path / "out"
    output.mkdir()
    runner = Mock()
    monkeypatch.setattr(vivado_handling, "VivadoRunner", runner)
    monkeypatch.setattr(
        pcileech.os,
        "access",
        lambda path, mode: os.fspath(path) != str(output),
    )
    args = SimpleNamespace(
        output=str(output), datastore=str(tmp_path), board="x", vivado_path="/v"
    )

    with pytest.raises(ConfigurationError, match="is not writable"):
        pcileech.run_host_vivado(args)
    runner.assert_not_called()
    assert str(output) in logged[0]


def test_symlinked_default_output_gets_no_chown(tmp_path, monkeypatch, logged):
    capture = _capture(tmp_path / "capture")
    shared = tmp_path / "shared"
    shared.mkdir()
    (capture / "output").symlink_to(shared)
    monkeypatch.setattr(pcileech.os, "access", lambda path, mode: False)
    _owned_by_root(monkeypatch, shared)

    _fail(SimpleNamespace(datastore=str(capture)))

    (message,) = logged
    assert "chown" not in message
    assert "--output <directory>" in message


def test_container_stage_leaves_the_write_check_to_the_container(
    tmp_path, monkeypatch, logged
):
    output = _capture(tmp_path / "capture") / "output"
    output.mkdir()
    monkeypatch.setattr(pcileech.os, "access", lambda path, mode: False)
    args = SimpleNamespace(datastore=str(tmp_path / "capture"))

    assert pcileech.ensure_output_directory(args, check_access=False) == output
    assert logged == []
