"""Extract diagnostics from the Vivado batch log and build reports."""

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from .vivado_error_reporter import (
    ErrorSeverity,
    RUN_FAILURE_STEPS,
    VivadoErrorParser,
    VivadoRunResult,
    classify_gate,
)
from ..telemetry import scrub_message

MESSAGE_ID = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,23} [A-Za-z0-9]{1,12}-[0-9]{1,6}")

STEPS = frozenset(
    {
        "setup",
        "synth_design",
        "opt_design",
        "place_design",
        "phys_opt_design",
        "route_design",
        "gate",
        "write_bitstream",
        "unknown",
    }
)
SETUP_COMMANDS = {"create_project", "read_ip", "import_ip", "generate_target"}


@dataclass(frozen=True)
class VivadoDiagnosticError:
    """Keep the tool ID, category, and text for one error."""

    id: str | None
    category: str
    message: str


@dataclass(frozen=True)
class VivadoDiagnostics:
    """Record the local evidence available for a Vivado run."""

    exit_code: int | None = None
    timed_out: bool = False
    last_step: str = "unknown"
    gate: str | None = None
    gate_message: str | None = None
    error_count: int = 0
    critical_warning_count: int = 0
    warning_count: int = 0
    message_ids: dict[str, int] = field(default_factory=dict)
    errors: tuple[VivadoDiagnosticError, ...] = ()
    part: str | None = None
    jobs: int | None = None
    timing: dict[str, float | int] | None = None
    utilization: dict[str, float | None] | None = None

    def failure_message(self) -> str:
        """Summarize the gate or first tool error in plain text."""
        outcome = "timed out" if self.timed_out else "failed"
        message = f"Vivado build {outcome} (rc={self.exit_code})"
        if self.gate:
            detail = (
                f"{message}: {self.gate} gate: {scrub_message(self.gate_message or '')}"
            )
        else:
            label = "error" if self.error_count == 1 else "errors"
            detail = f"{message} at {self.last_step}: {self.error_count} {label}"
            if self.errors:
                first = self.errors[0]
                code = (
                    f"[{first.id}] "
                    if first.id and MESSAGE_ID.fullmatch(first.id)
                    else ""
                )
                detail += f"; first: {code}{scrub_message(first.message)}"
        return detail[:300]


def _read_report(path: Path, started_at_ns: int | None) -> str:
    try:
        if started_at_ns is not None and path.stat().st_mtime_ns < started_at_ns:
            return ""
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _timing_report(
    path: Path, started_at_ns: int | None
) -> dict[str, float | int] | None:
    lines = iter(_read_report(path, started_at_ns).splitlines())
    for line in lines:
        if re.match(r"^\s*WNS\(ns\)\s+TNS\(ns\)\s+TNS Failing Endpoints\b", line):
            for row in lines:
                if not row.strip() or not row.strip(" -\t"):
                    continue
                try:
                    wns, tns, endpoints = row.split()[:3]
                    wns_ns, tns_ns = float(wns), float(tns)
                    if math.isfinite(wns_ns) and math.isfinite(tns_ns):
                        return {
                            "wns_ns": wns_ns,
                            "tns_ns": tns_ns,
                            "failing_endpoints": int(endpoints),
                        }
                except ValueError:
                    pass
                return None
    return None


_UTILIZATION_ROWS = {
    "Slice LUTs": "lut_pct",
    "CLB LUTs": "lut_pct",
    "Slice Registers": "ff_pct",
    "CLB Registers": "ff_pct",
    "Block RAM Tile": "bram_pct",
    "DSPs": "dsp_pct",
    "DSP Slices": "dsp_pct",
}


