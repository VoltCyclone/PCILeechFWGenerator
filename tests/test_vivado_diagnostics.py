"""Vivado batch diagnostics and report extraction."""

import contextlib
import io
import sys

from pcileechfwgenerator.telemetry import scrub_message
from pcileechfwgenerator.vivado_handling.vivado_diagnostics import (
    build_vivado_diagnostics,
)
from pcileechfwgenerator.vivado_handling.vivado_error_reporter import (
    VivadoErrorParser,
    VivadoRunResult,
    run_vivado_with_error_reporting,
)

import pytest

PART = "xc7a35tcsg325-2"
BOARD = "pcileech_35t325_x1"

# A sourced Tcl failure prints its expanded result before the Tcl stack.
# The # echo and the quoted stack command must not count as additional errors.
GATE_LOGS = [
    (
        "timing",
        "Routed timing summary failed: setup (clk_pcie -> clk_pcie); "
        "see reports/timing_summary.rpt",
    ),
    (
        "timing",
        "Routed timing summary failed: pulse width or another non-path check; "
        "see reports/timing_summary.rpt",
    ),
    ("timing", "No min timing paths; cannot qualify this build"),
    ("timing", "Routed max timing failed: slack=-0.25"),
    (
        "clock_coverage",
        "Cannot verify clock coverage for no_clock; inspect reports/check_timing.rpt",
    ),
    ("drc", "Unresolved DRC violation: NSTD-1 (Critical Warning)"),
    ("cdc", "Board CDC disposition check failed; see reports/cdc_check.log"),
    (
        "cdc",
        "Unqualified critical CDC findings; review reports/cdc.rpt "
        "before bitstream generation",
    ),
    ("bus_skew", "Cannot verify bus-skew results"),
    ("bus_skew", "Unqualified bus skew: Slack (VIOLATED): -0.3ns"),
    (
        "pcie_contract",
        "Board PCIe contract changed: CONFIG.PL_LINK_CAP_MAX_LINK_WIDTH "
        "expected=X1 actual=X4",
    ),
    ("msix_layout", "MSI-X layout disagrees with its served BAR descriptor"),
    (
        "donor_ip_override",
        "PCILeechFWGenerator: mandatory donor IP override failed on CONFIG.Vendor_ID",
    ),
    (
        "donor_ip_override",
        "PCILeechFWGenerator: mandatory donor IP read-back mismatch on "
        "CONFIG.Device_ID",
    ),
    ("requester", "Requester capability readback disagrees with donor"),
    ("requester", "Unqualified requester Vivado version"),
    (
        "ip_import",
        "Failed to import IP pcie_7x_0 without modifying staged inputs: bad IP",
    ),
    ("other", "Missing staged IP memory: /tmp/config.coe"),
]


@pytest.fixture(params=GATE_LOGS, ids=[gate for gate, _ in GATE_LOGS])
def gate_log(request, tmp_path):
    """Create a batch log fixture for one gate family."""
    gate, message = request.param
    log = tmp_path / "vivado_build.log"
    log.write_text(
        f'Command: route_design\n# error "{message}"\n{message}\n'
        f'    while executing\n"error \\"{message}\\""\n'
        '    (file "build_all.tcl" line 123)\n'
    )
    return log, gate, message


def _diagnostics(log, build_dir=None, *, timed_out=False):
    return build_vivado_diagnostics(
        VivadoRunResult(
            -1 if timed_out else 1,
            *VivadoErrorParser().parse_log_file(log),
            timed_out=timed_out,
        ),
        log.parent,
        build_dir=build_dir or log.parent,
        board=BOARD,
        part=PART,
        jobs=12,
    )


def test_gate_log(gate_log):
    """Count the expanded Tcl error once and classify its gate."""
    log, gate, message = gate_log
    diagnostics = _diagnostics(log)
    assert diagnostics.gate == gate
    assert diagnostics.last_step == "gate"
    assert diagnostics.gate_message == message
    assert diagnostics.error_count == 1
    assert diagnostics.failure_message().startswith(
        f"Vivado build failed (rc=1): {gate} gate: {scrub_message(message)}"
    )


