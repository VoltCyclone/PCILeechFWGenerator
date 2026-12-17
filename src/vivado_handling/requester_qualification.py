"""Fail-closed source and live-target binding of startup-controller evidence."""

import hashlib
import json
import re
from pathlib import Path
from typing import Iterable, Optional, Tuple

from ..device_clone import requester_tracking as models

MIN_STARTUP_VIVADO = models.MIN_STARTUP_VIVADO
MIN_STARTUP_PCIE_7X_REVISION = models.MIN_STARTUP_PCIE_7X_REVISION
_MIN_STARTUP_VIVADO_PARTS = tuple(int(p) for p in MIN_STARTUP_VIVADO.split("."))
_VERSION_RE = re.compile(r"[0-9]+(?:\.[0-9]+)+")


def parse_vivado_version(text: object) -> Optional[Tuple[int, ...]]:
    """Return a Vivado version like 2026.1 or 2026.1.1 as ints, else None."""
    if not isinstance(text, str):
        return None
    text = text.strip().lstrip("v")
    if not _VERSION_RE.fullmatch(text):
        return None
    return tuple(int(part) for part in text.split("."))


def startup_vivado_version_error(version: object) -> Optional[str]:
    """Return the guard message for a known Vivado older than 2026.1.

    An unknown or unparseable version returns None: the Tcl guard inside
    Vivado is authoritative and fails closed on it.
    """
    parsed = parse_vivado_version(version)
    if parsed is None or parsed >= _MIN_STARTUP_VIVADO_PARTS:
        return None
    return unqualified_vivado_message(str(version).strip())


def unqualified_vivado_message(version: str) -> str:
    """Return the message shared by the Python preflight and the Tcl guard."""
    return (
        f"Unqualified requester Vivado version {version}: this donor's "
        "completion-timeout capability needs the startup controller qualified "
        f"on Vivado {MIN_STARTUP_VIVADO} or newer. Build with Vivado "
        f"{MIN_STARTUP_VIVADO} or newer."
    )


def startup_vivado_version_check_tcl() -> str:
    """Return Tcl that refuses a Vivado older than 2026.1, or an unparseable one.

    The startup guard runs it beside the live-IP checks, and build_all.tcl
    runs it before project creation, so an older Vivado stops before project
    and IP setup can fail on it first.
    """
    # The DRP startup controller was qualified against the pcie_7x core that
    # Vivado 2026.1 generates. Newer releases are allowed; older ones and
    # unparseable version strings are refused. Say which version to install.
    return (
        "set _startup_vivado [version -short]\n"
        "if {![regexp {^[0-9]+(\\.[0-9]+)+$} $_startup_vivado] || "
        f"[package vcompare $_startup_vivado {MIN_STARTUP_VIVADO}] < 0}} "
        f'{{error "{unqualified_vivado_message("$_startup_vivado")}"}}\n'
    )


def qualify_staged_startup(
    staging_dir: Path, *, sources: Iterable[str], board: Optional[str]
) -> Optional[models.RequesterStartupQualification]:
    """Select shipped qualification only for its authoritative source inventory."""
    pinned = models.QUALIFIED_STARTUP_SOURCES.get(board or "")
    if pinned is None:
        return None
    inventory = set(sources)
    if not {"pcileech_req_gate.sv", *pinned} <= inventory:
        return None
    for name, expected in pinned.items():
        source = Path(staging_dir) / "src" / name
        if (
            not source.is_file()
            or hashlib.sha256(source.read_bytes()).hexdigest() != expected
        ):
            return None
    return models.startup_qualification_for(board or "")


