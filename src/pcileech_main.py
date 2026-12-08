#!/usr/bin/env python3
"""
CLI entry point module for packaging.

This module provides the main entry point for the installed pcileech package.
"""

from __future__ import annotations

import sys
from functools import cache
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import ModuleType


@cache
def _load_orchestrator() -> ModuleType:
    """Load the orchestrator bundled with this wheel or editable checkout."""
    # The wheel and source layouts both place pcileech.py next to the package
    # directory. Anchor loading to that path so the working directory and
    # Python's top-level module cache cannot substitute another orchestrator.
    path = Path(__file__).resolve().parent.parent / "pcileech.py"
    if path.is_symlink() or not path.is_file():
        raise ImportError("The bundled pcileech.py is missing or is a symlink")

    spec = spec_from_file_location(f"{__package__}._orchestrator", path)
    if spec is None or spec.loader is None:
        raise ImportError("Could not load the bundled pcileech.py")
    orchestrator = module_from_spec(spec)
    spec.loader.exec_module(orchestrator)
    return orchestrator


def main() -> int:
    """Main entry point for installed package.

    This delegates to the unified pcileech.py orchestrator which handles
    the 3-stage build flow: host collection -> container templating -> host Vivado.
    """
    try:
        return int(_load_orchestrator().main() or 0)
    except ImportError as e:
        print(
            f"Error: Could not import pcileech main function: {e}",
            file=sys.stderr,
        )
        print(
            "Please ensure the package is properly installed.",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
