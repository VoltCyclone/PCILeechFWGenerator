#!/usr/bin/env python3
"""
Vivado log analyzer for PCILeechFWGenerator.

Extracts only the actionable lines from Vivado synthesis/implementation logs
and reports. Designed to keep failure diagnoses small enough to fit in an LLM
context window.

Usage:
    analyze.py <path>

<path> can be:
    - a single .log or .rpt file
    - a Vivado .runs/ directory (scans synth_1 / impl_1 runme.log)
    - any build output directory (scans vivado_build.log, the Stage-3 gate
      reports under reports/, and nested vivado*.log / build*.log /
      *_timing_summary / *utilization / *drc / *cdc reports below it)

Exit codes:
    0  ran successfully (summary printed, or nothing found AND no failure signal)
    1  a failure signal was seen but nothing could be classified (inconclusive),
       or no logs were found at the path
    2  bad invocation / path does not exist
"""

from __future__ import annotations

import os
import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import Iterable, Iterator, Optional

MAX_LINES_PER_CATEGORY = 20
MAX_FINDINGS = 80
UTIL_THRESHOLD = 95.0

OPT_TS = r"(?:\[[\d:.]+\]\s*)?"  # optional leading [HH:MM:SS(.ms)] timestamp

# Severity + bracketed code, tolerant of leading whitespace and the timestamp.
ERROR_RE = re.compile(
    rf"^\s*{OPT_TS}(ERROR|CRITICAL WARNING):\s*\[([^\]]+)\]\s*(.*)$"
)

# A bare "ERROR" with no bracketed code (plain Tcl / wrapper errors).
UNCODED_ERROR_RE = re.compile(rf"^\s*{OPT_TS}ERROR\b[:\s]")

# Lines we must never mistake for a failure signal (benign status output).
INFO_PREFIX_RE = re.compile(rf"^\s*{OPT_TS}(?:INFO|WARNING|DEBUG|NOTE)\b[:\s]", re.I)

# Tcl / gate / wrapper failures that carry no "ERROR:" prefix. These are how
# build_all.tcl's Stage-3 gates and raw Tcl exceptions surface a failure, so
# missing them produces a dangerous "looks clean" result on a failed build.
FATAL_RE = re.compile(rf"^\s*{OPT_TS}FATAL\b", re.I)
TCL_ERROR_RES = [
    re.compile(r"\bwhile executing\b"),
    re.compile(r"\binvalid command name\b"),
    re.compile(r"can't read \""),
    re.compile(r'^\s*error\s+"'),  # Tcl: error "..."
]
# Gate-failure wording. Uses \bfailed\b / \bfailure\b (not a bare \bfail) so an
# identifier like "failed_counter" does not trip it, and excludes "passed".
GATE_FAIL_RES = [
    re.compile(
        r"\b(?:timing|drc|cdc|clock)\s+(?:gate|check)\b[^\n]*\b(?:failed|failure)\b",
        re.I,
    ),
    re.compile(r"\bUnqualified\b[^\n]*\b(?:clock coverage|CDC)\b", re.I),
    re.compile(r"\bgate\b[^\n]*\b(?:failed|failure)\b", re.I),
    re.compile(r"\b(?:timing|clock)\b[^\n]*\bnot met\b", re.I),
]

# Only treat an error as licensing when the wording is a genuine entitlement
# failure. "Common 17-69" alone is Vivado's generic "Command failed" wrapper.
LICENSE_RE = re.compile(
    r"(no valid license|license was not found|licens(?:e|ing) (?:not found|"
    r"expired|unavailable|was not found)|not licensed|requires a license|"
    r"no license (?:found|available))",
    re.I,
)

# File-oriented "missing input" wording. Deliberately NOT a bare "not found" so
# that "module 'x' not found" (a synthesis error) is not mis-filed here.
MISSING_FILE_RE = re.compile(
    r"(cannot find the file|does not exist|no such file|file not found|"
    r"unable to open (?:file|the file))",
    re.I,
)

# Timing summary two-row table + single-line / VIOLATED / verdict fallbacks.
TIMING_HEADER_RE = re.compile(r"\bWNS\(ns\)")
TIMING_METRIC_RE = re.compile(r"^(WNS|WHS|WPWS|TNS|THS|TPWS)\(ns\)$")
TIMING_ONELINE_RE = re.compile(
    r"^\s*(WNS|WHS|WPWS|TNS|THS|TPWS)\s*\(ns\)\s*[:=]\s*(-\d[\d.]*)"
)
SLACK_VIOLATED_RE = re.compile(r"Slack\s*\(VIOLATED\)\s*:\s*(-[\d.]+)\s*ns", re.I)
TIMING_VERDICT_RE = re.compile(r"Timing constraints are not met", re.I)

