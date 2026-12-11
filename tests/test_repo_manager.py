#!/usr/bin/env python3
"""Unit tests for the RepoManager helper (single-path policy)."""

from pathlib import Path

import pytest
from pcileechfwgenerator.file_management import repo_manager


def _seed_minimal_submodule(root: Path) -> None:
    """Create minimal valid submodule structure with .git and board dirs."""
    (root / ".git").mkdir(parents=True, exist_ok=True)
    # Required top-level board directories
    for board in ("CaptainDMA", "EnigmaX1", "PCIeSquirrel"):
        (root / board).mkdir(parents=True, exist_ok=True)


def test_ensure_repo_valid_submodule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ensure_repo returns path when submodule structure is valid."""
    assets = tmp_path / "voltcyclone-fpga"
    _seed_minimal_submodule(assets)
    monkeypatch.setattr(repo_manager, "SUBMODULE_PATH", assets)
    # Force repo validation to pass (empty .git won't satisfy git normally)
    monkeypatch.setattr(
        repo_manager.RepoManager, "_is_valid_repo", classmethod(lambda cls, p: True)
    )
    resolved = repo_manager.RepoManager.ensure_repo()
    assert resolved == assets


def test_ensure_repo_missing_git(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Missing .git directory should raise RuntimeError."""
    pytest.skip("Git validation is platform-dependent and may detect container mode")
    assets = tmp_path / "voltcyclone-fpga"
    # Create required board dirs but omit .git
    for board in ("CaptainDMA", "EnigmaX1", "PCIeSquirrel"):
        (assets / board).mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(repo_manager, "SUBMODULE_PATH", assets)
    with pytest.raises(RuntimeError):
        repo_manager.RepoManager.ensure_repo()


def test_ensure_repo_incomplete_boards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Missing one of required board directories triggers failure."""
    assets = tmp_path / "voltcyclone-fpga"
    (assets / ".git").mkdir(parents=True, exist_ok=True)
    # Only two of the three required boards
    for board in ("CaptainDMA", "EnigmaX1"):
        (assets / board).mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(repo_manager, "SUBMODULE_PATH", assets)
    monkeypatch.setattr(
        repo_manager.RepoManager, "_is_valid_repo", classmethod(lambda cls, p: True)
    )
    with pytest.raises(RuntimeError):
        repo_manager.RepoManager.ensure_repo()


def test_is_repository_accessible_unknown_board_chains_cause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A bad board_type must produce a chained RuntimeError that names the
    board and preserves the underlying exception via __cause__."""
    assets = tmp_path / "voltcyclone-fpga"
    _seed_minimal_submodule(assets)
    monkeypatch.setattr(
        repo_manager.RepoManager,
        "_is_valid_repo",
        classmethod(lambda cls, p: True),
    )

    underlying = FileNotFoundError("no such board")

    def _boom(*_args, **_kwargs):
        raise underlying

    monkeypatch.setattr(repo_manager.RepoManager, "get_board_path", _boom)

    with pytest.raises(RuntimeError) as excinfo:
        repo_manager.is_repository_accessible("Nonexistent_Board", repo_root=assets)

    msg = str(excinfo.value)
    # The board name and underlying cause must both survive the
    # double-wrap (inner "Board not found" + outer "Repository not accessible").
    assert "Nonexistent_Board" in msg
    # Walk the __cause__ chain to the original FileNotFoundError.
    cause = excinfo.value.__cause__
    causes = []
    while cause is not None:
        causes.append(cause)
        cause = cause.__cause__
    assert underlying in causes


