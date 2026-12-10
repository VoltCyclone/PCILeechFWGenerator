"""The build backend refuses to package an empty board submodule."""

import importlib.util
from pathlib import Path

import pytest

_BACKEND = Path(__file__).resolve().parents[1] / "build_backend" / "pcileech_build.py"


def _load_backend():
    spec = importlib.util.spec_from_file_location("pcileech_build", _BACKEND)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


backend = _load_backend()


def _boards(root: Path) -> Path:
    tree = root / "lib" / "voltcyclone-fpga"
    for name in backend.REQUIRED_BOARD_DIRS:
        (tree / name).mkdir(parents=True)
    return tree


def test_empty_submodule_stops_the_build(tmp_path: Path) -> None:
    tree = tmp_path / "lib" / "voltcyclone-fpga"
    tree.mkdir(parents=True)  # what a clone without --recurse-submodules leaves
    with pytest.raises(SystemExit) as exc:
        backend.require_boards(tree)
    message = str(exc.value)
    assert "git submodule update --init --recursive" in message
    assert "CaptainDMA" in message


def test_populated_submodule_passes(tmp_path: Path) -> None:
    backend.require_boards(_boards(tmp_path))


@pytest.mark.parametrize("hook", ["build_wheel", "build_sdist", "build_editable"])
def test_every_build_hook_checks_before_setuptools(
    hook: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    called = []
    monkeypatch.setattr(
        backend._setuptools, hook, lambda *a, **k: called.append(hook) or "out"
    )
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit):
        getattr(backend, hook)(str(tmp_path))
    assert called == []

    _boards(tmp_path)
    assert getattr(backend, hook)(str(tmp_path)) == "out"
    assert called == [hook]


def test_pyproject_uses_this_backend() -> None:
    pyproject = (_BACKEND.parents[1] / "pyproject.toml").read_text()
    assert 'build-backend = "pcileech_build"' in pyproject
    assert 'backend-path = ["build_backend"]' in pyproject
