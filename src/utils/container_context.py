"""Locate the source checkout used to build a container image."""

import os
from importlib.util import find_spec
from pathlib import Path

# Everything the Containerfile COPYs from the build context. A directory
# missing any of these fails mid-build, so it must not count as a context.
_CONTEXT_DIRS = ("src", "configs")
_CONTEXT_FILES = (
    "Containerfile",
    "pcileech.py",
    "requirements.txt",
    "requirements-tui.txt",
    "pyproject.toml",
    "setup.cfg",
    "vfio_helper.c",
    "patch_vfio_constants.py",
    "build_vfio_constants.sh",
    "entrypoint.sh",
)


# Copied individually by the Containerfile's build stage, so an empty or
# partial src/ fails the build even though the directory exists.
_CONTEXT_SOURCE_FILES = ("src/cli/vfio_constants.py",)


def _is_build_context(path: Path) -> bool:
    return (
        all((path / name).is_dir() for name in _CONTEXT_DIRS)
        and all((path / name).is_file() for name in _CONTEXT_FILES)
        and all((path / name).is_file() for name in _CONTEXT_SOURCE_FILES)
    )


def find_container_build_context() -> Path | None:
    """Find a checkout via the environment, entry point, or working directory.

    An explicit PCILEECH_SOURCE_DIR is authoritative: if it is not a usable
    checkout the result is None, never a different tree the user didn't ask for.
    """
    source_dir = os.environ.get("PCILEECH_SOURCE_DIR")
    if source_dir:
        try:
            override = Path(source_dir).expanduser().resolve()
        except (OSError, RuntimeError):
            return None
        return override if _is_build_context(override) else None

    entry_point = find_spec("pcileech")
    if entry_point is not None and entry_point.origin:
        checkout = Path(entry_point.origin).resolve().parent
        if _is_build_context(checkout):
            return checkout

    cwd = Path.cwd()
    return cwd if _is_build_context(cwd) else None


def missing_container_build_context_message() -> str:
    """Explain how to proceed after context resolution fails."""
    invalid_override = (
        "PCILEECH_SOURCE_DIR is set but does not point to a valid source checkout. "
        if "PCILEECH_SOURCE_DIR" in os.environ
        else ""
    )
    return (
        invalid_override
        + "The wheel does not bundle the container build context. "
        "Use '--container-mode local', or clone a source checkout with "
        "'git clone --recurse-submodules "
        "https://github.com/VoltCyclone/PCILeechFWGenerator' and run from the "
        "checkout or set PCILEECH_SOURCE_DIR to its path."
    )