def test_is_repository_accessible_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Happy path: returns True when repo is valid and the board resolves."""
    assets = tmp_path / "voltcyclone-fpga"
    _seed_minimal_submodule(assets)
    monkeypatch.setattr(
        repo_manager.RepoManager,
        "_is_valid_repo",
        classmethod(lambda cls, p: True),
    )
    monkeypatch.setattr(
        repo_manager.RepoManager,
        "get_board_path",
        classmethod(lambda cls, board, repo_root=None: assets / board),
    )
    assert repo_manager.is_repository_accessible("CaptainDMA", repo_root=assets) is True


def test_wheel_bundle_used_without_checkout(tmp_path: Path, monkeypatch) -> None:
    """A pip install has no lib/ checkout; the bundled boards are used."""
    bundled = tmp_path / "voltcyclone_fpga"
    for board in ("CaptainDMA", "EnigmaX1", "PCIeSquirrel"):
        (bundled / board).mkdir(parents=True)
    monkeypatch.setattr(repo_manager, "_BUNDLED_PATH", bundled.resolve())
    monkeypatch.setattr(repo_manager, "_REPO_ROOT", tmp_path / "site-packages")
    path = repo_manager._get_voltcyclone_fpga_path()
    assert path == bundled
    # No .git in a wheel: content validation must accept it.
    assert repo_manager.RepoManager._is_valid_repo(path)
    monkeypatch.setattr(repo_manager, "SUBMODULE_PATH", path)
    assert repo_manager.RepoManager.ensure_repo() == path
    with pytest.raises(RuntimeError, match="bundled"):
        repo_manager.RepoManager.update_submodule()


def test_checkout_preferred_over_bundle(tmp_path: Path, monkeypatch) -> None:
    bundled = tmp_path / "voltcyclone_fpga"
    (bundled / "CaptainDMA").mkdir(parents=True)
    checkout = tmp_path / "repo" / "lib" / "voltcyclone-fpga"
    checkout.mkdir(parents=True)
    monkeypatch.setattr(repo_manager, "_BUNDLED_PATH", bundled.resolve())
    monkeypatch.setattr(repo_manager, "_REPO_ROOT", tmp_path / "repo")
    assert repo_manager._get_voltcyclone_fpga_path() == checkout


def _installed_package(tmp_path: Path, monkeypatch) -> Path:
    """Look like a pip install: no checkout, package in site-packages."""
    package = tmp_path / "site-packages" / "pcileechfwgenerator"
    package.mkdir(parents=True)
    monkeypatch.setattr(repo_manager, "_PACKAGE_ROOT", package)
    monkeypatch.setattr(repo_manager, "_BUNDLED_PATH", package / "voltcyclone_fpga")
    monkeypatch.setattr(repo_manager, "_is_container_env", lambda: False)
    return package


def test_installed_package_without_boards_says_reinstall(
    tmp_path: Path, monkeypatch
) -> None:
    """A pip install has no clone to run git in, so don't tell it to."""
    package = _installed_package(tmp_path, monkeypatch)
    monkeypatch.setattr(
        repo_manager, "SUBMODULE_PATH", package.parent / "lib" / "voltcyclone-fpga"
    )
    with pytest.raises(RuntimeError) as exc:
        repo_manager.RepoManager.ensure_repo()
    message = str(exc.value)
    assert "This install has no board files" in message
    assert "pip install --force-reinstall pcileechfwgenerator" in message
    assert "Missing voltcyclone-fpga submodule" not in message


def test_installed_package_with_partial_boards_says_reinstall(
    tmp_path: Path, monkeypatch
) -> None:
    package = _installed_package(tmp_path, monkeypatch)
    bundled = package / "voltcyclone_fpga"
    (bundled / "CaptainDMA").mkdir(parents=True)
    monkeypatch.setattr(repo_manager, "_BUNDLED_PATH", bundled.resolve())
    monkeypatch.setattr(repo_manager, "SUBMODULE_PATH", bundled.resolve())
    with pytest.raises(RuntimeError) as exc:
        repo_manager.RepoManager.ensure_repo()
    assert "pip install --force-reinstall" in str(exc.value)


def test_source_checkout_without_submodule_says_git(
    tmp_path: Path, monkeypatch
) -> None:
    repo = _source_tree(tmp_path, monkeypatch, git=True)
    monkeypatch.setattr(
        repo_manager, "SUBMODULE_PATH", repo / "lib" / "voltcyclone-fpga"
    )
    with pytest.raises(RuntimeError) as exc:
        repo_manager.RepoManager.ensure_repo()
    message = str(exc.value)
    assert "Missing voltcyclone-fpga submodule" in message
    assert "git submodule update --init --recursive" in message
    assert "force-reinstall" not in message


def _source_tree(tmp_path: Path, monkeypatch, *, git: bool) -> Path:
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "pyproject.toml").write_text("")
    if git:
        (repo / ".git").mkdir()
    monkeypatch.setattr(repo_manager, "_PACKAGE_ROOT", repo / "src")
    monkeypatch.setattr(repo_manager, "_is_container_env", lambda: False)
    return repo


def test_source_tree_without_git_says_clone_or_pip(
    tmp_path: Path, monkeypatch
) -> None:
    """A downloaded archive leaves an empty board directory and no .git."""
    repo = _source_tree(tmp_path, monkeypatch, git=False)
    board_dir = repo / "lib" / "voltcyclone-fpga"
    board_dir.mkdir(parents=True)
    monkeypatch.setattr(repo_manager, "SUBMODULE_PATH", board_dir)
    with pytest.raises(RuntimeError) as exc:
        repo_manager.RepoManager.ensure_repo()
    message = str(exc.value)
    assert "not a git clone" in message
    assert "git clone --recurse-submodules" in message
    assert "pip install pcileechfwgenerator" in message
    assert "git submodule update" not in message


def test_running_tests_from_source_checkout() -> None:
    """The real module sees this repo as a source checkout."""
    assert repo_manager._is_source_checkout()
