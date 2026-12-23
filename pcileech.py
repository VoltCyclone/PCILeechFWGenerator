#!/usr/bin/env python3
"""
PCILeech Firmware Generator - Unified Entry Point

This is the single entry point for all PCILeech functionality with automatic
dependency checking and installation.
"""

import argparse
import codecs
import errno
import importlib
import logging
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import NoReturn, Optional

project_root = Path(__file__).resolve().parent


def _bootstrap_pcileechfwgenerator() -> None:
    """Make ``from pcileechfwgenerator.x import y`` resolve to ``src/x``.

    The package layout in ``pyproject.toml`` maps ``pcileechfwgenerator`` to
    ``src/``, which only works when this project has been pip-installed. When
    ``pcileech.py`` is run directly from a source checkout (or imported from
    ``cli.py``) we synthesize the namespace mapping so the rest of the file's
    ``from pcileechfwgenerator.*`` imports resolve.

    Idempotent: safe to call multiple times. When the package is already
    importable (installed via pip or already cached in ``sys.modules``) the
    function is a no-op and does not mutate ``sys.path`` — that avoids
    accidentally shadowing other modules in the user's environment.
    """
    if "pcileechfwgenerator" in sys.modules:
        return

    import importlib.util

    if importlib.util.find_spec("pcileechfwgenerator") is not None:
        # Package is installed (editable or regular); nothing to do.
        return

    src_path = project_root / "src"
    if not src_path.exists():
        return

    # Source checkout without a pip install: extend sys.path and synthesize
    # the namespace mapping.
    for p in (str(project_root), str(src_path)):
        if p not in sys.path:
            sys.path.insert(0, p)

    import types

    pkg = types.ModuleType("pcileechfwgenerator")
    pkg.__path__ = [str(src_path)]
    pkg.__file__ = str(src_path / "__init__.py")
    sys.modules["pcileechfwgenerator"] = pkg


# Run bootstrap at import time so subsequent ``from pcileechfwgenerator.*``
# imports in this file resolve correctly. The function itself is idempotent
# and is also called from ``main()`` for callers who import this module
# without triggering top-level statements (rare, but defensive).
_bootstrap_pcileechfwgenerator()


def get_version():
    """Get the current version from the centralized version resolver."""
    try:
        from pcileechfwgenerator.utils.version_resolver import get_version_info

        version_info = get_version_info()
        title = version_info.get("title", "PCILeech Firmware Generator")
        version = version_info.get("version", "unknown")
        return f"{title} v{version}"
    except (ImportError, AttributeError, KeyError):
        return "PCILeech Firmware Generator (version unknown)"


class RequirementsError(Exception):
    """Raised when requirements cannot be satisfied."""

    pass


def _is_interactive_stdin() -> bool:
    """Check if stdin is interactive (safe for all environments)."""
    try:
        return sys.stdin.isatty()
    except (AttributeError, OSError, ValueError):
        return False


def check_and_install_requirements():
    """Check if all requirements are installed and optionally install them."""
    requirements_file = project_root / "requirements.txt"

    if not requirements_file.exists():
        print("Warning: requirements.txt not found")
        return True

    # Parse requirements.txt
    missing_packages = []
    with open(requirements_file, "r") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue

            # Handle different requirement formats
            package_name = (
                line.split("==")[0]
                .split(">=")[0]
                .split("<=")[0]
                .split("~=")[0]
                .split("!=")[0]
            )
            package_name = package_name.strip()

            # Skip git+https and other URL-based requirements for now
            if package_name.startswith(("git+", "http://", "https://", "-e")):
                continue

            # Check if package is importable
            if not is_package_available(package_name):
                missing_packages.append(line.strip())

    if not missing_packages:
        return True

    print("\nMissing required packages:")
    for pkg in missing_packages:
        print(f"  • {pkg}")

    # Ask user if they want to install
    if os.getenv("PCILEECH_AUTO_INSTALL") == "1":
        install = True
    else:
        print("\nInstallation options:")
        print("  1. Auto-install missing packages (requires pip)")
        print("  2. Exit and install manually")
        print("  3. Continue anyway (may cause errors)")

        if not _is_interactive_stdin():
            print(
                "\nError: Non-interactive environment detected.\n"
                "Set PCILEECH_AUTO_INSTALL=1 to auto-install or run in an interactive terminal."
            )
            sys.exit(1)

        choice = input("\nChoice [1/2/3]: ").strip()
        install = choice == "1"

        if choice == "2":
            print(f"\nTo install manually:\n  pip install -r {requirements_file}")
            print("\nTip: Set PCILEECH_AUTO_INSTALL=1 to auto-install next time")
            sys.exit(1)
        elif choice == "3":
            print("Warning: Continuing without installing dependencies")
            return False

    if install:
        return install_requirements(requirements_file)

    return False


def is_package_available(package_name):
    """Check if a package is available for import."""
    if not package_name:
        return False

    # Handle package name mappings (PyPI name vs import name)
    import_mappings = {
        "pyyaml": "yaml",
        "pillow": "PIL",
        "beautifulsoup4": "bs4",
        "python-dateutil": "dateutil",
        "msgpack": "msgpack",
        "protobuf": "google.protobuf",
        "pycryptodome": "Crypto",
        "pyserial": "serial",
        "python-magic": "magic",
        "opencv-python": "cv2",
        "scikit-learn": "sklearn",
        "matplotlib": "matplotlib",  # not matplotlib.pyplot to avoid backend init
    }

    import_name = import_mappings.get(package_name.lower(), package_name)
    if not import_name:
        return False

    try:
        importlib.import_module(import_name)
        return True
    except (ImportError, ModuleNotFoundError, ValueError):
        # Try alternative import patterns
        alternatives = [
            package_name.replace("-", "_"),
            package_name.replace("_", "-"),
            package_name.lower(),
        ]

        for alt_name in alternatives:
            try:
                importlib.import_module(alt_name)
                return True
            except (ImportError, ModuleNotFoundError, ValueError):
                continue

        return False


def install_requirements(requirements_file):
    """Install requirements using pip."""
    print(f"\nInstalling requirements from {requirements_file}...")

    try:
        # Use current Python interpreter to ensure we install to the right environment
        cmd = [sys.executable, "-m", "pip", "install", "-r", str(requirements_file)]

        # Check if we're in a virtual environment
        in_venv = hasattr(sys, "real_prefix") or (
            hasattr(sys, "base_prefix") and sys.base_prefix != sys.prefix
        )

        if in_venv:
            print("Detected virtual environment")
        else:
            print(
                "Warning: Installing to system Python (consider using a virtual environment)\n"
                "Note: Python 3.12+/Debian 12+ may show 'externally-managed-environment' errors.\n"
                "See site/docs/installation-python312.md for details."
            )

            # Ask for confirmation for system-wide install
            if os.getenv("PCILEECH_AUTO_INSTALL") != "1":
                if not _is_interactive_stdin():
                    print(
                        "Non-interactive shell; refusing to install to system Python."
                    )
                    return False
                confirm = (
                    input("\nInstall to system Python anyway? [y/N]: ").strip().lower()
                )
                if confirm not in ("y", "yes"):
                    print(
                        "\nAborted. Recommended setup:\n"
                        f"  python3 -m venv ~/.pcileech-venv\n"
                        f"  source ~/.pcileech-venv/bin/activate\n"
                        f"  pip install -r {requirements_file}\n"
                        f"  sudo ~/.pcileech-venv/bin/python3 {sys.argv[0]} {' '.join(sys.argv[1:])}"
                    )
                    sys.exit(1)

            # Try --user flag, but catch externally-managed-environment errors
            cmd.append("--user")

        # Run pip install
        result = subprocess.run(cmd, capture_output=True, text=True, check=False)

        if result.returncode == 0:
            print("Requirements installed successfully")
            return True
        # no-dd-sa:python-best-practices/if-return-no-else
        else:
            print("Failed to install requirements:")
            if result.stderr:
                print(f"  {result.stderr}")

            # Check for externally-managed-environment error
            if "externally-managed-environment" in result.stderr:
                print(
                    "\nPython 3.12+ / Debian 12+ detected with PEP 668 protection.\n\n"
                    "Solution 1 (Recommended): Use a virtual environment\n"
                    f"  python3 -m venv ~/.pcileech-venv\n"
                    f"  source ~/.pcileech-venv/bin/activate\n"
                    f"  pip install -r {requirements_file}\n"
                    f"  sudo ~/.pcileech-venv/bin/python3 {sys.argv[0]} {' '.join(sys.argv[1:])}\n\n"
                    "Solution 2: Use pipx\n"
                    f"  pipx install pcileechfwgenerator[tui]\n"
                    f"  sudo $(which pcileech) tui\n\n"
                    "Solution 3: Override (not recommended)\n"
                    f"  pip install --break-system-packages -r {requirements_file}\n\n"
                    "See: site/docs/installation-python312.md for detailed instructions"
                )
            else:
                print(
                    f"\nTry installing manually:\n  pip install -r {requirements_file}"
                )

            return False

    except FileNotFoundError:
        print("Error: pip not found. Please install pip first.")
        return False
    except subprocess.SubprocessError as e:
        print(f"Error during installation process: {e}")
        return False
    except (OSError, PermissionError) as e:
        print(f"Error: Cannot write to installation directory: {e}")
        return False
    except Exception as e:
        print(f"Unexpected error installing requirements: {e}")
        return False


def check_critical_imports():
    """Check for imports that are absolutely required for basic functionality.

    Only checks TUI dependencies if the 'tui' command is being used.
    """
    # Check if user is trying to run TUI command
    is_tui_command = len(sys.argv) > 1 and sys.argv[1] == "tui"

    critical_packages = {
        "psutil": "System information (install with: pip install psutil)",
    }

    # Only require textual/rich for TUI command
    if is_tui_command:
        critical_packages["textual"] = (
            "TUI functionality (install with: pip install textual)"
        )
        critical_packages["rich"] = "Rich text display (install with: pip install rich)"

    missing_critical = []

    for package, description in critical_packages.items():
        if not is_package_available(package):
            missing_critical.append((package, description))

    return missing_critical


