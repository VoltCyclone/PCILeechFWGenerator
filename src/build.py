"""
PCILeech FPGA Firmware Builder Main Script
Usage:
    python3 build.py \
            --bdf 0000:03:00.0 \
            --board pcileech_75t484_x1 \
            [--vivado] \
            [--preload-msix]
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from concurrent.futures import as_completed
from dataclasses import dataclass, is_dataclass, replace
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple, Union

from pcileechfwgenerator.host_collect.offline import MSIX_LAYOUT_FIELDS
from pcileechfwgenerator.host_collect.snapshot import (
    SnapshotError,
    load_configured_snapshot,
    load_snapshot,
    verify_current_device,
)
from pcileechfwgenerator.string_utils import (
    log_debug_safe,
    log_error_safe,
    log_info_safe,
    log_warning_safe,
    safe_format,
)
from pcileechfwgenerator.templating.template_context_validator import (
    clear_global_template_cache,
)
from pcileechfwgenerator.utils.build_logger import get_build_logger
from pcileechfwgenerator.utils.file_manifest import create_manifest_tracker
from pcileechfwgenerator.utils.template_validator import create_template_validator
from pcileechfwgenerator.utils.vfio_decision import make_vfio_decision

from .device_clone.constants import PRODUCTION_DEFAULTS
from .device_clone.msix_capability import parse_msix_capability
from .exceptions import MSIXPreloadError  # noqa: F401 - needed for a unit test
from .exceptions import (
    ConfigurationError,
    DeviceConfigError,
    FileOperationError,
    ModuleImportError,
    PCILeechBuildError,
    PlatformCompatibilityError,
    VivadoIntegrationError,
)
from .log_config import get_logger, setup_logging

BUFFER_SIZE = 1024 * 1024
CONFIG_SPACE_PATH_TEMPLATE = "/sys/bus/pci/devices/{}/config"
DEFAULT_OUTPUT_DIR = "output"
DEFAULT_PROFILE_DURATION = 30
MAX_PARALLEL_FILE_WRITES = 4
FILE_WRITE_TIMEOUT = 30

REQUIRED_MODULES = [
    "pcileechfwgenerator.device_clone.pcileech_generator",
    "pcileechfwgenerator.device_clone.behavior_profiler",
    "pcileechfwgenerator.templating.tcl_builder",
]

SPECIAL_FILE_EXTENSIONS = {".coe", ".hex"}
SYSTEMVERILOG_EXTENSION = ".sv"


def _preflight_startup_vivado_version(
    output_dir: Union[str, Path],
    vivado_path: str,
    detected_version: Optional[str],
    logger: logging.Logger,
) -> None:
    """Fail fast when a startup-qualified build would hit an old Vivado.

    Advisory only: the Tcl guard inside Vivado stays authoritative. An
    unknown version passes here and is checked there.
    """
    from .vivado_handling.requester_plan import POLICY_JSON
    from .vivado_handling.requester_qualification import (
        startup_vivado_version_error,
    )

    policy_file = Path(output_dir) / POLICY_JSON
    try:
        policy = json.loads(policy_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(policy, dict) or not policy.get("startup_qualification"):
        return
    version = detected_version
    if not version or version == "unknown":
        from .vivado_handling.vivado_utils import _detect_version, get_vivado_version

        version = get_vivado_version(str(Path(vivado_path) / "bin" / "vivado"))
        if version == "unknown":
            version = _detect_version(Path(vivado_path))
    error = startup_vivado_version_error(version)
    if error is None:
        return
    log_error_safe(logger, error, prefix="VIVADO")
    raise VivadoIntegrationError(error)


def _as_int(value: Union[int, str], field: str) -> int:
    """Normalize numeric identifier that may be int, hex (0x) or decimal string."""
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        s = value.strip()
        # int(s, 0) accepts 0x... hex, 0o... octal, or decimal (no prefix)
        if not s:
            raise TypeError(
                safe_format(
                    "Unsupported numeric format for {field}: {val}",
                    field=field,
                    val=value,
                )
            )
        try:
            return int(s, 0)
        except ValueError:
            if re.fullmatch(r"[0-9A-Fa-f]+", s):
                return int(s, 16)
            if re.fullmatch(r"\d+", s):
                return int(s, 10)
            raise TypeError(
                safe_format(
                    "Unsupported numeric format for {field}: {val}",
                    field=field,
                    val=value,
                )
            )
    raise TypeError(safe_format("Unsupported type for {field}", field=field))


def _optional_int(value: Optional[Union[int, str]]) -> Optional[int]:
    """Optional version of _as_int returning None when not parseable."""
    if value in (None, ""):
        return None
    try:
        return _as_int(value, "optional_field")
    except Exception:  # pragma: no cover
        return None


def _bar_field(bar: object, name: str) -> object:
    """Read a field from a stored BAR record (dict or object)."""
    if isinstance(bar, dict):
        return bar.get(name)
    return getattr(bar, name, None)


def _bar_int(bar: object, name: str) -> Optional[int]:
    """Read an integer BAR field, rejecting bools and non-integers."""
    value = _bar_field(bar, name)
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def _stored_served_bar_indexes(
    bar_config: Dict[str, object],
) -> Tuple[Set[object], object]:
    """Return the served BAR indexes and the register BAR index."""
    descriptors = bar_config.get("served_bars")
    if not isinstance(descriptors, (list, tuple)):
        register_index = bar_config.get(
            "served_bar_index", bar_config.get("bar_index", 0)
        )
        return {register_index}, register_index
    register_index = next(
        (
            _bar_field(bar, "index")
            for bar in descriptors
            if _bar_field(bar, "role") in ("registers", "registers+msix")
        ),
        None,
    )
    return {_bar_field(bar, "index") for bar in descriptors}, register_index


def _legacy_donor_size(legacy_roundup: object, index: int, size: int) -> Optional[int]:
    """Recover a donor size from an older single-BAR round-up record.

    Used only when the record's geometry agrees with the stored aperture.
    """
    if not isinstance(legacy_roundup, dict):
        return None
    if not (
        legacy_roundup.get("index") == index
        and legacy_roundup.get("cloned_size") == size == 4096
        and legacy_roundup.get("host_bar_sizing_readback_differs") is True
    ):
        return None
    candidate = _bar_int(legacy_roundup, "donor_size")
    if candidate is not None and 0 < candidate < size:
        return candidate
    return None


def _resized_record(bar: object, cloned_size: int, donor_size: int) -> object:
    """Return a copy of a stored BAR record with the served aperture size."""
    if isinstance(bar, dict):
        return {**bar, "size": cloned_size, "donor_size": donor_size}
    if is_dataclass(bar) and not isinstance(bar, type):
        return replace(bar, size=cloned_size, donor_size=donor_size)
    raise ValueError("stored BAR record cannot be resized")


def _resolve_stored_memory_bar(
    bar: object,
    *,
    served: bool,
    legacy_roundup: object,
    strict: bool,
    size_policy: Callable[..., int],
) -> Tuple[object, int, Optional[Tuple[int, int]]]:
    """Apply the served-aperture policy to one stored BAR record.

    Returns the (possibly resized) record, the donor size to bound evidence
    with (0 when the record is not a sized memory BAR), and the
    ``(donor_size, cloned_size)`` round-up when one applies.
    """
    index = _bar_int(bar, "index")
    size = _bar_int(bar, "size")
    is_memory = (
        _bar_field(bar, "is_memory") is not False
        and _bar_field(bar, "is_io") is not True
    )
    if index is None or size is None or not is_memory:
        return bar, 0, None

    donor_size: Optional[int] = size
    if _bar_field(bar, "donor_size") is not None:
        donor_size = _bar_int(bar, "donor_size")
    else:
        donor_size = _legacy_donor_size(legacy_roundup, index, size) or size
    if donor_size is None or donor_size > size:
        raise ValueError("donor size disagrees with stored BAR aperture")
    if not served:
        return bar, max(donor_size, 0), None

    cloned_size = size_policy(index, donor_size, strict=strict)
    if cloned_size == donor_size:
        return bar, max(donor_size, 0), None
    if size not in (donor_size, cloned_size):
        raise ValueError("donor size disagrees with served BAR aperture")
    if size != cloned_size or isinstance(bar, dict):
        bar = _resized_record(bar, cloned_size, donor_size)
    return bar, donor_size, (donor_size, cloned_size)


def _resize_stored_descriptor(
    bar: object, roundups: Dict[object, Tuple[int, int]]
) -> object:
    """Resize a stored served-BAR descriptor that still has its donor size."""
    roundup = roundups.get(_bar_field(bar, "index"))
    if roundup is None or _bar_field(bar, "size") != roundup[0]:
        return bar
    raw = bar if isinstance(bar, dict) else getattr(bar, "model_dump")()
    return {**raw, "size": roundup[1]}


def _rederive_bar_models(
    template_context: Dict[str, Any],
    snapshot: Any,
    *,
    writable_bar_fallback: bool = False,
    strict_bar_fidelity: bool = False,
) -> Dict[str, Any]:
    """Never serve BAR models carried inside a stored template context.

    Stored models are a file anyone can edit; only the capture's learning
    manifest is evidence. Strip every stored model and re-derive them through
    the same trust boundary Stage 2 uses (``compile_manifest_bar_models``).
    """
    from pcileechfwgenerator.device_clone.bar_model_loader import serialize_bar_model
    from pcileechfwgenerator.device_clone.pcileech_context import (
        _EVIDENCE_ONLY_BAR_KEYS,
    )
    from pcileechfwgenerator.device_clone.register_policy import (
        LearningBuildBlocked,
        compilation_report,
        compile_manifest_bar_models,
        learning_build_blockers,
        servable_models,
        served_bar_fidelity,
    )
    from pcileechfwgenerator.device_clone.served_bar import (
        apply_served_bar_roundups,
        register_bar_config,
        served_bars_from_config,
        served_memory_bar_size,
    )

    def record_fidelity(config: Dict[str, Any]) -> None:
        config["served_bar_fidelity"] = served_bar_fidelity(config)
        descriptors = served_bars_from_config(config)
        config["served_bar_fidelities"] = {
            str(bar.index): served_bar_fidelity(
                {**config, "served_bar_index": bar.index}
            )
            for bar in descriptors or ()
        }

    learning = getattr(snapshot, "learning", None)
    if learning is not None:
        blockers = learning_build_blockers(learning)
        if blockers:
            raise LearningBuildBlocked(blockers)
    context = dict(template_context)
    context.pop("bar_models", None)
    bar_config = context.get("bar_config")
    if not isinstance(bar_config, dict):
        return context
    legacy_roundup = bar_config.get("served_bar_aperture_roundup")
    bar_config = {
        k: v for k, v in bar_config.items() if k not in _EVIDENCE_ONLY_BAR_KEYS
    }

    descriptors = bar_config.get("served_bars")
    served_indexes, register_index = _stored_served_bar_indexes(bar_config)
    bars = bar_config.get("bars")
    memory_bars = []
    roundups: Dict[object, Tuple[int, int]] = {}
    resized_bars = []
    for bar in bars if bars is not None else descriptors or ():
        index = _bar_field(bar, "index")
        bar, donor_size, roundup = _resolve_stored_memory_bar(
            bar,
            served=index in served_indexes,
            legacy_roundup=legacy_roundup if index == register_index else None,
            strict=strict_bar_fidelity,
            size_policy=served_memory_bar_size,
        )
        if roundup is not None:
            roundups[index] = roundup
        if donor_size:
            memory_bars.append((index, donor_size))
        resized_bars.append(bar)

    if roundups:
        bar_config["bars"] = resized_bars
        if descriptors is not None:
            bar_config["served_bars"] = [
                _resize_stored_descriptor(bar, roundups) for bar in descriptors
            ]
        if register_index in roundups:
            donor_size, cloned_size = roundups[register_index]
            if bar_config.get("aperture_size") in (None, donor_size):
                bar_config["aperture_size"] = cloned_size

    bar_config = register_bar_config(bar_config)
    bar_config["bar_fallback"] = (
        "generic_ram" if writable_bar_fallback else "readonly_zero"
    )
    context["bar_config"] = bar_config
    results = (
        compile_manifest_bar_models(learning, memory_bars, include_empty=True)
        if learning is not None
        else {}
    )
    served = servable_models(results)
    apply_served_bar_roundups(bar_config, served, roundups, get_logger(__name__))
    if served:
        bar_config["bar_models"] = {
            index: serialize_bar_model(model) for index, model in served.items()
        }
    bar_config["bar_model_report"] = compilation_report(results)
    record_fidelity(bar_config)
    if learning is None:
        return context
    for index, mode in bar_config["served_bar_fidelities"].items():
        if int(index) != bar_config.get("served_bar_index", 0) and mode in (
            "generic_ram",
            "readonly_zero",
        ):
            log_warning_safe(
                get_logger(__name__),
                safe_format(
                    "BAR{idx}: no learned model; serving {mode} outside MSI-X "
                    "windows. Donor behavior there is unverified.",
                    idx=index,
                    mode=mode,
                ),
                prefix="BAR",
            )
    if bar_config["served_bar_fidelity"] in ("generic_ram", "readonly_zero"):
        log_warning_safe(
            get_logger(__name__),
            safe_format(
                "Served BAR has no learned register model; emulating {mode}, "
                "not the donor's register behavior",
                mode=bar_config["served_bar_fidelity"],
            ),
            prefix="BAR",
        )
    return context


def _subsystem_fields(host_context: Dict[str, Any]) -> Dict[str, Any]:
    """Subsystem IDs for a fallback device_config, keeping 0 distinct from None.

    The ``*_int`` keys are what the template helpers read first; without them
    they parse the string form, which misreads digit-only hex as decimal.
    """
    fields: Dict[str, Any] = {}
    for key in ("subsystem_vendor_id", "subsystem_device_id"):
        value = host_context.get(key)
        if isinstance(value, str):
            # PCI IDs are always hex, even when every digit is 0-9.
            text = value.strip().lower().removeprefix("0x")
            value = int(text, 16) if text else None
        fields[key] = None if value is None else format(value, "04x")
        if value is not None:
            fields[f"{key}_int"] = value
    return fields


@dataclass(slots=True)
class BuildConfiguration:
    """Configuration for the firmware build process."""

    bdf: str
    board: str
    output_dir: Path
    enable_profiling: bool = True
    preload_msix: bool = True
    profile_duration: float = DEFAULT_PROFILE_DURATION
    parallel_writes: bool = True
    max_workers: int = MAX_PARALLEL_FILE_WRITES
    output_template: Optional[str] = None
    donor_template: Optional[str] = None
    vivado_path: Optional[str] = None
    vivado_jobs: int = 4
    vivado_timeout: Optional[int] = None
    enable_error_injection: bool = False
    # Opt-out: serve generic writable RAM when the served BAR has no model.
    writable_bar_fallback: bool = False
    strict_bar_fidelity: bool = False
    # Opt-in: restore the hard abort when a donor completion-timeout capability
    # (DevCap2 ranges / Disable Supported) cannot be represented on this board's
    # IP. Default False: warn and build, recording the gap.
    strict_cpl_timeout_fidelity: bool = False
    # Legacy FT601 PHY (FT601_PHY_MMCM=0) on boards that default to the MMCM one.
    ft601_legacy_phy: bool = False
    disable_vfio: bool = False
    enable_mmio_learning: bool = True
    force_recapture: bool = False
    from_capture: Optional[Path] = None
    # Stage 1 capture of a donor that is present and verified: local builds
    # render from it instead of re-reading the device.
    capture_dir: Optional[Path] = None
    # True only for an explicit --from-capture build; such builds are
    # unverified and are the only ones that get the offline warnings and lock.
    offline_input: bool = False
    # Set only after the user accepted the unverified-build risk.
    offline_risk_accepted: bool = False


def _in_container() -> bool:
    """Whether this process runs inside the Stage 2 build container."""
    return Path("/run/.containerenv").exists() or Path("/.dockerenv").exists()


@dataclass(slots=True)
class MSIXData:
    """Container for MSI-X capability data."""

    preloaded: bool
    msix_info: Optional[Dict[str, Any]] = None
    config_space_hex: Optional[str] = None
    config_space_bytes: Optional[bytes] = None


@dataclass(slots=True)
class ExtractedDeviceInfo:
    """Flat device identifiers extracted at build time from the template context.

    Distinct from :class:`pcileechfwgenerator.device_clone.device_config.DeviceConfiguration`,
    which is the rich, nested device profile. This is a build-time summary only.
    """

    vendor_id: int
    device_id: int
    revision_id: int
    class_code: int
    requires_msix: bool
    pcie_lanes: int


# Backward-compatible alias. The original name collided with the rich
# device_clone.DeviceConfiguration model; new code should use ExtractedDeviceInfo.
DeviceConfiguration = ExtractedDeviceInfo


class ModuleChecker:
    """Validates that required Python modules are importable."""

    def __init__(self, required_modules: List[str]):
        self.required_modules = required_modules
        self.logger = get_logger(self.__class__.__name__)

    def check_all(self) -> None:
        for module in self.required_modules:
            self._check_module(module)

    def _check_module(self, module: str) -> None:
        try:
            __import__(module)
        except ImportError as err:
            self._handle_import_error(module, err)

    def _handle_import_error(self, module: str, error: ImportError) -> None:
        diagnostics = self._gather_diagnostics(module)
        error_msg = (
            f"Required module `{module}` is missing. "
            "Ensure the production container/image is built correctly.\n"
            f"{diagnostics}"
        )
        raise ModuleImportError(error_msg) from error

    def _gather_diagnostics(self, module: str) -> str:
        lines = [
            "\n[DIAGNOSTICS] Python module import failure",
            f"Python version: {sys.version}",
            f"PYTHONPATH: {os.environ.get('PYTHONPATH', 'Not set')}",
            f"Current directory: {os.getcwd()}",
        ]

        module_parts = module.split(".")
        module_path = os.path.join(*module_parts) + ".py"
        alt_module_path = (
            os.path.join(*module_parts[1:]) + ".py" if len(module_parts) > 1 else ""
        )

        lines.extend(
            [
                f"Looking for module file at: {module_path}",
                (
                    f"✓ File exists at {module_path}"
                    if os.path.exists(module_path)
                    else f"✗ File not found at {module_path}"
                ),
            ]
        )

        if alt_module_path:
            lines.extend(
                [
                    f"Looking for module file at: {alt_module_path}",
                    (
                        f"✓ File exists at {alt_module_path}"
                        if os.path.exists(alt_module_path)
                        else f"✗ File not found at {alt_module_path}"
                    ),
                ]
            )

        module_dir = os.path.dirname(module_path)
        lines.append(f"Checking for __init__.py files in path: {module_dir}")

        current_dir = ""
        for part in module_dir.split(os.path.sep):
            if not part:
                continue
            current_dir = os.path.join(current_dir, part)
            init_path = os.path.join(current_dir, "__init__.py")
            status = "✓" if os.path.exists(init_path) else "✗"
            lines.append(f"{status} __init__.py in {current_dir}")

        lines.append("\nPython module search path:")
        lines.extend(f"  - {path}" for path in sys.path)

        return "\n".join(lines)


class MSIXManager:
    """Preloads MSI-X capability data before VFIO binding."""

    def __init__(self, bdf: str, logger: Optional[logging.Logger] = None):
        self.bdf = bdf
        self.logger = logger or get_logger(self.__class__.__name__)

    def preload_data(self) -> MSIXData:
        """Load a validated capture or read live config; invalid captures fail closed."""
        disable_vfio = bool(os.environ.get("DEVICE_CONTEXT_PATH")) or any(
            os.environ.get(name, "").lower() in ("1", "true", "yes", "on")
            for name in ("PCILEECH_DISABLE_VFIO", "PCILEECH_HOST_CONTEXT_ONLY")
        )
        # Keep validation outside the optional live-probe exception handler.
        snapshot = load_configured_snapshot(self.bdf, include_msix_only=True)
        if snapshot is not None:
            if not disable_vfio and verify_current_device(snapshot) == "absent":
                # A live run needs the device; only offline builds may proceed.
                raise SnapshotError("the donor device is not present for a live build")
            raw = snapshot.msix["msix_info"]
            if raw and int(raw.get("table_size", 0)) > 0:
                # load_snapshot verified these against the config bytes; extra
                # sidecar keys are unverified and never forwarded (#682).
                msix_info = {key: raw[key] for key in MSIX_LAYOUT_FIELDS}
                return MSIXData(
                    preloaded=True,
                    msix_info=msix_info,
                    config_space_hex=snapshot.config_space.hex(),
                    config_space_bytes=snapshot.config_space,
                )
            return MSIXData(preloaded=False)
        if disable_vfio:
            return MSIXData(preloaded=False)
        try:
            config_space_path = CONFIG_SPACE_PATH_TEMPLATE.format(self.bdf)
            if not os.path.exists(config_space_path):
                log_warning_safe(
                    self.logger,
                    "Config space not accessible via sysfs, skipping MSI-X preload",
                    prefix="MSIX",
                )
                return MSIXData(preloaded=False)

            config_space_bytes = self._read_config_space(config_space_path)
            config_space_hex = config_space_bytes.hex()
            msix_info = parse_msix_capability(config_space_hex)

            if msix_info["table_size"] > 0:
                log_info_safe(
                    self.logger,
                    safe_format(
                        "Found MSI-X capability: {vectors} vectors",
                        vectors=msix_info["table_size"],
                    ),
                    prefix="MSIX",
                )
                return MSIXData(
                    preloaded=True,
                    msix_info=msix_info,
                    config_space_hex=config_space_hex,
                    config_space_bytes=config_space_bytes,
                )
            else:
                # No MSI-X capability found -> treat as not preloaded so callers
                # don't assume hardware MSI-X values are available.
                log_info_safe(
                    self.logger,
                    "No MSI-X capability found",
                    prefix="MSIX",
                )
                return MSIXData(preloaded=False, msix_info=None)

        except (OSError, IOError) as e:
            log_warning_safe(
                self.logger,
                safe_format("MSI-X preload failed - I/O error: {err}", err=str(e)),
                prefix="MSIX",
            )
            if self.logger.isEnabledFor(logging.DEBUG):
                import traceback

                log_debug_safe(
                    self.logger,
                    safe_format(
                        "MSI-X preload I/O traceback:\n{tb}",
                        tb=traceback.format_exc(),
                    ),
                    prefix="MSIX",
                )
            return MSIXData(preloaded=False)
        except Exception as e:
            log_warning_safe(
                self.logger,
                safe_format(
                    "MSI-X preload failed - unexpected error: {err}", err=str(e)
                ),
                prefix="MSIX",
            )
            if self.logger.isEnabledFor(logging.DEBUG):
                import traceback

                log_debug_safe(
                    self.logger,
                    safe_format(
                        "MSI-X preload unexpected traceback:\n{tb}",
                        tb=traceback.format_exc(),
                    ),
                    prefix="MSIX",
                )
            return MSIXData(preloaded=False)

    def inject_data(self, result: Dict[str, Any], msix_data: MSIXData) -> None:
        """Inject preloaded MSI-X data into the generation result."""
        if not self._should_inject(msix_data):
            return

        log_info_safe(
            self.logger, safe_format("Using preloaded MSI-X data"), prefix="MSIX"
        )

        if msix_data.msix_info is not None:
            if "msix_data" not in result or not result["msix_data"]:
                result["msix_data"] = self._create_msix_result(msix_data.msix_info)

            if (
                "template_context" in result
                and "msix_config" in result["template_context"]
            ):
                result["template_context"]["msix_config"].update(
                    {
                        "is_supported": True,
                        "num_vectors": msix_data.msix_info["table_size"],
                    }
                )

    def _read_config_space(self, path: str) -> bytes:
        """Read PCI config space from sysfs."""
        with open(path, "rb") as f:
            return f.read()

    def _should_inject(self, msix_data: MSIXData) -> bool:
        """Check if MSI-X data should be injected."""
        return (
            msix_data.preloaded
            and msix_data.msix_info is not None
            and msix_data.msix_info.get("table_size", 0) > 0
        )

    def _create_msix_result(self, msix_info: Dict[str, Any]) -> Dict[str, Any]:
        """Create MSI-X result dictionary from capability info."""
        return {
            "capability_info": msix_info,
            "table_size": msix_info["table_size"],
            "table_bir": msix_info["table_bir"],
            "table_offset": msix_info["table_offset"],
            "pba_bir": msix_info["pba_bir"],
            "pba_offset": msix_info["pba_offset"],
            "enabled": msix_info["enabled"],
            "function_mask": msix_info["function_mask"],
            "is_valid": True,
            "validation_errors": [],
        }


class FileOperationsManager:
    """Manages file operations with optional parallel processing."""

    def __init__(
        self,
        output_dir: Path,
        parallel: bool = True,
        max_workers: int = MAX_PARALLEL_FILE_WRITES,
        logger: Optional[logging.Logger] = None,
    ):
        self.output_dir = output_dir
        self.parallel = parallel
        self.max_workers = max_workers
        self.logger = logger or get_logger(self.__class__.__name__)
        self._ensure_output_dir()

    def write_systemverilog_modules(
        self, modules: Dict[str, str]
    ) -> Tuple[List[str], List[str]]:
        """Write SystemVerilog modules to disk. COE files handled separately."""
        sv_dir = self.output_dir / "src"
        sv_dir.mkdir(parents=True, exist_ok=True)

        write_tasks = []
        sv_files = []
        special_files = []

        for name, content in modules.items():
            if name.endswith(".coe"):
                continue

            file_path, category = self._determine_file_path(name, sv_dir)

            if category == "sv":
                sv_files.append(file_path.name)
            else:
                special_files.append(file_path.name)

            write_tasks.append((file_path, content))

        if self.parallel and len(write_tasks) > 1:
            self._parallel_write(write_tasks)
        else:
            self._sequential_write(write_tasks)

        return sv_files, special_files

    def write_json(self, filename: str, data: Any, indent: int = 2) -> None:
        """Write JSON data to a file."""
        file_path = self.output_dir / filename
        log_info_safe(
            self.logger,
            "Writing JSON file: {filename}",
            filename=filename,
            prefix="BUILD",
        )
        try:
            with open(file_path, "w", buffering=BUFFER_SIZE) as f:
                json.dump(
                    data,
                    f,
                    indent=indent,
                    default=self._json_serialize_default,
                )
            log_info_safe(
                self.logger,
                "Successfully wrote JSON file: {filename}",
                filename=filename,
                prefix="BUILD",
            )
        except (OSError, IOError) as e:
            raise FileOperationError(
                f"Failed to write JSON file {filename}: I/O error - {e}"
            ) from e
        except (TypeError, ValueError) as e:
            raise FileOperationError(
                f"Failed to write JSON file {filename}: Invalid data - {e}"
            ) from e
        except Exception as e:
            raise FileOperationError(
                f"Failed to write JSON file {filename}: Unexpected error - {e}"
            ) from e

    def write_text(self, filename: str, content: str) -> None:
        """Write text content to a file."""
        file_path = self.output_dir / filename
        log_info_safe(
            self.logger,
            "Writing text file: {filename}",
            filename=filename,
            prefix="BUILD",
        )
        try:
            with open(file_path, "w", buffering=BUFFER_SIZE) as f:
                f.write(content)
            log_info_safe(
                self.logger,
                "Successfully wrote text file: {filename}",
                filename=filename,
                prefix="BUILD",
            )
        except (OSError, IOError) as e:
            raise FileOperationError(
                f"Failed to write text file {filename}: I/O error - {e}"
            ) from e
        except UnicodeEncodeError as e:
            raise FileOperationError(
                f"Failed to write text file {filename}: Encoding error - {e}"
            ) from e
        except Exception as e:
            raise FileOperationError(
                f"Failed to write text file {filename}: Unexpected error - {e}"
            ) from e

    def list_artifacts(self) -> List[str]:
        """List all file artifacts in the output directory."""
        return [
            str(p.relative_to(self.output_dir))
            for p in self.output_dir.rglob("*")
            if p.is_file()
        ]

    def _ensure_output_dir(self) -> None:
        """Ensure the output directory exists."""
        self.output_dir.mkdir(parents=True, exist_ok=True)

    def _determine_file_path(self, name: str, base_dir: Path) -> Tuple[Path, str]:
        """Determine the file path and category for a module."""
        if any(name.endswith(ext) for ext in SPECIAL_FILE_EXTENSIONS):
            return base_dir / name, "special"

        if name.endswith((SYSTEMVERILOG_EXTENSION, ".v")):
            return base_dir / name, "sv"
        else:
            return base_dir / f"{name}{SYSTEMVERILOG_EXTENSION}", "sv"

    def _parallel_write(self, write_tasks: List[Tuple[Path, str]]) -> None:
        """Write files in parallel."""
        with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
            futures = {
                executor.submit(self._write_single_file, path, content): path
                for path, content in write_tasks
            }

            failed_writes = []
            try:
                for future in as_completed(futures, timeout=FILE_WRITE_TIMEOUT):
                    path = futures[future]
                    try:
                        future.result()
                    except (OSError, IOError) as e:
                        failed_writes.append((path, f"I/O error: {e}"))
                    except UnicodeEncodeError as e:
                        failed_writes.append((path, f"Encoding error: {e}"))
                    except Exception as e:
                        failed_writes.append((path, f"Unexpected error: {e}"))
            except FutureTimeoutError as e:
                raise FileOperationError(
                    f"Parallel write timed out after {FILE_WRITE_TIMEOUT}s"
                ) from e

            if failed_writes:
                error_details = "; ".join([f"{p}: {e}" for p, e in failed_writes])
                raise FileOperationError(
                    f"Failed to write {len(failed_writes)} file(s): {error_details}"
                )

    def _sequential_write(self, write_tasks: List[Tuple[Path, str]]) -> None:
        """Write files sequentially."""
        for path, content in write_tasks:
            try:
                self._write_single_file(path, content)
            except (OSError, IOError) as e:
                raise FileOperationError(
                    f"Failed to write file {path}: I/O error - {e}"
                ) from e
            except UnicodeEncodeError as e:
                raise FileOperationError(
                    f"Failed to write file {path}: Encoding error - {e}"
                ) from e
            except Exception as e:
                raise FileOperationError(
                    f"Failed to write file {path}: Unexpected error - {e}"
                ) from e

    def _write_single_file(self, path: Path, content: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", buffering=BUFFER_SIZE, encoding="utf-8") as f:
            f.write(content)

    def _json_serialize_default(self, obj: Any) -> str:
        """Default JSON serialization function for complex objects."""
        return obj.__dict__ if hasattr(obj, "__dict__") else str(obj)


class ConfigurationManager:
    """Manages build configuration and validation."""

    def __init__(self, logger: Optional[logging.Logger] = None):
        self.logger = logger or get_logger(self.__class__.__name__)

    def create_from_args(self, args: argparse.Namespace) -> BuildConfiguration:
        """Create build configuration from command line arguments."""
        self._validate_args(args)

        use_prod = os.environ.get("PCILEECH_PRODUCTION_DEFAULTS", "").lower() in (
            "1",
            "true",
            "yes",
        )
        enable_profiling = args.profile > 0
        preload_msix = getattr(args, "preload_msix", True)

        from_capture = getattr(args, "from_capture", None)
        offline_risk_accepted = False
        if from_capture:
            from .host_collect.offline import load_offline_capture
            from .utils.vfio_decision import VFIODecision

            snapshot = load_offline_capture(Path(from_capture), args.bdf)
            if (
                args.profile
                or getattr(args, "donor_template", None)
                or getattr(args, "force_recapture", False)
            ):
                raise ConfigurationError(
                    "Offline builds cannot profile, recapture or override donor data"
                )
            from .host_collect.offline_notice import confirm_offline_build

            accepted = bool(getattr(args, "accept_offline_risk", False))
            # A forwarded acceptance already showed the warning on the host.
            confirm_offline_build(accepted, warn=not accepted)
            offline_risk_accepted = True
            args.bdf = snapshot.identity.bdf
            vfio_decision = VFIODecision(
                False, ["explicit offline capture"], "offline_capture"
            )
        else:
            vfio_decision = make_vfio_decision(args, logger=self.logger)
        disable_vfio = not vfio_decision.enabled
        if use_prod:
            if not getattr(args, "profile_explicit", True):
                enable_profiling = PRODUCTION_DEFAULTS.get("BEHAVIOR_PROFILING", True)
            preload_msix = PRODUCTION_DEFAULTS.get("MSIX_CAPABILITY", True)

        if disable_vfio:
            enable_profiling = False

        # MMIO learning requires root and should be disabled in containers
        enable_mmio_learning = (
            not getattr(args, "no_mmio_learning", False) and not disable_vfio
        )
        force_recapture = getattr(args, "force_recapture", False)

        return BuildConfiguration(
            bdf=args.bdf,
            board=args.board,
            output_dir=Path(args.output).resolve(),
            enable_profiling=enable_profiling,
            preload_msix=preload_msix,
            profile_duration=(0 if disable_vfio else args.profile),
            output_template=getattr(args, "output_template", None),
            donor_template=getattr(args, "donor_template", None),
            vivado_path=getattr(args, "vivado_path", None),
            vivado_jobs=getattr(args, "vivado_jobs", 4),
            vivado_timeout=getattr(args, "vivado_timeout", None),
            enable_error_injection=getattr(args, "enable_error_injection", False),
            writable_bar_fallback=getattr(args, "writable_bar_fallback", False),
            strict_bar_fidelity=getattr(args, "strict_bar_fidelity", False),
            strict_cpl_timeout_fidelity=getattr(
                args, "strict_cpl_timeout_fidelity", False
            ),
            ft601_legacy_phy=getattr(args, "ft601_legacy_phy", False),
            disable_vfio=disable_vfio,
            enable_mmio_learning=enable_mmio_learning,
            force_recapture=force_recapture,
            from_capture=Path(from_capture).resolve() if from_capture else None,
            capture_dir=(
                Path(args.capture_dir).resolve()
                if getattr(args, "capture_dir", None) and not from_capture
                else None
            ),
            offline_input=bool(from_capture),
            offline_risk_accepted=offline_risk_accepted,
        )

    def extract_device_config(
        self, template_context: Dict[str, Any], has_msix: bool
    ) -> ExtractedDeviceInfo:
        """Extract and validate device configuration from build results."""
        device_config = template_context.get("device_config")
        pcie_config = template_context.get("pcie_config", {})

        # Fail immediately if device config is missing or empty - no fallbacks
        if not device_config:
            raise ConfigurationError(
                "Device configuration is missing from template context. "
                "This would result in generic firmware that is not device-specific. "
                "Ensure proper device detection and configuration space analysis."
            )

        required_fields = {
            "vendor_id": "Vendor ID",
            "device_id": "Device ID",
            "revision_id": "Revision ID",
            "class_code": "Class Code",
        }

        log_debug_safe(
            self.logger,
            "Validating device config fields: "
            + ", ".join(
                [
                    f"{k}={device_config.get(k, 'missing')}"
                    for k in required_fields.keys()
                ]
            ),
            prefix="BUILD",
        )

        for field, display_name in required_fields.items():
            value = device_config.get(field)
            if value is None:
                raise ConfigurationError(
                    "Cannot generate device-specific firmware without "
                    f"valid {display_name}."
                )

            if isinstance(value, (int, str)):
                int_value = _as_int(value, field)
                if int_value == 0:
                    # Revision ID = 0x00 is valid for many real devices
                    # Only vendor_id, device_id, and class_code should be non-zero
                    if field == "revision_id":
                        log_info_safe(
                            self.logger,
                            "Revision ID is 0x00 - this is valid for many devices",
                            prefix="BUILD",
                        )
                        vendor_id = _as_int(
                            device_config.get("vendor_id", 0), "vendor_id"
                        )
                        device_id = _as_int(
                            device_config.get("device_id", 0), "device_id"
                        )
                        if vendor_id == 0 or device_id == 0:
                            raise ConfigurationError(
                                "Cannot accept Revision ID = 0x00 when Vendor ID "
                                f"(0x{vendor_id:04X}) or Device ID "
                                f"(0x{device_id:04X}) are also zero - this "
                                "indicates an uninitialized device"
                            )
                    else:
                        raise ConfigurationError(
                            f"{display_name} is zero (0x{int_value:04X}), which "
                            "indicates "
                            "a generic or uninitialized value. Use a real device "
                            "for cloning."
                        )

        vendor_id = _as_int(device_config["vendor_id"], "vendor_id")
        device_id = _as_int(device_config["device_id"], "device_id")

        if vendor_id == 0 or device_id == 0:
            raise ConfigurationError(
                f"Invalid vendor/device ID combination "
                f"(0x{vendor_id:04X}:0x{device_id:04X}). "
                f"Zero values indicate uninitialized or generic configuration."
            )

        if vendor_id == 0xFFFF or device_id == 0xFFFF:
            raise ConfigurationError(
                f"Invalid vendor/device ID combination "
                f"(0x{vendor_id:04X}:0x{device_id:04X}). "
                f"FFFF values indicate invalid or uninitialized configuration."
            )

        revision_id = _as_int(device_config["revision_id"], "revision_id")
        class_code = _as_int(device_config["class_code"], "class_code")

        return ExtractedDeviceInfo(
            vendor_id=vendor_id,
            device_id=device_id,
            revision_id=revision_id,
            class_code=class_code,
            requires_msix=has_msix,
            pcie_lanes=pcie_config.get("max_lanes", 1),
        )

    def _validate_args(self, args: argparse.Namespace) -> None:
        """Validate command line arguments."""
        if not getattr(args, "from_capture", None) and not self._is_valid_bdf(args.bdf):
            raise ConfigurationError(
                f"Invalid BDF format: {args.bdf}. "
                "Expected format: XXXX:XX:XX.X (e.g., 0000:03:00.0)"
            )

        if not math.isfinite(args.profile) or args.profile < 0:
            raise ConfigurationError(
                safe_format(
                    "Invalid profile duration: {profile}. Must be >= 0 and finite",
                    profile=args.profile,
                )
            )

    def _is_valid_bdf(self, bdf: str) -> bool:
        """Check if BDF string matches XXXX:XX:XX.X format."""
        pattern = r"^[0-9a-fA-F]{4}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-9a-fA-F]$"
        return isinstance(bdf, str) and bool(re.match(pattern, bdf))


class FirmwareBuilder:
    """
    This class orchestrates the firmware generation process using
    dedicated manager classes for different responsibilities.
    """

    def __init__(
        self,
        config: BuildConfiguration,
        msix_manager: Optional[MSIXManager] = None,
        file_manager: Optional[FileOperationsManager] = None,
        config_manager: Optional[ConfigurationManager] = None,
        logger: Optional[logging.Logger] = None,
    ):
        """Initialize the firmware builder with dependency injection."""
        self.config = config
        self.offline_capture = None
        self.capture_mode = "offline"
        # Legacy host-context-only flags are aliases for the same strict reader,
        # never permission to probe hardware when saved data is incomplete.
        if config.disable_vfio and not config.from_capture:
            # The env-var capture path exists for the live container stage
            # only; elsewhere it would bypass --from-capture handling.
            if not _in_container():
                raise ConfigurationError(
                    "Host-context-only mode is internal to container builds; "
                    "use --from-capture"
                )
            default_context = Path(
                os.environ.get("MSIX_DATA_PATH", "/app/output/msix_data.json")
            ).with_name("device_context.json")
            context_path = Path(
                os.environ.get("DEVICE_CONTEXT_PATH", str(default_context))
            )
            msix_path = Path(
                os.environ.get(
                    "MSIX_DATA_PATH", str(context_path.with_name("msix_data.json"))
                )
            )
            if (
                context_path.name != "device_context.json"
                or msix_path.name != "msix_data.json"
                or context_path.parent.resolve() != msix_path.parent.resolve()
            ):
                raise ConfigurationError(
                    "Host-context-only mode requires a canonical capture pair; "
                    "use --from-capture"
                )
            # The live container stage cannot size BARs or read the device, so
            # it renders from the host-verified capture with the same validated
            # renderer as offline builds (but no unverified-build safeguards).
            snapshot = load_snapshot(context_path, msix_path, config.bdf)
            from .host_collect.offline import (
                validate_offline_snapshot,
                validate_render_request,
            )

            try:
                validate_offline_snapshot(snapshot)
                validate_render_request(
                    snapshot,
                    context_path.parent,
                    config.output_dir,
                    config.output_template,
                )
            except ConfigurationError as error:
                raise ConfigurationError(
                    "Container builds render from the saved capture, which "
                    f"cannot be rendered ({error})"
                ) from None
            self.offline_capture = snapshot
            self.capture_mode = "container"
            config.enable_mmio_learning = False
        if config.from_capture:
            config.offline_input = True
            if not config.offline_risk_accepted:
                raise ConfigurationError(
                    "Offline builds require accepting the unverified-build risk "
                    "(--accept-offline-risk or the interactive prompt)"
                )
            from .host_collect.offline import (
                load_offline_capture,
                validate_render_request,
            )

            self.offline_capture = load_offline_capture(config.from_capture, config.bdf)
            if (
                config.enable_profiling
                or config.donor_template
                or config.force_recapture
            ):
                raise ConfigurationError(
                    "Offline configuration requests live collection or donor overrides"
                )
            validate_render_request(
                self.offline_capture,
                config.from_capture,
                config.output_dir,
                config.output_template,
            )
            config.disable_vfio = True
            config.enable_mmio_learning = False
        if config.capture_dir and not config.from_capture and not config.disable_vfio:
            self._load_local_capture(config)
        self.logger = logger or get_logger(self.__class__.__name__)

        self.build_logger = get_build_logger(self.logger)
        self.file_manifest = create_manifest_tracker(self.logger)
        self.template_validator = create_template_validator(
            self._get_repo_root(), self.logger
        )

        self.msix_manager = msix_manager or MSIXManager(config.bdf, self.logger)
        self.file_manager = file_manager or FileOperationsManager(
            config.output_dir,
            parallel=config.parallel_writes,
            max_workers=config.max_workers,
            logger=self.logger,
        )
        self.config_manager = config_manager or ConfigurationManager(self.logger)

        self._init_components()
        self._device_config: Optional[DeviceConfiguration] = None
        # Completion-timeout fidelity gaps found while staging the PCIe IP
        # override (non-strict mode). Recorded here so run_vivado() can repeat
        # the warning as a banner right before the long synthesis.
        self._cpl_timeout_fidelity_gaps: List[Dict[str, Any]] = []

    def _load_local_capture(self, config: BuildConfiguration) -> None:
        """Render a local build from its Stage 1 capture.

        Stage 2 does no device reads: config space, BARs, MSI-X and learned
        register behavior all come from the capture the host just collected.
        The only live access is a read-only identity check of the PCI header,
        so a capture is never applied to a different device. Behavior
        profiling observes the live donor and is the explicit exception: a
        local build that requests it keeps the live path.
        """
        from .host_collect.offline import (
            validate_offline_snapshot,
            validate_render_request,
        )

        if config.enable_profiling and config.profile_duration > 0:
            raise ConfigurationError(
                "Behavior profiling observes the live donor; it cannot be "
                "combined with rendering from the Stage 1 capture"
            )
        if config.capture_dir is None:
            raise ConfigurationError("No Stage 1 capture directory was supplied")
        directory = Path(config.capture_dir)
        snapshot = load_snapshot(
            directory / "device_context.json",
            directory / "msix_data.json",
            config.bdf,
        )
        if verify_current_device(snapshot) != "verified":
            raise SnapshotError(
                "the donor is not present; rebuild from the saved capture with "
                "--from-capture"
            )
        try:
            validate_offline_snapshot(snapshot)
            validate_render_request(
                snapshot, directory, config.output_dir, config.output_template
            )
        except (ConfigurationError, SnapshotError) as error:
            raise ConfigurationError(
                f"The Stage 1 capture cannot be rendered ({error})"
            ) from None
        self.offline_capture = snapshot
        self.capture_mode = "local"
        config.enable_profiling = False
        config.enable_mmio_learning = False

    def _clean_stale_build_state(self) -> None:
        """Wipe Vivado project/scratch state left over from a prior build.

        Prevents the "IP locked / file already in project / no reference
        checkpoint" warning cascade when re-running in the same output dir.
        Source files and final artifacts (bit/mcs/dcp/rpt/log) are preserved;
        only Vivado-generated state is removed.
        """
        from pcileechfwgenerator.vivado_handling import clean_stale_build_state
        from pcileechfwgenerator.vivado_handling.pcileech_build_integration import (
            STAGE2_MANIFEST_NAME,
        )

        # A manifest from an earlier run must not outlive a failed Stage 2:
        # Stage 3 only accepts the set this run finalizes.
        (self.config.output_dir / STAGE2_MANIFEST_NAME).unlink(missing_ok=True)

        clean_stale_build_state(
            self.config.output_dir,
            logger=self.logger,
            prefix="BUILD",
        )

    def _validate_board_template(self) -> None:
        """Validate board template before build."""
        self.build_logger.info(
            safe_format("Validating board: {board}", board=self.config.board),
            prefix="TEMPLATE",
        )

        is_valid, warnings = self.template_validator.validate_board_template(
            self.config.board
        )

        if warnings:
            for warning in warnings:
                self.build_logger.warning(warning, prefix="TEMPLATE")

        if not is_valid:
            self.build_logger.warning(
                "Board template validation failed - build may fail", prefix="TEMPLATE"
            )
        else:
            self.build_logger.info(
                "Board template validation passed", prefix="TEMPLATE"
            )

    def _get_repo_root(self) -> Path:
        """Get the repository root path."""
        current_file = Path(__file__).resolve()
        for parent in current_file.parents:
            if (parent / ".git").exists():
                return parent
            if (parent / "lib" / "voltcyclone-fpga").exists():
                return parent
            if (parent / "pcileech-fpga").exists():
                return parent

        return Path.cwd()

    def _phase(self, message: str) -> None:
        """Log a build phase message with standardized formatting."""
        self.build_logger.phase(message)

    def build(self) -> List[str]:
        """Run the full firmware generation flow."""
        try:
            self.build_logger.push_phase("stale_state_cleanup")
            self._clean_stale_build_state()
            self.build_logger.pop_phase("stale_state_cleanup")

            if self.config.offline_input and self.offline_capture is not None:
                from .host_collect.offline_notice import write_build_warning

                write_build_warning(self.config.output_dir, self.offline_capture)

            self.build_logger.push_phase("template_validation")
            self._validate_board_template()
            self.build_logger.pop_phase("template_validation")

            self.build_logger.push_phase("host_context_check")
            host_context = self._check_host_collected_context()
            self.build_logger.pop_phase("host_context_check")

            donor_template = self._load_donor_template()

            if host_context:
                self.build_logger.push_phase("host_context_generation")
                self._phase("Using host-collected device context …")

                config_space_hex = host_context.get("config_space_hex", "")
                config_space_bytes = (
                    bytes.fromhex(config_space_hex) if config_space_hex else b""
                )

                config_space_data = {
                    "raw_config_space": config_space_bytes,
                    "config_space_hex": config_space_hex,
                    "vendor_id": format(host_context.get("vendor_id", 0), "04x"),
                    "device_id": format(host_context.get("device_id", 0), "04x"),
                    "class_code": format(host_context.get("class_code", 0), "06x"),
                    "revision_id": format(host_context.get("revision_id", 0), "02x"),
                    "device_info": {
                        "vendor_id": host_context.get("vendor_id"),
                        "device_id": host_context.get("device_id"),
                        "class_code": host_context.get("class_code"),
                        "revision_id": host_context.get("revision_id"),
                        "subsystem_vendor_id": host_context.get("subsystem_vendor_id"),
                        "subsystem_device_id": host_context.get("subsystem_device_id"),
                    },
                }

                self.build_logger.info(
                    safe_format(
                        "Using device IDs: VID=0x{vid} DID=0x{did} Class=0x{cls}",
                        vid=config_space_data["vendor_id"],
                        did=config_space_data["device_id"],
                        cls=config_space_data["class_code"],
                    ),
                    prefix="HOST_CFG",
                )

                if not host_context.get("device_config"):
                    host_context["device_config"] = {
                        "device_bdf": self.config.bdf,
                        "vendor_id": format(host_context.get("vendor_id", 0), "04x"),
                        "device_id": format(host_context.get("device_id", 0), "04x"),
                        "class_code": format(host_context.get("class_code", 0), "06x"),
                        "revision_id": format(
                            host_context.get("revision_id", 0), "02x"
                        ),
                        # None (not collected / type-1) lets templates fall
                        # back to the main IDs; a raw 0 is donor data.
                        **_subsystem_fields(host_context),
                        "enable_perf_counters": False,
                        "enable_advanced_features": False,
                        "enable_error_injection": False,
                        "enable_dma_operations": False,
                        "enable_interrupt_coalescing": False,
                    }
                    self.build_logger.info(
                        "Constructed device_config from host context device IDs",
                        prefix="HOST_CFG",
                    )
                else:
                    self.build_logger.info(
                        "Using existing device_config from host context",
                        prefix="HOST_CFG",
                    )

                generation_result = {
                    "template_context": host_context,
                    "systemverilog_modules": {},
                    "config_space_data": config_space_data,
                    "msix_data": host_context.get("msix_data"),
                }
                self.build_logger.info(
                    "Complete device context loaded from host - "
                    "skipping container VFIO operations",
                    prefix="HOST_CFG",
                )
                self._write_template_context_audit(host_context)
                self.build_logger.pop_phase("host_context_generation")
            else:
                # Fallback to container-based generation with MSI-X preloading
                self.build_logger.push_phase("firmware_generation")
                msix_data = self._preload_msix()

                self._phase("Generating PCILeech firmware …")
                generation_result = self._generate_firmware(donor_template)

                self._inject_msix(generation_result, msix_data)
                self.build_logger.pop_phase("firmware_generation")

            self.build_logger.push_phase("module_writing")
            self._phase("Writing SystemVerilog modules …")
            self._write_modules(generation_result)
            self.build_logger.pop_phase("module_writing")

            self.build_logger.push_phase("profile_generation")
            self._phase("Generating behavior profile …")
            self._generate_profile()
            self.build_logger.pop_phase("profile_generation")

            self.build_logger.push_phase("tcl_generation")
            self._phase("Generating TCL scripts …")
            self._generate_tcl_scripts(generation_result)
            self.build_logger.pop_phase("tcl_generation")

            self.build_logger.push_phase("constraint_writing")
            self._write_xdc_files(generation_result)
            self.build_logger.pop_phase("constraint_writing")

            # Last Stage 2 step that mutates src/ip/constraints: overlay the
            # fresh generated memories onto the staged IP and record the
            # artifact set Stage 3 must consume.
            self.build_logger.push_phase("artifact_finalization")
            self._phase("Finalizing build artifacts …")
            self._finalize_stage2_artifacts(generation_result)
            self.build_logger.pop_phase("artifact_finalization")

            self.build_logger.push_phase("device_info_saving")
            self._phase("Saving device information …")
            self._save_device_info(generation_result)
            self.build_logger.pop_phase("device_info_saving")

            self._store_device_config(generation_result)

            self.build_logger.push_phase("post_build_validation")
            self._phase("Running post-build validation …")
            self._run_post_build_validation(generation_result)
            self.build_logger.pop_phase("post_build_validation")

            if self.config.output_template:
                self.build_logger.push_phase("donor_template_generation")
                self._phase("Writing donor template …")
                self._generate_donor_template(generation_result)
                self.build_logger.pop_phase("donor_template_generation")

            self.build_logger.push_phase("manifest_saving")
            self._save_file_manifest()
            self.build_logger.pop_phase("manifest_saving")

            return self.file_manager.list_artifacts()

        except PlatformCompatibilityError:
            raise
        except (ConfigurationError, FileOperationError, VivadoIntegrationError):
            raise
        except KeyboardInterrupt:
            log_warning_safe(
                self.logger,
                "Build interrupted by user",
                prefix="BUILD",
            )
            raise
        except Exception as e:
            log_error_safe(
                self.logger,
                safe_format("Build failed: {err}", err=str(e)),
                prefix="BUILD",
            )
            if self.logger.isEnabledFor(logging.DEBUG):
                import traceback

                log_debug_safe(
                    self.logger,
                    safe_format(
                        "Build failure traceback:\n{tb}",
                        tb=traceback.format_exc(),
                    ),
                    prefix="BUILD",
                )
            raise PCILeechBuildError(
                safe_format("Build failed: {err}", err=str(e))
            ) from e

    def _save_file_manifest(self) -> None:
        """Save the file manifest for audit purposes."""
        manifest_path = self.config.output_dir / "file_manifest.json"
        self.file_manifest.save_manifest(manifest_path)

        manifest = self.file_manifest.get_manifest()
        self.build_logger.info(
            safe_format(
                "Saved file manifest: {files} files, {size} bytes, "
                "{dups} duplicates skipped",
                files=manifest.total_files,
                size=manifest.total_size_bytes,
                dups=len(manifest.duplicate_operations),
            ),
            prefix="FILEMGR",
        )

    def _warn_relaxed_cpl_timeout_fidelity(self) -> None:
        """Re-warn about relaxed completion-timeout fidelity before synthesis.

        The gaps were already detailed and written to
        ``cpl_timeout_fidelity_report.json`` during Stage 2 staging, but that
        warning is easy to lose in the staging log. Repeat it as a short banner
        here, right before the long Vivado build, so the user sees up front that
        this bitstream is a deliberate, recorded fidelity relaxation (and how to
        turn it into a hard abort) rather than discovering it afterwards.
        """
        gaps = getattr(self, "_cpl_timeout_fidelity_gaps", None)
        if not gaps:
            return
        caps = ", ".join(str(g.get("capability")) for g in gaps)
        log_warning_safe(
            self.logger,
            safe_format(
                "Building with relaxed completion-timeout fidelity: {count} "
                "donor DevCap2 bit(s) the hard IP cannot represent ({caps}) are "
                "emitted as the IP default. Host-observable in config space, not "
                "used by storage-class drivers; see cpl_timeout_fidelity_report."
                "json. Pass --strict-cpl-timeout-fidelity to abort instead.",
                count=len(gaps),
                caps=caps,
            ),
            prefix="VIVADO",
        )

    def run_vivado(self) -> None:
        """Hand-off to Vivado in batch mode using VivadoRunner."""
        self._warn_relaxed_cpl_timeout_fidelity()
        try:
            from .vivado_handling import VivadoRunner, find_vivado_installation
        except ImportError as e:
            raise VivadoIntegrationError("Vivado handling modules not available") from e

        detected_version: Optional[str] = None
        if self.config.vivado_path:
            vivado_path = self.config.vivado_path
            log_info_safe(
                self.logger,
                safe_format(
                    "Using user-specified Vivado path: {path}", path=vivado_path
                ),
                prefix="VIVADO",
            )
            vivado_exe = Path(vivado_path) / "bin" / "vivado"
            if not vivado_exe.exists():
                raise VivadoIntegrationError(
                    safe_format(
                        "Vivado executable not found at {exe}",
                        exe=str(vivado_exe),
                    )
                )
        else:
            vivado_info = find_vivado_installation()
            if not vivado_info:
                raise VivadoIntegrationError(
                    "Vivado not found in PATH. Use --vivado-path to specify "
                    "installation directory."
                )
            # Extract root path from executable path
            # e.g., /tools/Xilinx/2025.1/Vivado/bin/vivado ->
            #       /tools/Xilinx/2025.1/Vivado
            vivado_exe_path = Path(vivado_info["executable"])
            vivado_path = str(vivado_exe_path.parent.parent)
            detected_version = vivado_info.get("version")
            log_info_safe(
                self.logger,
                safe_format("Auto-detected Vivado at: {path}", path=vivado_path),
                prefix="VIVADO",
            )

        _preflight_startup_vivado_version(
            self.config.output_dir, vivado_path, detected_version, self.logger
        )

        runner = VivadoRunner(
            board=self.config.board,
            output_dir=self.config.output_dir,
            vivado_path=vivado_path,
            logger=self.logger,
            device_config=(
                self._device_config.__dict__ if self._device_config else None
            ),
            vivado_jobs=self.config.vivado_jobs,
            vivado_timeout=self.config.vivado_timeout,
        )

        runner.run()

    def _init_components(self) -> None:
        """Initialize PCILeech generator and other components."""

        from .device_clone.pcileech_generator import (
            PCILeechGenerationConfig,
            PCILeechGenerator,
        )

        offline_capture = getattr(self, "offline_capture", None)
        preloaded_config_space = (
            offline_capture.config_space
            if offline_capture
            else self._load_preloaded_config_space()
        )

        if preloaded_config_space:
            log_info_safe(
                self.logger,
                safe_format(
                    "Using preloaded config space from host: {size} bytes",
                    size=len(preloaded_config_space),
                ),
                prefix="BUILD",
            )
        else:
            if getattr(self.config, "disable_vfio", False):
                # In host-context-only mode we must fail fast if data is missing
                log_error_safe(
                    self.logger,
                    "Host-prepared config space not found "
                    "but VFIO is disabled; aborting",
                    prefix="BUILD",
                )
                raise PCILeechBuildError(
                    "Missing preloaded config space "
                    "(DEVICE_CONTEXT_PATH/MSIX_DATA_PATH); "
                    "container is configured to not perform "
                    "VFIO/sysfs reads."
                )
            else:
                log_info_safe(
                    self.logger,
                    "No preloaded config space available - will use VFIO",
                    prefix="BUILD",
                )

        gen_cfg = PCILeechGenerationConfig(
            device_bdf=self.config.bdf,
            board=self.config.board,
            template_dir=None,
            output_dir=self.config.output_dir,
            enable_behavior_profiling=self.config.enable_profiling,
            behavior_capture_duration=self.config.profile_duration,
            enable_error_injection=getattr(
                self.config, "enable_error_injection", False
            ),
            writable_bar_fallback=getattr(self.config, "writable_bar_fallback", False),
            strict_bar_fidelity=getattr(self.config, "strict_bar_fidelity", False),
            ft601_legacy_phy=getattr(self.config, "ft601_legacy_phy", False),
            preloaded_config_space=preloaded_config_space,
            offline_capture=offline_capture,
            capture_mode=getattr(self, "capture_mode", "offline"),
            enable_mmio_learning=(
                False if offline_capture else self.config.enable_mmio_learning
            ),
            force_recapture=self.config.force_recapture,
        )
        # Explicitly relax VFIO when host data is provided or VFIO is disabled
        # Note: Container environments typically have VFIO warnings due to
        # device binding limitations, but this is expected and handled gracefully
        if getattr(self.config, "disable_vfio", False) or preloaded_config_space:
            setattr(gen_cfg, "strict_vfio", False)

        self.gen = PCILeechGenerator(gen_cfg)

        if self.config.enable_profiling and not getattr(
            self.config, "disable_vfio", False
        ):
            from .device_clone.behavior_profiler import BehaviorProfiler

            self.profiler = BehaviorProfiler(bdf=self.config.bdf)
        else:
            Noop = type("NoopProfiler", (), {})  # pragma: no cover - trivial
            self.profiler = Noop()
            self.profiler.capture_behavior_profile = lambda duration: {
                "duration": duration,
                "events": [],
            }

    def _load_donor_template(self) -> Optional[Dict[str, Any]]:
        """Load donor template if provided."""
        if self.config.donor_template:
            from .device_clone.donor_info_template import DonorInfoTemplateGenerator

            log_info_safe(
                self.logger,
                safe_format(
                    "Loading donor template from: {path}",
                    path=self.config.donor_template,
                ),
                prefix="BUILD",
            )
            try:
                template = DonorInfoTemplateGenerator.load_template(
                    self.config.donor_template
                )
                log_info_safe(
                    self.logger, "Donor template loaded successfully", prefix="BUILD"
                )
                return template
            except Exception as e:
                log_error_safe(
                    self.logger,
                    safe_format("Failed to load donor template: {err}", err=str(e)),
                    prefix="BUILD",
                )
                raise PCILeechBuildError(
                    safe_format("Failed to load donor template: {err}", err=str(e))
                ) from e
        return None

    def _load_preloaded_config_space(self) -> Optional[bytes]:
        """Load config only from a complete capture matching the requested donor."""
        snapshot = load_configured_snapshot(self.config.bdf)
        return snapshot.config_space if snapshot is not None else None

    def _check_host_collected_context(self) -> Optional[Dict[str, Any]]:
        """Return validated host context; rejected captures must stop the build."""
        if getattr(self, "offline_capture", None) is not None:
            return None

        snapshot = load_configured_snapshot(self.config.bdf)
        if snapshot is None:
            return None
        # Only a capture carrying a rendered template context may skip the
        # generator; plain identity captures must be rendered.
        template_context = snapshot.context.get("template_context")
        if isinstance(template_context, dict) and template_context:
            return _rederive_bar_models(
                template_context,
                snapshot,
                writable_bar_fallback=getattr(
                    self.config, "writable_bar_fallback", False
                ),
                strict_bar_fidelity=getattr(self.config, "strict_bar_fidelity", False),
            )
        return None

    def _preload_msix(self) -> MSIXData:
        """Preload MSI-X data if configured."""
        if getattr(self, "offline_capture", None) is not None:
            return MSIXData(preloaded=False)

        if self.config.preload_msix:
            return self.msix_manager.preload_data()
        return MSIXData(preloaded=False)

    def _generate_firmware(
        self, donor_template: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """Generate PCILeech firmware with optional donor template."""
        if donor_template:
            self.gen.config.donor_template = donor_template
        result = self.gen.generate_pcileech_firmware()

        result.setdefault("template_context", {})
        result.setdefault("systemverilog_modules", {})
        result.setdefault("config_space_data", {})
        result.setdefault("msix_data", None)

        tc = result["template_context"]
        tc.setdefault(
            "msix_config",
            {
                "is_supported": False,
                "num_vectors": 0,
            },
        )
        tc.setdefault("msix_data", None)

        try:
            from pcileechfwgenerator.device_clone.hex_formatter import (
                ConfigSpaceHexFormatter,
            )

            config_space_bytes = None
            if "config_space_data" in result:
                config_space_bytes = result["config_space_data"].get("raw_config_space")
                if not config_space_bytes:
                    config_space_bytes = result["config_space_data"].get(
                        "config_space_bytes"
                    )
            if not config_space_bytes and "template_context" in result:
                config_space_bytes = result["template_context"].get(
                    "config_space_bytes"
                )
            if config_space_bytes:
                formatter = ConfigSpaceHexFormatter()
                config_space_hex = formatter.format_config_space_to_hex(
                    config_space_bytes
                )
                if "template_context" in result:
                    result["template_context"]["config_space_hex"] = config_space_hex
                    result["template_context"]["config_space_coe"] = config_space_hex
        except Exception as e:
            log_error_safe(
                self.logger,
                safe_format("Config space hex generation failed: {err}", err=str(e)),
                prefix="BUILD",
            )
            raise PCILeechBuildError(f"Failed to generate config space hex: {e}") from e

        self._write_template_context_audit(result.get("template_context") or {})
        return result

    def _write_template_context_audit(self, ctx: Dict[str, Any]) -> None:
        """Write template key and BAR fidelity reports for the build."""
        try:
            keys = sorted(ctx.keys())
            audit = {
                "context_key_count": len(keys),
                "context_keys": keys,
                "generated_at": time.time(),
            }
            audit_path = self.config.output_dir / "template_context_keys.json"
            with open(audit_path, "w") as f:
                json.dump(audit, f, indent=2)
            bar_config = ctx.get("bar_config")
            if isinstance(bar_config, dict) and "served_bar_fidelity" in bar_config:
                # What the served BAR actually emulates, and every learned
                # behavior that was left out (never silent).
                with open(self.config.output_dir / "bar_model_report.json", "w") as f:
                    report = {
                        "served_bar_index": bar_config.get("served_bar_index"),
                        "served_bar_fidelity": bar_config["served_bar_fidelity"],
                        "bars": bar_config.get("bar_model_report", {}),
                    }
                    if "served_bar_aperture_roundup" in bar_config:
                        report["served_bar_aperture_roundup"] = bar_config[
                            "served_bar_aperture_roundup"
                        ]
                    json.dump(report, f, indent=2, default=str)
            log_debug_safe(
                self.logger,
                safe_format(
                    "Template context audit written ({count} keys) → {path}",
                    count=len(keys),
                    path=str(audit_path),
                ),
                prefix="BUILD",
            )
        except Exception as e:
            log_debug_safe(
                self.logger,
                safe_format("Template context audit skipped: {err}", err=str(e)),
                prefix="BUILD",
            )

    def _inject_msix(self, result: Dict[str, Any], msix_data: MSIXData) -> None:
        """Inject MSI-X data into generation result."""
        self.msix_manager.inject_data(result, msix_data)

    def _write_modules(self, result: Dict[str, Any]) -> None:
        """Write SystemVerilog modules to disk."""
        from pcileechfwgenerator.device_clone.writemask_generator import RW1C_MASK_SV

        modules = result.get("systemverilog_modules", {})
        # The overlay's RW1C mask is authoritative, like the writemask COE;
        # the firmware component fills in only when the overlay has none.
        rw1c_sv = (result.get("firmware_components") or {}).get("rw1c_mask_sv")
        if RW1C_MASK_SV not in modules and isinstance(rw1c_sv, str) and rw1c_sv:
            modules = {**modules, RW1C_MASK_SV: rw1c_sv}
        # Remove stale device BAR files: the build TCL globs src/*.sv, so a
        # leftover file from an earlier run would be compiled in.
        generated_bar_names = ["pcileech_bar_impl_device.sv"] + [
            f"pcileech_bar_impl_device_bar{index}.sv" for index in range(6)
        ]
        for name in generated_bar_names:
            stale = self.config.output_dir / "src" / name
            if name not in modules and stale.exists():
                stale.unlink()
        # Generated initialization memories are written here, fresh, so no
        # later step can observe a COE left by an earlier run. They are
        # overlaid onto the staged IP in _finalize_stage2_artifacts.
        self._generated_memories = self._collect_generated_memories(result)
        if self._generated_memories:
            src_dir = self.config.output_dir / "src"
            src_dir.mkdir(parents=True, exist_ok=True)
            for name, content in self._generated_memories.items():
                try:
                    (src_dir / name).write_text(content, encoding="utf-8")
                except OSError as e:
                    raise FileOperationError(
                        safe_format(
                            "Failed to write generated memory {name}: {err}",
                            name=name,
                            err=e,
                        )
                    ) from e
        if not modules:
            log_warning_safe(
                self.logger,
                "No SystemVerilog modules in generation result",
                prefix="BUILD",
            )
            return

        sv_files, special_files = self.file_manager.write_systemverilog_modules(modules)
        # Board sources copied later must not overwrite these.
        self._generated_sources = set(sv_files) | set(special_files)

        log_info_safe(
            self.logger,
            safe_format(
                "Wrote {count} SystemVerilog modules: {files}",
                count=len(sv_files),
                files=", ".join(sv_files),
            ),
            prefix="BUILD",
        )
        if special_files:
            log_info_safe(
                self.logger,
                safe_format(
                    "Wrote {count} special files: {files}",
                    count=len(special_files),
                    files=", ".join(special_files),
                ),
                prefix="BUILD",
            )

    @staticmethod
    def _collect_generated_memories(result: Dict[str, Any]) -> Dict[str, str]:
        """Return this run's generated ``.coe`` contents keyed by file name.

        The overlay generator's modules are authoritative. The writemask
        firmware component is used only when no writemask module was rendered.
        """
        from pcileechfwgenerator.vivado_handling.pcileech_build_integration import (
            WRITEMASK_COE,
        )

        modules = result.get("systemverilog_modules") or {}
        memories = {
            name: content
            for name, content in modules.items()
            if name.endswith(".coe") and isinstance(content, str) and content.strip()
        }
        components = result.get("firmware_components") or {}
        writemask = components.get("writemask_coe")
        if WRITEMASK_COE not in memories and isinstance(writemask, str):
            if writemask.strip():
                memories[WRITEMASK_COE] = writemask
        return memories

    def _finalize_stage2_artifacts(self, result: Dict[str, Any]) -> None:
        """Overlay generated memories onto staged IP and write the manifest.

        Runs after every Stage 2 step that writes ``src/``, ``ip/``,
        ``constraints/`` or the donor IP override, so Stage 3 receives one
        complete, validated artifact set and never needs the board repository.
        """
        from pcileechfwgenerator.vivado_handling.pcileech_build_integration import (
            HDL_SUFFIXES,
            stage_generated_memories,
            write_stage2_manifest,
        )

        output_dir = self.config.output_dir
        memories = getattr(self, "_generated_memories", None)
        if memories is None:
            memories = self._collect_generated_memories(result)
        hashes = stage_generated_memories(output_dir, memories)

        board_files = getattr(self, "_staged_board_files", None) or {}
        sources = {
            name
            for name in getattr(self, "_generated_sources", ())
            if name.endswith(HDL_SUFFIXES)
        }
        for key in ("systemverilog", "verilog", "packages"):
            sources.update(
                Path(p).name
                for p in board_files.get(key, ())
                if Path(p).name.endswith(HDL_SUFFIXES)
            )

        from pcileechfwgenerator.file_management.repo_manager import FT601_MMCM_XDC
        from pcileechfwgenerator.vivado_handling.requester_plan import (
            FT601_MMCM_SOURCE,
            REQUESTER_SOURCE,
            stage_requester_plan,
        )

        legacy_ft601 = bool(getattr(self.config, "ft601_legacy_phy", False))
        for needed in (FT601_MMCM_SOURCE, REQUESTER_SOURCE):
            if legacy_ft601 and needed not in sources:
                # The requester plan is what binds FT601_PHY_MMCM=0.
                raise PCILeechBuildError(
                    safe_format(
                        "--ft601-legacy-phy needs a board with the MMCM FT601 "
                        "PHY and requester RTL; {board} lacks {src}",
                        src=needed,
                        board=self.config.board,
                    )
                )
        constraints = [Path(p).name for p in board_files.get("constraints", ())]
        if legacy_ft601:
            # The unified build imports only what is listed here. Drop the
            # copy too, so output/constraints shows what the build uses.
            constraints = [c for c in constraints if c != FT601_MMCM_XDC]
            (output_dir / "constraints" / FT601_MMCM_XDC).unlink(missing_ok=True)
        written = getattr(self, "_written_xdc", None)
        if written and legacy_ft601:
            combined = (output_dir / "constraints" / written).read_text("utf-8")
            if f"{FT601_MMCM_XDC} ====" in combined:
                raise PCILeechBuildError(
                    "Legacy FT601 PHY build: the combined board XDC still "
                    "includes the MMCM FT601 constraints"
                )
        if written:
            # board_xdc_content is read_combined_xdc()'s complete board set,
            # without the MMCM FT601 constraints for a legacy-PHY build.
            # Importing it alongside the originals duplicates clock constraints.
            constraints = [written]

        stage_requester_plan(
            output_dir,
            result,
            sources=sources,
            board=self.config.board,
            ft601_phy_mmcm=(
                None if FT601_MMCM_SOURCE not in sources else not legacy_ft601
            ),
        )
        manifest_path = write_stage2_manifest(
            output_dir,
            board=self.config.board,
            sources=sources,
            constraints=constraints,
            generated_memories=hashes,
            ip_definitions=[
                name
                for name in (result.get("tcl_scripts") or {})
                if name.endswith(".xci")
            ],
            impl_hooks=[Path(p).name for p in board_files.get("impl_hooks", ())],
            cdc_check=bool(board_files.get("cdc_check")),
        )
        log_info_safe(
            self.logger,
            safe_format(
                "  • Finalized {sources} sources, {mems} generated memories → {path}",
                sources=len(sources),
                mems=len(hashes),
                path=str(manifest_path),
            ),
            prefix="BUILD",
        )

    def _generate_profile(self) -> None:
        """Generate behavior profile if configured."""
        if getattr(self.config, "disable_vfio", False):
            log_info_safe(
                self.logger,
                "Profiling disabled (host-context-only mode)",
                prefix="BUILD",
            )
            return
        if self.profiler and self.config.profile_duration > 0:
            profile = self.profiler.capture_behavior_profile(
                duration=self.config.profile_duration
            )
            self.file_manager.write_json("behavior_profile.json", profile)
            log_info_safe(
                self.logger,
                "Saved behavior profile to behavior_profile.json",
                prefix="BUILD",
            )

    def _generate_tcl_scripts(self, result: Dict[str, Any]) -> None:
        """Stage the board RTL and constraints for the unified build.

        Board ``vivado_*.tcl`` project scripts are not staged.
        ``build_all.tcl`` is the only Stage 3 entry and builds from the Stage 2
        artifacts.
        """
        board = self.config.board
        if not board or not board.strip():
            raise ConfigurationError(
                "Board name is required for TCL script copying. "
                "Use --board to specify a valid board configuration "
                "(e.g., pciescreamer, ac701_ft601)"
            )

        # Ensure RTL and constraints from the PCILeech submodule are available
        # for Vivado by copying them into the output structure
        try:
            from pcileechfwgenerator.file_management.file_manager import (
                FileManager as _FM,
            )

            fm = _FM(self.config.output_dir)
            fm.create_pcileech_structure()
            # Record exactly what was staged so the Stage 2 manifest excludes
            # anything left in src/ or constraints/ by an earlier run.
            self._staged_board_files = fm.copy_pcileech_sources(
                self.config.board,
                generated=getattr(self, "_generated_sources", ()),
            )
            self._reconcile_rw1c_mask()

        except Exception as e:
            log_error_safe(
                self.logger,
                safe_format(
                    "Failed to stage board sources: {err}",
                    err=str(e),
                ),
                prefix="BUILD",
            )
            raise

        # Patch staged sources with donor IDs. Kept outside the copy try/except
        # so a FifoPatchError doesn't get logged as "Failed to stage board sources".
        self._patch_fifo_with_donor_ids(result)

    def _reconcile_rw1c_mask(self) -> None:
        """Drop the generated RW1C mask when the board RTL doesn't use it."""
        from pcileechfwgenerator.device_clone.writemask_generator import RW1C_MASK_SV
        from pcileechfwgenerator.vivado_handling.pcileech_build_integration import (
            reconcile_rw1c_mask_source,
        )

        generated = set(getattr(self, "_generated_sources", ()))
        board_files = getattr(self, "_staged_board_files", None) or {}
        staged = set(generated)
        for key in ("systemverilog", "verilog", "packages"):
            staged.update(Path(p).name for p in board_files.get(key, ()))
        src_dir = self.config.output_dir / "src"
        if not reconcile_rw1c_mask_source(src_dir, staged):
            generated.discard(RW1C_MASK_SV)
            self._generated_sources = generated
            self._drop_rw1c_writemask_grants(src_dir)

    def _drop_rw1c_writemask_grants(self, src_dir: Path) -> None:
        """Re-render the writemask without RW1C grants for this board.

        Without the RW1C module the RTL writes those bits as plain RW, so a
        host write-1-to-clear would latch them. Fall back to the read-only
        status policy instead.
        """
        from pcileechfwgenerator.device_clone.writemask_generator import (
            WritemaskGenerator,
        )
        from pcileechfwgenerator.vivado_handling.pcileech_build_integration import (
            CFGSPACE_COE,
            WRITEMASK_COE,
        )

        memories = getattr(self, "_generated_memories", None) or {}
        if WRITEMASK_COE not in memories:
            return
        cfgspace = memories.get(CFGSPACE_COE)
        if cfgspace is None and (src_dir / CFGSPACE_COE).is_file():
            cfgspace = (src_dir / CFGSPACE_COE).read_text(encoding="utf-8")
        if cfgspace is None:
            raise PCILeechBuildError(
                "Cannot drop RW1C writemask grants: no generated cfgspace COE"
            )
        gen = WritemaskGenerator()
        writemask = gen.render_writemask_coe(
            gen.parse_cfg_space(cfgspace), include_rw1c=False
        )
        memories[WRITEMASK_COE] = writemask
        self._generated_memories = memories
        (src_dir / WRITEMASK_COE).write_text(writemask, encoding="utf-8")

    def _patch_fifo_with_donor_ids(self, result: Dict[str, Any]) -> None:
        """Rewrite donor PCIe IDs into the staged ``pcileech_fifo.sv``.

        Closes issue #593: upstream ships the FIFO with hardcoded Xilinx IDs
        in the RW reset block, and the CaptainDMA/75t484_x1 fifo references
        ``IfPCIeFifoCore`` fields its header doesn't declare. Both are fixed
        post-copy so the upstream submodule stays unmodified.

        Also writes a Vivado TCL override for the PCIe IP's CONFIG.* fields so
        the host sees donor IDs during PCIe enumeration (T2).
        """
        from pcileechfwgenerator.vivado_handling.fifo_donor_patcher import (
            FifoPatchError,
            apply_fifo_donor_patch,
            donor_ids_from_template_context,
        )
        from pcileechfwgenerator.vivado_handling.pcie_ip_donor_override import (
            PcieIpOverrideError,
            apply_pcie_ip_donor_override,
            donor_pcie_ip_config_from_result,
            validate_donor_ip_build_config,
        )

        donor = donor_ids_from_template_context(result.get("template_context", {}))
        if donor is None:
            # Real donor identity is mandatory — there is no synthetic-donor
            # mode. Continuing would emit a bitstream carrying Xilinx default
            # IDs (the explicit anti-pattern this project forbids) and leave
            # the upstream undeclared `dpcie.pcie_cfg_*` assigns to crash
            # synthesis (issue #631). Fail loudly instead.
            raise DeviceConfigError(
                "Cannot patch FIFO: donor vendor/device IDs are missing from "
                "the template context. The build collected no usable donor "
                "identity, so it would produce firmware with Xilinx default "
                "IDs. Re-run donor collection (Stage 1) and confirm the "
                "device's vendor/device IDs were captured before building "
                "(issues #593, #631)."
            )

        src_dir = self.config.output_dir / "src"
        try:
            summary = apply_fifo_donor_patch(src_dir, donor)
        except FifoPatchError as e:
            log_error_safe(
                self.logger,
                safe_format(
                    "FIFO donor-ID patch failed: {err}",
                    err=str(e),
                ),
                prefix="BUILD",
            )
            raise

        if not summary.get("processed"):
            log_warning_safe(
                self.logger,
                safe_format(
                    "FIFO not patched: {reason}",
                    reason=summary.get("reason", "unknown"),
                ),
                prefix="BUILD",
            )
        else:
            log_info_safe(
                self.logger,
                safe_format(
                    "  • Patched FIFO with donor IDs "
                    "(vendor=0x{vid:04X} device=0x{did:04X} rev=0x{rev:02X})",
                    vid=donor.vendor_id,
                    did=donor.device_id,
                    rev=donor.revision_id,
                ),
                prefix="BUILD",
            )
            log_info_safe(
                self.logger,
                "  • Enabled shadow config space (rw[203]=0 serve cloned "
                "0xA8-0xFF/0x10C+, rw[206]=1 masked host writes)",
                prefix="BUILD",
            )
            if summary.get("cfg_assigns_commented"):
                log_warning_safe(
                    self.logger,
                    safe_format(
                        "Board {board}: pcileech_fifo.sv writes to "
                        "dpcie.pcie_cfg_* fields the staged "
                        "pcileech_header.svh does not declare. The patcher "
                        "commented those assigns out so synthesis succeeds; "
                        "donor IDs reach the design via the cfgspace shadow "
                        "and the IP CONFIG override (issue #593).",
                        board=self.config.board,
                    ),
                    prefix="BUILD",
                )

        self._patch_cfg_dsn(result, donor, src_dir)

        # Override the Vivado PCIe IP CONFIG so donor IDs reach the IP
        # block itself, not just the cfgspace shadow.
        extra_ip_cfg = None
        try:
            extra_ip_cfg = donor_pcie_ip_config_from_result(result)
            validate_donor_ip_build_config(extra_ip_cfg)
            from pcileechfwgenerator.vivado_handling.requester_plan import (
                requester_policy_from_result,
            )

            board_files = getattr(self, "_staged_board_files", None) or {}
            requester_sources = set(getattr(self, "_generated_sources", ()))
            for category in ("systemverilog", "verilog", "packages"):
                requester_sources.update(
                    Path(p).name for p in board_files.get(category, ())
                )
            requester_policy = requester_policy_from_result(
                self.config.output_dir,
                result,
                sources=requester_sources,
                board=self.config.board,
            )
            strict_cpl_timeout = getattr(
                self.config, "strict_cpl_timeout_fidelity", False
            )
            override_options: Dict[str, Any] = {
                "extra": extra_ip_cfg,
                "strict_cpl_timeout": strict_cpl_timeout,
            }
            if requester_policy is not None:
                override_options["requester_policy"] = requester_policy
            ip_summary = apply_pcie_ip_donor_override(
                self.config.output_dir, donor, **override_options
            )
            log_info_safe(
                self.logger,
                safe_format(
                    "  • Wrote PCIe IP CONFIG override {name}",
                    name=Path(ip_summary["override_path"]).name,
                ),
                prefix="BUILD",
            )
            # Only in non-strict mode are the gaps actually dropped and the
            # build allowed to proceed; in strict mode they stay mandatory and
            # Stage 3 aborts, so reporting them here would misdescribe the run.
            if not strict_cpl_timeout:
                self._report_cpl_timeout_fidelity(
                    ip_summary.get("cpl_timeout_fidelity_gaps", [])
                )
        except (PcieIpOverrideError, ValueError) as e:
            # The override is the only path by which donor identity and the
            # MSI-X layout reach the hard PCIe IP. Continuing without it would
            # build stock identity (and a stale override from an earlier run
            # could otherwise be mistaken for this run's).
            log_error_safe(
                self.logger,
                safe_format(
                    "PCIe IP donor override failed: {err}",
                    err=str(e),
                ),
                prefix="BUILD",
            )
            raise

        # Patch the XCI baseline so Vivado's IP starting point matches the
        # donor before the TCL override runs. Without this, Vivado may read
        # stale Xilinx defaults at project-open and skip IP regeneration,
        # baking the wrong IDs into the bitstream (issue #622).
        try:
            from pcileechfwgenerator.vivado_handling.ip_lock_resolver import (
                patch_xci_donor_ids,
            )

            xci_summary = patch_xci_donor_ids(
                self.config.output_dir,
                donor,
                class_code=(
                    extra_ip_cfg.class_code if extra_ip_cfg is not None else None
                ),
                logger=self.logger,
                prefix="BUILD",
            )
            if xci_summary.num_patched:
                log_info_safe(
                    self.logger,
                    safe_format(
                        "  • Patched donor IDs into {count} XCI baseline " "file(s)",
                        count=xci_summary.num_patched,
                    ),
                    prefix="BUILD",
                )
        except Exception as e:
            log_warning_safe(
                self.logger,
                safe_format(
                    "XCI donor-ID baseline patch skipped: {err}",
                    err=str(e),
                ),
                prefix="BUILD",
            )

    def _patch_cfg_dsn(self, result: Dict[str, Any], donor: Any, src_dir: Path) -> None:
        """Write the clone DSN into the staged ``pcileech_pcie_cfg_a7.sv``.

        The hard DSN reports the cfg_dsn port, and the board RTL resets it to
        the stock PCILeech serial. ``dsn_policy`` picks the value, and the IP
        override reads the same policy for DSN_Enabled.
        """
        from pcileechfwgenerator.vivado_handling.cfg_dsn_patcher import (
            CfgDsnPatchError,
            apply_cfg_dsn_patch,
            clone_dsn_for_donor,
        )

        clone = clone_dsn_for_donor(result.get("template_context") or {}, donor)
        try:
            summary = apply_cfg_dsn_patch(src_dir, clone.value)
        except CfgDsnPatchError as e:
            log_error_safe(
                self.logger,
                safe_format("cfg_dsn patch failed: {err}", err=str(e)),
                prefix="BUILD",
            )
            raise

        if not summary.get("processed"):
            log_warning_safe(
                self.logger,
                safe_format(
                    "cfg_dsn not patched: {reason}",
                    reason=summary.get("reason", "unknown"),
                ),
                prefix="BUILD",
            )
        elif clone.source == "donor":
            # The DSN is a per-unit identifier and build logs get shared, so
            # the value stays out of the log.
            log_info_safe(
                self.logger,
                "  • Patched cfg_dsn with the donor DSN",
                prefix="BUILD",
            )
        elif clone.source == "disabled":
            log_info_safe(
                self.logger,
                "  • Donor has no DSN and no extended capabilities: hard DSN "
                "disabled, cfg_dsn set to 0",
                prefix="BUILD",
            )
        elif clone.source == "unverified":
            log_warning_safe(
                self.logger,
                "The donor capture has no DSN and does not record whether the "
                "donor has extended capabilities. The hard DSN stays on with a "
                "deterministic value so no extended capability is hidden. "
                "Re-collect the donor to clone it exactly",
                prefix="BUILD",
            )
        else:
            log_warning_safe(
                self.logger,
                "Donor has no DSN but has extended capabilities. The hard DSN "
                "stays on to keep them, so the clone advertises a deterministic "
                "DSN the donor lacks",
                prefix="BUILD",
            )

    def _report_cpl_timeout_fidelity(self, gaps: List[Dict[str, Any]]) -> None:
        """Warn and record completion-timeout capabilities the IP can't represent.

        Never silent; mirrors the served-BAR fidelity report. These DevCap2 bits
        govern the device's own requester completion-timeout mechanism; the hard
        IP owns the actual timeout behavior, so a gap is host-observable in config
        space (e.g. lspci) but not consumed by storage/AHCI-class function
        drivers — a clone-fingerprint difference, not a DMA/host functional
        failure. Only called in the non-strict (warn) path; strict mode leaves
        these mandatory.
        """
        if not gaps:
            # Clear any prior record so a reused builder never re-warns with a
            # stale banner for a now-clean donor.
            self._cpl_timeout_fidelity_gaps = []
            return
        # Remember them so run_vivado() can re-warn right before synthesis;
        # the per-gap detail and the JSON report below are the authoritative
        # record.
        self._cpl_timeout_fidelity_gaps = gaps
        for gap in gaps:
            log_warning_safe(
                self.logger,
                safe_format(
                    "Completion-timeout fidelity gap: donor {cap} = {donor}, "
                    "built as {emitted} ({reason}). Host-observable in config "
                    "space but not used by storage-class drivers; the clone "
                    "still works. Pass --strict-cpl-timeout-fidelity to abort "
                    "instead.",
                    cap=gap.get("capability"),
                    donor=gap.get("donor"),
                    emitted=gap.get("emitted"),
                    reason=gap.get("reason"),
                ),
                prefix="BUILD",
            )
        try:
            report = {
                "board": self.config.board,
                "generated_at": time.time(),
                "gaps": gaps,
            }
            with open(
                self.config.output_dir / "cpl_timeout_fidelity_report.json", "w"
            ) as f:
                json.dump(report, f, indent=2, default=str)
        except OSError as e:
            log_warning_safe(
                self.logger,
                safe_format(
                    "Could not write cpl_timeout_fidelity_report.json: {err}",
                    err=str(e),
                ),
                prefix="BUILD",
            )

    def _write_xdc_files(self, result: Dict[str, Any]) -> None:
        """Write XDC constraint files to output directory."""
        ctx = result.get("template_context", {})
        board_xdc_content = ctx.get("board_xdc_content", "")

        if not board_xdc_content:
            log_warning_safe(
                self.logger,
                "No board XDC content available to write",
                prefix="BUILD",
            )
            return

        constraints_dir = self.config.output_dir / "constraints"
        constraints_dir.mkdir(parents=True, exist_ok=True)

        board_name = self.config.board
        xdc_filename = f"{board_name}.xdc"
        xdc_path = constraints_dir / xdc_filename

        xdc_path.write_text(board_xdc_content, encoding="utf-8")
        self._written_xdc = xdc_filename

        log_info_safe(
            self.logger,
            safe_format(
                "Wrote XDC constraints file: {filename} ({size} bytes)",
                filename=xdc_filename,
                size=len(board_xdc_content),
            ),
            prefix="BUILD",
        )

    def _save_device_info(self, result: Dict[str, Any]) -> None:
        """Save device information for auditing."""
        config_space_data = result.get("config_space_data", {})
        device_info = config_space_data.get("device_info", {})
        if not device_info:
            log_warning_safe(
                self.logger,
                "No device info available to save",
                prefix="BUILD",
            )
            return
        if getattr(self, "offline_capture", None) is not None:
            from .host_collect.offline import capture_provenance

            device_info = {
                **device_info,
                "input_capture": {
                    **capture_provenance(
                        self.offline_capture, getattr(self, "capture_mode", "offline")
                    ),
                    # A donor template is merged over the capture; say so, so
                    # IDs or BARs are not attributed to the capture alone.
                    "donor_template_applied": bool(
                        getattr(self.config, "donor_template", None)
                    ),
                },
            }
        self.file_manager.write_json("device_info.json", device_info)

    def _store_device_config(self, result: Dict[str, Any]) -> None:
        """Store device configuration for Vivado integration."""
        ctx = result.get("template_context", {})
        msix_data = result.get("msix_data", {})

        if msix_data is None:
            msix_data = {}

        has_msix = "msix_data" in result and result["msix_data"] is not None
        self._device_config = self.config_manager.extract_device_config(ctx, has_msix)

    def _run_post_build_validation(self, result: Dict[str, Any]) -> None:
        """Run post-build validation checks for driver compatibility."""
        from pcileechfwgenerator.utils.post_build_validator import PostBuildValidator

        validator = PostBuildValidator(self.logger)

        is_valid, validation_results = validator.validate_build_output(
            output_dir=self.config.output_dir, generation_result=result
        )

        validator.print_validation_report()

        errors = [r for r in validation_results if r.severity == "error"]
        if errors:
            log_warning_safe(
                self.logger,
                safe_format(
                    "Build completed with {count} validation errors - "
                    "firmware may not work with OS drivers",
                    count=len(errors),
                ),
                prefix="BUILD",
            )

        warnings = [r for r in validation_results if r.severity == "warning"]
        validation_data = {
            "validation_passed": is_valid,
            "total_checks": len(validation_results),
            "errors": len(errors),
            "warnings": len(warnings),
            "results": [
                {
                    "check": r.check_name,
                    "valid": r.is_valid,
                    "severity": r.severity,
                    "message": r.message,
                    "details": r.details,
                }
                for r in validation_results
            ],
        }

        self.file_manager.write_json("validation_report.json", validation_data)

    def _generate_donor_template(self, result: Dict[str, Any]) -> None:
        """Generate and save donor info template if requested."""
        from .device_clone.donor_info_template import DonorInfoTemplateGenerator

        template_context = result.get("template_context", {})
        device_config = template_context.get("device_config", {})

        generator = DonorInfoTemplateGenerator()
        template = generator.generate_blank_template()

        if device_config:
            ident = template["device_info"]["identification"]
            ident["vendor_id"] = device_config.get("vendor_id")
            ident["device_id"] = device_config.get("device_id")
            ident["subsystem_vendor_id"] = device_config.get("subsystem_vendor_id")
            ident["subsystem_device_id"] = device_config.get("subsystem_device_id")
            ident["class_code"] = device_config.get("class_code")
            ident["revision_id"] = device_config.get("revision_id")

        template["metadata"]["device_bdf"] = self.config.bdf

        if self.config.output_template:
            output_path = Path(self.config.output_template)
            if not output_path.is_absolute():
                output_path = self.config.output_dir / output_path

            generator.save_template_dict(template, output_path, pretty=True)
            log_info_safe(
                self.logger,
                safe_format(
                    "Generated donor info template {name}", name=output_path.name
                ),
                prefix="BUILD",
            )


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    """Parse command line arguments."""
    parser = argparse.ArgumentParser(
        description=("PCILeech FPGA Firmware Builder - Improved Modular Edition"),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  # Basic build\n"
            "  %(prog)s --bdf 0000:03:00.0 --board pcileech_75t484_x1\n\n"
            "  # Build with Vivado integration\n"
            "  %(prog)s --bdf 0000:03:00.0 --board pcileech_75t484_x1 --vivado\n\n"
            "  # Build with custom Vivado settings\n"
            "  %(prog)s --bdf 0000:03:00.0 --board pcileech_75t484_x1 "
            "--vivado-path /tools/Xilinx/2025.1/Vivado --vivado-jobs 8\n\n"
            "  # Build with behavior profiling\n"
            "  %(prog)s --bdf 0000:03:00.0 --board pcileech_75t484_x1 "
            "--profile 60\n\n"
            "  # Build without MSI-X preloading\n"
            "  %(prog)s --bdf 0000:03:00.0 --board pcileech_75t484_x1 "
            "--no-preload-msix\n"
        ),
    )

    parser.add_argument(
        "--bdf",
        help="PCI Bus/Device/Function address (e.g., 0000:03:00.0)",
    )
    parser.add_argument(
        "--board",
        required=True,
        help="Target FPGA board key (e.g., pcileech_75t484_x1)",
    )
    parser.add_argument(
        "--profile",
        type=float,
        default=None,
        metavar="SECONDS",
        help=(
            "Capture behavior profile for N seconds (default: "
            f"{DEFAULT_PROFILE_DURATION}, 0 to disable)"
        ),
    )
    parser.add_argument(
        "--vivado", action="store_true", help="Run Vivado build after generation"
    )
    parser.add_argument(
        "--output",
        default=DEFAULT_OUTPUT_DIR,
        help=f"Output directory (default: {DEFAULT_OUTPUT_DIR})",
    )
    parser.add_argument(
        "--no-preload-msix",
        action="store_false",
        dest="preload_msix",
        default=True,
        help="Disable preloading of MSI-X data before VFIO binding",
    )
    parser.add_argument("--from-capture", help="Validated offline capture directory")
    parser.add_argument(
        "--accept-offline-risk",
        action="store_true",
        help="Accept the risks of an unverified --from-capture build without a prompt",
    )
    parser.add_argument(
        "--host-context-only",
        action="store_true",
        help=("Do not touch VFIO/sysfs; require DEVICE_CONTEXT_PATH/MSIX_DATA_PATH"),
    )
    parser.add_argument(
        "--output-template",
        help="Output donor info JSON template alongside build artifacts",
    )
    parser.add_argument(
        "--donor-template",
        help="Use donor info JSON template to override discovered values",
    )
    parser.add_argument(
        "--vivado-path",
        help=(
            "Manual path to Vivado installation directory (e.g., "
            "/tools/Xilinx/2025.1/Vivado)"
        ),
    )
    parser.add_argument(
        "--vivado-jobs",
        type=int,
        default=4,
        choices=range(1, 65),
        metavar="N",
        help="Number of parallel jobs for Vivado builds (1-64, default: 4)",
    )
    parser.add_argument(
        "--vivado-timeout",
        type=int,
        default=None,
        choices=range(60, 86401),
        metavar="SECONDS",
        help="Stop Vivado after this many seconds (60-86400, default: no limit)",
    )

    # MMIO Learning Arguments
    parser.add_argument(
        "--no-mmio-learning",
        action="store_true",
        help=(
            "Disable automatic MMIO trace capture for BAR register learning. "
            "When disabled, uses synthetic BAR content generation."
        ),
    )
    parser.add_argument(
        "--no-mmio-exercise",
        action="store_true",
        help="Trace only the driver probe; do not exercise the device",
    )

    parser.add_argument(
        "--force-recapture",
        action="store_true",
        help=(
            "Force recapture of MMIO traces even if cached models exist. "
            "Useful when driver or device behavior has changed."
        ),
    )

    parser.add_argument(
        "--strict-bar-fidelity",
        action="store_true",
        help="Reject served memory BARs smaller than 4 KiB instead of rounding up",
    )
    parser.add_argument(
        "--writable-bar-fallback",
        action="store_true",
        help=(
            "Opt out of the read-only fallback for a served BAR with no learned "
            "register model: emulate generic writable RAM (zerowrite4k, aliases "
            "every 4 KiB) instead. Not donor behavior; use only for drivers that "
            "need scratch-register readback."
        ),
    )

    parser.add_argument(
        "--ft601-legacy-phy",
        action="store_true",
        help=(
            "Build the legacy FT601 PHY (FT601_PHY_MMCM=0) instead of the "
            "MMCM-compensated one, and leave its constraints out. Only for "
            "boards with the MMCM FT601 PHY (CaptainDMA 100T)."
        ),
    )

    parser.add_argument(
        "--enable-error-injection",
        action="store_true",
        help=(
            "Enable hardware error injection test hooks (AER). Disabled by default; "
            "use only in controlled validation scenarios."
        ),
    )

    parser.add_argument(
        "--issue-report-json",
        metavar="PATH",
        help=(
            "If the build fails, write a structured machine-readable JSON error "
            "report to PATH (for GitHub issues)."
        ),
    )

    parser.add_argument(
        "--print-issue-report",
        action="store_true",
        help=(
            "On failure emit the structured JSON issue report to stdout "
            "(in addition to normal logging)."
        ),
    )

    parser.add_argument(
        "--no-repro-hint",
        action="store_true",
        help="Suppress the reproduction command hint on failure.",
    )

    parsed = parser.parse_args(argv)
    parsed.profile_explicit = parsed.profile is not None
    if parsed.profile is None:
        parsed.profile = 0 if parsed.from_capture else DEFAULT_PROFILE_DURATION
    return parsed