# DRC rule-table rows in a report_drc report:  CODE-n  Severity  Description  N
DRC_ROW_RE = re.compile(
    r"^\s*([A-Z][A-Z0-9]*-\d+)\s+(Critical Warning|Error|Warning|Advisory)\s+"
    r"(.*\S)\s+(\d+)\s*$"
)

SKIP_DIR_PARTS = {".git", "node_modules", "__pycache__", ".Xil"}
NUMERIC_RE = re.compile(r"-?\d+(?:\.\d+)?")
NA_TOKENS = {"NA", "N/A", "INF", "-INF", "+INF"}

CATEGORY_ORDER = [
    "build-failure",
    "ip-licensing",
    "missing-files",
    "synthesis",
    "place-route",
    "timing",
    "drc",
    "resource-exhaustion",
    "other-errors",
]


def iter_lines(path: Path) -> Iterable[str]:
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                yield line.rstrip("\n")
    except OSError as exc:  # noqa: PERF203 — tiny outer loop
        print(f"# could not read {path}: {exc}", file=sys.stderr)


def _looks_like_our_output(path: Path) -> bool:
    """Skip a file that is a previously-saved summary from this very script."""
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            return fh.readline().startswith("# Vivado log summary")
    except OSError:
        return False


def collect_logs(root: Path) -> list[Path]:
    if root.is_file():
        return [root]
    patterns = [
        "*.log",
        "vivado.log",
        "vivado_build.log",
        "**/vivado*.log",
        "**/vivado_build.log",
        "**/runme.log",
        "**/*build*.log",
        "**/reports/*.rpt",
        "**/reports/*.log",
        "**/*timing_summary*.rpt",
        "**/*check_timing*.rpt",
        "**/*utilization*.rpt",
        "**/*drc*.rpt",
        "**/*cdc*.rpt",
        "**/*cdc*.log",
    ]
    found: set[Path] = set()
    for pat in patterns:
        for hit in root.glob(pat):
            if not hit.is_file() or hit.stat().st_size == 0:
                continue
            if SKIP_DIR_PARTS & set(hit.parts):
                continue
            if _looks_like_our_output(hit):
                continue
            found.add(hit)
    return sorted(found)


def _classify_error(code: str, msg: str, full: str) -> tuple[str, str]:
    """Bucket an ERROR/CRITICAL WARNING line by its bracketed code + message."""
    if LICENSE_RE.search(full):
        return "ip-licensing", msg
    if MISSING_FILE_RE.search(msg):
        return "missing-files", msg
    if code.startswith("DRC"):
        return "drc", msg
    if code.startswith("Synth"):
        return "synthesis", msg
    if code.startswith("Place") or code.startswith("Route"):
        return "place-route", msg
    if code.startswith("Timing"):
        return "timing", msg
    return "other-errors", msg


def _is_failure_signal(line: str) -> bool:
    if INFO_PREFIX_RE.match(line):
        return False
    if FATAL_RE.match(line):
        return True
    for rx in TCL_ERROR_RES:
        if rx.search(line):
            return True
    for rx in GATE_FAIL_RES:
        if rx.search(line):
            return True
    return False


def categorize(line: str) -> Optional[tuple[str, str]]:
    """Return (category, normalized_line) for a single line, or None to skip."""
    m = ERROR_RE.match(line)
    if m:
        severity, code, msg = m.groups()
        code = code.strip()
        cat, text = _classify_error(code, msg, line)
        return cat, f"{severity} [{code}] {text}"

    if UNCODED_ERROR_RE.match(line):
        return "build-failure", line.strip()

    m = TIMING_ONELINE_RE.match(line)
    if m:
        return "timing", f"{m.group(1)} = {m.group(2)} ns (negative slack)"

    m = SLACK_VIOLATED_RE.search(line)
    if m:
        return "timing", f"Slack (VIOLATED) = {m.group(1)} ns"

    if TIMING_VERDICT_RE.search(line):
        return "timing", "Timing constraints are not met"

    m = DRC_ROW_RE.match(line)
    if m:
        rule, sev, desc, count = m.groups()
        if int(count) > 0:
            return "drc", f"[DRC {rule}] {sev}: {desc} ({count} violation(s))"
        return None

    if _is_failure_signal(line):
        return "build-failure", line.strip()

    return None


def _parse_number_row(line: str) -> Optional[list[Optional[float]]]:
    """A row of whitespace-separated numbers; NA/inf tolerated as None slots."""
    toks = line.split()
    if not toks:
        return None
    vals: list[Optional[float]] = []
    for t in toks:
        if NUMERIC_RE.fullmatch(t):
            vals.append(float(t))
        elif t.upper() in NA_TOKENS:
            vals.append(None)
        else:
            return None
    return vals