def safe_import_with_fallback(module_name, fallback_msg=None):
    """Safely import a module with a helpful error message."""
    try:
        return importlib.import_module(module_name)
    except (ImportError, ModuleNotFoundError) as e:
        if fallback_msg:
            print(f"Error: {fallback_msg}")
        else:
            print(
                f"Error: Required module '{module_name}' not available\n"
                f"  Install with: pip install {module_name}"
            )
        raise RequirementsError(f"Missing required module: {module_name}") from e


# Early requirements check before any other imports
if __name__ == "__main__":
    pass  # Requirements check moved to main() after argparse


# Import our custom utilities (after requirements check)
try:
    from pcileechfwgenerator.log_config import get_logger, setup_logging
    from pcileechfwgenerator.string_utils import (
        log_debug_safe,
        log_error_safe,
        log_info_safe,
        log_warning_safe,
        safe_format,
    )
    from pcileechfwgenerator.utils.platform_support import (
        unsupported_platform_message,
    )
    from pcileechfwgenerator.utils.validation_constants import KNOWN_DEVICE_TYPES
except (ImportError, ModuleNotFoundError) as e:
    print(
        f"Error: Failed to import PCILeech modules: {e}\n"
        "Make sure you're running from the PCILeech project directory"
    )
    sys.exit(1)


def get_available_boards():
    """Get list of available board configurations."""
    try:
        from pcileechfwgenerator.device_clone.board_config import list_supported_boards

        boards = list_supported_boards()
        return sorted(boards) if boards else get_fallback_boards()
    except (ImportError, AttributeError, ValueError):
        return get_fallback_boards()


def get_fallback_boards():
    """Get fallback board list when discovery fails."""
    from pcileechfwgenerator.device_clone.constants import BOARD_FALLBACKS

    return sorted(list(BOARD_FALLBACKS))


def check_sudo():
    """Check if running as root and warn if not."""
    logger = get_logger(__name__)
    if not hasattr(os, "geteuid"):
        # Non-POSIX system (e.g., Windows)
        log_warning_safe(
            logger, "Non-POSIX OS detected; root check skipped", prefix="SUDO"
        )
        return False
    if os.geteuid() != 0:
        log_warning_safe(
            logger,
            "Root privileges required for hardware access. Please run with sudo or as root user.",
            prefix="SUDO",
        )
        return False
    return True


def check_vfio_requirements():
    """Check if VFIO modules are loaded and rebuild constants."""
    logger = get_logger(__name__)
    try:
        # Check if VFIO modules are loaded
        with open("/proc/modules", "r") as f:
            modules = f.read()
            if "vfio " not in modules or "vfio_pci " not in modules:
                log_warning_safe(
                    logger,
                    "VFIO modules not loaded. Run: sudo modprobe vfio vfio-pci",
                    prefix="VFIO",
                )
                return False
    except (FileNotFoundError, PermissionError, OSError):
        # /proc/modules not available or inaccessible, skip check
        pass

    # Always rebuild VFIO constants to ensure they match the current kernel
    log_info_safe(
        logger, "Rebuilding VFIO constants for current kernel...", prefix="VFIO"
    )
    if not rebuild_vfio_constants():
        log_warning_safe(
            logger,
            "VFIO constants rebuild failed - may cause ioctl errors",
            prefix="VFIO",
        )

    return True


def rebuild_vfio_constants():
    """Rebuild VFIO constants using the build script."""
    logger = get_logger(__name__)
    script = project_root / "build_vfio_constants.sh"

    if not script.exists():
        log_warning_safe(
            logger,
            safe_format("VFIO constants script missing: {script}", script=script),
            prefix="VFIO",
        )
        return False

    if not os.access(script, os.X_OK):
        log_warning_safe(
            logger,
            safe_format(
                "VFIO constants script not executable: {script}", script=script
            ),
            prefix="VFIO",
        )
        return False

    try:
        result = subprocess.run(
            [str(script)],
            capture_output=True,
            text=True,
            cwd=project_root,
            timeout=60,
        )

        if result.returncode == 0:
            log_info_safe(logger, "VFIO constants rebuilt successfully", prefix="VFIO")
            return True
        else:
            error_detail = (result.stderr or result.stdout or "").strip()
            if not error_detail:
                error_detail = safe_format(
                    "script exited with code {code} (no output captured - "
                    "ensure gcc and linux-headers are installed)",
                    code=result.returncode,
                )
            log_warning_safe(
                logger,
                safe_format(
                    "VFIO constants rebuild failed: {error}", error=error_detail
                ),
                prefix="VFIO",
            )
            return False

    except subprocess.TimeoutExpired:
        log_warning_safe(logger, "VFIO constants rebuild timed out", prefix="VFIO")
        return False
    except subprocess.SubprocessError as e:
        log_warning_safe(
            logger,
            safe_format("VFIO constants rebuild failed: {error}", error=str(e)),
            prefix="VFIO",
        )
        return False
    except (OSError, PermissionError) as e:
        log_warning_safe(
            logger,
            safe_format("VFIO constants script execution error: {error}", error=str(e)),
            prefix="VFIO",
        )
        return False


def vivado_job_count(value: str) -> int:
    """Parse a positive Vivado launch_runs job count."""
    try:
        jobs = int(value)
    except ValueError:
        jobs = 0
    if jobs < 1:
        raise argparse.ArgumentTypeError("vivado-jobs must be a positive integer")
    return jobs


def profile_seconds(value: str) -> float:
    """Parse a finite, bounded profiling duration, including fractional seconds."""
    import math

    seconds = float(value)
    if not math.isfinite(seconds) or not 0 <= seconds <= 3600:
        raise argparse.ArgumentTypeError("profile must be between 0 and 3600 seconds")
    return seconds


def validate_build_options(args: argparse.Namespace) -> None:
    """Reject unsupported overrides before touching donor hardware."""
    unsupported = [
        name
        for name in ("advanced_sv", "enable_variance")
        if getattr(args, name, False)
    ]
    if getattr(args, "device_type", "generic") not in (None, "generic"):
        unsupported.append("device_type")
    if unsupported:
        raise ValueError("Unsupported build options: " + ", ".join(unsupported))
    local = (
        getattr(args, "local", False)
        or getattr(args, "container_mode", "auto") == "local"
    )
    if profile_seconds(str(getattr(args, "profile", 0))) and not local:
        raise ValueError("Behavior profiling requires explicit local mode")
    donor_template = getattr(args, "donor_template", None)
    if donor_template and not Path(donor_template).expanduser().is_file():
        raise ValueError("Donor template file does not exist")
    require_cdc_qualified_board(args)


def require_cdc_qualified_board(args: argparse.Namespace) -> None:
    """Refuse a full build for a board whose CDC findings are not qualified.

    Without a qualified board CDC checker the routed-design gate fails on any
    critical crossing, and the stock board designs have hundreds, so the build
    would only fail after a full Vivado run. Collect-only and templates-only
    runs never reach that gate and stay allowed.
    """
    if getattr(args, "host_collect_only", False) or getattr(
        args, "templates_only", False
    ):
        return
    board = getattr(args, "board", None)
    from pcileechfwgenerator.vivado_handling.pcileech_build_integration import (
        QUALIFIED_CDC_CHECKER_SHA256,
    )

    if not board or board in QUALIFIED_CDC_CHECKER_SHA256:
        return
    supported = ", ".join(sorted(QUALIFIED_CDC_CHECKER_SHA256))
    raise ValueError(
        f"Board {board} cannot produce a bitstream yet: its clock-domain "
        "crossings are not qualified, so Vivado would fail at the CDC check "
        f"after a full build. Full builds support: {supported}. To generate "
        "this board's RTL without Vivado, add --templates-only."
    )


def build_output_directory(args: argparse.Namespace) -> Path:
    """Resolve the artifact directory consistently for all pipeline stages."""
    output = getattr(args, "output", None) or getattr(args, "build_dir", None)
    if output:
        return Path(output).expanduser().resolve()
    return (
        Path(getattr(args, "datastore", "pcileech_datastore")).expanduser().resolve()
        / "output"
    )


def ensure_output_directory(
    args: argparse.Namespace, check_access: bool = True
) -> Path:
    """Create the artifact directory, or explain how to make it writable.

    ``check_access=False`` skips the host write check for a container stage,
    whose writer may be a remapped UID the host user is not.
    """
    output_dir = build_output_directory(args)
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        if error.errno not in (errno.EACCES, errno.EPERM, errno.EROFS):
            raise
        raise_unwritable_output(output_dir, args, error.errno == errno.EROFS)
    if check_access:
        require_writable_output(output_dir, args)
    return output_dir


def require_writable_output(output_dir: Path, args: argparse.Namespace) -> None:
    """Fail before a stage starts writing into a directory it cannot write."""
    if not os.access(output_dir, os.R_OK | os.W_OK | os.X_OK):
        raise_unwritable_output(output_dir, args)


