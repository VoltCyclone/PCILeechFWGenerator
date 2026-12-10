#!/usr/bin/env python3
"""
Vivado Error Reporter - Enhanced Error Detection and Reporting

This module provides comprehensive error detection, parsing, and reporting
for Vivado builds with colored console output and detailed error analysis.
"""

import os
import re
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from threading import RLock, TIMEOUT_MAX, Timer, current_thread, main_thread
from typing import Callable, List, Optional, Tuple, Union

from pcileechfwgenerator.string_utils import (
    log_error_safe,
    log_info_safe,
    log_warning_safe,
    safe_format,
)

from ..log_config import get_logger
from .vivado_utils import vivado_environment

logger = get_logger(__name__)

# Vivado prints the Tcl error result before its "while executing" stack.
# The echoed source and the subsequent stack frames may contain the same text.
RUN_FAILURE_STEPS = {
    "Synthesis failed": "synth_design",
    "Post-route physical optimization failed": "phys_opt_design",
    "Bitstream generation failed": "write_bitstream",
}
_GATE_PREFIXES = {
    "timing": (
        r"Routed (?:timing summary|(?:max|min) timing failed)"
        r"|No (?:max|min) timing paths|WNS\b"
    ),
    "clock_coverage": r"(?:Cannot verify|Unqualified) clock coverage",
    "drc": r"Unresolved DRC violation",
    "cdc": r"Board CDC disposition|Unqualified critical CDC|XILINX_VIVADO is not set",
    "bus_skew": r"Cannot verify bus-skew results|Unqualified bus skew",
    "pcie_contract": (
        r"Board PCIe contract|Expected exactly one board PCIe IP"
        r"|Cannot preserve the board PCIe interface"
    ),
    "msix_layout": r"MSI-X\b",
    "donor_ip_override": (
        r"(?:PCILeechFWGenerator: )?(?:mandatory donor IP "
        r"(?:override failed|read-back mismatch)|expected exactly one PCIe IP named)"
    ),
    "requester": (
        r"(?:(?:Unqualified|Qualified|Invalid|Unsupported) )?Requester\b"
        r"|Cannot preserve existing top-level generic"
    ),
    "ip_import": (
        r"Failed to import IP|No staged IP definitions|Staged IP definition missing"
    ),
    "other": (
        r"Bitstream not found at|Failed to copy bitstream"
        r"|IP \S+ (?:references an unrecorded memory|lost initialization file"
        r"|initialization differs from Stage 2|has disabled initialization)"
        r"|Missing staged IP memory|Generated memory is not bound to an IP"
    ),
}
_GATE_PATTERNS = {
    gate: re.compile(pattern, re.I) for gate, pattern in _GATE_PREFIXES.items()
}
_DIAGNOSTIC_LINE = re.compile(
    r"^(ERROR|CRITICAL WARNING|WARNING|INFO):\s*(?:\[([^\]]+)\]\s*)?(.*)$"
)


def classify_gate(message: str) -> str | None:
    """Identify the gate from the expanded Tcl error result."""
    message = message.removeprefix("Command failed: ")
    return next(
        (gate for gate, pattern in _GATE_PATTERNS.items() if pattern.match(message)),
        None,
    )


class VivadoErrorType(Enum):
    """Types of Vivado errors."""

    SYNTAX_ERROR = "syntax"
    TIMING_ERROR = "timing"
    RESOURCE_ERROR = "resource"
    CONSTRAINT_ERROR = "constraint"
    IP_ERROR = "ip"
    SIMULATION_ERROR = "simulation"
    IMPLEMENTATION_ERROR = "implementation"
    BITSTREAM_ERROR = "bitstream"
    LICENSING_ERROR = "licensing"
    FILE_ERROR = "file"
    UNKNOWN_ERROR = "unknown"


_GATE_CATEGORIES = {
    "timing": VivadoErrorType.TIMING_ERROR,
    "bus_skew": VivadoErrorType.TIMING_ERROR,
    "clock_coverage": VivadoErrorType.CONSTRAINT_ERROR,
    "drc": VivadoErrorType.CONSTRAINT_ERROR,
    "cdc": VivadoErrorType.CONSTRAINT_ERROR,
    "pcie_contract": VivadoErrorType.IP_ERROR,
    "msix_layout": VivadoErrorType.IP_ERROR,
    "donor_ip_override": VivadoErrorType.IP_ERROR,
    "requester": VivadoErrorType.IP_ERROR,
    "ip_import": VivadoErrorType.IP_ERROR,
}


class ErrorSeverity(Enum):
    """Error severity levels."""

    INFO = "info"
    WARNING = "warning"
    ERROR = "error"
    CRITICAL = "critical"


@dataclass
class VivadoError:
    """Structured representation of a Vivado error."""

    error_type: VivadoErrorType
    severity: ErrorSeverity
    message: str
    file_path: Optional[str] = None
    line_number: Optional[int] = None
    column: Optional[int] = None
    details: Optional[str] = None
    suggested_fix: Optional[str] = None
    raw_message: Optional[str] = None
    message_id: Optional[str] = None

    @property
    def location_str(self) -> str:
        """Get formatted location string."""
        if self.file_path:
            location = self.file_path
            if self.line_number:
                location += f":{self.line_number}"
                if self.column:
                    location += f":{self.column}"
            return location
        return "Unknown location"

    @property
    def severity_icon(self) -> str:
        """Get icon for severity level."""
        icons = {
            ErrorSeverity.INFO: "ℹ️",
            ErrorSeverity.WARNING: "⚠️",
            ErrorSeverity.ERROR: "❌",
            ErrorSeverity.CRITICAL: "🚨",
        }
        return icons[self.severity]