def test_extracts_reports_from_staged_build_and_counts_messages(tmp_path):
    """Read nested build reports and count messages by severity and ID."""
    log = tmp_path / "vivado_build.log"
    log.write_text(
        "Command: synth_design\n"
        "WARNING: [Synth 8-439] Heads up\n"
        "INFO: [Vivado 12-1] Started\n"
        "ERROR: [Synth 8-439] Missing port [/tmp/source.sv:5]\n"
        "Command: route_design -directive Explore\n"
        "CRITICAL WARNING: [DRC NSTD-1] Unspecified I/O standard\n"
        "ERROR: [DRC NSTD-1] Unspecified I/O standard\n"
    )
    build_dir = tmp_path / BOARD
    reports = build_dir / "reports"
    reports.mkdir(parents=True)
    (reports / "timing_summary.rpt").write_text(
        "    WNS(ns)      TNS(ns)  TNS Failing Endpoints  TNS Total Endpoints\n"
        "    -------      -------  ---------------------  -------------------\n"
        "     -0.316       -5.0                        7                  900\n"
    )
    run_dir = build_dir / "vivado_project" / f"pcileech_{BOARD}.runs" / "impl_1"
    run_dir.mkdir(parents=True)
    (run_dir / "top_utilization_placed.rpt").write_text(
        "| Site Type | Used | Fixed | Prohibited | Available | Util% |\n"
        "| Slice LUTs* | 95 | 0 | 0 | 100 | 95.0 |\n"
        "| Slice Registers | 3 | 0 | 0 | 100 | 3.0 |\n"
        "| Block RAM Tile | 1.5 | 0 | 0 | 10 | 15.0 |\n"
        "| DSPs | 0 | 0 | 0 | 100 | 0.0 |\n"
    )
    diagnostics = _diagnostics(log, build_dir)
    assert diagnostics.last_step == "route_design"
    assert diagnostics.gate is None
    assert diagnostics.part == PART
    assert diagnostics.jobs == 12
    assert diagnostics.timing == {
        "wns_ns": -0.316,
        "tns_ns": -5.0,
        "failing_endpoints": 7,
    }
    assert diagnostics.utilization == {
        "lut_pct": 95.0,
        "ff_pct": 3.0,
        "bram_pct": 15.0,
        "dsp_pct": 0.0,
    }
    assert diagnostics.message_ids == {"Synth 8-439": 1, "DRC NSTD-1": 2}
    assert [error.id for error in diagnostics.errors] == [
        "Synth 8-439",
        "DRC NSTD-1",
    ]
    assert diagnostics.error_count == 2
    assert diagnostics.warning_count == diagnostics.critical_warning_count == 1


def test_missing_and_invalid_reports(tmp_path):
    """Keep an incomplete timeout result when report metrics are unavailable."""
    log = tmp_path / "vivado_build.log"
    reports = tmp_path / "reports"
    reports.mkdir()
    (reports / "timing_summary.rpt").write_text(
        "WNS(ns) TNS(ns) TNS Failing Endpoints\n"
        "------  -----  ---------------------\nNaN 0 0\n"
    )
    diagnostics = _diagnostics(log, timed_out=True)
    assert diagnostics.last_step == "unknown"
    assert diagnostics.timing is None
    assert diagnostics.utilization is None
    assert diagnostics.failure_message().startswith("Vivado build timed out (rc=-1)")


def test_timeout_kills_process_with_stdout_open(tmp_path, capsys):
    """Enforce the timeout while the child holds its output stream open."""
    executable = tmp_path / "fake-vivado"
    executable.write_text(
        f"#!{sys.executable}\n"
        "import time\n"
        "print('ERROR: [Synth 8-439] Flow stopped', flush=True)\n"
        "time.sleep(20)\n"
    )
    executable.chmod(0o755)
    result = run_vivado_with_error_reporting(
        tmp_path / "build_all.tcl",
        tmp_path,
        str(executable),
        vivado_timeout=1,
    )
    assert result.timed_out and result.exit_code == -1
    assert result.errors[0].message_id == "Synth 8-439"
    report = (tmp_path / "error_report.txt").read_text()
    assert "VIVADO BUILD ERROR REPORT" in report
    assert "Flow stopped" in report
    assert "\x1b" not in report
    assert "VIVADO BUILD ERROR REPORT" in capsys.readouterr().out


def test_uses_current_child_log_and_ignores_stale_reports(tmp_path):
    """Use the synthesis error and reject timing from a previous run."""
    import os
    from dataclasses import replace

    from pcileechfwgenerator.vivado_handling.vivado_error_reporter import (
        _filesystem_now_ns,
    )

    log = tmp_path / "vivado_build.log"
    build_dir = tmp_path / BOARD
    reports = build_dir / "reports"
    reports.mkdir(parents=True)
    (reports / "timing_summary.rpt").write_text(
        "WNS(ns) TNS(ns) TNS Failing Endpoints\n------  -----  ---------------------\n"
        "1 0 0\n"
    )
    # A report from an earlier run is clearly older than this run's start.
    os.utime(reports / "timing_summary.rpt", ns=(0, 1_000_000_000))
    started = _filesystem_now_ns(tmp_path)
    run_dir = build_dir / "vivado_project" / f"pcileech_{BOARD}.runs" / "synth_1"
    run_dir.mkdir(parents=True)
    (run_dir / "runme.log").write_text(
        "Command: synth_design -top top\nERROR: [Synth 8-439] Missing module\n"
    )
    log.write_text("Synthesis failed\n")
    result = VivadoRunResult(1, *VivadoErrorParser().parse_log_file(log))
    diagnostics = build_vivado_diagnostics(
        replace(result, started_at_ns=started),
        tmp_path,
        build_dir=build_dir,
        board=BOARD,
        part=PART,
        jobs=4,
    )
    assert diagnostics.timing is None
    assert diagnostics.gate is None
    assert diagnostics.last_step == "synth_design"
    assert diagnostics.message_ids == {"Synth 8-439": 1}
    assert diagnostics.failure_message().endswith("first: [Synth 8-439] Missing module")


