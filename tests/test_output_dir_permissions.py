"""An output directory left unwritable (e.g. root-owned after a sudo run)."""

import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import pcileech
from pcileechfwgenerator.exceptions import ConfigurationError
from pcileechfwgenerator.telemetry import scrub_message
from tests.snapshot_helpers import offline_fixture

_real_mkdir = Path.mkdir
_real_stat = Path.stat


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


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    return home


def test_root_owned_capture_names_folder_and_fixes(tmp_path, monkeypatch):
    capture = tmp_path / "capture"
    capture.mkdir()
    _deny_mkdir(monkeypatch, capture / "output")
    _owned_by_root(monkeypatch, capture)

    with pytest.raises(ConfigurationError) as raised:
        pcileech.ensure_output_directory(SimpleNamespace(datastore=str(capture)))

    message = str(raised.value)
    assert raised.value.__cause__ is None
    assert str(capture / "output") in message
    assert f"{capture} is not writable by the current user" in message
    assert "owned by root, probably from an earlier sudo run" in message
    assert f"sudo chown -R $(id -u):$(id -g) {capture}" in message
    assert "run this build with sudo" in message
    assert "--output <directory>" in message


def test_existing_unwritable_output_is_refused(tmp_path, monkeypatch):
    output = tmp_path / "capture" / "output"
    output.mkdir(parents=True)
    monkeypatch.setattr(pcileech.os, "access", lambda path, mode: False)

    with pytest.raises(ConfigurationError) as raised:
        pcileech.ensure_output_directory(
            SimpleNamespace(datastore=str(tmp_path / "capture"))
        )

    message = str(raised.value)
    assert f"The build output directory {output} is not writable" in message
    # Owned by the test user, so no root hint and no sudo re-run advice.
    assert "owned by root" not in message
    assert "run this build with sudo" not in message
    assert f"sudo chown -R $(id -u):$(id -g) {output}" in message


def test_no_recursive_chown_for_a_folder_outside_datastore_and_home(
    tmp_path, monkeypatch
):
    system = tmp_path / "opt"
    system.mkdir()
    _deny_mkdir(monkeypatch, system / "fw")
    _owned_by_root(monkeypatch, system)
    args = SimpleNamespace(output=str(system / "fw"), datastore=str(tmp_path / "ds"))

    with pytest.raises(ConfigurationError) as raised:
        pcileech.ensure_output_directory(args)

    message = str(raised.value)
    assert "sudo chown" not in message
    assert "--output <directory>" in message


def test_running_as_root_gets_no_sudo_hint(tmp_path, monkeypatch):
    capture = tmp_path / "capture"
    capture.mkdir()
    _deny_mkdir(monkeypatch, capture / "output")
    _owned_by_root(monkeypatch, capture, euid=0)

    with pytest.raises(ConfigurationError) as raised:
        pcileech.ensure_output_directory(SimpleNamespace(datastore=str(capture)))

    assert "owned by root" not in str(raised.value)


def test_quotes_paths_with_spaces(tmp_path, monkeypatch):
    capture = tmp_path / "my capture"
    capture.mkdir()
    _deny_mkdir(monkeypatch, capture / "output")

    with pytest.raises(ConfigurationError) as raised:
        pcileech.ensure_output_directory(SimpleNamespace(datastore=str(capture)))

    assert f"sudo chown -R $(id -u):$(id -g) '{capture}'" in str(raised.value)


def test_offline_build_reports_actionable_error(tmp_path, monkeypatch):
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

    (error,) = reported.call_args.args
    assert isinstance(error, ConfigurationError)
    assert f"sudo chown -R $(id -u):$(id -g) {capture}" in str(error)
    # Telemetry keeps the advice but not the user's paths.
    scrubbed = scrub_message(str(error))
    assert str(capture) not in scrubbed
    assert "owned by root" in scrubbed


def test_vivado_stage_refuses_unwritable_output(tmp_path, monkeypatch):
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
