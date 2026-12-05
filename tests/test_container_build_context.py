"""Regression tests for building container images from a source checkout."""

import shutil
import subprocess
from types import SimpleNamespace
from unittest.mock import ANY, Mock

import pytest
from pcileechfwgenerator.cli import container
from pcileechfwgenerator.exceptions import ConfigurationError
from pcileechfwgenerator.utils import container_context

import pcileech

PIN = "0123456789abcdef0123456789abcdef01234567"


def make_checkout(path):
    for name in container_context._CONTEXT_DIRS:
        (path / name).mkdir(parents=True)
    for name in container_context._CONTEXT_FILES:
        (path / name).touch()
    for name in container_context._CONTEXT_SOURCE_FILES:
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).touch()
    return path


@pytest.fixture
def wheel_install(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PCILEECH_SOURCE_DIR", raising=False)
    monkeypatch.setattr(
        container_context,
        "find_spec",
        lambda _: SimpleNamespace(origin=str(tmp_path / "site-packages/pcileech.py")),
    )


def test_context_resolution_order(monkeypatch, tmp_path, wheel_install):
    cwd = make_checkout(tmp_path / "cwd")
    entry_point = make_checkout(tmp_path / "entry-point")
    override = make_checkout(tmp_path / "override")
    monkeypatch.chdir(cwd)
    monkeypatch.setattr(
        container_context,
        "find_spec",
        lambda _: SimpleNamespace(origin=str(entry_point / "pcileech.py")),
    )

    monkeypatch.setenv("PCILEECH_SOURCE_DIR", "../override")
    assert container_context.find_container_build_context() == override
    monkeypatch.delenv("PCILEECH_SOURCE_DIR")
    assert container_context.find_container_build_context() == entry_point
    (entry_point / "requirements.txt").unlink()
    assert container_context.find_container_build_context() == cwd


def test_invalid_override(monkeypatch, tmp_path, wheel_install):
    override = tmp_path / "incomplete"
    override.mkdir()
    (override / "Containerfile").touch()
    monkeypatch.setenv("PCILEECH_SOURCE_DIR", str(override))

    assert container_context.find_container_build_context() is None
    run = Mock()
    monkeypatch.setattr(container, "subprocess", SimpleNamespace(run=run))
    with pytest.raises(ConfigurationError, match="PCILEECH_SOURCE_DIR is set"):
        container.build_image("pcileech-fwgen", "latest")
    run.assert_not_called()

    # An explicit override is authoritative: a usable checkout elsewhere must
    # not silently replace the tree the user pointed at.
    monkeypatch.chdir(make_checkout(tmp_path / "checkout"))
    assert container_context.find_container_build_context() is None


def test_partial_copy_is_not_a_context(tmp_path, wheel_install):
    partial = make_checkout(tmp_path / "partial")
    (partial / "configs").rmdir()

    assert not container_context._is_build_context(partial)


def test_empty_src_is_not_a_context(tmp_path, wheel_install):
    # The Containerfile COPYs src/cli/vfio_constants.py by name.
    checkout = make_checkout(tmp_path / "empty-src")
    (checkout / "src/cli/vfio_constants.py").unlink()

    assert not container_context._is_build_context(checkout)


def test_rebuild_keeps_existing_image_without_checkout(monkeypatch, wheel_install):
    run = Mock()
    monkeypatch.setattr(container, "check_podman_available", lambda: True)
    monkeypatch.setattr(container, "require_podman", lambda: None)
    monkeypatch.setattr(container, "image_exists", lambda _: True)
    monkeypatch.setattr(container, "subprocess", SimpleNamespace(run=run))
    cfg = SimpleNamespace(resolve_image_parts=lambda: ("pcileech-fwgen", "latest"))

    with (
        pytest.warns(DeprecationWarning),
        pytest.raises(ConfigurationError, match="source checkout"),
    ):
        container.run_build(cfg)
    # No `podman rmi`: the working image survives a rebuild that can't happen.
    run.assert_not_called()


def test_explicit_container_requires_checkout(monkeypatch, tmp_path, wheel_install):
    monkeypatch.setattr(pcileech, "_detect_container_runtime", lambda: "podman")
    monkeypatch.setattr(pcileech, "build_output_directory", lambda _: tmp_path / "out")
    run = Mock()
    log_error = Mock()
    monkeypatch.setattr(pcileech, "_run_in_container", run)
    monkeypatch.setattr(pcileech, "log_error_safe", log_error)

    assert (
        pcileech.run_container_templating(SimpleNamespace(container_mode="container"))
        == 1
    )
    run.assert_not_called()
    message = log_error.call_args.args[1]
    assert "The wheel does not bundle the container build context." in message
    assert "git clone --recurse-submodules" in message
    assert "run from the checkout or set PCILEECH_SOURCE_DIR to its path" in message
    assert "--container-mode local" in message


def test_auto_mode_falls_back_to_local(monkeypatch, tmp_path, wheel_install):
    monkeypatch.setattr(pcileech, "_detect_container_runtime", lambda: "podman")
    monkeypatch.setattr(pcileech, "build_output_directory", lambda _: tmp_path / "out")
    choose_mode = Mock()
    run_local = Mock(return_value=0)
    log_info = Mock()
    monkeypatch.setattr(pcileech, "_choose_container_mode", choose_mode)
    monkeypatch.setattr(pcileech, "run_local_templating", run_local)
    monkeypatch.setattr(pcileech, "log_info_safe", log_info)
    args = SimpleNamespace(container_mode="auto")

    assert pcileech.run_container_templating(args) == 0
    choose_mode.assert_not_called()
    run_local.assert_called_once_with(args)
    log_info.assert_any_call(
        ANY,
        "Auto mode is falling back to local mode because no usable "
        "container build context (git checkout with a pinned "
        "voltcyclone-fpga submodule) was found.",
        prefix="BUILD",
    )


def test_auto_mode_without_pin_falls_back_to_local(monkeypatch, tmp_path):
    checkout = make_checkout(tmp_path / "zip download")
    monkeypatch.setattr(pcileech, "_detect_container_runtime", lambda: "podman")
    monkeypatch.setattr(pcileech, "build_output_directory", lambda _: tmp_path / "out")
    monkeypatch.setattr(
        container_context, "find_container_build_context", lambda: checkout
    )
    monkeypatch.setattr(container_context, "resolve_board_ref", lambda _ctx: None)
    choose_mode = Mock()
    run_local = Mock(return_value=0)
    monkeypatch.setattr(pcileech, "_choose_container_mode", choose_mode)
    monkeypatch.setattr(pcileech, "run_local_templating", run_local)
    args = SimpleNamespace(container_mode="auto")

    assert pcileech.run_container_templating(args) == 0
    choose_mode.assert_not_called()
    run_local.assert_called_once_with(args)


def test_run_build_without_pin_keeps_existing_image(monkeypatch, tmp_path):
    checkout = make_checkout(tmp_path / "zip download")
    run = Mock()
    monkeypatch.setattr(container, "check_podman_available", lambda: True)
    monkeypatch.setattr(container, "require_podman", lambda: None)
    monkeypatch.setattr(container, "image_exists", lambda _: True)
    monkeypatch.setattr(container, "find_container_build_context", lambda: checkout)
    monkeypatch.setattr(container, "resolve_board_ref", lambda _ctx: None)
    monkeypatch.setattr(container, "subprocess", SimpleNamespace(run=run))
    cfg = SimpleNamespace(resolve_image_parts=lambda: ("pcileech-fwgen", "latest"))

    with (
        pytest.warns(DeprecationWarning),
        pytest.raises(ConfigurationError, match="ZIP download"),
    ):
        container.run_build(cfg)
    run.assert_not_called()


def test_ensure_container_image_refuses_without_pin(monkeypatch, tmp_path):
    checkout = make_checkout(tmp_path / "zip download")
    monkeypatch.setattr(
        container_context, "find_container_build_context", lambda: checkout
    )
    monkeypatch.setattr(container_context, "resolve_board_ref", lambda _ctx: None)
    run = Mock()
    monkeypatch.setattr(pcileech, "subprocess", SimpleNamespace(run=run))

    assert not pcileech._ensure_container_image("podman", Mock())
    run.assert_not_called()


def test_ensure_container_image_uses_checkout(monkeypatch, tmp_path, wheel_install):
    checkout = make_checkout(tmp_path / "source checkout")
    monkeypatch.setenv("PCILEECH_SOURCE_DIR", str(checkout))
    run = Mock(return_value=SimpleNamespace(returncode=0))
    monkeypatch.setattr(pcileech, "subprocess", SimpleNamespace(run=run))
    monkeypatch.setattr(container_context, "resolve_board_ref", lambda _ctx: PIN)

    assert pcileech._ensure_container_image("docker", Mock())
    run.assert_called_once_with(
        [
            "docker",
            "build",
            "--no-cache",
            "-t",
            "pcileech-fwgen",
            "-f",
            str(checkout / "Containerfile"),
            "--build-arg",
            f"VOLTCYCLONE_FPGA_REF={PIN}",
            str(checkout),
        ],
        cwd=checkout,
    )


def _git(cwd, *args):
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
    )


