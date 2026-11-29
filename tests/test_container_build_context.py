"""Regression tests for building container images from a source checkout."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from pcileechfwgenerator.cli import container
from pcileechfwgenerator.exceptions import ConfigurationError
from pcileechfwgenerator.utils import container_context

import pcileech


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
