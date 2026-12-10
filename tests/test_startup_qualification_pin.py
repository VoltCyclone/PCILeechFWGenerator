"""The startup qualification is bound to the board source the generator ships.

Stale pins pointing at an older board make every requester build of a
donor with ABCD ranges and Disable Supported fail read-back. A board
bump that changes a pinned file must fail here, not in a user's Vivado run.
"""

import hashlib
import subprocess
import sys

import pytest
from pcileechfwgenerator.device_clone.requester_tracking import (
    QUALIFIED_STARTUP_SOURCES,
    STARTUP_TARGETS,
)
from pcileechfwgenerator.file_management.board_discovery import get_board_config
from pcileechfwgenerator.file_management.repo_manager import RepoManager
from pcileechfwgenerator.vivado_handling.requester_plan import REQUESTER_SOURCE
from pcileechfwgenerator.vivado_handling.requester_qualification import (
    qualify_staged_startup,
)

BOARDS = sorted(QUALIFIED_STARTUP_SOURCES)


def _board_dir(board):
    try:
        return RepoManager.get_board_path(board, repo_root=RepoManager.ensure_repo())
    except Exception:  # pragma: no cover - submodule missing
        return None


pytestmark = pytest.mark.skipif(
    _board_dir(BOARDS[0]) is None, reason="needs voltcyclone-fpga"
)

PINS = [(board, name) for board in BOARDS for name in QUALIFIED_STARTUP_SOURCES[board]]


@pytest.mark.parametrize("board,name", PINS)
def test_pinned_source_matches_shipped_board(board, name):
    path = _board_dir(board) / "src" / name
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    assert (
        digest == QUALIFIED_STARTUP_SOURCES[board][name]
    ), f"{board} {name} changed: recheck the DRP startup wiring and re-pin"


@pytest.mark.parametrize("board", BOARDS)
def test_shipped_board_is_qualified(board, tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    names = {REQUESTER_SOURCE, *QUALIFIED_STARTUP_SOURCES[board]}
    for name in names:
        (src / name).write_bytes((_board_dir(board) / "src" / name).read_bytes())
    qualification = qualify_staged_startup(tmp_path, sources=names, board=board)
    assert qualification is not None
    assert qualification.board == board


@pytest.mark.parametrize("board", BOARDS)
def test_qualified_target_matches_board_config(board):
    """The guard's part must be the part the build selects, at Gen1."""
    config = get_board_config(board)
    assert config["fpga_part"] == STARTUP_TARGETS[board]["part"]
    assert config["pcie_link_speed"] == "2.5_GT/s"


def test_qualification_is_board_specific(tmp_path):
    """The 100T top does not qualify the 75T board, or the reverse."""
    src = tmp_path / "src"
    src.mkdir()
    names = {REQUESTER_SOURCE, *QUALIFIED_STARTUP_SOURCES["pcileech_100t484_x1"]}
    for name in names:
        path = _board_dir("pcileech_100t484_x1") / "src" / name
        (src / name).write_bytes(path.read_bytes())
    assert (
        qualify_staged_startup(tmp_path, sources=names, board="pcileech_75t484_x1")
        is None
    )


def test_75t_is_in_sync_with_100t():
    """The 75T board is a renamed copy of the 100T; its own check enforces it."""
    script = _board_dir("pcileech_75t484_x1") / "check_100t_sync.py"
    result = subprocess.run(
        [sys.executable, str(script)], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr
