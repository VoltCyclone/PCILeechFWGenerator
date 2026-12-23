"""
Configuration models for the PCILeech TUI application using Pydantic.

This module defines Pydantic models for representing build configurations
with robust validation.
"""

import math
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from pydantic import BaseModel, Field, field_validator, model_validator

from ...log_config import get_logger
from ...string_utils import log_warning_safe
from ...utils.validation_constants import KNOWN_DEVICE_TYPES

logger = get_logger(__name__)

# Sentinel board value meaning "no board picked yet"; the build refuses it.
DEFAULT_BOARD_TYPE = "default"

_board_choices_cache: Optional[List[Tuple[str, str]]] = None


def _discover_board_choices() -> List[Tuple[str, str]]:
    """Return ``(board_name, display_name)`` for every board the CLI offers.

    Uses the same board discovery as the CLI ``--board`` choices. If the
    voltcyclone-fpga submodule is missing or discovery fails, fall back to
    the static board table so the TUI still imports and saved profiles still
    validate; the build itself reports the missing submodule.
    """
    from ...file_management.board_discovery import (
        BoardDiscovery,
        discover_all_boards,
    )

    try:
        boards = discover_all_boards()
    except Exception as exc:
        log_warning_safe(
            logger,
            "Board discovery failed, using the built-in board list: {error}",
            error=str(exc),
            prefix="TUI",
        )
        boards = {}

    if not boards:
        boards = {name: dict(cfg) for name, cfg in BoardDiscovery.BOARD_CONFIGS.items()}

    # Recommended boards first, then alphabetical by product name.
    display_info = sorted(
        BoardDiscovery.get_board_display_info(boards),
        key=lambda item: (
            not item[1]["is_recommended"],
            item[1]["display_name"].lower(),
        ),
    )
    return [(name, info["display_name"]) for name, info in display_info]


def get_board_choices(refresh: bool = False) -> List[Tuple[str, str]]:
    """Boards the TUI can pick, as ``(board_name, display_name)`` pairs."""
    global _board_choices_cache
    if refresh or _board_choices_cache is None:
        _board_choices_cache = _discover_board_choices()
    return list(_board_choices_cache)


def get_valid_board_types(refresh: bool = False) -> List[str]:
    """Board names BuildConfiguration accepts, plus the ``default`` sentinel."""
    return [name for name, _ in get_board_choices(refresh)] + [DEFAULT_BOARD_TYPE]


# Snapshot kept for callers that import the list directly. Validation reads
# get_valid_board_types() so it follows the discovered boards.
VALID_BOARD_TYPES = get_valid_board_types()

# Define valid device types
VALID_DEVICE_TYPES = KNOWN_DEVICE_TYPES

# Define valid optimization levels
VALID_OPTIMIZATION_LEVELS = ["debug", "balanced", "size", "performance"]


