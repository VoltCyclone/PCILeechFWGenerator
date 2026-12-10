#!/usr/bin/env python3
"""USB device management and firmware flashing utilities."""

import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import List, Tuple

from pcileechfwgenerator.error_utils import (
    format_user_friendly_error,
    log_error_with_root_cause,
)

from ..log_config import get_logger
from ..shell import Shell
from ..string_utils import log_info_safe, safe_format

logger = get_logger(__name__)

USBLOADER_DOCS_URL = "https://docs.lambdaconcept.com/screamer/programming.html"


class UsbloaderNotFoundError(RuntimeError):
    """``usbloader`` is not on PATH, so ``pcileech flash`` cannot run."""


def usbloader_missing_message(firmware: "Path | None" = None) -> str:
    """Explain what to do when ``usbloader`` is missing.

    Most users who hit this own a board that usbloader doesn't flash, so say
    which boards it is for before telling anyone to install it.
    """
    target = f" ({firmware})" if firmware is not None else ""
    return (
        "usbloader was not found in PATH.\n"
        "  - `pcileech flash` only flashes LambdaConcept boards (Squirrel, "
        "Screamer) through usbloader.\n"
        "  - Other boards, such as CaptainDMA or ZDMA, are flashed with the "
        f"vendor's own tool: load the generated bitstream{target} with it. "
        "You don't need usbloader.\n"
        f"  - For a LambdaConcept board, install usbloader ({USBLOADER_DOCS_URL}). "
        "sudo uses its own PATH, so put usbloader somewhere root can find it, "
        "such as /usr/local/bin."
    )


def list_usb_devices() -> List[Tuple[str, str]]:
    """Return list of USB devices as (vid:pid, description) tuples.

    Returns:
        List of tuples containing (vid:pid, description) for each USB device
    """
    shell = Shell()

    try:
        output = shell.run("lsusb").splitlines()
    except Exception:
        logger.warning("Failed to list USB devices")
        return []

    devices = []
    for line in output:
        match = re.match(
            r"Bus.*Device.*ID\s+([0-9a-fA-F]{4}:[0-9a-fA-F]{4})\s+(.*)", line
        )
        if match:
            vid_pid = match.group(1)
            # Strip whitespace from description
            description = match.group(2).strip()
            devices.append((vid_pid, description))

    return devices


def select_usb_device() -> str:
    """Interactive USB device selection for flashing.

    Returns:
        Selected device VID:PID string

    Raises:
        RuntimeError: If no USB devices found or selection fails
    """
    devices = list_usb_devices()
    if not devices:
        error_msg = "No USB devices found"
        logger.error(error_msg)
        raise RuntimeError(error_msg)

    print("\nSelect FPGA board / USB programmer:")
    for i, (vid_pid, description) in enumerate(devices):
        print(f" [{i}] {vid_pid}  {description}")

    while True:
        try:
            selection = input("Enter number: ")
            index = int(selection)
            return devices[index][0]  # Return VID:PID
        except (ValueError, IndexError):
            print("  Invalid selection — please try again.")
        except KeyboardInterrupt:
            logger.warning("USB device selection interrupted by user")
            raise


def flash_firmware(bin_path: Path) -> None:
    """Flash firmware to FPGA board using usbloader.

    Args:
        bin_path: Path to firmware binary file

    Raises:
        RuntimeError: If flashing fails or usbloader not found
    """
    logger.info("Starting firmware flash process")

    if shutil.which("usbloader") is None:
        print(usbloader_missing_message(bin_path), file=sys.stderr)
        # The exception text goes into error reports: keep it short and
        # free of paths.
        raise UsbloaderNotFoundError("usbloader not found in PATH")

    if not bin_path.exists():
        error_msg = f"Firmware file not found: {bin_path}"
        logger.error(error_msg)
        raise RuntimeError(error_msg)

    try:
        vid_pid = select_usb_device()
        log_info_safe(
            logger,
            safe_format("Selected USB device: {vidpid}", vidpid=vid_pid),
            prefix="FLASH",
        )
        print(f"[*] Flashing firmware using VID:PID {vid_pid}")

        # Use safer subprocess call with proper argument list
        subprocess.run(
            ["usbloader", "--vidpid", vid_pid, "-f", str(bin_path)], check=True
        )
        logger.info("Firmware flashed successfully")
        print("[✓] Firmware flashed successfully")

    except subprocess.CalledProcessError as e:
        # Log concise root cause and show user-friendly guidance
        log_error_with_root_cause(logger, "Flash failed", e)
        print(
            format_user_friendly_error(e, context="firmware flash"),
            file=sys.stderr,
        )
        raise RuntimeError("Flash failed") from e
    except Exception as e:
        log_error_with_root_cause(logger, "Unexpected error during firmware flash", e)
        print(
            format_user_friendly_error(e, context="firmware flash"),
            file=sys.stderr,
        )
        raise RuntimeError("Unexpected error during firmware flash") from e
