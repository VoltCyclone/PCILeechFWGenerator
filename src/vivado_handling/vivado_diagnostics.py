"""Extract diagnostics from the Vivado batch log and build reports."""

import math
import re
import signal
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .vivado_error_reporter import (
    COMMAND_LINE,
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
    monitor_error: str | None = None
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
    # Critical report_cdc rules and the clock pairs they occur on; set only
    # when the CDC gate failed.
    cdc: dict | None = None

    def failure_message(self) -> str:
        """Summarize the gate or first tool error in plain text."""
        outcome = "timed out" if self.timed_out else "failed"
        status = f"rc={self.exit_code}"
        if self.monitor_error:
            status += f", stopped after its output monitor failed: {self.monitor_error}"
        elif self.exit_code is not None and not self.timed_out:
            status += _signal_note(self.exit_code)
        message = f"Vivado build {outcome} ({status})"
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


def _signal_note(exit_code: int) -> str:
    """Name the signal that ended Vivado, or its bin/vivado wrapper.

    Popen reports -N for its own child. The wrapper is a shell script, which
    returns 128+N when the real tool under it is killed.
    """
    number = -exit_code if exit_code < 0 else exit_code - 128
    try:
        return f", killed by {signal.Signals(number).name}"
    except ValueError:
        return ""


def _read_report(path: Path, started_at_ns: int | None) -> str:
    try:
        if started_at_ns is not None and path.stat().st_mtime_ns < started_at_ns:
            return ""
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _timing_report(path: Path, started_at_ns: int | None) -> dict[str, Any] | None:
    text = _read_report(path, started_at_ns)
    summary = _timing_summary_row(text.splitlines())
    if summary is None:
        return None
    clocks = _timing_clock_rows(text.splitlines())
    if clocks:
        summary["clocks"] = clocks
    return summary


def _timing_summary_row(lines: list[str]) -> dict[str, Any] | None:
    rows = iter(lines)
    for line in rows:
        if re.match(r"^\s*WNS\(ns\)\s+TNS\(ns\)\s+TNS Failing Endpoints\b", line):
            for row in rows:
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


# Clock names come from the board constraints and the IP (net_clk,
# clk_125mhz_mux_x0y0, "input port clock"); anything else is dropped.
CLOCK_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_ .\[\]/-]{0,95}")
MAX_TIMING_CLOCKS = 16
_CLOCK_COLUMNS = (("wns_ns", "WNS(ns)"), ("whs_ns", "WHS(ns)"), ("wpws_ns", "WPWS(ns)"))


def _timing_clock_rows(lines: list[str]) -> list[dict[str, Any]]:
    """Read setup, hold and pulse-width slack per clock (Intra Clock Table).

    The overall WNS is often an I/O path that hides every internal clock, and
    the PCIe max-skew check only shows up as pulse-width slack. Values are
    right-aligned under their header; a clock without a check leaves it blank.
    """
    try:
        start = next(
            i for i, line in enumerate(lines) if line.startswith("| Intra Clock Table")
        )
        header_at = next(
            i
            for i in range(start, min(start + 8, len(lines)))
            if lines[i].startswith("Clock ") and "WNS(ns)" in lines[i]
        )
    except StopIteration:
        return []
    header = lines[header_at]
    if not all(name in header for _, name in _CLOCK_COLUMNS):
        return []
    ends = {key: header.index(name) + len(name) for key, name in _CLOCK_COLUMNS}
    name_end = header.index("WNS(ns)") - 1
    clocks = []
    for row in lines[header_at + 1 :]:
        if not row.strip(" -"):
            if row.strip():
                continue  # the dashed rule under the header
            break
        if row.startswith("|"):
            break
        name = row[:name_end].strip()
        if not CLOCK_NAME.fullmatch(name):
            continue
        entry: dict[str, Any] = {"clock": name}
        for key, end in ends.items():
            try:
                # WNS sits right after the clock column: never read into it.
                start = name_end if key == "wns_ns" else end - 12
                value = float(row[max(0, start) : end])
            except ValueError:
                value = None
            entry[key] = value if value is not None and math.isfinite(value) else None
        clocks.append(entry)
        if len(clocks) == MAX_TIMING_CLOCKS:
            break
    return clocks


CDC_RULE = re.compile(r"CDC-[0-9]{1,3}")
CDC_CLOCK = CLOCK_NAME
_CDC_SUMMARY_ROW = re.compile(r"^(CDC-[0-9]{1,3})\s+Critical\s+([0-9]+)\s")
_CDC_DETAIL_ROW = re.compile(r"^\s*[0-9]+\s+(CDC-[0-9]{1,3})\s+Critical\s")
_CDC_EXCEPTION = re.compile(
    r"\s(?:False Path|Asynch Clock Groups|Max Delay Datapath Only|Max Delay)\s"
)
MAX_CDC_RULES = 20
MAX_CDC_CLOCK_PAIRS = 10


