"""Check the installed launcher and its bundled orchestrator."""

import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import pytest
from pcileechfwgenerator import pcileech_main


@pytest.mark.parametrize(("value", "exit_code"), [(0, 0), (1, 1), (None, 0), (42, 42)])
def test_main_delegates_and_preserves_exit_code(monkeypatch, value, exit_code):
    orchestrator_main = Mock(return_value=value)
    monkeypatch.setattr(
        pcileech_main,
        "_load_orchestrator",
        lambda: SimpleNamespace(main=orchestrator_main),
    )

    assert pcileech_main.main() == exit_code
    orchestrator_main.assert_called_once_with()


def test_main_handles_missing_bundled_orchestrator(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(pcileech_main, "__file__", tmp_path / "src/pcileech_main.py")
    monkeypatch.setattr(
        pcileech_main,
        "_load_orchestrator",
        pcileech_main._load_orchestrator.__wrapped__,
    )

    assert pcileech_main.main() == 1
    assert "The bundled pcileech.py is missing" in capsys.readouterr().err


def test_load_orchestrator_uses_bundled_file(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    unrelated_module = ModuleType("pcileech")
    monkeypatch.setitem(sys.modules, "pcileech", unrelated_module)
    original_path = sys.path.copy()

    orchestrator = pcileech_main._load_orchestrator.__wrapped__()

    bundled_file = Path(pcileech_main.__file__).resolve().parent.parent / "pcileech.py"
    assert Path(orchestrator.__file__).samefile(bundled_file)
    assert sys.modules["pcileech"] is unrelated_module
    assert sys.path == original_path


def test_load_orchestrator_rejects_symlink(monkeypatch, tmp_path):
    checkout = tmp_path / "checkout"
    package = checkout / "src"
    package.mkdir(parents=True)
    sibling = tmp_path / "other.py"
    sibling.touch()
    (checkout / "pcileech.py").symlink_to(sibling)
    monkeypatch.setattr(pcileech_main, "__file__", package / "pcileech_main.py")

    with pytest.raises(ImportError, match="is a symlink"):
        pcileech_main._load_orchestrator.__wrapped__()