@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
def test_resolve_board_ref_reads_submodule_pin(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    # Record a gitlink without needing a real submodule remote.
    _git(
        repo,
        "update-index",
        "--add",
        "--cacheinfo",
        f"160000,{PIN},{container_context.BOARD_SUBMODULE}",
    )
    _git(repo, "commit", "-q", "-m", "pin")

    assert container_context.resolve_board_ref(repo) == PIN


@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
def test_resolve_board_ref_ignores_vendored_directory(tmp_path):
    """A plain directory yields a tree SHA from HEAD:path; that's not a pin."""
    repo = tmp_path / "repo"
    boards = repo / container_context.BOARD_SUBMODULE
    boards.mkdir(parents=True)
    (boards / "board.xdc").write_text("# constraints\n")
    _git(repo, "init", "-q")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "vendored")

    assert container_context.resolve_board_ref(repo) is None


def test_resolve_board_ref_outside_git(tmp_path):
    assert container_context.resolve_board_ref(tmp_path) is None


def test_build_image_refuses_checkout_without_pin(monkeypatch, tmp_path):
    checkout = make_checkout(tmp_path / "zip download")
    monkeypatch.setattr(container, "find_container_build_context", lambda: checkout)
    monkeypatch.setattr(container, "resolve_board_ref", lambda _ctx: None)
    run = Mock()
    monkeypatch.setattr(container, "subprocess", SimpleNamespace(run=run))

    with pytest.raises(ConfigurationError, match="ZIP download"):
        container.build_image("pcileech-fwgen", "latest")
    run.assert_not_called()