def test_monitor_failure_does_not_claim_a_vivado_step(tmp_path):
    """Keep parsed errors without attributing an incomplete log to a step."""
    log = tmp_path / "vivado_build.log"
    log.write_text("Command: route_design\nBoard CDC disposition check failed\n")
    result = VivadoRunResult(
        -1, *VivadoErrorParser().parse_log_file(log), monitor_failed=True
    )
    diagnostics = build_vivado_diagnostics(
        result, tmp_path, build_dir=tmp_path, board=BOARD, part=PART, jobs=4
    )
    assert diagnostics.last_step == "unknown"
    assert diagnostics.gate is diagnostics.gate_message is None
    assert diagnostics.error_count == 1


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (
            "PCILeechFWGenerator: mandatory donor IP read-back mismatch on "
            "CONFIG.Vendor_ID (expected 10DE, got FACE)",
            "donor_ip_override gate: PCILeechFWGenerator: mandatory donor IP "
            "read-back mismatch on <value>",
        ),
        (
            "ERROR: [Synth 8-12345] Value '058000' at /tmp/private.xci",
            "first: [Synth 8-12345] Value '<value>' at <path>",
        ),
    ],
)
def test_failure_message_scrubs_donor_values(tmp_path, line, expected):
    """Keep raw text in local diagnostics while scrubbing exception text."""
    log = tmp_path / "vivado_build.log"
    log.write_text(line)
    diagnostics = _diagnostics(log)
    assert diagnostics.failure_message().endswith(expected)
    assert diagnostics.errors[0].message in line


CDC_REPORT = """CDC Report

ID      Severity  Count  Description
------  --------  -----  -------------------------------------------------------
CDC-1   Critical   2411  1-bit unknown CDC circuitry
CDC-3   Info         18  1-bit synchronized with ASYNC_REG property
CDC-10  Critical     87  Combinational logic detected before a synchronizer

Source Clock: net_clk
Destination Clock: userclk1
CDC Type: No Common Primary Clock

Row  ID      Severity  Description                    Depth  Exception   Source (From)  Destination (To)
---  ------  --------  -----------------------------  -----  ----------  -------------  ----------------
  1  CDC-10  Critical  Combinational logic detected       2  False Path  a_reg/C        b_reg/D

Source Clock: userclk1
Destination Clock: net_clk
CDC Type: No Common Primary Clock

Row  ID      Severity  Description                    Depth  Exception   Source (From)  Destination (To)
---  ------  --------  -----------------------------  -----  ----------  -------------  ----------------
  1  CDC-3   Info      1-bit synchronized                 2              c_reg/C        d_reg/D
  2  CDC-1   Critical  1-bit unknown CDC circuitry        0              secret_reg/C   e_reg/D
"""


def test_cdc_report_keeps_rules_and_clocks_not_cells(tmp_path):
    """Critical rules and their clock pairs; unexcepted pairs first, no cells."""
    from pcileechfwgenerator.vivado_handling.vivado_diagnostics import _cdc_report

    path = tmp_path / "cdc.rpt"
    path.write_text(CDC_REPORT)
    report = _cdc_report(path, None)
    assert report == {
        "rules": {"CDC-1": 2411, "CDC-10": 87},
        "clock_pairs": [
            {
                "from": "userclk1",
                "to": "net_clk",
                "rules": ["CDC-1"],
                "excepted": False,
            },
            {
                "from": "net_clk",
                "to": "userclk1",
                "rules": ["CDC-10"],
                "excepted": True,
            },
        ],
    }
    assert "secret_reg" not in str(report)


def test_cdc_report_absent_or_clean(tmp_path):
    """No report, or no critical rows, gives None."""
    from pcileechfwgenerator.vivado_handling.vivado_diagnostics import _cdc_report

    assert _cdc_report(tmp_path / "missing.rpt", None) is None
    clean = tmp_path / "cdc.rpt"
    clean.write_text("CDC-3   Info         18  1-bit synchronized\n")
    assert _cdc_report(clean, None) is None