@dataclass(frozen=True)
class VivadoRunResult:
    """Process outcome, with messages in their original log order."""

    exit_code: int | None
    errors: list[VivadoError]
    warnings: list[VivadoError]
    timed_out: bool = False
    started_at_ns: int | None = None
    monitor_failed: bool = False
    # Why the Vivado process could not be started (OSError text, no path).
    launch_error: str | None = None


def _launch_error_text(exc: OSError) -> str:
    """Why Popen failed, naming the file but not its directory.

    Error reports must not carry host paths, but the basename says whether
    Vivado itself or something else (such as the working folder) was missing.
    """
    reason = exc.strerror or type(exc).__name__
    if exc.filename:
        return f"{reason} ({os.path.basename(str(exc.filename).rstrip('/'))})"
    return reason


class ColorFormatter:
    """ANSI color formatter for console output."""

    # ANSI color codes
    COLORS = {
        "RED": "\033[91m",
        "GREEN": "\033[92m",
        "YELLOW": "\033[93m",
        "BLUE": "\033[94m",
        "MAGENTA": "\033[95m",
        "CYAN": "\033[96m",
        "WHITE": "\033[97m",
        "BOLD": "\033[1m",
        "UNDERLINE": "\033[4m",
        "RESET": "\033[0m",
    }

    def __init__(self, use_colors: Optional[bool] = None):
        """Initialize color formatter."""
        if use_colors is None:
            # Auto-detect if terminal supports colors
            self.use_colors = hasattr(sys.stdout, "isatty") and sys.stdout.isatty()
        else:
            self.use_colors = use_colors

    def colorize(self, text: str, color: str) -> str:
        """Apply color to text if colors are enabled."""
        if not self.use_colors:
            return text
        color_code = self.COLORS[color.upper()]
        reset_code = self.COLORS["RESET"]
        return f"{color_code}{text}{reset_code}"

    def error(self, text: str) -> str:
        """Format error text."""
        return self.colorize(text, "RED")

    def warning(self, text: str) -> str:
        """Format warning text."""
        return self.colorize(text, "YELLOW")

    def info(self, text: str) -> str:
        """Format info text."""
        return self.colorize(text, "BLUE")

    def success(self, text: str) -> str:
        """Format success text."""
        return self.colorize(text, "GREEN")

    def bold(self, text: str) -> str:
        """Format bold text."""
        return self.colorize(text, "BOLD")

    def underline(self, text: str) -> str:
        """Format underlined text."""
        return self.colorize(text, "UNDERLINE")


VIVADO_LAUNCH_LICENSE_FIX = (
    "Vivado 2026.1 and newer need a license even for the free tier. Generate a "
    "free BASIC license on AMD's licensing site and save it in ~/.Xilinx, or "
    "use Vivado 2025.2, which needs none. Under sudo, the license in the "
    "invoking user's ~/.Xilinx is used when XILINXD_LICENSE_FILE is unset."
)