def startup_qualification_guard_tcl(
    qualification: models.RequesterStartupQualification,
    *,
    ip_variable: str,
    root_expression: str = "[file normalize [file dirname [info script]]]",
) -> str:
    """Validate the actual selected HDL and exact live model-qualified target.

    Python is already required by portable build preflight. Only standard-library
    hashing is executed here; no model run or owner-side artifact is required.
    """
    qualification = models.RequesterStartupQualification.model_validate(
        qualification.model_dump()
    )
    target = models.STARTUP_TARGETS[qualification.board]
    expected = json.dumps(qualification.source_sha256, sort_keys=True)
    checker = (
        "import hashlib,json,pathlib,sys; "
        "root=pathlib.Path(sys.argv[1]); expected=json.loads(sys.argv[2]); "
        "bad=[n for n,h in expected.items() "
        "if hashlib.sha256((root/'src'/n).read_bytes()).hexdigest()!=h]; "
        "sys.exit('Unqualified requester startup source hash: '"
        "+','.join(bad) if bad else 0)"
    )
    return (
        f"set _startup_ip {ip_variable}\n"
        + startup_vivado_version_check_tcl()
        + 'if {[get_property IPDEF $_startup_ip] ne "xilinx.com:ip:pcie_7x:3.3"} '
        '{error "Unqualified requester IP version"}\n'
        # pcie_7x has been 3.3 since 2016.2, so the IPDEF alone says little.
        # The core revision is what changes between releases (2026.1: Rev 27).
        "set _startup_rev [get_property CORE_REVISION $_startup_ip]\n"
        "if {![string is integer -strict $_startup_rev] || "
        f"$_startup_rev < {MIN_STARTUP_PCIE_7X_REVISION}}} "
        '{error "Unqualified requester IP version: pcie_7x core revision '
        f"$_startup_rev, need {MIN_STARTUP_PCIE_7X_REVISION} or newer "
        f'(Vivado {MIN_STARTUP_VIVADO} or newer)"}}\n'
        f'if {{[get_property PART [current_project]] ne "{target["part"]}"}} '
        '{error "Unqualified requester FPGA part"}\n'
        "if {[get_property top [get_filesets sources_1]] "
        f'ne "{target["top"]}"}} {{error "Unqualified requester selected top"}}\n'
        "foreach {key expected} {\n"
        "    Link_Speed 2.5_GT/s Maximum_Link_Width X1 Interface_Width 64_bit\n"
        "    Device_Port_Type PCI_Express_Endpoint_device\n"
        "    Cpl_Timeout_Range Ranges_A,_B,_C_&_D\n"
        "} {\n"
        "    if {![string equal -nocase [get_property CONFIG.$key $_startup_ip] "
        "$expected]} {\n"
        '        error "Unqualified requester target CONFIG.$key"\n'
        "    }\n"
        "}\n"
        "set _startup_clock [get_property CONFIG.User_Clk_Freq $_startup_ip]\n"
        "if {![string is double -strict $_startup_clock] "
        '|| $_startup_clock != 62.5} {error "Unqualified requester user clock"}\n'
        "foreach key {Extended_Tag_Field RECRC_Check RECRC_Check_Trim} {\n"
        "    set value [string tolower [string trim "
        "[get_property CONFIG.$key $_startup_ip]]]\n"
        '    if {$value ni {false 0}} {error "Unqualified requester CONFIG.$key"}\n'
        "}\n"
        # AER on and off are both proven (2026-11-12 and 2026-11-19 campaigns):
        # the DRP word at 0x019 and the controller result are identical. The
        # donor override now always writes AER_Enabled false (RAM-130) and
        # reads it back before this guard runs, so only "off" reaches here.
        "set value [string tolower [string trim "
        "[get_property CONFIG.AER_Enabled $_startup_ip]]]\n"
        'if {$value ni {false 0 true 1}} {error "Unqualified requester CONFIG.AER_Enabled"}\n'
        f"set _startup_root {root_expression}\n"
        f"foreach name {{{' '.join(sorted(qualification.source_sha256))}}} {{\n"
        "    set path [file normalize [file join $_startup_root src $name]]\n"
        "    set selected [get_files -quiet $path]\n"
        "    if {[llength $selected] != 1 || "
        "[file normalize [get_property NAME $selected]] ne $path} {\n"
        '        error "Qualified requester source is not selected: $name"\n'
        "    }\n"
        "}\n"
        f"exec python3 -c {{{checker}}} $_startup_root {{{expected}}}\n"
    )
