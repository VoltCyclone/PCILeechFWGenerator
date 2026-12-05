"""Locate the source checkout used to build a container image."""

import os
import re
import shutil
import subprocess  # nosec B404 - argv-only git call below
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
    "MANIFEST.in",
    "README.md",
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
        invalid_override + "The wheel does not bundle the container build context. "
        "Use '--container-mode local', or clone a source checkout with "
        "'git clone --recurse-submodules "
        "https://github.com/VoltCyclone/PCILeechFWGenerator' and run from the "
        "checkout or set PCILEECH_SOURCE_DIR to its path."
    )


BOARD_SUBMODULE = "lib/voltcyclone-fpga"
_COMMIT_SHA = re.compile(r"[0-9a-f]{40}")


def resolve_board_ref(context: Path) -> str | None:
    """Return the voltcyclone-fpga commit the checkout pins, or None.

    Reads the submodule gitlink (mode 160000) from the superproject's HEAD
    tree, so the answer is the pinned commit even when the submodule is
    uninitialized or checked out elsewhere. Returns None outside a git
    checkout (for example a GitHub ZIP download), when git is unavailable,
    or when lib/voltcyclone-fpga is a plain directory rather than a submodule.
    """
    git = shutil.which("git")
    if git is None:
        return None
    try:
        result = subprocess.run(  # nosec B603 - fixed argv, no shell
            [
                git,
                # A root shell on a user-owned checkout trips git's
                # dubious-ownership check. ls-tree only reads objects (no
                # hooks, no fsmonitor), so trusting this one path is safe.
                "-c",
                f"safe.directory={context}",
                "-C",
                str(context),
                "ls-tree",
                "HEAD",
                "--",
                f"./{BOARD_SUBMODULE}",
            ],
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    # "<mode> <type> <sha>\t<path>"; only a gitlink names a pinned commit.
    fields = result.stdout.split(None, 3)
    if len(fields) < 3 or fields[0] != "160000" or fields[1] != "commit":
        return None
    return fields[2] if _COMMIT_SHA.fullmatch(fields[2]) else None


MANUAL_BUILD_HINT = (
    "podman build --build-arg "
    "VOLTCYCLONE_FPGA_REF=$(git rev-parse HEAD:lib/voltcyclone-fpga) "
    "-t {img} -f Containerfile ."
)


def missing_board_ref_message(context: Path) -> str:
    """Explain why a checkout without a readable board pin can't be built."""
    return (
        f"Could not read the pinned {BOARD_SUBMODULE} commit from {context}. "
        "Container builds fetch board files at exactly that commit, so they "
        "need a git checkout: 'git clone --recurse-submodules "
        "https://github.com/VoltCyclone/PCILeechFWGenerator' "
        "(a ZIP download has no submodule pin)."
    )
