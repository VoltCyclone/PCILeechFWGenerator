"""Tcl-level checks of the near-critical net replication hook."""

import shutil
import subprocess

import pytest

from pcileechfwgenerator.vivado_handling.timing_hooks import (
    REPLICATE_NEAR_CRITICAL_NETS_TCL,
)

# A fake netlist: each net has a fanout and a single driver cell, each cell a
# primitive group and flags; two clocks with one path each.
HARNESS = r"""
set ::nets {
    deep_lut      {fanout 113 driver lut_a}
    small_lut     {fanout 4   driver lut_b}
    sync_ff       {fanout 40  driver sync_reg}
    kept_lut      {fanout 60  driver lut_dt}
    debug_net     {fanout 60  driver lut_c  debug 1}
    clock_net     {fanout 900 driver bufg}
    relaxed_lut   {fanout 80  driver lut_d}
    to_sync       {fanout 30  driver lut_e  load async}
    to_clock      {fanout 30  driver lut_e  load clock}
    to_clear      {fanout 30  driver lut_e  load clr}
    power_net     {fanout 30  driver lut_e  type POWER}
}
set ::cells {
    lut_a    {group LUT}
    lut_b    {group LUT}
    sync_reg {group FLOP_LATCH async 1}
    lut_dt   {group LUT dont_touch 1}
    lut_c    {group LUT}
    bufg     {group CLK}
    lut_d    {group LUT}
    lut_e    {group LUT}
}
set ::paths {
    tight   {clock userclk1 slack 1.64 requirement 16 nets {deep_lut small_lut sync_ff kept_lut debug_net clock_net to_sync to_clock to_clear power_net}}
    relaxed {clock net_clk  slack 9.0  requirement 10 nets {relaxed_lut}}
}
proc field {dict key {default 0}} {expr {[dict exists $dict $key] ? [dict get $dict $key] : $default}}
proc get_clocks {args} {return {userclk1 net_clk}}
proc get_timing_paths {args} {
    set group [lindex $args [expr {[lsearch $args -group] + 1}]]
    set out {}
    dict for {name path} $::paths {if {[dict get $path clock] eq $group} {lappend out $name}}
    return $out
}
proc get_nets {args} {
    if {[lsearch $args -of_objects] >= 0} {return [dict get $::paths [lindex $args end] nets]}
    return [lindex $args end]
}
proc net_of {object} {lindex [split $object /] 0}
proc get_pins {args} {
    set filter [lindex $args end]
    set of [lsearch $args -of_objects]
    if {$of >= 0} {
        set net [lindex $args [expr {$of + 1}]]
        return [expr {[string match *OUT* $filter] ? "$net/driver" : "$net/loads"}]
    }
    # Load pins filtered for clock, PRE and CLR pins.
    set net [net_of [lindex $args end-2]]
    return [expr {[field [dict get $::nets $net] load ""] in {clock clr} ? "$net/bad" : ""}]
}
proc get_cells {args} {
    set net [net_of [lindex $args [expr {[lsearch $args -of_objects] + 1}]]]
    if {[lsearch $args -filter] >= 0} {
        return [expr {[field [dict get $::nets $net] load ""] eq "async" ? "$net/sync" : ""}]
    }
    return [dict get $::nets $net driver]
}
proc get_property {args} {
    set name [lindex $args end-1]; set object [lindex $args end]
    switch -- $name {
        NAME {return $object}
        TYPE {return [field [dict get $::nets $object] type SIGNAL]}
        SLACK {return [dict get $::paths $object slack]}
        REQUIREMENT {return [dict get $::paths $object requirement]}
        FLAT_PIN_COUNT {return [dict get $::nets $object fanout]}
        MARK_DEBUG {return [field [dict get $::nets $object] debug]}
        PRIMITIVE_GROUP {return [dict get $::cells $object group]}
        ASYNC_REG {return [field [dict get $::cells $object] async]}
        DONT_TOUCH {
            if {[dict exists $::cells $object]} {return [field [dict get $::cells $object] dont_touch]}
            return 0
        }
    }
}
proc phys_opt_design {args} {
    if {$::fail} {error "replication not supported here"}
    puts "REPLICATED [lsort [lindex $args end]]"
}
"""


def _run(tmp_path, fail=False):
    tcl = shutil.which("tclsh")
    if not tcl:
        pytest.skip("Tcl interpreter required")
    script = tmp_path / "hook.tcl"
    script.write_text(
        f"set ::fail {int(fail)}\n" + HARNESS + REPLICATE_NEAR_CRITICAL_NETS_TCL
    )
    return subprocess.run([tcl, str(script)], capture_output=True, text=True)


def test_replicates_only_safe_medium_fanout_nets_on_near_critical_paths(tmp_path):
    """Synchronizers, DONT_TOUCH, MARK_DEBUG, clocks and small nets are left alone."""
    result = _run(tmp_path)
    assert result.returncode == 0, result.stderr
    assert "replicating 1 near-critical nets" in result.stdout
    assert "REPLICATED deep_lut" in result.stdout


def test_replication_failure_only_warns(tmp_path):
    """The build continues when phys_opt refuses the replication."""
    result = _run(tmp_path, fail=True)
    assert result.returncode == 0, result.stderr
    assert "WARNING: pcileech: near-critical net replication skipped" in result.stdout


def test_hook_leaves_run_script_globals_alone(tmp_path):
    """The hook runs in the impl run's interpreter: no global may change."""
    tcl = shutil.which("tclsh")
    if not tcl:
        pytest.skip("Tcl interpreter required")
    script = tmp_path / "hook.tcl"
    script.write_text(
        "set ::fail 0\n"
        + HARNESS
        + "set before [lsort [info globals]]\n"
        + "set ::nets_before $::nets\n"
        + REPLICATE_NEAR_CRITICAL_NETS_TCL
        + "\nset after [lsort [info globals]]\n"
        + 'if {$before ne [lsearch -all -inline -not [lsearch -all -inline -not $after before] nets_before]} {puts "LEAK [list $before] [list $after]"; exit 1}\n'
        + 'if {$::nets ne $::nets_before} {puts "CLOBBERED"; exit 1}\n'
    )
    result = subprocess.run([tcl, str(script)], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
