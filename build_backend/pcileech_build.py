"""Build backend: setuptools, plus a check that the board files are present.

The board files come from the lib/voltcyclone-fpga git submodule. A clone
made without --recurse-submodules leaves that directory empty, and setuptools
would quietly build a package with no boards in it; the install then fails at
run time. Refuse to build instead, and say how to fix it.
"""

from pathlib import Path

from setuptools import build_meta as _setuptools
from setuptools.build_meta import *  # noqa: F401,F403 - re-export the other hooks

BOARD_TREE = Path("lib") / "voltcyclone-fpga"
REQUIRED_BOARD_DIRS = ("CaptainDMA", "EnigmaX1", "PCIeSquirrel")


def require_boards(tree: Path = BOARD_TREE) -> None:
    """Stop the build when the board tree lacks a required board directory."""
    missing = [name for name in REQUIRED_BOARD_DIRS if not (tree / name).is_dir()]
    if missing:
        raise SystemExit(
            f"error: {tree} has no board files (missing: {', '.join(missing)}).\n"
            "They come from a git submodule. In your clone, run\n"
            "  git submodule update --init --recursive\n"
            "and install again, or install the released package instead:\n"
            "  pip install pcileechfwgenerator"
        )


def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
    require_boards()
    return _setuptools.build_wheel(
        wheel_directory, config_settings, metadata_directory
    )


def build_sdist(sdist_directory, config_settings=None):
    require_boards()
    return _setuptools.build_sdist(sdist_directory, config_settings)


def build_editable(wheel_directory, config_settings=None, metadata_directory=None):
    require_boards()
    return _setuptools.build_editable(
        wheel_directory, config_settings, metadata_directory
    )