def main(argv: Optional[List[str]] = None) -> int:
    """Main entry point for the PCILeech firmware builder."""
    if not logging.getLogger().handlers:
        setup_logging(level=logging.INFO)

    logger = get_logger("pcileech_builder")
    args = None

    try:
        # Avoid stale template cache state in long-lived local processes
        if not os.environ.get("PCILEECH_DISABLE_TEMPLATE_CACHE_RESET"):
            clear_global_template_cache()
            log_debug_safe(logger, "Template validation cache reset at build start")

        module_checker = ModuleChecker(REQUIRED_MODULES)
        module_checker.check_all()

        args = parse_args(argv)
        if getattr(args, "no_mmio_exercise", False):
            os.environ["PCILEECH_MMIO_EXERCISE"] = "0"

        config_manager = ConfigurationManager(logger)
        config = config_manager.create_from_args(args)

        start_time = time.perf_counter()

        builder = FirmwareBuilder(config, logger=logger)
        artifacts = builder.build()

        elapsed_time = time.perf_counter() - start_time
        log_info_safe(logger, "Build finished in {secs:.1f} s ✓", secs=elapsed_time)

        if args.vivado:
            builder.run_vivado()

        _display_summary(artifacts, config.output_dir, logger=logger)

        try:
            from pcileechfwgenerator.utils.coe_report import (
                generate_coe_report_if_enabled,
            )

            generate_coe_report_if_enabled(config.output_dir, logger=logger)
        except Exception as e:
            log_debug_safe(
                logger,
                "COE visualization skipped due to unexpected error (non-fatal): {err}",
                err=str(e),
            )

        return 0

    except ModuleImportError as e:
        print(f"[FATAL] {e}", file=sys.stderr)
        _maybe_emit_issue_report(e, logger, args if "args" in locals() else None)
        return 2

    except PlatformCompatibilityError as e:
        log_info_safe(
            logger, "Build skipped due to platform compatibility: {err}", err=str(e)
        )
        _maybe_emit_issue_report(e, logger, args if "args" in locals() else None)
        return 1

    except ConfigurationError as e:
        log_error_safe(logger, "Configuration error: {err}", err=str(e))
        _maybe_emit_issue_report(e, logger, args if "args" in locals() else None)
        return 1

    except (FileOperationError, VivadoIntegrationError) as e:
        error_type = type(e).__name__
        log_error_safe(
            logger,
            "Build failed ({error_type}): {err}",
            error_type=error_type,
            err=str(e),
        )
        if logger.isEnabledFor(logging.DEBUG):
            import traceback

            log_debug_safe(logger, "Full traceback:\n{tb}", tb=traceback.format_exc())
        _maybe_emit_issue_report(e, logger, args)
        return 1

    except PCILeechBuildError as e:
        log_error_safe(logger, "Build failed: {err}", err=str(e))
        if logger.isEnabledFor(logging.DEBUG):
            import traceback

            log_debug_safe(logger, "Full traceback:\n{tb}", tb=traceback.format_exc())
        _maybe_emit_issue_report(e, logger, args)
        return 1

    except KeyboardInterrupt:
        log_warning_safe(logger, "Build interrupted by user", prefix="BUILD")
        return 130

    except Exception as e:
        error_str = str(e)
        error_type = type(e).__name__
        if (
            "requires Linux" in error_str
            or "platform incompatibility" in error_str
            or "only available on Linux" in error_str
        ):
            log_info_safe(
                logger,
                "Build skipped due to platform compatibility (see details above)",
                prefix="BUILD",
            )
        else:
            log_error_safe(
                logger,
                "Unexpected error ({error_type}): {err}",
                error_type=error_type,
                err=str(e),
                prefix="BUILD",
            )
            if logger.isEnabledFor(logging.DEBUG):
                import traceback

                log_debug_safe(
                    logger,
                    "Full traceback for unexpected error:\n{tb}",
                    tb=traceback.format_exc(),
                    prefix="BUILD",
                )
        _maybe_emit_issue_report(e, logger, args)
        return 1