class BuildConfiguration(BaseModel):
    """Configuration for a PCILeech firmware build with validation."""

    # Basic configuration
    name: str = Field(
        default="Default Configuration", description="Name of the configuration profile"
    )
    description: str = Field(
        default="", description="Description of this configuration profile"
    )
    device_id: Optional[str] = Field(
        default=None, description="Device ID of the target device"
    )
    board_type: str = Field(default="default", description="Board type for the build")
    device_type: str = Field(
        default="generic", description="Type of device being emulated"
    )
    output_directory: Optional[str] = Field(
        default=None, description="Directory to store build outputs"
    )

    datastore_directory: Optional[str] = Field(
        default=None,
        description="Directory for the donor capture (separate from outputs)",
    )

    # Build options
    optimization_level: str = Field(
        default="balanced", description="Optimization level for the build"
    )
    debug_mode: bool = Field(
        default=False, description="Enable debug mode with additional logging"
    )
    enable_logging: bool = Field(default=True, description="Enable logging features")
    enable_performance_counters: bool = Field(
        default=False, description="Enable performance counters"
    )
    enable_error_counters: bool = Field(
        default=True, description="Enable error counters"
    )

    # Advanced options
    advanced_sv: bool = Field(
        default=False, description="Enable advanced SystemVerilog features"
    )
    enable_variance: bool = Field(
        default=False, description="Enable manufacturing variance simulation"
    )
    behavior_profiling: bool = Field(
        default=False, description="Enable behavior profiling"
    )
    profile_duration: float = Field(
        default=30.0, description="Duration for behavior profiling in seconds"
    )
    power_management: bool = Field(
        default=True, description="Enable power management features"
    )
    error_handling: bool = Field(
        default=True, description="Enable error handling features"
    )
    flash_after_build: bool = Field(
        default=False, description="Automatically flash FPGA after build completes"
    )

    # Legacy / compatibility options (present in the older dataclass model)
    donor_dump: bool = Field(
        default=False, description="Use donor_dump kernel module for donor info"
    )
    auto_install_headers: bool = Field(
        default=False, description="Auto-install kernel headers when needed"
    )
    local_build: bool = Field(
        default=False,
        description="Run templating locally; host donor collection is still required",
    )
    skip_board_check: bool = Field(
        default=False, description="Skip hardware/board checks during generation"
    )
    donor_info_file: Optional[str] = Field(
        default=None,
        description="Path to donor template JSON overrides (not an offline capture)",
    )
    disable_ftrace: bool = Field(
        default=False, description="Disable ftrace instrumentation"
    )
    mmio_learning: bool = Field(
        default=True,
        description=(
            "Learn BAR registers by tracing the native driver's probe "
            "(mmiotrace; rebinds the donor driver and offlines CPUs briefly)"
        ),
    )
    writable_bar_fallback: bool = Field(
        default=False,
        description=(
            "Serve generic writable RAM for a BAR with no learned register "
            "model instead of read-only zeros (not donor behavior)"
        ),
    )
    register_bar: Optional[int] = Field(
        default=None,
        ge=0,
        le=5,
        description="Donor memory BAR to serve as the register BAR (default: auto)",
    )
    strict_bar_fidelity: bool = Field(
        default=False,
        description="Reject served memory BARs smaller than 4 KiB",
    )
    strict_cpl_timeout_fidelity: bool = Field(
        default=False,
        description=(
            "Abort when a donor completion-timeout capability cannot be "
            "represented on this board (default: warn and record the gap)"
        ),
    )
    ft601_legacy_phy: bool = Field(
        default=False,
        description=(
            "Build the legacy FT601 PHY instead of the MMCM-compensated one "
            "(CaptainDMA 100T only)"
        ),
    )
    mmio_exercise: bool = Field(
        default=True,
        description=(
            "While tracing, exercise the donor through its driver (link "
            "up/down, block reads, runtime suspend), restoring afterwards"
        ),
    )
    # Some callers expect a shorthand 'performance_counters' flag (legacy)
    performance_counters: bool = Field(
        default=False, description="Enable performance counters (legacy alias)"
    )

    # Advanced custom parameters
    custom_parameters: Dict[str, Any] = Field(
        default_factory=dict, description="Custom build parameters"
    )
    feature_flags: Dict[str, bool] = Field(
        default_factory=dict, description="Feature flag overrides"
    )
    compatibility_overrides: List[str] = Field(
        default_factory=list, description="Compatibility overrides"
    )

    # Metadata
    created_at: Optional[str] = Field(
        default=None, description="Creation timestamp (ISO format)"
    )
    last_used: Optional[str] = Field(
        default=None, description="Last used timestamp (ISO format)"
    )

    # Validators
    @field_validator("board_type")
    @classmethod
    def validate_board_type(cls, v):
        """Validate that the board type is supported."""
        valid = get_valid_board_types()
        if v not in valid:
            raise ValueError(
                f'Invalid board type: {v}. Valid types are: {", ".join(valid)}'
            )
        return v

    @field_validator("name")
    @classmethod
    def validate_name(cls, v):
        """Validate that the name is not empty."""
        if not v or len(v.strip()) == 0:
            raise ValueError("Configuration name cannot be empty")
        return v.strip()

    @field_validator("device_type")
    @classmethod
    def validate_device_type(cls, v):
        """Validate that the device type is supported."""
        if v not in VALID_DEVICE_TYPES:
            raise ValueError(
                f'Invalid device type: {v}. Valid types are: {", ".join(VALID_DEVICE_TYPES)}'
            )
        return v

    @field_validator("optimization_level")
    @classmethod
    def validate_optimization_level(cls, v):
        """Validate that the optimization level is supported."""
        if v not in VALID_OPTIMIZATION_LEVELS:
            raise ValueError(
                f'Invalid optimization level: {v}. Valid levels are: {", ".join(VALID_OPTIMIZATION_LEVELS)}'
            )
        return v

    @field_validator("profile_duration")
    @classmethod
    def validate_profile_duration(cls, v):
        """Validate that the profile duration is reasonable."""
        if not math.isfinite(v) or v <= 0:
            raise ValueError(f"Profile duration must be positive, got {v}")
        if v > 3600:
            raise ValueError(
                f"Profile duration too long: {v}. Maximum is 3600 seconds (1 hour)"
            )
        return v

    @model_validator(mode="before")
    @classmethod
    def set_timestamps(cls, values):
        """Set timestamps only when missing.

        Previously this unconditionally rewrote ``last_used`` on every
        construction, so every read-path that round-tripped through
        BuildConfiguration(...) clobbered the value. Now the validator
        treats existing values as authoritative. Use ``mark_used()`` to
        record an intentional usage.
        """
        if isinstance(values, dict):
            if values.get("created_at") is None:
                values["created_at"] = datetime.now().isoformat()
            if values.get("last_used") is None:
                values["last_used"] = datetime.now().isoformat()

        return values

    def mark_used(self) -> None:
        """Update ``last_used`` to the current time.

        Call this from the *real* load-to-use path. Don't call it from
        validation, listing, or any other read-only probe.
        """
        self.last_used = datetime.now().isoformat()

    model_config = {
        "validate_assignment": True,  # Validate when attributes are assigned
        "extra": "forbid",  # Forbid extra attributes not defined in the model
    }

    # Method for compatibility with the existing codebase
    def to_dict(self) -> Dict[str, Any]:
        """Convert configuration to a dictionary for serialization."""
        # Use pydantic v2 model_dump when available, fall back to dict()
        try:
            return self.model_dump()
        except Exception:
            return self.dict()

    # Compatibility helpers for legacy code expecting dataclass-like API
    def copy(self) -> "BuildConfiguration":
        """Return a deep copy of this configuration (compatibility with dataclass)."""
        try:
            return self.model_copy(deep=True)
        except Exception:
            # Fallback: create a new instance from dict
            return self.__class__(**self.to_dict())

    @property
    def is_advanced(self) -> bool:
        """Compatibility property to match legacy BuildConfiguration API."""
        return bool(self.advanced_sv)

    # Keep alias semantics so callers using either name work
    @model_validator(mode="after")
    def _sync_legacy_flags(self):
        # Mirror enable_performance_counters into the legacy
        # 'performance_counters' flag only when the latter wasn't explicitly
        # provided. ``model_fields_set`` lists fields the caller actually set.
        try:
            fields_set = getattr(self, "model_fields_set", set()) or set()
            legacy_explicit = "performance_counters" in fields_set
            new_val = getattr(self, "enable_performance_counters", False)
            old_val = getattr(self, "performance_counters", False)

            if legacy_explicit and "enable_performance_counters" in fields_set:
                if bool(old_val) != bool(new_val):
                    raise ValueError(
                        "Conflicting values for performance_counters and "
                        "enable_performance_counters"
                    )
            elif not legacy_explicit and new_val:
                object.__setattr__(self, "performance_counters", True)
        except ValueError:
            raise
        except Exception:
            pass
        return self

    # Class method for compatibility with the existing codebase
    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "BuildConfiguration":
        """Create a configuration from a dictionary.

        Unknown keys are dropped (matching the legacy dataclass behavior) so
        that profiles serialized by older versions still load despite this
        model's ``extra='forbid'`` policy.
        """
        valid_keys = set(cls.model_fields)
        filtered = {k: v for k, v in data.items() if k in valid_keys}
        return cls(**filtered)

    def save_to_file(self, file_path):
        """Save configuration to a file."""
        import json
        import os

        # Ensure directory exists when ``file_path`` includes one. A bare
        # filename has no parent dir and would crash makedirs("").
        dir_part = os.path.dirname(file_path)
        if dir_part:
            os.makedirs(dir_part, exist_ok=True)

        # Write JSON to file
        with open(file_path, "w") as f:
            json.dump(self.to_dict(), f, indent=2)

    @classmethod
    def load_from_file(cls, file_path):
        """Load configuration from a file."""
        import json

        with open(file_path, "r") as f:
            data = json.load(f)

        return cls.from_dict(data)