def raise_unwritable_output(
    output_dir: Path, args: argparse.Namespace, read_only: bool = False
) -> NoReturn:
    """Log which directory blocks the build and how to fix it, then raise.

    The usual cause is an earlier ``sudo`` run that left the capture or its
    output owned by root, so a later non-root (offline) build cannot write.
    The log names the paths; the raised error does not, so telemetry stays
    path-free whatever characters the user's folder names contain.
    """
    import shlex

    from pcileechfwgenerator.exceptions import ConfigurationError

    # The nearest folder that exists is the one refusing the write.
    output_dir = output_dir.resolve()
    blocker, owner = output_dir, None
    while True:
        try:
            owner = blocker.stat().st_uid
            break
        except OSError:
            if blocker == blocker.parent:
                break
            blocker = blocker.parent
    try:
        read_only = read_only or bool(os.statvfs(blocker).f_flag & os.ST_RDONLY)
    except (OSError, AttributeError):
        pass
    euid = os.geteuid() if hasattr(os, "geteuid") else None

    if blocker == output_dir:
        problem = f"The build output directory {output_dir}"
    else:
        problem = f"Cannot create the build output directory {output_dir}: {blocker}"
    quoted = shlex.quote(str(blocker))
    # A fresh directory the user owns always works and touches nothing else.
    note, fixes = "", ["write the build somewhere you own with --output <directory>"]
    if read_only:
        reason = "is on a read-only file system"
    else:
        reason = "is not writable by the current user"
        if owner == 0 and euid not in (None, 0):
            note = " (owned by root, probably from an earlier sudo run)"
        # Never suggest a sudo rerun (it would write into the root-owned tree)
        # or a recursive chown (output/ may be shared or hold mounts). The
        # capture folder itself may be reclaimed, non-recursively, so the
        # default output/ can be created; an explicit --output never asks.
        datastore = Path(getattr(args, "datastore", "pcileech_datastore"))
        datastore = datastore.expanduser().resolve()
        try:
            is_capture = (datastore / "device_context.json").is_file()
        except OSError:
            is_capture = False
        explicit_output = getattr(args, "output", None) or getattr(
            args, "build_dir", None
        )
        if owner is not None and owner == euid:
            fixes.append(f"make it writable: chmod u+rwx {quoted}")
        elif is_capture and blocker == datastore and not explicit_output:
            fixes.append(f"take ownership: sudo chown $(id -u):$(id -g) {quoted}")
    steps = "\n".join(f"  - {fix}" for fix in fixes)
    log_error_safe(
        get_logger(__name__),
        "{problem} {reason}{note}. Fix it with one of:\n{steps}",
        prefix="BUILD",
        problem=problem,
        reason=reason,
        note=note,
        steps=steps,
    )
    # "user <word>" would be scrubbed as a user name in telemetry.
    summary = "is on a read-only file system" if read_only else "is not writable by you"
    raise ConfigurationError(
        f"The build output directory {summary}{note}; see the fix above"
    ) from None


# Console-script aliases. Windows launchers are pcileech-build.exe and so on.
_ALIAS_COMMANDS = {
    "pcileech-build": "build",
    "pcileech-tui": "tui",
    "pcileech-generate": "build",  # generate is just an alias for build
}


def _alias_command(argv0: str) -> Optional[str]:
    """Return the command a console-script alias implies, if any."""
    name = Path(argv0).name.lower()
    if name.endswith(".exe"):
        name = name[: -len(".exe")]
    return _ALIAS_COMMANDS.get(name)


def _argv_with_alias(
    parser: argparse.ArgumentParser, argv0: str, argv: list[str]
) -> list[str]:
    """Put a console-script alias's subcommand where argparse expects it.

    ``pcileech-build --bdf ...`` becomes ``build --bdf ...``, after any
    top-level flags, unless a subcommand is already there.
    """
    command = _alias_command(argv0)
    if command is None:
        return argv
    root_options = {opt for action in parser._actions for opt in action.option_strings}
    subcommands = next(
        action.choices
        for action in parser._actions
        if isinstance(action, argparse._SubParsersAction)
    )
    index = next(
        (i for i, arg in enumerate(argv) if arg not in root_options), len(argv)
    )
    if index < len(argv) and argv[index] in subcommands:
        return argv
    return [*argv[:index], command, *argv[index:]]


def _tolerate_unencodable_output() -> None:
    """Replace characters a legacy code page can't encode instead of crashing.

    Redirected Windows output uses cp1252 or similar, which has no log
    separator or emoji. UTF-8 streams are left exactly as they are.
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            if not codecs.lookup(stream.encoding).name.startswith("utf"):
                stream.reconfigure(errors="replace")
        except (AttributeError, LookupError, TypeError, ValueError):
            pass


def create_parser():
    """Create the main argument parser with subcommands."""
    parser = argparse.ArgumentParser(
        prog="pcileech",
        description="PCILeech Firmware Generator - Unified Entry Point",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Commands:
  build          Build firmware (CLI mode)
  tui            Launch interactive TUI
  flash          Flash firmware to device
  check          Check VFIO configuration and ACS bypass requirements
  donor-template Generate donor info template
  version        Show version information

Examples:
  # Interactive TUI mode
  sudo python3 pcileech.py tui

  # CLI build mode
  sudo python3 pcileech.py build --bdf 0000:03:00.0 --board pcileech_75t484_x1

  # Check VFIO configuration
  sudo python3 pcileech.py check --device 0000:03:00.0

  # Flash firmware
  sudo python3 pcileech.py flash firmware.bin

  # Generate donor template
  sudo python3 pcileech.py donor-template --save-to my_device.json

Environment Variables:
  PCILEECH_AUTO_INSTALL=1      Automatically install missing dependencies
  PCILEECH_AUTO_CONTAINER=1    Skip container mode prompt (auto-select container)
  NO_INTERACTIVE=1             Disable all interactive prompts
  CI=1                         CI mode (implies NO_INTERACTIVE)
        """,
    )

    # Add global options
    parser.add_argument("--version", action="version", version=get_version())
    parser.add_argument(
        "--verbose", "-v", action="store_true", help="Enable verbose logging"
    )
    parser.add_argument(
        "--quiet", "-q", action="store_true", help="Suppress non-error messages"
    )
    parser.add_argument(
        "--skip-requirements-check",
        action="store_true",
        help="Skip automatic requirements checking",
    )
    _add_error_reporting_flags(parser, default=False)
    _add_version_check_flag(parser, default=False)

    # Create subparsers for different modes
    subparsers = parser.add_subparsers(dest="command", help="Available commands")

    capture_parser = subparsers.add_parser(
        "capture", help="Collect, import or validate a donor capture"
    )
    capture_actions = capture_parser.add_subparsers(
        dest="capture_action", required=True
    )
    collect_parser = capture_actions.add_parser(
        "collect", help="Explicit Linux host collection"
    )
    collect_parser.add_argument("--bdf", required=True)
    collect_parser.add_argument("--output", required=True)
    collect_parser.add_argument(
        "--no-mmio-learning",
        action="store_true",
        help="Skip tracing the native driver (no rebind, no CPU offlining)",
    )
    collect_parser.add_argument(
        "--no-mmio-exercise",
        action="store_true",
        help=(
            "Trace only the driver probe; do not exercise the device "
            "(link up/down, block reads, runtime suspend) during capture"
        ),
    )
    for action in ("validate", "import"):
        action_parser = capture_actions.add_parser(action)
        action_parser.add_argument("--input", required=True)
        # Import must name the donor it expects; validate may check one.
        action_parser.add_argument("--bdf", required=action == "import")
        if action == "import":
            action_parser.add_argument("--output", required=True)

    # Build command (CLI mode)
    build_parser = subparsers.add_parser("build", help="Build firmware (CLI mode)")
    build_parser.add_argument(
        "--bdf",
        help="PCI address (required for live collection; checked if supplied offline)",
    )
    build_parser.add_argument(
        "--from-capture", help="Validated offline capture directory"
    )
    build_parser.add_argument(
        "--accept-offline-risk",
        action="store_true",
        help=(
            "Accept the risks of an unverified offline build without the "
            "interactive y/N prompt (required when not run at a terminal)"
        ),
    )
    build_parser.add_argument(
        "--templates-only",
        action="store_true",
        help="Generate artifacts without running Vivado",
    )
    build_parser.add_argument(
        "--board",
        required=True,
        help="Target board configuration",
    )
    build_parser.add_argument(
        "--advanced-sv",
        action="store_true",
        help="Legacy override (unsupported; omit this option)",
    )
    build_parser.add_argument(
        "--enable-variance",
        action="store_true",
        help="Legacy override (unsupported; omit this option)",
    )
    build_parser.add_argument(
        "--strict-bar-fidelity",
        action="store_true",
        help="Reject served memory BARs smaller than 4 KiB instead of rounding up",
    )
    build_parser.add_argument(
        "--strict-cpl-timeout-fidelity",
        action="store_true",
        help=(
            "Abort when a donor completion-timeout capability (DevCap2 ranges / "
            "Disable Supported) cannot be represented on this board's IP, instead "
            "of warning and building with the gap recorded"
        ),
    )
    build_parser.add_argument(
        "--register-bar",
        type=int,
        choices=range(6),
        metavar="N",
        help=(
            "Serve this donor memory BAR (0-5) as the register BAR. Default: the "
            "largest; if that is 4 GiB or more, the largest non-prefetchable one "
            "below 4 GiB"
        ),
    )
    build_parser.add_argument(
        "--writable-bar-fallback",
        action="store_true",
        help=(
            "Opt out of the read-only fallback for a served BAR with no learned "
            "register model: emulate generic writable RAM (zerowrite4k, aliases "
            "every 4 KiB) instead. Not donor behavior."
        ),
    )
    build_parser.add_argument(
        "--ft601-legacy-phy",
        action="store_true",
        help=(
            "Build the legacy FT601 PHY (FT601_PHY_MMCM=0) instead of the "
            "MMCM-compensated one, and leave its constraints out. Only for "
            "boards with the MMCM FT601 PHY (CaptainDMA 100T)."
        ),
    )
    build_parser.add_argument(
        "--enable-error-injection",
        action="store_true",
        help=(
            "Enable hardware error injection test hooks (AER). "
            "Use only in controlled test environments."
        ),
    )
    build_parser.add_argument(
        "--output",
        "--build-dir",
        dest="output",
        help="Artifact directory (default: <datastore>/output)",
    )
    build_parser.add_argument(
        "--profile",
        type=profile_seconds,
        default=0.0,
        metavar="SECONDS",
        help="Local behavior profiling duration; 0 disables profiling (default)",
    )
    build_parser.add_argument(
        "--generate-donor-template",
        help="Generate donor info JSON template alongside build artifacts",
    )
    build_parser.add_argument(
        "--donor-template",
        help="Use donor info JSON template to override discovered values",
    )
    build_parser.add_argument(
        "--device-type",
        choices=KNOWN_DEVICE_TYPES,
        default="generic",
        help="Legacy device override (only generic/automatic detection is supported)",
    )
    build_parser.add_argument(
        "--vivado-path",
        help="Manual path to Vivado installation directory (e.g., /tools/Xilinx/2025.1/Vivado)",
    )
    build_parser.add_argument(
        "--vivado-jobs",
        type=vivado_job_count,
        default=4,
        help="Number of parallel jobs for Vivado builds (default: 4)",
    )
    build_parser.add_argument(
        "--vivado-timeout",
        type=int,
        default=None,
        choices=range(60, 86401),
        metavar="SECONDS",
        help="Stop Vivado after this many seconds (60-86400, default: no limit)",
    )
    build_parser.add_argument(
        "--host-collect-only",
        action="store_true",
        help="Stage 1: collect PCIe data on host and exit (no build)",
    )
    build_parser.add_argument(
        "--local",
        action="store_true",
        help="Run full pipeline locally instead of container",
    )
    build_parser.add_argument(
        "--datastore",
        default="pcileech_datastore",
        help="Host dir for device_context.json and outputs",
    )
    build_parser.add_argument(
        "--no-mmio-learning",
        action="store_true",
        help="Disable MMIO trace capture for BAR register learning",
    )
    build_parser.add_argument(
        "--no-mmio-exercise",
        action="store_true",
        help=(
            "Trace only the driver probe; do not exercise the device "
            "(link up/down, block reads, runtime suspend) during capture"
        ),
    )
    build_parser.add_argument(
        "--force-recapture",
        action="store_true",
        help="Force recapture of MMIO traces even if cached models exist",
    )
    build_parser.add_argument(
        "--container-mode",
        choices=["auto", "container", "local"],
        default="auto",
        help=(
            "Templating execution mode: 'auto' (detect best, prompt if needed), "
            "'container' (isolated, requires podman/docker), "
            "'local' (direct execution). Default: auto"
        ),
    )

    # TUI command
    tui_parser = subparsers.add_parser("tui", help="Launch interactive TUI")
    tui_parser.add_argument("--profile", help="Load configuration profile on startup")

    # Flash command
    flash_parser = subparsers.add_parser("flash", help="Flash firmware to device")
    flash_parser.add_argument("firmware", help="Path to firmware file")

    # Check command (VFIO)
    check_parser = subparsers.add_parser(
        "check", help="Check VFIO configuration and ACS bypass requirements"
    )
    check_parser.add_argument("--device", help="Specific device to check (BDF format)")
    check_parser.add_argument(
        "--interactive",
        "-i",
        action="store_true",
        help="Generate the fix script and ask before running it (implies --fix)",
    )
    check_parser.add_argument(
        "--fix", action="store_true", help="Attempt to fix issues automatically"
    )

    # Version command
    subparsers.add_parser("version", help="Show version information")

    # Donor template command
    donor_parser = subparsers.add_parser(
        "donor-template", help="Generate donor info template"
    )
    donor_parser.add_argument(
        "--save-to",
        default="donor_info_template.json",
        help="File path to save template (default: donor_info_template.json)",
    )
    donor_parser.add_argument(
        "--compact",
        action="store_true",
        help="Generate compact JSON without indentation",
    )
    donor_parser.add_argument(
        "--blank",
        action="store_true",
        help="Generate minimal template with only essential fields",
    )
    donor_parser.add_argument(
        "--bdf", help="Pre-fill template with device info from specified BDF"
    )
    donor_parser.add_argument("--validate", help="Validate an existing donor info file")

    # Accept these flags at any command level without overriding a parent flag.
    for subparser in [
        *subparsers.choices.values(),
        *capture_actions.choices.values(),
    ]:
        _add_error_reporting_flags(subparser, default=argparse.SUPPRESS)
        _add_version_check_flag(subparser, default=argparse.SUPPRESS)

    return parser