def _display_summary(
    artifacts: List[str], output_dir: Path, logger: logging.Logger
) -> None:
    """Display a summary of generated artifacts."""
    log_info_safe(
        logger, "\nGenerated artifacts in {dir}", dir=str(output_dir), prefix="SUMMARY"
    )

    sv_files = [a for a in artifacts if a.endswith(".sv")]
    tcl_files = [a for a in artifacts if a.endswith(".tcl")]
    json_files = [a for a in artifacts if a.endswith(".json")]
    other_files = [a for a in artifacts if a not in sv_files + tcl_files + json_files]

    if sv_files:
        log_info_safe(
            logger,
            "\n  SystemVerilog modules ({count}):",
            count=len(sv_files),
            prefix="SUMMARY",
        )
        for f in sorted(sv_files):
            log_info_safe(logger, "    - {file}", file=f, prefix="SUMMARY")

    if tcl_files:
        log_info_safe(
            logger, "\n  TCL scripts ({count}):", count=len(tcl_files), prefix="SUMMARY"
        )
        for f in sorted(tcl_files):
            log_info_safe(logger, "    - {file}", file=f, prefix="SUMMARY")

    if json_files:
        log_info_safe(
            logger, "\n  JSON files ({count}):", count=len(json_files), prefix="SUMMARY"
        )
        for f in sorted(json_files):
            log_info_safe(logger, "    - {file}", file=f, prefix="SUMMARY")

    if other_files:
        log_info_safe(
            logger,
            "\n  Other files ({count}):",
            count=len(other_files),
            prefix="SUMMARY",
        )
        for f in sorted(other_files):
            log_info_safe(logger, "    - {file}", file=f, prefix="SUMMARY")

    log_info_safe(logger, "\nTotal: {n} files", n=len(artifacts), prefix="SUMMARY")