class VivadoErrorParser:
    """Parser for Vivado log files and error messages."""

    # Regex patterns for different types of Vivado errors
    ERROR_PATTERNS = {
        VivadoErrorType.SYNTAX_ERROR: [
            r"ERROR: \[Synth 8-(\d+)\] (.*?) \[(.*?):(\d+)\]",
            r"ERROR: \[HDL 9-(\d+)\] (.*?) \[(.*?):(\d+)\]",
            r"ERROR: \[Vivado 12-(\d+)\] (.*?) \[(.*?):(\d+)\]",
            r"ERROR: \[Coretcl 2-(\d+)\] (.*?) \[(.*?):(\d+)\]",
        ],
        VivadoErrorType.TIMING_ERROR: [
            r"ERROR: \[Timing 38-(\d+)\] (.*)",
            r"ERROR: \[Route 35-(\d+)\] (.*)",
            r"CRITICAL WARNING: \[Timing 38-(\d+)\] (.*)",
            r"ERROR: \[Vivado 12-4739\] (.*)",  # Timing not met
        ],
        VivadoErrorType.RESOURCE_ERROR: [
            r"ERROR: \[Place 30-(\d+)\] (.*)",
            r"ERROR: \[Opt 31-(\d+)\] (.*)",
            r"ERROR: \[Synth 8-6859\] (.*)",  # Resource over-utilization
            r"ERROR: \[Place 30-640\] (.*)",  # Placement failed
        ],
        VivadoErrorType.CONSTRAINT_ERROR: [
            r"ERROR: \[Vivado 12-(\d+)\] (.*constraint.*)",
            r"ERROR: \[Common 17-(\d+)\] (.*constraint.*)",
            r"WARNING: \[Vivado 12-(\d+)\] (.*constraint.*)",
            r"ERROR: \[Designutils 20-(\d+)\] (.*)",
        ],
        VivadoErrorType.IP_ERROR: [
            r"ERROR: \[IP_Flow 19-(\d+)\] (.*)",
            r"ERROR: \[Vivado 12-(\d+)\] (.*IP.*)",
            r"ERROR: \[BD 5-(\d+)\] (.*)",
            r"ERROR: \[Coretcl 2-(\d+)\] (.*IP.*)",
        ],
        VivadoErrorType.IMPLEMENTATION_ERROR: [
            r"ERROR: \[Route 35-(\d+)\] (.*)",
            r"ERROR: \[Place 30-(\d+)\] (.*)",
            r"ERROR: \[PhysOpt 32-(\d+)\] (.*)",
            r"ERROR: \[Opt 31-(\d+)\] (.*)",
        ],
        VivadoErrorType.BITSTREAM_ERROR: [
            r"ERROR: \[Bitstream 2-(\d+)\] (.*)",
            r"ERROR: \[Vivado 12-(\d+)\] (.*bitstream.*)",
            r"ERROR: \[DRC 23-(\d+)\] (.*)",
        ],
        VivadoErrorType.LICENSING_ERROR: [
            # 17-349 (part not licensed) and 17-3969 (2026.1+ refuses to
            # launch without a tier license) both carry a license message.
            r"ERROR: \[Common 17-(\d+)\] (.*licen[cs]e.*)",
            r"ERROR: \[Vivado 12-(\d+)\] (.*license.*)",
            r"WARNING: \[Common 17-(\d+)\] (.*license.*)",
        ],
        VivadoErrorType.FILE_ERROR: [
            r"ERROR: \[Common 17-(\d+)\] (.*file.*)",
            r"ERROR: \[Vivado 12-(\d+)\] (.*file.*not found.*)",
            r"ERROR: \[Coretcl 2-(\d+)\] (.*file.*)",
        ],
    }

    # PCILeech-specific error fixes
    ERROR_FIXES = {
        "Synth 8-6859": "Multi-driven net - check PCIe configuration space shadow logic or TLP handling",
        "Timing 38-282": "Add PCIe clock constraints or optimize TLP processing pipeline",
        "Place 30-640": "Reduce PCILeech logic complexity or use a larger FPGA (pcileech_100t484_x1)",
        "Route 35-39": "PCIe routing congestion - review pin assignments or use different board",
        "Vivado 12-4739": "PCIe timing not met - check clock constraints and TLP timing",
        "Common 17-349": "Check Vivado license for PCIe IP core generation",
        "HDL 9-806": "SystemVerilog syntax error in generated PCILeech modules",
        "Coretcl 2-1": "TCL script error in PCILeech build process",
        "Synth 8-3331": "Check PCIe configuration space register definitions",
        "Synth 8-3332": "Verify PCIe capability structure generation",
        "Place 30-574": "PCIe IP core placement failed - check FPGA part compatibility",
        "Route 35-7": "PCIe differential pair routing failed - verify board constraints",
        "DRC 23-20": "PCIe I/O standard mismatch - check board-specific constraints",
        "IP_Flow 19-3664": "PCIe IP core generation failed - verify Vivado version compatibility",
    }

    # PCILeech-specific error patterns and context
    PCILEECH_ERROR_CONTEXT = {
        "pcileech_tlps128": "TLP (Transaction Layer Packet) processing module",
        "cfgspace_shadow": "PCIe configuration space shadow logic",
        "bar_controller": "Base Address Register (BAR) controller",
        "msix_table": "MSI-X interrupt table management",
        "option_rom": "Option ROM handling logic",
        "pmcsr_stub": "Power Management Control/Status Register stub",
        "cfg_mgmt": "PCIe configuration management interface",
        "pcie_7x": "Xilinx 7-series PCIe IP core",
        "axi_pcie": "AXI PCIe bridge interface",
        "donor_dump": "Donor device configuration extraction",
    }

    def __init__(self):
        """Initialize the error parser."""
        self.errors: List[VivadoError] = []
        self.warnings: List[VivadoError] = []

    def parse_log_file(
        self, log_file: Union[str, Path]
    ) -> Tuple[List[VivadoError], List[VivadoError]]:
        """Parse a Vivado log file for errors and warnings."""
        log_path = Path(log_file)
        if not log_path.exists():
            return [], []

        self.errors.clear()
        self.warnings.clear()

        try:
            with open(log_path, "r", encoding="utf-8", errors="ignore") as f:
                content = f.read()
                self._parse_content(content)
        except Exception as e:
            log_error_safe(
                logger, safe_format("Failed to parse Vivado log: {err}", err=str(e))
            )

        return self.errors, self.warnings

    def parse_output(self, output: str) -> Tuple[List[VivadoError], List[VivadoError]]:
        """Parse Vivado output text for errors and warnings."""
        self.errors.clear()
        self.warnings.clear()
        self._parse_content(output)
        return self.errors, self.warnings

    def _parse_content(self, content: str) -> None:
        """Parse content for errors and warnings."""
        lines = content.split("\n")

        for line_num, line in enumerate(lines, 1):
            line = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", line).strip()
            if not line:
                continue

            # Check for errors
            error = self._parse_error_line(line, line_num)
            if error:
                if (
                    error.severity == ErrorSeverity.ERROR
                    or error.severity == ErrorSeverity.CRITICAL
                ):
                    self.errors.append(error)
                else:
                    self.warnings.append(error)

    def _parse_error_line(self, line: str, line_num: int) -> Optional[VivadoError]:
        """Parse a single line for error patterns."""
        diagnostic = _DIAGNOSTIC_LINE.match(line)
        if not diagnostic:
            gate = classify_gate(line)
            if gate or line in RUN_FAILURE_STEPS:
                category = _GATE_CATEGORIES.get(gate, VivadoErrorType.UNKNOWN_ERROR)
                return VivadoError(category, ErrorSeverity.ERROR, line)
            return None

        level, message_id, message = diagnostic.groups()
        # Check error patterns
        for error_type, patterns in self.ERROR_PATTERNS.items():
            for pattern in patterns:
                match = re.search(pattern, line, re.IGNORECASE)
                if match:
                    error = self._create_error_from_match(
                        match, error_type, line, line_num
                    )
                    error.message_id = message_id
                    return error

        severity = {
            "ERROR": ErrorSeverity.ERROR,
            "CRITICAL WARNING": ErrorSeverity.CRITICAL,
            "WARNING": ErrorSeverity.WARNING,
            "INFO": ErrorSeverity.INFO,
        }[level]
        category = VivadoErrorType.UNKNOWN_ERROR
        if level == "ERROR" and message_id and message_id.startswith("Synth "):
            category = VivadoErrorType.SYNTAX_ERROR
        elif (
            level in {"ERROR", "CRITICAL WARNING"}
            and message_id
            and message_id.startswith("DRC ")
        ):
            category = VivadoErrorType.CONSTRAINT_ERROR
        return VivadoError(
            category, severity, message, raw_message=line, message_id=message_id
        )

    def _create_error_from_match(
        self, match, error_type: VivadoErrorType, line: str, line_num: int
    ) -> VivadoError:
        """Create VivadoError from regex match with PCILeech context."""
        groups = match.groups()

        # Determine severity
        severity = ErrorSeverity.ERROR
        if line.startswith("CRITICAL WARNING:"):
            severity = ErrorSeverity.CRITICAL
        elif line.startswith("WARNING:"):
            severity = ErrorSeverity.WARNING

        # Extract message and location
        message = groups[1] if len(groups) > 1 else groups[0]
        file_path = groups[2] if len(groups) > 2 else None
        line_number = (
            int(groups[3]) if len(groups) > 3 and groups[3].isdigit() else None
        )

        # Get suggested fix with PCILeech context
        error_code = groups[0] if groups else ""
        suggested_fix = self.ERROR_FIXES.get(
            f"{error_type.value.title()} {error_code}", None
        )

        # Enhance message with PCILeech context if applicable
        enhanced_message = self._add_pcileech_context(message, file_path)

        # Get PCILeech-specific fix if available
        if not suggested_fix:
            suggested_fix = self._get_pcileech_specific_fix(
                message, file_path, error_type
            )

        return VivadoError(
            error_type=error_type,
            severity=severity,
            message=enhanced_message,
            file_path=file_path,
            line_number=line_number,
            suggested_fix=suggested_fix,
            raw_message=line,
        )

    def _add_pcileech_context(self, message: str, file_path: Optional[str]) -> str:
        """Add PCILeech-specific context to error messages."""
        if not file_path:
            return message

        # Extract filename from path
        filename = file_path.split("/")[-1] if "/" in file_path else file_path

        # Add context based on PCILeech module
        for module_name, description in self.PCILEECH_ERROR_CONTEXT.items():
            if module_name in filename.lower():
                return f"{message} (in {description})"

        # Add general PCILeech context for known file patterns
        if any(
            pattern in filename.lower()
            for pattern in ["pcileech", "tlp", "pcie", "cfg"]
        ):
            return f"{message} (in PCILeech firmware module)"

        return message

    def _get_pcileech_specific_fix(
        self, message: str, file_path: Optional[str], error_type: VivadoErrorType
    ) -> Optional[str]:
        """Get PCILeech-specific fix suggestions based on context."""
        message_lower = message.lower()
        file_lower = file_path.lower() if file_path else ""

        # PCILeech-specific error patterns and fixes
        pcileech_fixes = {
            # Configuration space errors
            (
                "multi-driven",
                "cfgspace",
            ): "Check configuration space shadow logic - ensure only one driver per register",
            (
                "multi-driven",
                "cfg_mgmt",
            ): "Verify PCIe configuration management interface connections",
            # TLP processing errors
            (
                "undefined",
                "tlp",
            ): "Check TLP (Transaction Layer Packet) signal definitions in PCILeech modules",
            (
                "width mismatch",
                "tlp",
            ): "Verify TLP data width matches PCIe IP core configuration (128-bit expected)",
            # BAR controller errors
            (
                "multi-driven",
                "bar",
            ): "Check Base Address Register (BAR) controller logic for conflicting drivers",
            (
                "undefined",
                "bar",
            ): "Verify BAR controller signal definitions and PCIe address mapping",
            # MSI-X errors
            (
                "undefined",
                "msix",
            ): "Check MSI-X interrupt table definitions and capability structure",
            (
                "width mismatch",
                "msix",
            ): "Verify MSI-X table entry width and interrupt vector assignments",
            # Option ROM errors
            (
                "undefined",
                "option_rom",
            ): "Check Option ROM controller signal definitions and SPI flash interface",
            (
                "multi-driven",
                "option_rom",
            ): "Verify Option ROM window control logic for conflicting access",
            # Power management errors
            (
                "undefined",
                "pmcsr",
            ): "Check Power Management Control/Status Register stub implementation",
            ("multi-driven", "pmcsr"): "Verify power state control logic in PMCSR stub",
            # Timing-specific PCILeech fixes
            (
                "timing",
                "pcie",
            ): "Add PCIe clock constraints - check if 100MHz/125MHz/250MHz clocks are properly constrained",
            (
                "timing",
                "tlp",
            ): "Optimize TLP processing pipeline - consider adding pipeline registers",
            # Resource-specific PCILeech fixes
            (
                "utilization",
                "",
            ): "Use a larger board (pcileech_100t484_x1) or reduce logic usage",
            (
                "placement",
                "pcie",
            ): "Check PCIe IP core placement - ensure it's placed near PCIe pins",
        }

        # Check for specific patterns
        for (pattern, context), fix in pcileech_fixes.items():
            if pattern in message_lower and (not context or context in file_lower):
                return fix

        # General PCILeech fixes by error type
        if error_type == VivadoErrorType.SYNTAX_ERROR:
            if "pcileech" in file_lower:
                return "Check generated PCILeech SystemVerilog modules for syntax issues - may need to regenerate"

        elif error_type == VivadoErrorType.TIMING_ERROR:
            if any(term in file_lower for term in ["pcie", "tlp", "cfg"]):
                return "PCIe timing violation - check clock domain crossings and add appropriate constraints"

        elif error_type == VivadoErrorType.RESOURCE_ERROR:
            return "PCILeech design too large - use a larger board (pcileech_100t484_x1) or reduce the feature set"

        elif error_type == VivadoErrorType.CONSTRAINT_ERROR:
            return (
                "Check board-specific constraints for PCIe pins and clocks in XDC file"
            )

        elif error_type == VivadoErrorType.IP_ERROR:
            return "PCIe IP core issue - verify Vivado version supports your target board's PCIe configuration"

        elif error_type == VivadoErrorType.LICENSING_ERROR:
            if "cannot be launched" in message_lower:
                return VIVADO_LAUNCH_LICENSE_FIX
            return "Check that your Vivado license covers the target FPGA part"

        return None