def _add_error_reporting_flags(parser, *, default) -> None:
    parser.add_argument(
        "--report-errors",
        action="store_true",
        default=default,
        help=(
            "Compatibility flag. Anonymous error and build success reports are "
            "enabled by default. Success reports include board, version, stage, "
            "duration bucket and available Vivado timing/utilization. A random "
            "anonymous install ID links error and success reports from this install."
        ),
    )
    parser.add_argument(
        "--no-report-errors",
        action="store_true",
        default=default,
        help="Disable anonymous error and build success reports for this run.",
    )


def _add_version_check_flag(parser, *, default) -> None:
    parser.add_argument(
        "--skip-version-check",
        action="store_true",
        default=default,
        help=(
            "Don't check for or show newer releases this run. "
            "PCILEECH_DISABLE_UPDATE_CHECK=1 does the same for every run."
        ),
    )


def _configure_telemetry(args) -> None:
    """Hand the opt-out flag and run context to the error reporter."""
    try:
        from pcileechfwgenerator import telemetry

        telemetry.configure(
            opt_out=getattr(args, "no_report_errors", False),
            command=getattr(args, "command", None),
            board=getattr(args, "board", None),
        )
        telemetry.record_options(args)
    except Exception:  # noqa: BLE001 - reporting must never break a command
        pass


def _set_stage(stage: str, mode: str | None = None) -> None:
    try:
        from pcileechfwgenerator import telemetry

        telemetry.set_stage(stage)
        if mode is not None:
            telemetry.set_mode(mode)
    except Exception:  # noqa: BLE001 - reporting must never break a command
        pass


def _report_error(exc: BaseException) -> None:
    """Send an anonymous error report; never raises, even if the import fails."""
    try:
        from pcileechfwgenerator.telemetry import report_exception

        report_exception(exc)
    except Exception:  # noqa: BLE001 - must never mask the original error
        pass


def main():
    """Main entry point."""
    # Defensive: bootstrap is idempotent. Calling here too lets callers that
    # import a single function out of this module without triggering top-level
    # statements (e.g. ``importlib.util.spec_from_file_location``) still work.
    _bootstrap_pcileechfwgenerator()
    _tolerate_unencodable_output()

    # Parse args early to check for skip flag
    parser = create_parser()
    args = parser.parse_args(_argv_with_alias(parser, sys.argv[0], sys.argv[1:]))
    _configure_telemetry(args)
    if getattr(args, "no_mmio_exercise", False):
        # Read by the host-collection observer, in-process or in children.
        os.environ["PCILEECH_MMIO_EXERCISE"] = "0"

    # Before the requirements check, so nobody installs packages for a
    # command that can't run here.
    refusal = unsupported_platform_message(args.command)
    if refusal is not None:
        setup_logging(level=logging.ERROR if args.quiet else logging.INFO)
        log_error_safe(get_logger(__name__), "{reason}", prefix="MAIN", reason=refusal)
        return 1

    # Skip requirements check if requested
    offline_request = bool(getattr(args, "from_capture", None)) or (
        args.command == "capture" and args.capture_action != "collect"
    )
    if not args.skip_requirements_check and not offline_request:
        try:
            requirements_ok = check_and_install_requirements()

            # Check critical packages that might not be in requirements.txt
            missing_critical = check_critical_imports()
            if missing_critical:
                print("\n❌ Critical packages missing:")
                for package, description in missing_critical:
                    print(f"   - {package}: {description}")

                if not requirements_ok:
                    print("\nPlease install missing packages and try again.")
                    return 1
        except KeyboardInterrupt:
            print("\nInstallation interrupted by user")
            return 1
        except RequirementsError:
            return 1
        except (OSError, IOError) as e:
            print(f"Error accessing requirements file: {e}")
            return 1
        except Exception as e:
            print(f"Unexpected error during requirements check: {e}")
            return 1

    # Setup logging with our custom configuration
    if args.verbose:
        setup_logging(level=logging.DEBUG)
    elif args.quiet:
        setup_logging(level=logging.ERROR)
    else:
        setup_logging(level=logging.INFO)

    logger = get_logger(__name__)

    # No command, and no console-script alias to imply one
    if not args.command:
        parser.print_help()
        return 1

    cached_update = _startup_update_notice(args)

    # Check sudo requirements for hardware operations (the gate above already
    # refused these commands off Linux)
    needs_hardware = (args.command in ["build", "check"] and not offline_request) or (
        args.command == "capture" and args.capture_action == "collect"
    )
    if needs_hardware and not check_sudo():
        log_error_safe(
            logger,
            "Root privileges required for hardware operations.",
            prefix="MAIN",
        )
        return 1

    # Check VFIO requirements for build operations
    if (
        args.command == "build"
        and not offline_request
        and not check_vfio_requirements()
    ):
        log_error_safe(
            logger,
            "Run 'sudo python3 pcileech.py check' to validate VFIO setup.",
            prefix="MAIN",
        )
        return 1

    handlers = {
        "capture": handle_capture,
        "build": handle_build,
        "tui": handle_tui,
        "flash": handle_flash,
        "check": handle_check,
        "version": handle_version,
        "donor-template": handle_donor_template,
    }
    handler = handlers.get(args.command)
    if handler is None:
        parser.print_help()
        return 1

    result = 1  # Also emit the nudge when the handler raises.
    try:
        result = handler(args)
        return result
    except RequirementsError:
        return 1
    finally:
        if result and args.command in {"build", "capture", "flash", "check"}:
            _failure_update_notice(cached_update)


def _startup_update_notice(args) -> tuple[str, str] | None:
    """Show a cached update notice and refresh the cache; never raises.

    Returns the cached (latest, current) pair so a failed command can repeat
    the notice. Nothing here waits on the network.
    """
    if args.command == "version":  # handle_version reports it itself
        return None
    try:
        from pcileechfwgenerator.cli import version_checker

        if version_checker.updates_suppressed(
            skip=getattr(args, "skip_version_check", False)
        ):
            return None
        cached_update = version_checker.get_cached_update()
        if cached_update is not None and version_checker.interactive_output():
            version_checker.prompt_for_update(*cached_update)
        if args.command != "tui":  # the TUI refreshes on mount
            version_checker.refresh_in_background()
        return cached_update
    except Exception:  # noqa: BLE001 - an update notice must never break a run
        return None