def _maybe_emit_issue_report(
    exc: Exception, logger: logging.Logger, args: Optional[argparse.Namespace]
) -> None:
    """Emit structured issue report if user requested it via CLI flags.

    Safe best-effort; never raises.
    """
    if not args:
        return
    want_file = getattr(args, "issue_report_json", None)
    want_stdout = getattr(args, "print_issue_report", False)
    repro_disabled = getattr(args, "no_repro_hint", False)
    repro_cmd = None
    if not repro_disabled:
        repro_cmd = _build_reproduction_command(args)

    try:
        from pcileechfwgenerator.error_utils import (
            build_issue_report,
            format_issue_report_human_hint,
            write_issue_report,
        )

        report = None
        if want_file or want_stdout:
            build_args = [a for a in sys.argv[1:]]
            report = build_issue_report(
                exc,
                context="firmware-build",
                build_args=build_args,
                extra_metadata={
                    "selected_board": getattr(args, "board", None),
                    "bdf": getattr(args, "bdf", None),
                },
                include_traceback=logger.isEnabledFor(logging.DEBUG),
            )

        if report is not None:
            path_used = None
            if want_file:
                ok, err = write_issue_report(want_file, report)
                if not ok:
                    log_warning_safe(
                        logger,
                        "Failed to write issue report JSON: {err}",
                        err=err,
                    )
                else:
                    path_used = want_file

            if want_stdout:
                print(json.dumps(report, indent=2, sort_keys=True))

            hint = format_issue_report_human_hint(path_used, report)
            log_info_safe(logger, hint.rstrip())

        if repro_cmd:
            log_info_safe(
                logger,
                safe_format("Reproduce with: {cmd}", cmd=repro_cmd),
                prefix="BUILD",
            )
    except Exception as emit_err:  # pragma: no cover - best effort
        log_warning_safe(
            logger,
            safe_format("Issue report generation failed: {err}", err=str(emit_err)),
            prefix="BUILD",
        )