def test_timing_report_keeps_slack_per_clock():
    """Setup, hold and pulse-width slack per clock; blank checks are None."""
    from pathlib import Path

    from pcileechfwgenerator.vivado_handling.vivado_diagnostics import _timing_report

    path = Path(__file__).parent / "data" / "timing_summary_clocks.rpt"
    assert _timing_report(path, None) == {
        "wns_ns": 0.316,
        "tns_ns": 0.0,
        "failing_endpoints": 0,
        "clocks": [
            {"clock": "net_ft601_clk", "wns_ns": None, "whs_ns": None, "wpws_ns": 3.0},
            {"clock": "clk_125mhz", "wns_ns": 3.483, "whs_ns": 0.083, "wpws_ns": 0.036},
            {"clock": "userclk1", "wns_ns": 1.64, "whs_ns": 0.017, "wpws_ns": 0.547},
        ],
    }


def test_timing_report_without_clock_table(tmp_path):
    """Older or truncated reports still give the design summary."""
    from pathlib import Path

    from pcileechfwgenerator.vivado_handling.vivado_diagnostics import _timing_report

    text = (Path(__file__).parent / "data" / "timing_summary_clocks.rpt").read_text()
    path = tmp_path / "timing_summary.rpt"
    path.write_text(text.split("| Intra Clock Table")[0])
    assert "clocks" not in _timing_report(path, None)


def test_timing_report_reads_wns_next_to_the_longest_clock_name(tmp_path):
    """A clock name filling its column must not bleed into the WNS value."""
    from pathlib import Path

    from pcileechfwgenerator.vivado_handling.vivado_diagnostics import _timing_report

    lines = (
        (Path(__file__).parent / "data" / "timing_summary_clocks.rpt")
        .read_text()
        .splitlines()
    )
    header = next(line for line in lines if line.startswith("Clock "))
    column = header.index("WNS(ns)")
    lines = [
        "c" * (column - 1) + " " + line[column:] if "userclk1" in line else line
        for line in lines
    ]
    path = tmp_path / "timing_summary.rpt"
    path.write_text("\n".join(lines) + "\n")
    assert _timing_report(path, None)["clocks"][-1] == {
        "clock": "c" * (column - 1),
        "wns_ns": 1.64,
        "whs_ns": 0.017,
        "wpws_ns": 0.547,
    }


def _run_script(tmp_path, body, stdout=None):
    """Run a stand-in Vivado and summarize it the way the build does."""
    vivado = tmp_path / "vivado"
    vivado.write_text(f"#!/bin/sh\n{body}\n")
    vivado.chmod(0o755)
    with contextlib.redirect_stdout(stdout or io.StringIO()):
        result = run_vivado_with_error_reporting(
            tmp_path / "build_all.tcl", tmp_path, str(vivado)
        )
    diagnostics = build_vivado_diagnostics(
        result, tmp_path, build_dir=tmp_path, board=BOARD, part=PART, jobs=4
    )
    return result, diagnostics.failure_message()


@pytest.mark.parametrize("name", ["HUP", "KILL"])
def test_killed_vivado_names_the_signal(tmp_path, name):
    """SIGHUP's -1 must not be mistaken for a monitor failure."""
    result, message = _run_script(tmp_path, f"echo hi; kill -{name} $$")
    assert not result.monitor_failed
    assert f"killed by SIG{name}" in message


def test_monitor_failure_names_its_cause(tmp_path):
    """Say why the run was stopped, without the text that was being echoed."""

    class ClosedStdout(io.StringIO):
        def write(self, text):
            raise BrokenPipeError(32, "Broken pipe", "/home/user/private")

    result, message = _run_script(tmp_path, "echo hi; sleep 5", ClosedStdout())
    assert result.monitor_failed
    assert "BrokenPipeError: Broken pipe" in message
    assert "private" not in message


def test_ordinary_failure_message_is_unchanged(tmp_path):
    _, message = _run_script(tmp_path, "exit 1")
    assert message == "Vivado build failed (rc=1) at unknown: 0 errors"


@pytest.mark.parametrize("name", ["HUP", "KILL", "SEGV"])
def test_vivado_killed_under_its_wrapper_names_the_signal(tmp_path, name):
    """bin/vivado is a shell script that returns 128+N when its child is killed."""
    result, message = _run_script(tmp_path, f"sh -c 'kill -{name} $$'\nexit $?")
    assert result.exit_code > 128
    assert f"killed by SIG{name}" in message


def test_exit_code_that_maps_to_no_signal_is_not_explained(tmp_path):
    _, message = _run_script(tmp_path, "exit 255")
    assert message == "Vivado build failed (rc=255) at unknown: 0 errors"