def _cdc_report(path: Path, started_at_ns: int | None) -> dict | None:
    """Critical CDC rules from ``report_cdc -details``, with their clock pairs.

    Only rule IDs, counts and clock names are kept: the detail rows also name
    cells, which say nothing the rule and clocks don't and are left out.
    """
    rules: dict[str, int] = {}
    pairs: dict[tuple[str, str], set[str]] = {}
    # A pair is "excepted" while every critical row on it sits under a timing
    # exception; one unexcepted row is the likelier real problem.
    excepted: dict[tuple[str, str], bool] = {}
    source = destination = None
    for line in _read_report(path, started_at_ns).splitlines():
        if summary := _CDC_SUMMARY_ROW.match(line):
            rules[summary.group(1)] = int(summary.group(2))
        elif line.startswith("Source Clock:"):
            source, destination = line.split(":", 1)[1].strip(), None
        elif line.startswith("Destination Clock:"):
            destination = line.split(":", 1)[1].strip()
        elif (detail := _CDC_DETAIL_ROW.match(line)) and source and destination:
            if CDC_CLOCK.fullmatch(source) and CDC_CLOCK.fullmatch(destination):
                key = (source, destination)
                pairs.setdefault(key, set()).add(detail.group(1))
                excepted[key] = excepted.get(key, True) and bool(
                    _CDC_EXCEPTION.search(line)
                )
    if not rules:
        return None
    ranked = sorted(rules.items(), key=lambda item: item[1], reverse=True)
    return {
        "rules": dict(ranked[:MAX_CDC_RULES]),
        "clock_pairs": [
            {
                "from": src,
                "to": dst,
                "rules": sorted(ids),
                "excepted": excepted[(src, dst)],
            }
            for (src, dst), ids in sorted(
                pairs.items(), key=lambda item: excepted[item[0]]
            )[:MAX_CDC_CLOCK_PAIRS]
        ],
    }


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


def _step_name(command: str | None) -> str:
    if command in SETUP_COMMANDS:
        return "setup"
    return command if command in STEPS else "unknown"


def _last_step(log: str) -> str:
    command = None
    for match in COMMAND_LINE.finditer(log):
        command = match[1]
    return _step_name(command)


def build_vivado_diagnostics(
    result: VivadoRunResult,
    output_dir: Path,
    *,
    build_dir: Path,
    board: str,
    part: str | None,
    jobs: int | None,
    failed: bool | None = None,
    own_output: bool = False,
) -> VivadoDiagnostics:
    """Collect current batch, tool-run and report diagnostics.

    ``failed`` defaults to a nonzero exit status. Pass True for a run that
    exited 0 without a bitstream, so its gate and errors are still reported.
    ``own_output`` takes the step and messages from this process's stdout
    only and reads no log or report, since another run sharing ``output/``
    may have written them.
    """
    failed = result.exit_code != 0 if failed is None else failed
    started = result.started_at_ns
    runs = build_dir / "vivado_project" / f"pcileech_{board}.runs"
    if own_output:
        last_step = _step_name(result.stdout_last_command)
        messages = (
            result.errors if result.stdout_errors is None else result.stdout_errors
        )
        warnings = (
            result.warnings
            if result.stdout_warnings is None
            else result.stdout_warnings
        )
    else:
        last_step = _last_step(_read_report(output_dir / "vivado_build.log", started))
        messages, warnings = result.errors, result.warnings
    gate = gate_message = None
    failed_step = None
    for error in messages:
        if error.severity == ErrorSeverity.ERROR:
            classification = classify_gate(error.message)
            if classification:
                gate, gate_message = classification, error.message
            failed_step = RUN_FAILURE_STEPS.get(error.message, failed_step)

    if not failed:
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
        for name in () if own_output else names:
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
        monitor_error=result.monitor_error,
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
                if e.message_id and (failed or e.severity == ErrorSeverity.CRITICAL)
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
        timing=(
            None
            if own_output
            else _timing_report(build_dir / "reports" / "timing_summary.rpt", started)
        ),
        utilization=None if own_output else _utilization_report(runs, started),
        cdc=(
            _cdc_report(build_dir / "reports" / "cdc.rpt", started)
            if gate == "cdc" and not own_output
            else None
        ),
    )