def _failure_update_notice(cached_update: tuple[str, str] | None) -> None:
    """After a failed command, say an upgrade may already fix it; never raises."""
    if cached_update is None:
        return
    try:
        from pcileechfwgenerator.cli import version_checker

        version_checker.prompt_for_update(*cached_update, failed=True)
    except Exception:  # noqa: BLE001 - must never mask the command's result
        pass


def handle_capture(args: argparse.Namespace) -> int:
    """Execute explicit collection or pure capture validation/import."""
    from pcileechfwgenerator.host_collect.collector import HostCollector
    from pcileechfwgenerator.host_collect.offline import (
        import_capture,
        load_offline_capture,
    )

    try:
        if args.capture_action == "collect":
            directory = Path(args.output).expanduser().resolve()
            rc = HostCollector(
                args.bdf,
                directory,
                complete_capture=True,
                enable_mmio_learning=not args.no_mmio_learning,
            ).run()
            if rc:
                return rc
            load_offline_capture(directory, args.bdf)
        elif args.capture_action == "import":
            import_capture(
                Path(args.input).expanduser(),
                Path(args.output).expanduser(),
                args.bdf,
            )
        else:
            load_offline_capture(Path(args.input).expanduser(), args.bdf)
        print("Capture validated: schema 1 with offline resource extension 1")
        print(
            "Consistency verified; authenticity and hardware behavior "
            "are not established."
        )
        return 0
    except Exception as exc:
        log_error_safe(
            get_logger(__name__), "Capture operation failed: {error}", error=str(exc)
        )
        return 1


def run_offline_build(args: argparse.Namespace) -> int:
    """Generate solely from a complete capture, with optional host synthesis."""
    from pcileechfwgenerator.host_collect.offline import (
        load_offline_capture,
        validate_render_request,
    )

    source = Path(args.from_capture).expanduser().resolve()
    snapshot = load_offline_capture(source, args.bdf)
    if args.board not in set(get_available_boards()):
        raise ValueError("Unknown target board")
    if (
        args.profile
        or args.host_collect_only
        or args.force_recapture
        or args.donor_template
    ):
        raise ValueError(
            "Offline builds cannot profile, collect, recapture or override donor data"
        )
    output = build_output_directory(args)
    validate_render_request(snapshot, source, output, args.generate_donor_template)
    from pcileechfwgenerator.host_collect.offline_notice import (
        confirm_offline_build,
    )

    confirm_offline_build(getattr(args, "accept_offline_risk", False))
    # Accepted once on the host; the templating stage only records it.
    args.accept_offline_risk = True
    args.bdf = snapshot.identity.bdf
    args.datastore = str(source)
    args.from_capture = str(source)
    use_container = args.container_mode == "container" and not args.local
    _set_stage("template", "container" if use_container else "local")
    rc = run_container_templating(args) if use_container else run_local_templating(args)
    if rc or args.templates_only:
        return rc
    _set_stage("vivado", "host")
    return run_host_vivado(args)


def handle_build(args):
    """Run a build and report the successful completion of its final stage."""
    started = time.monotonic()
    _configure_telemetry(args)
    args._vivado_diagnostics = None
    rc = _run_build_pipeline(args)
    if rc == 0:
        try:
            from pcileechfwgenerator.telemetry import report_success

            if getattr(args, "host_collect_only", False):
                stage = "collect"
            elif getattr(args, "templates_only", False):
                stage = "template"
            else:
                stage = "vivado"
            report_success(stage, time.monotonic() - started, args._vivado_diagnostics)
        except (Exception, KeyboardInterrupt):
            pass  # Reporting must not change the build result.
    return rc


def _run_build_pipeline(args):
    """Handle the build stages and their failures."""
    logger = get_logger(__name__)
    try:
        validate_build_options(args)
        if getattr(args, "from_capture", None):
            return run_offline_build(args)
        if not args.bdf:
            raise ValueError(
                "Live builds require --bdf; use --from-capture for offline input"
            )
        # Validate board before proceeding
        valid_boards = set(get_available_boards())
        if args.board not in valid_boards:
            print(
                f"Error: Unknown board '{args.board}'\n"
                f"Valid options: {', '.join(sorted(valid_boards))}"
            )
            return 1

        from pcileechfwgenerator.host_collect.snapshot import (
            SnapshotError,
            load_snapshot,
            verify_current_device,
        )

        host_only = getattr(args, "host_collect_only", False)
        # Resolve once and show it: a relative default lands wherever the
        # command runs, and users clearing a capture need the exact folder.
        datastore = Path(args.datastore).expanduser().resolve()
        # Every later stage re-reads args.datastore; give them this exact path
        # (a quoted "~/x" would otherwise be expanded here but not there).
        args.datastore = str(datastore)
        log_info_safe(
            logger,
            safe_format("Datastore: {path}", path=str(datastore)),
            prefix="BUILD",
        )
        device_ctx = datastore / "device_context.json"
        msix_path = datastore / "msix_data.json"
        learning_path = datastore / "register_learning.json"

        def _present(path: Path) -> bool:
            return path.exists() or path.is_symlink()

        # device_context.json is linked last and commits a capture. Other
        # capture files without it mean an interrupted Stage 1: an error,
        # never a capture to reuse or permission to replace data.
        reused = _present(device_ctx)
        if not reused and (_present(msix_path) or _present(learning_path)):
            log_error_safe(
                logger,
                safe_format(
                    "An earlier Stage 1 was interrupted and left a partial "
                    "capture in {path}. Pass a different --datastore or "
                    "remove that directory and rerun.",
                    path=str(datastore),
                ),
                prefix="BUILD",
            )
            return 1
        if not reused:
            log_info_safe(
                logger,
                "No datastore found; running host collect now",
                prefix="BUILD",
            )
            _set_stage("collect", "host")
            rc = run_host_collect(args)
            if host_only or rc != 0:
                return rc
        try:
            snapshot = load_snapshot(device_ctx, msix_path, args.bdf)
            donor_absent = reused and verify_current_device(snapshot) == "absent"
        except SnapshotError as error:
            if not host_only:
                raise
            log_error_safe(
                logger,
                safe_format(
                    "Cannot reuse capture{where}: {error}",
                    where="" if str(datastore) in str(error) else f" in {datastore}",
                    error=str(error),
                ),
                prefix="BUILD",
            )
            return 1
        if host_only:
            _set_stage("collect", "host")
            log_info_safe(logger, "Capture already present, reusing", prefix="BUILD")
            return 0
        if donor_absent:
            log_warning_safe(
                logger,
                "Donor is not present at the captured address; rebuilding from "
                "the saved capture as an unverified offline build",
                prefix="BUILD",
            )
            args.from_capture = str(datastore.resolve())
            return run_offline_build(args)

        # Stage 2: templating / parsing (container or local)
        container_mode = getattr(args, "container_mode", "auto")
        if container_mode == "local" or getattr(args, "local", False):
            _set_stage("template", "local")
            rc = run_local_templating(args)
        else:
            _set_stage("template", "container")
            # auto or container - will be resolved in run_container_templating
            rc = run_container_templating(args)
        if rc != 0:
            return rc

        # Stage 3: host-side Vivado batch
        if getattr(args, "templates_only", False):
            return 0
        _set_stage("vivado", "host")
        return run_host_vivado(args)

    except KeyboardInterrupt:
        log_error_safe(logger, "Build interrupted by user", prefix="BUILD")
        return 1
    except (ImportError, ModuleNotFoundError) as e:
        log_error_safe(
            logger,
            safe_format("Required module not available: {error}", error=str(e)),
            prefix="BUILD",
        )
        _report_error(e)
        return 1
    except Exception as e:
        from pcileechfwgenerator.error_utils import log_error_with_root_cause

        log_error_with_root_cause(logger, "Build failed", e)

        _report_error(e)
        return 1


# ──────────────────────────────────────────────────────────────────────────────
# Orchestration helpers: host collect → templating (container/local) → Vivado
# ──────────────────────────────────────────────────────────────────────────────


def run_host_collect(args):
    """Stage 1: probe device and write datastore on the host."""
    logger = get_logger(__name__)
    try:
        from pcileechfwgenerator.host_collect.collector import HostCollector
    except (ImportError, ModuleNotFoundError) as e:
        log_error_safe(
            logger,
            safe_format("Host collector module not found: {err}", err=str(e)),
            prefix="BUILD",
        )
        _report_error(e)
        return 1

    datastore = Path(getattr(args, "datastore", "pcileech_datastore")).resolve()
    datastore.mkdir(parents=True, exist_ok=True)

    # Ensure output directory exists with proper permissions for container access
    output_dir = build_output_directory(args)
    output_dir.mkdir(parents=True, exist_ok=True)

    # Get MMIO learning flags
    enable_mmio_learning = not getattr(args, "no_mmio_learning", False)
    force_recapture = getattr(args, "force_recapture", False)

    log_info_safe(
        logger,
        "Stage 1: Collecting device data on host (VFIO operations enabled)",
        prefix="BUILD",
    )

    collector = HostCollector(
        args.bdf,
        datastore,
        logger,
        enable_mmio_learning=enable_mmio_learning,
        force_recapture=force_recapture,
        complete_capture=True,
        # Every Stage 2 render (local, container, offline) reads BAR lengths
        # from the capture, so a capture without them is a Stage 1 failure.
        strict_offline_resources=True,
    )
    rc = collector.run()
    if rc == 0:
        log_info_safe(
            logger,
            safe_format("Host collect complete → {path}", path=str(datastore)),
            prefix="BUILD",
        )
    return rc