class BuildProgress(BaseModel):
    """Progress information for a PCILeech firmware build."""

    build_id: str
    status: str  # "pending", "running", "completed", "failed", "cancelled"
    progress: float = Field(..., ge=0.0, le=100.0)  # 0.0 to 100.0
    current_step: Optional[str] = None
    message: Optional[str] = None
    start_time: Optional[float] = None
    end_time: Optional[float] = None
    logs: List[str] = Field(default_factory=list)
    errors: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)

    @field_validator("status")
    @classmethod
    def validate_status(cls, v):
        """Validate that the status is one of the allowed values."""
        valid_statuses = ["pending", "running", "completed", "failed", "cancelled"]
        if v not in valid_statuses:
            raise ValueError(
                f'Invalid status: {v}. Valid statuses are: {", ".join(valid_statuses)}'
            )
        return v

    @property
    def is_complete(self) -> bool:
        """Check if the build is complete."""
        return self.status in ("completed", "failed", "cancelled")

    @property
    def is_successful(self) -> bool:
        """Check if the build was successful."""
        return self.status == "completed" and not self.errors

    # Method for compatibility with the existing codebase
    def to_dict(self) -> Dict[str, Any]:
        """Convert progress information to a dictionary for serialization."""
        try:
            return self.model_dump()
        except Exception:
            return self.dict()