class VivadoErrorReporter:
    """Main error reporter class for Vivado builds."""

    def __init__(
        self, use_colors: Optional[bool] = None, output_file: Optional[Path] = None
    ):
        """Initialize the error reporter."""
        self.formatter = ColorFormatter(use_colors)
        self.parser = VivadoErrorParser()
        self.output_file = output_file
        self.logger = logger

    def monitor_vivado_process(
        self,
        process: subprocess.Popen,
        log_file: Optional[Path] = None,
        *,
        poll: Callable[[], int | None] | None = None,
    ) -> Tuple[int, List[VivadoError], List[VivadoError]]:
        """Monitor a running Vivado process and report errors in real-time."""
        poll = poll or process.poll
        errors = []
        warnings = []

        try:
            # Read output line by line
            if process.stdout:
                while True:
                    output = process.stdout.readline()
                    if output == "" and poll() is not None:
                        break
                    if output:
                        line = output.strip()
                        print(line)  # Echo the output

                        # Parse for errors
                        line_errors, line_warnings = self.parser.parse_output(line)
                        errors.extend(line_errors)
                        warnings.extend(line_warnings)

                        # Highlight errors in real-time
                        for error in line_errors:
                            self._print_error_highlight(error)

            # Get return code
            return_code = poll()
            if return_code is None:
                return_code = 0

            # Parse log file if provided
            if log_file and log_file.exists():
                log_errors, log_warnings = self.parser.parse_log_file(log_file)
                # The same messages normally appear in stdout and the batch log.
                if log_errors or log_warnings:
                    return return_code, log_errors, log_warnings

            return return_code, errors, warnings

        except Exception as e:
            log_error_safe(
                self.logger,
                safe_format("Error monitoring Vivado process: {err}", err=str(e)),
                prefix="VIVADO",
            )
            return -1, errors, warnings

    def generate_error_report(
        self,
        errors: List[VivadoError],
        warnings: List[VivadoError],
        build_stage: str = "Build",
        output_file: Optional[Path] = None,
    ) -> str:
        """Generate a comprehensive error report."""
        report_lines = []

        # Header
        report_lines.append("=" * 80)
        report_lines.append(f"VIVADO {build_stage.upper()} ERROR REPORT")
        report_lines.append("=" * 80)
        report_lines.append(f"Generated: {time.strftime('%Y-%m-%d %H:%M:%S')}")
        report_lines.append("")

        # Summary
        total_errors = len(errors)
        total_warnings = len(warnings)

        if total_errors == 0 and total_warnings == 0:
            report_lines.append(
                self.formatter.success("✅ No errors or warnings found!")
            )
            report_lines.append("")
        else:
            report_lines.append("SUMMARY:")
            if total_errors > 0:
                report_lines.append(
                    f"  {self.formatter.error('❌ Errors:')} {total_errors}"
                )
            if total_warnings > 0:
                report_lines.append(
                    f"  {self.formatter.warning('⚠️  Warnings:')} {total_warnings}"
                )
            report_lines.append("")

        # Error details
        if errors:
            report_lines.append(self.formatter.bold("ERRORS:"))
            report_lines.append("-" * 40)
            for i, error in enumerate(errors, 1):
                report_lines.extend(self._format_error_detail(error, i))
                report_lines.append("")

        # Warning details
        if warnings:
            report_lines.append(self.formatter.bold("WARNINGS:"))
            report_lines.append("-" * 40)
            for i, warning in enumerate(warnings, 1):
                report_lines.extend(self._format_error_detail(warning, i))
                report_lines.append("")

        # Error type summary
        if errors or warnings:
            report_lines.extend(self._generate_error_type_summary(errors, warnings))

        # Recommendations
        if errors:
            report_lines.extend(self._generate_recommendations(errors))

        report_lines.append("=" * 80)

        report_content = "\n".join(report_lines)

        # Write to file if specified
        if output_file:
            try:
                with open(output_file, "w", encoding="utf-8") as f:
                    # Write plain text version (no ANSI codes)
                    plain_content = self._strip_ansi_codes(report_content)
                    f.write(plain_content)
                log_info_safe(
                    self.logger,
                    safe_format(
                        "Error report written to: {path}", path=str(output_file)
                    ),
                    prefix="VIVADO",
                )
            except Exception as e:
                log_error_safe(
                    self.logger,
                    safe_format("Failed to write error report: {err}", err=str(e)),
                    prefix="VIVADO",
                )

        return report_content

    def _print_error_highlight(self, error: VivadoError) -> None:
        """Print highlighted error in real-time."""
        if (
            error.severity == ErrorSeverity.ERROR
            or error.severity == ErrorSeverity.CRITICAL
        ):
            print(
                self.formatter.error(
                    f"\n🚨 {error.severity.value.upper()}: {error.message}"
                )
            )
            if error.location_str != "Unknown location":
                print(self.formatter.error(f"   Location: {error.location_str}"))
            if error.suggested_fix:
                print(self.formatter.info(f"   Suggestion: {error.suggested_fix}"))
            print()

    def _format_error_detail(self, error: VivadoError, index: int) -> List[str]:
        """Format detailed error information."""
        lines = []

        # Error header
        severity_color = (
            "RED"
            if error.severity in [ErrorSeverity.ERROR, ErrorSeverity.CRITICAL]
            else "YELLOW"
        )
        header = f"{index}. {error.severity_icon} {error.severity.value.upper()}: {error.message}"
        lines.append(self.formatter.colorize(header, severity_color))

        # Location
        if error.location_str != "Unknown location":
            lines.append(f"   📍 Location: {error.location_str}")

        # Error type
        lines.append(f"   🏷️  Type: {error.error_type.value.replace('_', ' ').title()}")

        # Suggested fix
        if error.suggested_fix:
            lines.append(
                f"   💡 Suggestion: {self.formatter.colorize(error.suggested_fix, 'CYAN')}"
            )

        # Raw message (if different from parsed message)
        if error.raw_message and error.raw_message.strip() != error.message:
            lines.append(f"   📝 Raw: {error.raw_message}")

        return lines

    def _generate_error_type_summary(
        self, errors: List[VivadoError], warnings: List[VivadoError]
    ) -> List[str]:
        """Generate summary by error type."""
        lines = []
        lines.append(self.formatter.bold("ERROR TYPE BREAKDOWN:"))
        lines.append("-" * 40)

        # Count by type
        type_counts = {}
        for error in errors + warnings:
            error_type = error.error_type
            if error_type not in type_counts:
                type_counts[error_type] = {"errors": 0, "warnings": 0}

            if error.severity in [ErrorSeverity.ERROR, ErrorSeverity.CRITICAL]:
                type_counts[error_type]["errors"] += 1
            else:
                type_counts[error_type]["warnings"] += 1

        for error_type, counts in sorted(type_counts.items(), key=lambda x: x[0].value):
            type_name = error_type.value.replace("_", " ").title()
            error_count = counts["errors"]
            warning_count = counts["warnings"]

            line = f"  {type_name}:"
            if error_count > 0:
                line += f" {self.formatter.error(f'{error_count} errors')}"
            if warning_count > 0:
                if error_count > 0:
                    line += ","
                line += f" {self.formatter.warning(f'{warning_count} warnings')}"

            lines.append(line)

        lines.append("")
        return lines

    def _generate_recommendations(self, errors: List[VivadoError]) -> List[str]:
        """Generate recommendations based on error types."""
        lines = []
        lines.append(self.formatter.bold("RECOMMENDATIONS:"))
        lines.append("-" * 40)

        # Collect unique error types
        error_types = set(error.error_type for error in errors)

        recommendations = {
            VivadoErrorType.SYNTAX_ERROR: [
                "Review generated PCILeech SystemVerilog modules for syntax issues",
                "Check TLP processing logic and PCIe configuration space definitions",
                "Verify module declarations in pcileech_tlps128_* files",
                "Regenerate firmware if syntax errors persist in generated code",
            ],
            VivadoErrorType.TIMING_ERROR: [
                "Add PCIe clock constraints (100MHz, 125MHz, 250MHz) to XDC file",
                "Optimize TLP processing pipeline - add registers to critical paths",
                "Check clock domain crossings between PCIe and user logic",
                "Consider reducing PCILeech feature complexity for timing closure",
            ],
            VivadoErrorType.RESOURCE_ERROR: [
                "Use a larger FPGA board: pcileech_100t484_x1 (Artix-7 100T) instead of pcileech_75t484_x1",
                "Reduce PCILeech feature set (disable MSI-X, Option ROM, or advanced features)",
                "Optimize configuration space shadow logic resource usage",
                "Consider using block RAM for large data structures",
            ],
            VivadoErrorType.CONSTRAINT_ERROR: [
                "Check board-specific PCIe pin assignments in XDC file",
                "Verify PCIe differential pair constraints for your target board",
                "Add missing clock constraints for PCIe reference clocks",
                "Review I/O standards for PCIe pins (LVDS, HSTL, etc.)",
            ],
            VivadoErrorType.IP_ERROR: [
                "Regenerate PCIe IP core for your Vivado version and target board",
                "Check PCIe IP core configuration (lanes, speed, device/endpoint mode)",
                "Verify PCIe IP core licensing for your FPGA family",
                "Ensure PCIe IP core version matches your board's capabilities",
            ],
            VivadoErrorType.LICENSING_ERROR: [
                "Vivado 2026.1 and newer need a license even for the free tier: "
                "generate a free BASIC license or use Vivado 2025.2",
                "Under sudo, put the license in your own ~/.Xilinx folder or set "
                "XILINXD_LICENSE_FILE; root's ~/.Xilinx is also searched",
                "Check Vivado license for PCIe IP core generation",
                "Verify license supports your target FPGA family (7-series, UltraScale+)",
                "Contact system administrator for PCIe IP core license issues",
                "Consider using different board if license doesn't support current FPGA",
            ],
            VivadoErrorType.IMPLEMENTATION_ERROR: [
                "Review PCIe placement and routing for your board",
                "Check if PCILeech design fits target FPGA resources",
                "Optimize critical PCIe signal routing",
                "Consider placement constraints for PCIe IP core",
            ],
            VivadoErrorType.BITSTREAM_ERROR: [
                "Check DRC violations related to PCIe configuration",
                "Verify PCIe I/O standards and voltage levels",
                "Review bitstream configuration for PCIe functionality",
                "Check for conflicting PCIe pin assignments",
            ],
        }

        for error_type in error_types:
            if error_type in recommendations:
                type_name = error_type.value.replace("_", " ").title()
                lines.append(f"For {self.formatter.bold(type_name)} issues:")
                for rec in recommendations[error_type]:
                    lines.append(f"  • {rec}")
                lines.append("")

        return lines

    def _strip_ansi_codes(self, text: str) -> str:
        """Remove ANSI color codes from text."""
        ansi_escape = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")
        return ansi_escape.sub("", text)

    def print_summary(
        self,
        errors: List[VivadoError],
        warnings: List[VivadoError],
        return_code: Optional[int] = None,
    ) -> None:
        """Log a quick build summary.

        The pass/fail verdict follows the real build outcome (Vivado's
        ``return_code``) when it is known, not just the count of logged ERROR
        lines. Vivado logs ERROR-level messages that the build catches and
        continues past (for example donor CONFIG params a core won't accept),
        so a non-zero error count does not by itself mean the build failed.
        When ``return_code`` is ``None`` the outcome is unknown and we fall
        back to the old error-count heuristic.
        """
        total_errors = len(errors)
        total_warnings = len(warnings)

        if return_code is None:
            failed = total_errors > 0
        else:
            failed = return_code != 0

        if not failed and total_errors == 0 and total_warnings == 0:
            log_info_safe(self.logger, "Build completed successfully", prefix="VIVADO")
            return

        if total_errors > 0:
            # "found" when they failed the build, "logged" when they were
            # non-fatal and the build still completed.
            noun = "found" if failed else "logged (non-fatal)"
            log_error_safe(
                self.logger,
                safe_format("Errors: {count} {noun}", count=total_errors, noun=noun),
                prefix="VIVADO",
            )
        if total_warnings > 0:
            log_warning_safe(
                self.logger,
                safe_format("Warnings: {count}", count=total_warnings),
                prefix="VIVADO",
            )

        if failed:
            if return_code is None:
                log_error_safe(
                    self.logger, "Build FAILED due to errors", prefix="VIVADO"
                )
            else:
                log_error_safe(
                    self.logger,
                    safe_format(
                        "Build FAILED (Vivado exited with code {code})",
                        code=return_code,
                    ),
                    prefix="VIVADO",
                )
        elif total_errors > 0:
            log_warning_safe(
                self.logger,
                "Build completed; the error-level log message(s) above were "
                "non-fatal (the build did not abort)",
                prefix="VIVADO",
            )
        else:
            log_warning_safe(
                self.logger, "Build completed with warnings", prefix="VIVADO"
            )