def _ensure_container_image(runtime: str, logger, tag: str = "pcileech-fwgen") -> bool:
    """Always rebuild the container image to ensure latest code is used."""
    from pcileechfwgenerator.utils.container_context import (
        find_container_build_context,
        missing_board_ref_message,
        missing_container_build_context_message,
        resolve_board_ref,
    )

    context = find_container_build_context()
    if context is None:
        log_error_safe(
            logger, missing_container_build_context_message(), prefix="BUILD"
        )
        return False

    board_ref = resolve_board_ref(context)
    if board_ref is None:
        log_error_safe(logger, missing_board_ref_message(context), prefix="BUILD")
        return False

    try:
        log_info_safe(
            logger,
            safe_format(
                "Building container image: {tag} (always rebuilds for "
                "consistency; boards at {ref})",
                tag=tag,
                ref=board_ref[:12],
            ),
            prefix="BUILD",
        )
        build = subprocess.run(
            [
                runtime,
                "build",
                "--no-cache",
                "-t",
                tag,
                "-f",
                str(context / "Containerfile"),
                "--build-arg",
                f"VOLTCYCLONE_FPGA_REF={board_ref}",
                str(context),
            ],
            cwd=context,
        )
        return build.returncode == 0
    except subprocess.SubprocessError as e:
        log_error_safe(
            logger,
            safe_format("Container build process failed: {err}", err=str(e)),
            prefix="BUILD",
        )
        return False
    except (OSError, FileNotFoundError) as e:
        log_error_safe(
            logger,
            safe_format(
                "Container runtime or Containerfile not found: {err}", err=str(e)
            ),
            prefix="BUILD",
        )
        return False


def run_container_templating(args):
    """Stage 2a: launch container with datastore mounted to run templating."""
    from pcileechfwgenerator.utils.container_context import (
        find_container_build_context,
        missing_container_build_context_message,
        resolve_board_ref,
    )

    logger = get_logger(__name__)
    datastore = Path(getattr(args, "datastore", "pcileech_datastore")).resolve()
    output_dir = ensure_output_directory(args, check_access=False)

    # Determine execution mode
    mode = getattr(args, "container_mode", "auto")
    runtime = _detect_container_runtime()
    can_use_container = runtime is not None
    context = (
        find_container_build_context()
        if mode == "container" or (mode == "auto" and can_use_container)
        else None
    )

    # Log workflow explanation
    log_info_safe(
        logger,
        "Stage 2: Template generation from collected device data",
        prefix="BUILD",
    )

    # Resolve mode (logging happens in helper functions)
    if mode == "container":
        if not can_use_container:
            log_error_safe(
                logger,
                "Container mode requested but no podman/docker available",
                prefix="BUILD",
            )
            return 1
        if context is None:
            log_error_safe(
                logger, missing_container_build_context_message(), prefix="BUILD"
            )
            return 1
        use_container = True
    elif mode == "local":
        use_container = False
    else:  # mode == "auto"
        if not can_use_container:
            use_container = False
        elif context is None or resolve_board_ref(context) is None:
            log_info_safe(
                logger,
                "Auto mode is falling back to local mode because no usable "
                "container build context (git checkout with a pinned "
                "voltcyclone-fpga submodule) was found.",
                prefix="BUILD",
            )
            use_container = False
        else:
            # Both options available - check if interactive (logs decision)
            use_container = _choose_container_mode(runtime, logger)

    # Single logging point for final decision
    if use_container:
        log_info_safe(
            logger,
            safe_format(
                "Using container mode with {rt} (VFIO not needed - using host data)",
                rt=runtime,
            ),
            prefix="BUILD",
        )
        return _run_in_container(args, runtime, datastore, output_dir, logger)
    else:
        log_info_safe(logger, "Using local mode (direct execution)", prefix="BUILD")
        return run_local_templating(args)


def _detect_container_runtime():
    """Detect available container runtime (podman or docker)."""
    if shutil.which("podman"):
        return "podman"
    elif shutil.which("docker"):
        return "docker"
    return None


def _choose_container_mode(runtime: str, logger) -> bool:
    """
    Choose between container and local mode in auto mode.
    Only called when both options are available.

    Returns True for container mode, False for local mode.
    """
    # Check for non-interactive environment variables
    auto_container = os.environ.get("PCILEECH_AUTO_CONTAINER")
    no_interactive = os.environ.get("NO_INTERACTIVE")
    ci_mode = os.environ.get("CI")

    if auto_container or no_interactive or ci_mode:
        # Log which env var triggered auto-selection
        env_vars = []
        if auto_container:
            env_vars.append("PCILEECH_AUTO_CONTAINER=1")
        if no_interactive:
            env_vars.append("NO_INTERACTIVE=1")
        if ci_mode:
            env_vars.append("CI=1")

        log_debug_safe(
            logger,
            safe_format(
                "Auto mode: non-interactive ({vars}), defaulting to container",
                vars=", ".join(env_vars),
            ),
            prefix="BUILD",
        )
        return True

    # Interactive prompt
    print("\n" + "=" * 70)
    print("  Template Generation Mode Selection")
    print("=" * 70)
    print(f"\nContainer runtime: {runtime}\n")
    print("  [C] Container mode (recommended)")
    print("      • Isolated environment")
    print("      • Reproducible builds")
    print("      • No system dependency conflicts")
    print("      • Slightly slower startup\n")
    print("  [L] Local mode")
    print("      • Faster execution")
    print("      • Direct access to system")
    print("      • May have dependency conflicts")
    print("      • Less reproducible")
    print("\n" + "=" * 70)

    while True:
        try:
            prompt = "\nSelect mode [C/L] (default: Container): "
            choice = input(prompt).strip().upper()
        except (EOFError, KeyboardInterrupt, OSError):
            print("\nDefaulting to container mode")
            return True

        if choice in ("", "C", "CONTAINER"):
            log_debug_safe(logger, "Auto mode: user selected container", prefix="BUILD")
            return True
        elif choice in ("L", "LOCAL"):
            log_debug_safe(logger, "Auto mode: user selected local", prefix="BUILD")
            return False
        else:
            print("Invalid choice. Please enter 'C' for Container or 'L' for Local.")


def _run_in_container(args, runtime: str, datastore: Path, output_dir: Path, logger):
    """Execute templating in container."""
    validate_build_options(args)
    template_output = None
    if getattr(args, "generate_donor_template", None):
        from pcileechfwgenerator.host_collect.offline import resolve_template_export

        # The container only sees its mounts, so check the real path here.
        template_output = resolve_template_export(
            datastore, output_dir, args.generate_donor_template
        )
    if not _ensure_container_image(runtime, logger, tag="pcileech-fwgen"):
        return 1

    # Container environment configuration
    # These env vars tell the build system to use preloaded device data
    # instead of attempting VFIO operations inside the container
    log_info_safe(
        logger, "Container will use preloaded device context from host", prefix="BUILD"
    )
    log_debug_safe(
        logger,
        "Container env: PCILEECH_HOST_CONTEXT_ONLY=1 (use host data)",
        prefix="BUILD",
    )
    log_debug_safe(
        logger,
        "Container env: PCILEECH_DISABLE_VFIO=1 (no VFIO in container)",
        prefix="BUILD",
    )

    # Build command with container-specific env vars
    # These are ONLY set in the container subprocess, not globally
    cmd = [
        runtime,
        "run",
        "--rm",
        "-i",
    ]

    # Add user namespace mapping to prevent permission issues
    # This ensures files created in the container have the correct
    # ownership on the host
    if runtime == "podman":
        # Podman: keep the same user ID inside and outside the container
        cmd.extend(["--userns=keep-id"])
    elif runtime == "docker":
        # Docker: run as current user
        cmd.extend(["--user", f"{os.getuid()}:{os.getgid()}"])

    # Environment variables and volume mounts
    cmd.extend(
        [
            "-e",
            "DEVICE_CONTEXT_PATH=/datastore/device_context.json",
            "-e",
            "MSIX_DATA_PATH=/datastore/msix_data.json",
            "-e",
            "PCILEECH_HOST_CONTEXT_ONLY=1",
            "-e",
            "PCILEECH_DISABLE_VFIO=1",
            "-v",
            f"{datastore}:/datastore"
            + (":ro" if getattr(args, "from_capture", None) else ""),
            # The container renders from the capture, so it must honour the
            # same placeholder-ID escape hatch as the host.
            *(
                ["-e", "PCILEECH_ALLOW_PLACEHOLDER_IDS=1"]
                if os.environ.get("PCILEECH_ALLOW_PLACEHOLDER_IDS") == "1"
                else []
            ),
            # The capture host lock compares against the host's machine ID.
            *(
                ["-v", "/etc/machine-id:/etc/machine-id:ro"]
                if getattr(args, "from_capture", None)
                else []
            ),
            "-v",
            f"{str(output_dir)}:/artifacts",
            "pcileech-fwgen",
            "python3",
            "-m",
            "src.build",
            "--bdf",
            args.bdf,
            "--board",
            args.board,
            "--output",
            "/artifacts",
            "--profile",
            "0",
        ]
    )

    if getattr(args, "from_capture", None):
        cmd.extend(["--from-capture", "/datastore"])
        if getattr(args, "accept_offline_risk", False):
            cmd.append("--accept-offline-risk")

    # Forward optional CLI flags to container so behavior matches local mode
    if getattr(args, "enable_error_injection", False):
        cmd.append("--enable-error-injection")
    if getattr(args, "writable_bar_fallback", False):
        cmd.append("--writable-bar-fallback")
    if getattr(args, "register_bar", None) is not None:
        cmd.extend(["--register-bar", str(args.register_bar)])
    if getattr(args, "strict_bar_fidelity", False):
        cmd.append("--strict-bar-fidelity")
    if getattr(args, "strict_cpl_timeout_fidelity", False):
        cmd.append("--strict-cpl-timeout-fidelity")
    if getattr(args, "ft601_legacy_phy", False):
        cmd.append("--ft601-legacy-phy")
    if getattr(args, "no_mmio_learning", False):
        cmd.append("--no-mmio-learning")
    if getattr(args, "no_mmio_exercise", False):
        cmd.append("--no-mmio-exercise")
    if getattr(args, "force_recapture", False):
        cmd.append("--force-recapture")
    if getattr(args, "donor_template", None):
        template = Path(args.donor_template).expanduser().resolve()
        image_index = cmd.index("pcileech-fwgen")
        cmd[image_index:image_index] = ["-v", f"{template}:/donor/template.json:ro"]
        cmd.extend(["--donor-template", "/donor/template.json"])
    if template_output:
        template_output.parent.mkdir(parents=True, exist_ok=True)
        image_index = cmd.index("pcileech-fwgen")
        cmd[image_index:image_index] = [
            "-v",
            f"{template_output.parent}:/template-output",
        ]
        cmd.extend(["--output-template", f"/template-output/{template_output.name}"])

    log_info_safe(
        logger,
        safe_format("Executing in container using {rt}", rt=runtime),
        prefix="BUILD",
    )
    try:
        proc = subprocess.run(
            cmd,
            timeout=3600,  # 1 hour max for container builds
        )
        result = proc.returncode
    except subprocess.TimeoutExpired:
        log_error_safe(
            logger,
            "Container build timed out after 3600 seconds",
            prefix="BUILD",
        )
        return 1

    # Generate COE visualization report after container build completes successfully
    if result == 0:
        try:
            from pcileechfwgenerator.utils.coe_report import (
                generate_coe_report_if_enabled,
            )

            generate_coe_report_if_enabled(output_dir, logger=logger)
        except Exception as e:
            log_debug_safe(
                logger,
                safe_format(
                    "COE report generation failed (non-fatal): {err}", err=str(e)
                ),
                prefix="BUILD",
            )

    return result