def _utilization_report(
    runs: Path, started_at_ns: int | None
) -> dict[str, float | None] | None:
    # Vivado's project-mode run reports are named after the top module.
    for pattern in (
        "impl_1/*_utilization_placed.rpt",
        "synth_1/*_utilization_synth.rpt",
    ):
        for path in sorted(runs.glob(pattern)):
            values = dict.fromkeys(_UTILIZATION_ROWS.values())
            for line in _read_report(path, started_at_ns).splitlines():
                if not line.lstrip().startswith("|"):
                    continue
                cells = line.strip().strip("|").split("|")
                metric = _UTILIZATION_ROWS.get(cells[0].strip().rstrip("*").strip())
                if metric and len(cells) >= 5:
                    try:
                        percent = float(cells[-1].strip().lstrip("<"))
                    except ValueError:
                        continue
                    if math.isfinite(percent):
                        values[metric] = percent
            if any(value is not None for value in values.values()):
                return values
    return None


def _last_step(log: str) -> str:
    command = None
    for match in re.finditer(r"^[ \t]*Command:[ \t]+(\w+)", log, re.MULTILINE):
        command = match[1]
    if command in SETUP_COMMANDS:
        return "setup"
    return command if command in STEPS else "unknown"


def build_vivado_diagnostics(
    result: VivadoRunResult,
    output_dir: Path,
    *,
    build_dir: Path,
    board: str,
    part: str | None,
    jobs: int | None,
) -> VivadoDiagnostics:
    """Collect current batch, tool-run and report diagnostics."""
    started = result.started_at_ns
    runs = build_dir / "vivado_project" / f"pcileech_{board}.runs"
    log = _read_report(output_dir / "vivado_build.log", started)
    last_step = _last_step(log)
    messages, warnings = result.errors, result.warnings
    gate = gate_message = None
    failed_step = None
    for error in messages:
        if error.severity == ErrorSeverity.ERROR:
            classification = classify_gate(error.message)
            if classification:
                gate, gate_message = classification, error.message
            failed_step = RUN_FAILURE_STEPS.get(error.message, failed_step)

    if result.exit_code == 0:
        gate = gate_message = None
    elif result.monitor_failed:
        last_step = "unknown"
        gate = gate_message = None
    elif gate:
        last_step = "gate"
    elif (
        failed_step
        or result.timed_out
        or any("wait_on_run" in error.message for error in messages)
    ):
        # Project-mode tool errors may exist only in the child run log.
        names = ("synth_1",) if failed_step == "synth_design" else ("impl_1", "synth_1")
        for name in names:
            child_log = _read_report(runs / name / "runme.log", started)
            if not child_log:
                continue
            child_messages, child_warnings = VivadoErrorParser().parse_output(child_log)
            if child_messages or child_warnings:
                # Identical messages can also appear in the batch log.
                child_lines = {
                    m.raw_message for m in (*child_messages, *child_warnings)
                }
                messages = child_messages + [
                    m for m in messages if m.raw_message not in child_lines
                ]
                warnings = child_warnings + [
                    m for m in warnings if m.raw_message not in child_lines
                ]
            if last_step in {"setup", "unknown"}:
                last_step = _last_step(child_log)
            break
        if last_step == "unknown" and failed_step:
            last_step = failed_step

    errors = tuple(e for e in messages if e.severity == ErrorSeverity.ERROR)
    return VivadoDiagnostics(
        exit_code=result.exit_code,
        timed_out=result.timed_out,
        last_step=last_step,
        gate=gate,
        gate_message=gate_message,
        error_count=len(errors),
        critical_warning_count=len(messages) - len(errors),
        warning_count=sum(w.severity == ErrorSeverity.WARNING for w in warnings),
        message_ids=dict(
            Counter(
                e.message_id
                for e in messages
                if e.message_id
                and (result.exit_code != 0 or e.severity == ErrorSeverity.CRITICAL)
            )
        ),
        errors=tuple(
            VivadoDiagnosticError(
                error.message_id, error.error_type.value, error.message
            )
            for error in errors[:5]
        ),
        part=part,
        jobs=jobs,
        timing=_timing_report(build_dir / "reports" / "timing_summary.rpt", started),
        utilization=_utilization_report(runs, started),
    )