def create_enhanced_vivado_runner(
    use_colors: bool = True, log_file: Optional[Path] = None
) -> VivadoErrorReporter:
    """Create a Vivado error reporter instance."""
    return VivadoErrorReporter(use_colors=use_colors, output_file=log_file)


def _filesystem_now_ns(directory: Path) -> int:
    """Return the run start time on the clock that stamps files in *directory*.

    Logs and reports are judged current by comparing their mtime with this
    value. ``time.time_ns()`` can run a few milliseconds ahead of the coarse
    clock ext4 uses for mtimes, and a network mount can be skewed further, so
    a file Vivado writes right after launch could look older than the launch.
    Stamping a marker file puts both sides of the comparison on one clock.
    """
    marker = directory / ".vivado_run_started"
    try:
        directory.mkdir(parents=True, exist_ok=True)
        marker.write_bytes(b"")
        return marker.stat().st_mtime_ns
    except OSError:
        return time.time_ns()


def _current_log(path: Path, started_at_ns: int) -> bool:
    try:
        return path.stat().st_mtime_ns >= started_at_ns
    except OSError:
        return False


def run_vivado_with_error_reporting(
    tcl_script: Path,
    output_dir: Path,
    vivado_executable: Optional[str] = None,
    vivado_jobs: int = 4,
    vivado_timeout: int | None = None,
) -> VivadoRunResult:
    """Run Vivado and expose the parsed build messages."""
    # Avoid circular import by dynamically importing only when needed
    if not vivado_executable:
        # Import locally to prevent circular imports
        import importlib

        vivado_utils_module = importlib.import_module(
            ".vivado_utils", package="pcileechfwgenerator.vivado_handling"
        )
        get_vivado_executable = getattr(vivado_utils_module, "get_vivado_executable")

        vivado_executable = get_vivado_executable()
        if not vivado_executable:
            raise FileNotFoundError("Vivado executable not found")

    if vivado_timeout is None and "PCILEECH_VIVADO_TIMEOUT" in os.environ:
        setting = os.environ["PCILEECH_VIVADO_TIMEOUT"].strip()
        try:
            if (
                not re.fullmatch(r"[0-9]+", setting)
                or not 0 < int(setting) <= TIMEOUT_MAX
            ):
                raise ValueError
            vivado_timeout = int(setting)
        except ValueError:
            log_warning_safe(
                logger, "Ignoring PCILEECH_VIVADO_TIMEOUT: expected positive seconds"
            )

    # Setup error reporter
    output_dir = output_dir.resolve()
    log_file = output_dir / "vivado_build.log"
    reporter = VivadoErrorReporter(
        use_colors=True, output_file=output_dir / "error_report.txt"
    )

    # Run Vivado
    cmd = [
        vivado_executable,
        "-mode",
        "batch",
        "-source",
        str(tcl_script.resolve()),
        "-log",
        str(log_file),
    ]

    started_at_ns = _filesystem_now_ns(output_dir)

    # Note: -jobs parameter is not supported at Vivado command line level
    # It should only be used within TCL scripts with launch_runs command
    # Removing this incorrect usage to prevent Vivado errors

    try:
        process = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            cwd=output_dir,
            env=vivado_environment(),
            start_new_session=True,
        )
    except OSError as exc:
        log_error_safe(logger, safe_format("Failed to run Vivado: {err}", err=str(exc)))
        return VivadoRunResult(
            None,
            [],
            [],
            started_at_ns=started_at_ns,
            launch_error=_launch_error_text(exc),
        )

    timed_out = False
    process_lock = RLock()

    def poll() -> int | None:
        with process_lock:
            return process.poll()

    def kill_process_group() -> bool:
        # Do not let the monitor reap the PID between the check and signal.
        with process_lock:
            if process.poll() is not None:
                return False
            try:
                # Vivado's run children may still hold the stdout pipe open.
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                return False
            return True

    def enforce_timeout() -> None:
        nonlocal timed_out
        timed_out = kill_process_group()

    def terminate(signum, frame) -> None:
        # TUI cancellation sends SIGTERM to the parent CLI's process group.
        # Vivado runs in its own group so a timeout can kill its children.
        if not callable(previous_term_handler):
            # Unwind a possibly interrupted poll before checking the PID.
            raise SystemExit(128 + signum)
        kill_process_group()
        previous_term_handler(signum, frame)

    timer = (
        Timer(vivado_timeout, enforce_timeout) if vivado_timeout is not None else None
    )
    previous_term_handler = signal.getsignal(signal.SIGTERM)
    forward_term = (
        current_thread() is main_thread() and previous_term_handler != signal.SIG_IGN
    )
    if forward_term:
        signal.signal(signal.SIGTERM, terminate)
    if timer is not None:
        timer.start()
    try:
        try:
            monitor_code, errors, warnings = reporter.monitor_vivado_process(
                process, poll=poll
            )
            monitor_failed = monitor_code == -1
            if monitor_failed:
                # No reader remains to drain stdout, so reap after terminating.
                kill_process_group()
        finally:
            if timer is not None:
                timer.cancel()
                timer.join()
        return_code = process.wait()
    except BaseException:
        kill_process_group()
        process.wait()
        raise
    finally:
        if forward_term:
            signal.signal(signal.SIGTERM, previous_term_handler)

    if _current_log(log_file, started_at_ns):
        log_errors, log_warnings = reporter.parser.parse_log_file(log_file)
        # Preserve stdout-only Tcl failures if the killed child could not
        # flush its log. Otherwise the file is the authoritative copy.
        if len(log_errors) >= len(errors) and (log_errors or log_warnings):
            errors, warnings = log_errors, log_warnings

    if monitor_failed or timed_out:
        return_code = -1
    if timed_out:
        log_error_safe(logger, f"Vivado exceeded its {vivado_timeout}-second timeout")

    try:
        report = reporter.generate_error_report(
            errors, warnings, "Build", output_dir / "error_report.txt"
        )
        if return_code != 0:
            print(report)
        reporter.print_summary(errors, warnings, return_code)
    except Exception as exc:
        log_error_safe(
            logger, safe_format("Failed to report Vivado result: {err}", err=str(exc))
        )

    return VivadoRunResult(
        return_code, errors, warnings, timed_out, started_at_ns, monitor_failed
    )


if __name__ == "__main__":
    # Example usage
    import argparse

    parser = argparse.ArgumentParser(description="Vivado Error Reporter")
    parser.add_argument("log_file", help="Vivado log file to analyze")
    parser.add_argument(
        "--no-colors", action="store_true", help="Disable colored output"
    )
    parser.add_argument("--output", "-o", help="Output report file")

    args = parser.parse_args()

    reporter = VivadoErrorReporter(use_colors=not args.no_colors)
    errors, warnings = reporter.parser.parse_log_file(args.log_file)

    report = reporter.generate_error_report(
        errors, warnings, "Analysis", Path(args.output) if args.output else None
    )

    print(report)
    reporter.print_summary(errors, warnings)