def run_local_templating(args):
    """Stage 2b: run templating locally (no container)."""
    logger = get_logger(__name__)
    try:
        from pcileechfwgenerator.build import ConfigurationManager, FirmwareBuilder
    except (ImportError, ModuleNotFoundError) as e:
        log_error_safe(
            logger,
            safe_format("Build modules not found: {err}", err=str(e)),
            prefix="BUILD",
        )
        _report_error(e)
        return 1

    datastore = Path(getattr(args, "datastore", "pcileech_datastore")).resolve()
    output_dir = ensure_output_directory(args)

    # Local Stage 2 renders from the Stage 1 capture in the datastore and does
    # not re-read the device (review F-07). Only an explicit --profile request
    # keeps the live path, because profiling observes the running donor.
    # DEVICE_CONTEXT_PATH / PCILEECH_HOST_CONTEXT_ONLY stay container-only.
    _env_keys = ["MSIX_DATA_PATH"]
    _saved_env = {k: os.environ.get(k) for k in _env_keys}
    os.environ["MSIX_DATA_PATH"] = str(datastore / "msix_data.json")

    try:
        # Build a minimal args namespace for ConfigurationManager
        cfg_args = SimpleNamespace(
            bdf=args.bdf,
            board=args.board,
            output=str(output_dir),
            profile=getattr(args, "profile", 0),
            from_capture=getattr(args, "from_capture", None),
            capture_dir=(
                None
                if getattr(args, "from_capture", None)
                or (getattr(args, "profile", 0) or 0) > 0
                else str(datastore)
            ),
            accept_offline_risk=getattr(args, "accept_offline_risk", False),
            preload_msix=True,
            output_template=getattr(args, "generate_donor_template", None),
            donor_template=getattr(args, "donor_template", None),
            vivado_path=getattr(args, "vivado_path", None),
            vivado_jobs=getattr(args, "vivado_jobs", 4),
            vivado_timeout=getattr(args, "vivado_timeout", None),
            enable_error_injection=getattr(args, "enable_error_injection", False),
            writable_bar_fallback=getattr(args, "writable_bar_fallback", False),
            register_bar=getattr(args, "register_bar", None),
            strict_bar_fidelity=getattr(args, "strict_bar_fidelity", False),
            ft601_legacy_phy=getattr(args, "ft601_legacy_phy", False),
            no_mmio_learning=getattr(args, "no_mmio_learning", False),
            force_recapture=getattr(args, "force_recapture", False),
        )

        cfg = ConfigurationManager().create_from_args(cfg_args)
        if bool(cfg.enable_profiling) != bool(cfg_args.profile):
            raise ValueError(
                "Effective profiling differs from the requested setting; "
                "check VFIO and PCILEECH_PRODUCTION_DEFAULTS"
            )
        builder = FirmwareBuilder(cfg)
        artifacts = builder.build()
    finally:
        # Restore original env state to avoid polluting the process
        for k in _env_keys:
            if _saved_env[k] is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = _saved_env[k]
    log_info_safe(
        logger,
        safe_format("Templating complete; artifacts: {n}", n=len(artifacts)),
        prefix="BUILD",
    )

    # Generate COE visualization report
    try:
        from pcileechfwgenerator.utils.coe_report import generate_coe_report_if_enabled

        generate_coe_report_if_enabled(output_dir, logger=logger)
    except Exception as e:
        log_debug_safe(
            logger,
            safe_format("COE report generation failed (non-fatal): {err}", err=str(e)),
            prefix="BUILD",
        )

    return 0


def run_host_vivado(args):
    """Stage 3: host-side Vivado batch run using generated artifacts."""
    logger = get_logger(__name__)
    try:
        from pcileechfwgenerator.vivado_handling import (
            VivadoRunner,
            find_vivado_installation,
        )
    except (ImportError, ModuleNotFoundError) as e:
        log_error_safe(
            logger,
            safe_format("Vivado integration modules not found: {err}", err=str(e)),
            prefix="VIVADO",
        )
        _report_error(e)
        return 1

    output_dir = build_output_directory(args)
    if not output_dir.exists():
        log_error_safe(
            logger,
            safe_format("Output dir missing: {path}", path=str(output_dir)),
            prefix="VIVADO",
        )
        return 1
    require_writable_output(output_dir, args)
    try:
        from pcileechfwgenerator import telemetry

        telemetry.record_requester_policy(output_dir / "requester_policy.json")
    except Exception:  # noqa: BLE001 - reporting must never break a command
        pass

    vivado_path = getattr(args, "vivado_path", None)
    if not vivado_path:
        info = find_vivado_installation()
        if not info:
            log_error_safe(
                logger,
                "Vivado not found in PATH; specify --vivado-path",
                prefix="VIVADO",
            )
            return 1
        vivado_path = str(Path(info["executable"]).parent.parent)

    runner = VivadoRunner(
        board=args.board,
        output_dir=output_dir,
        vivado_path=vivado_path,
        logger=logger,
        device_config=None,
        vivado_jobs=getattr(args, "vivado_jobs", 4),
        vivado_timeout=getattr(args, "vivado_timeout", None),
    )
    runner.run()
    args._vivado_diagnostics = getattr(runner, "diagnostics", None)
    return 0


def handle_tui(args):
    """Handle TUI mode."""
    logger = get_logger(__name__)
    try:
        # Check if Textual is available with helpful error
        textual = safe_import_with_fallback(
            "textual",
            "Textual framework not installed. Install with: pip install textual rich psutil",
        )

        # Import TUI components
        from pcileechfwgenerator.tui.main import PCILeechTUI

        refusal = unsupported_platform_message("tui")
        if refusal is not None:
            log_error_safe(logger, "{reason}", prefix="TUI", reason=refusal)
            return 1

        # Check sudo/root access (same as CLI mode)
        if not check_sudo():
            log_warning_safe(
                logger,
                "Continuing without root privileges - limited functionality",
                prefix="TUI",
            )

        # Launch the TUI application
        log_info_safe(logger, "Launching interactive TUI", prefix="TUI")
        app = PCILeechTUI()
        # TUI builds run the CLI in a child process and inherit these opt-outs.
        overrides = {}
        if getattr(args, "no_report_errors", False):
            overrides["PCILEECH_TELEMETRY"] = "0"
        if getattr(args, "skip_version_check", False):
            from pcileechfwgenerator.cli.version_checker import DISABLE_UPDATE_CHECK_ENV

            overrides[DISABLE_UPDATE_CHECK_ENV] = "1"
        previous = {key: os.environ.get(key) for key in overrides}
        os.environ.update(overrides)
        try:
            app.run()
        finally:
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
        return 0

    except RequirementsError:
        return 1
    except KeyboardInterrupt:
        log_info_safe(logger, "TUI application interrupted by user", prefix="TUI")
        return 1
    except (ImportError, ModuleNotFoundError) as e:
        log_error_safe(
            logger,
            safe_format("TUI module not available: {error}", error=str(e)),
            prefix="TUI",
        )
        _report_error(e)
        return 1
    except Exception as e:
        from pcileechfwgenerator.error_utils import log_error_with_root_cause

        log_error_with_root_cause(logger, "TUI failed", e)

        _report_error(e)
        return 1


def handle_flash(args):
    """Handle firmware flashing."""
    logger = get_logger(__name__)
    try:
        # Check if firmware file exists
        firmware_path = Path(args.firmware)
        if not firmware_path.exists():
            log_error_safe(
                logger,
                safe_format("Firmware file not found: {path}", path=firmware_path),
                prefix="FLASH",
            )
            return 1

        log_info_safe(
            logger,
            safe_format("Flashing firmware: {path}", path=firmware_path),
            prefix="FLASH",
        )

        # Try to use the flash utility
        try:
            from pcileechfwgenerator.cli.flash import flash_firmware

            flash_firmware(firmware_path)
        except ImportError:
            # Fallback to direct usbloader if available
            try:
                result = subprocess.run(
                    ["usbloader", "-f", str(firmware_path)],
                    capture_output=True,
                    text=True,
                )
                if result.returncode != 0:
                    log_error_safe(
                        logger,
                        safe_format("Flash failed: {error}", error=result.stderr),
                        prefix="FLASH",
                    )
                    return 1
                log_info_safe(
                    logger,
                    safe_format("Successfully flashed {path}", path=firmware_path),
                    prefix="FLASH",
                )
            except FileNotFoundError:
                from pcileechfwgenerator.cli.flash import usbloader_missing_message

                print(usbloader_missing_message(firmware_path), file=sys.stderr)
                return 1

        return 0

    except KeyboardInterrupt:
        log_info_safe(logger, "Flash operation interrupted by user", prefix="FLASH")
        return 1
    except (ImportError, ModuleNotFoundError) as e:
        log_error_safe(
            logger,
            safe_format("Flash module not available: {error}", error=str(e)),
            prefix="FLASH",
        )
        _report_error(e)
        return 1
    except Exception as e:
        from pcileechfwgenerator.error_utils import log_error_with_root_cause

        log_error_with_root_cause(logger, "Flash failed", e)

        _report_error(e)
        return 1