def _build_reproduction_command(args: argparse.Namespace) -> str:
    """Build a reproduction command from original arguments.

    Sensitive values are kept because reproduction requires them; users can
    manually redact if desired. Output paths are normalized.
    """
    parts: List[str] = ["python3", "-m", "pcileechfwgenerator.build"]

    def _add(flag: str, value: Optional[str]) -> None:
        if value is None:
            return
        parts.append(flag)
        parts.append(str(value))

    _add("--bdf", getattr(args, "bdf", None))
    _add("--board", getattr(args, "board", None))
    if getattr(args, "profile", None) is not None:
        _add("--profile", getattr(args, "profile"))
    if getattr(args, "donor_template", None):
        _add("--donor-template", getattr(args, "donor_template"))
    if getattr(args, "output_template", None):
        _add("--output-template", getattr(args, "output_template"))
    if getattr(args, "vivado", False):
        parts.append("--vivado")
    if getattr(args, "vivado_path", None):
        _add("--vivado-path", getattr(args, "vivado_path"))
    if getattr(args, "vivado_jobs", None) not in (None, 4):
        _add("--vivado-jobs", getattr(args, "vivado_jobs"))
    if getattr(args, "vivado_timeout", None) is not None:
        _add("--vivado-timeout", getattr(args, "vivado_timeout"))
    if not getattr(args, "preload_msix", True):
        parts.append("--no-preload-msix")
    if getattr(args, "enable_error_injection", False):
        parts.append("--enable-error-injection")
    if getattr(args, "writable_bar_fallback", False):
        parts.append("--writable-bar-fallback")
    if getattr(args, "strict_bar_fidelity", False):
        parts.append("--strict-bar-fidelity")
    if getattr(args, "ft601_legacy_phy", False):
        parts.append("--ft601-legacy-phy")
    return " ".join(parts)


if __name__ == "__main__":
    sys.exit(main())