def _parse_util_row(line: str) -> Optional[tuple[str, float]]:
    if "|" not in line or line.lstrip().startswith("+"):
        return None
    cells = [c.strip() for c in line.split("|")]
    cells = [c for c in cells if c != ""]
    if len(cells) < 4:
        return None
    name, last = cells[0], cells[-1]
    if not re.search(r"[A-Za-z]", name):
        return None
    if not re.fullmatch(r"\d+(?:\.\d+)?", last):
        return None
    pct = float(last)
    if pct >= UTIL_THRESHOLD:
        return name, pct
    return None


def scan_file(path: Path) -> Iterator[tuple[str, str, int]]:
    """Yield (category, normalized_line, line_number) for one file."""
    timing_header: Optional[list[str]] = None
    # Only read utilization rows inside an actual utilization report, so a
    # timing/clock table row ending in a number is not misread as a percentage.
    util_context = "util" in path.name.lower()

    for i, line in enumerate(iter_lines(path), 1):
        if not util_context and "Util%" in line:
            util_context = True

        # Stateful timing-summary table handling.
        if timing_header is None:
            is_header = (
                TIMING_HEADER_RE.search(line)
                and not ERROR_RE.match(line)
                and "ERROR:" not in line
                and "WARNING:" not in line
            )
            if is_header:
                cols = re.split(r"\s{2,}", line.strip())
                if sum(1 for c in cols if TIMING_METRIC_RE.match(c)) >= 2:
                    timing_header = cols
                    continue
        else:
            stripped = line.strip()
            if not stripped or set(stripped) <= set("- "):
                continue  # blank or separator row between header and values
            vals = _parse_number_row(line)
            if vals is not None and len(vals) == len(timing_header):
                for name, val in zip(timing_header, vals):
                    if val is not None and val < 0 and TIMING_METRIC_RE.match(name):
                        metric = name[: name.index("(")]
                        yield "timing", f"{metric} = {val:g} ns (negative slack)", i
                timing_header = None
                continue
            timing_header = None  # not a value row; fall through to normal match

        hit = categorize(line)
        if hit is not None:
            yield hit[0], hit[1], i

        if util_context:
            u = _parse_util_row(line)
            if u is not None:
                yield "resource-exhaustion", f"{u[0]}: {u[1]:g}% utilization", i


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print((__doc__ or "").strip(), file=sys.stderr)
        return 2

    root = Path(argv[1]).expanduser().resolve()
    if not root.exists():
        print(f"path does not exist: {root}", file=sys.stderr)
        return 2

    logs = collect_logs(root)
    if not logs:
        print(f"no Vivado logs or reports found under {root}", file=sys.stderr)
        return 1

    buckets: dict[str, list[str]] = defaultdict(list)
    seen: dict[str, set[str]] = defaultdict(set)
    refs: dict[str, dict[str, str]] = defaultdict(dict)
    sources: dict[str, set[str]] = defaultdict(set)
    failure_signal = False

    for log in logs:
        try:
            rel = os.path.relpath(log)
        except ValueError:
            rel = str(log)
        for category, normalized, lineno in scan_file(log):
            if category == "build-failure":
                failure_signal = True
            if normalized in seen[category]:
                continue
            seen[category].add(normalized)
            buckets[category].append(normalized)
            refs[category][normalized] = f"{rel}:{lineno}"
            sources[category].add(log.name)

    if not buckets:
        if failure_signal:
            print("# ⚠ A failure signal was detected but no ERROR line could be")
            print("# classified. The build likely failed on a Tcl error or a")
            print("# Stage-3 gate. Check the run's exit status and the tail of the")
            print("# log / the gate reports (reports/*.rpt) directly.")
            print(f"# Scanned {len(logs)} file(s) under {root}.")
            return 1
        print("# No Vivado ERROR / CRITICAL WARNING lines and no failure signal found.")
        print(f"# Scanned {len(logs)} file(s) under {root}.")
        print("# If the build did fail, check the run's exit status and the")
        print("# Stage-3 gate reports (reports/*.rpt) directly — a failure can")
        print("# occur without an ERROR-prefixed line.")
        return 0

    nonempty = [c for c in CATEGORY_ORDER if buckets.get(c)]
    # Reserve budget across populated categories so a later category (e.g. a
    # single decisive DRC violation) is never crowded out by a noisy earlier one.
    per_cat = max(3, MAX_FINDINGS // max(1, len(nonempty)))
    per_cat = min(per_cat, MAX_LINES_PER_CATEGORY)

    out: list[str] = [f"# Vivado log summary — {len(logs)} file(s) scanned\n"]
    for cat in nonempty:
        items = buckets[cat]
        src_list = ", ".join(sorted(sources[cat]))
        out.append(f"## {cat}  ({len(items)} unique, from: {src_list})")
        for line in items[:per_cat]:
            out.append(f"  - {line}  [{refs[cat][line]}]")
        if len(items) > per_cat:
            out.append(f"  - ... {len(items) - per_cat} more in this category")
        out.append("")

    print("\n".join(out))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