def handle_check(args):
    """Handle VFIO checking."""
    logger = get_logger(__name__)
    try:
        # Import the VFIO diagnostics functionality
        from pcileechfwgenerator.cli.vfio_diagnostics import (
            Diagnostics,
            Status,
            remediation_script,
            render,
        )

        log_info_safe(
            logger,
            safe_format(
                "Running VFIO diagnostics{device}",
                device=f" for device {args.device}" if args.device else "",
            ),
            prefix="CHECK",
        )

        # Create diagnostics instance and run checks
        diag = Diagnostics(args.device)
        report = diag.run()

        # Render the report
        render(report)

        # --interactive only makes sense with a fix script to run.
        if args.fix or args.interactive:
            if report.overall == Status.OK:
                log_info_safe(
                    logger,
                    "System is VFIO-ready",
                    prefix="CHECK",
                )
                return 0

            # Generate remediation script using secure temp file
            import tempfile

            script_text = remediation_script(report)
            fd, temp_path = tempfile.mkstemp(suffix="_vfio_fix.sh", prefix="pcileech_")
            temp = Path(temp_path)
            try:
                os.write(fd, script_text.encode())
            finally:
                os.close(fd)
            temp.chmod(0o700)

            log_info_safe(
                logger,
                safe_format("Remediation script written to {path}", path=temp),
                prefix="CHECK",
            )

            if not args.interactive:
                log_info_safe(
                    logger,
                    safe_format(
                        "Remediation script written to {path}. "
                        "Use --interactive to run it, or execute manually.",
                        path=temp,
                    ),
                    prefix="CHECK",
                )
                return 1

            confirm = input("Run remediation script now? [y/N]: ").strip().lower()
            if confirm not in ("y", "yes"):
                log_info_safe(logger, "Aborted", prefix="CHECK")
                return 1

            log_info_safe(
                logger,
                "Executing remediation script (requires root)",
                prefix="CHECK",
            )
            try:
                subprocess.run(["sudo", str(temp)], check=True)

                # Re-run diagnostics after remediation
                log_info_safe(
                    logger,
                    "Re-running diagnostics after remediation",
                    prefix="CHECK",
                )
                new_report = Diagnostics(args.device).run()
                render(new_report)
                return 0 if new_report.can_proceed else 1
            except subprocess.CalledProcessError as e:
                log_error_safe(
                    logger,
                    safe_format("Remediation script failed: {error}", error=str(e)),
                    prefix="CHECK",
                )
                return 1
            except (OSError, PermissionError) as e:
                log_error_safe(
                    logger,
                    safe_format(
                        "Cannot execute remediation script: {error}", error=str(e)
                    ),
                    prefix="CHECK",
                )
                return 1

        # Exit with appropriate code
        return 0 if report.can_proceed else 1

    except (ImportError, ModuleNotFoundError) as e:
        log_error_safe(
            logger,
            safe_format(
                "VFIO diagnostics module not found. "
                "Ensure you're running from the PCILeech project directory. "
                "Details: {error}",
                error=str(e),
            ),
            prefix="CHECK",
        )
        _report_error(e)
        return 1
    except KeyboardInterrupt:
        log_info_safe(logger, "VFIO check interrupted by user", prefix="CHECK")
        return 1
    except Exception as e:
        from pcileechfwgenerator.error_utils import log_error_with_root_cause

        log_error_with_root_cause(logger, "VFIO check failed", e)

        _report_error(e)
        if logger.isEnabledFor(logging.DEBUG):
            import traceback

            traceback.print_exc()
        return 1


def handle_version(args):
    """Handle version information."""
    logger = get_logger(__name__)

    # Use centralized version resolver
    try:
        from pcileechfwgenerator.utils.version_resolver import get_version_info

        version_info = get_version_info()
        version = version_info.get("version", "unknown")
        title = version_info.get("title", "PCILeech Firmware Generator")
        build_date = version_info.get("build_date", "unknown")
        commit_hash = version_info.get("commit_hash", "unknown")

        log_info_safe(
            logger,
            safe_format("{title} v{version}", title=title, version=version),
            prefix="VERSION",
        )
        log_info_safe(
            logger,
            safe_format("Build date: {build_date}", build_date=build_date),
            prefix="VERSION",
        )
        log_info_safe(
            logger,
            safe_format("Commit hash: {commit_hash}", commit_hash=commit_hash),
            prefix="VERSION",
        )

    except (ImportError, ModuleNotFoundError, AttributeError):
        log_info_safe(logger, get_version(), prefix="VERSION")

    log_info_safe(logger, "Copyright (c) 2024 PCILeech Project", prefix="VERSION")
    log_info_safe(logger, "Licensed under MIT License", prefix="VERSION")

    # Show additional version info
    try:
        from importlib.metadata import version as get_pkg_version

        pkg_ver = get_pkg_version("pcileechfwgenerator")
        log_info_safe(
            logger,
            safe_format("Package version: {version}", version=pkg_ver),
            prefix="VERSION",
        )
    except Exception as e:
        log_debug_safe(
            logger,
            safe_format(
                "Package version info unavailable: {error}",
                prefix="VERSION",
                error=str(e),
            ),
        )

    try:
        from pcileechfwgenerator.cli import version_checker

        version_checker.report_update_status(
            skip=getattr(args, "skip_version_check", False)
        )
    except Exception:  # noqa: BLE001 - never fail the version command
        pass

    return 0


def handle_donor_template(args):
    """Handle donor template generation."""
    logger = get_logger(__name__)
    try:
        from pcileechfwgenerator.device_clone.donor_info_template import (
            DonorInfoTemplateGenerator,
        )

        # If validate flag is set, validate the file instead
        if args.validate:
            try:
                validator = DonorInfoTemplateGenerator()
                is_valid, errors = validator.validate_template_file(args.validate)
                if is_valid:
                    log_info_safe(
                        logger,
                        safe_format(
                            "Template file '{file}' is valid", file=args.validate
                        ),
                        prefix="DONOR",
                    )
                    return 0
                else:
                    log_error_safe(
                        logger,
                        safe_format(
                            "Template file '{file}' has validation errors:",
                            file=args.validate,
                        ),
                        prefix="DONOR",
                    )
                    for error in errors:
                        log_error_safe(
                            logger,
                            safe_format("  • {error}", error=error),
                            prefix="DONOR",
                        )
                    return 1
            except (OSError, IOError) as e:
                log_error_safe(
                    logger,
                    safe_format("Cannot read template file: {error}", error=str(e)),
                    prefix="DONOR",
                )
                return 1
            except Exception as e:
                from pcileechfwgenerator.error_utils import log_error_with_root_cause

                log_error_with_root_cause(logger, "Error validating template", e)
                return 1

        # Generate template
        generator = DonorInfoTemplateGenerator()

        # If BDF is specified, try to pre-fill with device info
        if args.bdf:
            log_info_safe(
                logger,
                safe_format(
                    "Generating template with device info from {bdf}", bdf=args.bdf
                ),
                prefix="DONOR",
            )
            try:
                template = generator.generate_template_from_device(args.bdf)
                # Check if we actually got device info
                if template["device_info"]["identification"]["vendor_id"] is None:
                    log_error_safe(
                        logger,
                        safe_format(
                            "Failed to read device information from {bdf}. Possible causes: device does not exist, insufficient permissions (try sudo), or lspci unavailable",
                            bdf=args.bdf,
                        ),
                        prefix="DONOR",
                    )
                    return 1
            except subprocess.SubprocessError as e:
                log_error_safe(
                    logger,
                    safe_format("Device query command failed: {error}", error=str(e)),
                    prefix="DONOR",
                )
                return 1
            except (OSError, PermissionError) as e:
                log_error_safe(
                    logger,
                    safe_format(
                        "Cannot access device information: {error}", error=str(e)
                    ),
                    prefix="DONOR",
                )
                return 1
            except Exception as e:
                from pcileechfwgenerator.error_utils import log_error_with_root_cause

                log_error_with_root_cause(logger, "Could not read device info", e)
                return 1
        elif args.blank:
            # Generate minimal template
            template = generator.generate_minimal_template()
            log_info_safe(
                logger, "Generating minimal donor info template", prefix="DONOR"
            )
        else:
            # Generate full template
            template = generator.generate_blank_template()

        # Save the template
        generator.save_template_dict(
            template, Path(args.save_to), pretty=not args.compact
        )
        log_info_safe(
            logger,
            safe_format("Donor info template saved to: {file}", file=args.save_to),
            prefix="DONOR",
        )

        if args.bdf:
            log_info_safe(
                logger,
                "Template pre-filled with device information. Review and complete missing fields.",
                prefix="DONOR",
            )
        else:
            log_info_safe(
                logger,
                "Next steps: (1) Fill device-specific values, (2) Run behavioral profiling, (3) Use template for device cloning",
                prefix="DONOR",
            )

        return 0

    except KeyboardInterrupt:
        log_info_safe(
            logger, "Donor template generation interrupted by user", prefix="DONOR"
        )
        return 1
    except (OSError, IOError, PermissionError) as e:
        log_error_safe(
            logger,
            safe_format("Cannot write template file: {error}", error=str(e)),
            prefix="DONOR",
        )
        return 1
    except Exception as e:
        from pcileechfwgenerator.error_utils import log_error_with_root_cause

        log_error_with_root_cause(logger, "Failed to generate donor template", e)
        return 1


if __name__ == "__main__":
    sys.exit(main())
