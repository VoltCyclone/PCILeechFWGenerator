"""Keep the board's PCIe interface stable when Vivado upgrades an IP."""

import re
from pathlib import Path
from typing import Iterable

# A named connection to one of the core's error-reporting ports, e.g.
# `.cfg_err_ecrc ( 1'b0 )`. pcie_7x only has those ports while
# CONFIG.err_reporting_if is true.
_ERR_REPORTING_PORT = re.compile(r"\.\s*cfg_err_\w+\s*\(")
_COMMENTS = re.compile(r"/\*.*?\*/|//[^\n]*", re.S)

# Added to the captured contract when the board's HDL connects cfg_err_*.
# RESTORE then sets it after any upgrade and VERIFY checks it after the donor
# override, so a board XCI that stores false (or a Vivado that keeps that
# stored value) fails with a named property instead of 19x Synth 8-11365.
REQUIRE_ERR_REPORTING_IF_TCL = (
    'puts "Board HDL connects cfg_err_*: requiring the PCIe error-reporting '
    'interface"\n'
    "dict set board_pcie_contract CONFIG.err_reporting_if true\n"
)


def hdl_connects_err_reporting(sources: Iterable[Path]) -> bool:
    """Return True if any board source connects a pcie_7x ``cfg_err_*`` port."""
    for path in sources:
        if Path(path).suffix.lower() not in (".sv", ".v", ".svh", ".vh"):
            continue
        text = Path(path).read_text(errors="replace")
        if _ERR_REPORTING_PORT.search(_COMMENTS.sub(" ", text)):
            return True
    return False


# Capture before upgrade: the donor override owns identity/BAR/MSI-X, while
# these settings belong to the board wiring and must not reset to IP defaults.
CAPTURE_PCIE_CONTRACT_TCL = r"""
set board_pcie_ip [get_ips -quiet pcie_7x_0]
if {[llength $board_pcie_ip] != 1} {error "Expected exactly one board PCIe IP"}
set board_pcie_contract [dict create]
foreach key {
    mode_selection en_ext_clk shared_logic_in_core cfg_fc_if
    Interface_Width User_Clk_Freq Ref_Clk_Freq Maximum_Link_Width Link_Speed
    PCI_CFG_Space EXT_PCI_CFG_Space PCI_CFG_Space_Addr EXT_PCI_CFG_Space_Addr
} {
    set prop CONFIG.$key
    if {[lsearch -exact [list_property $board_pcie_ip] $prop] < 0} {
        error "Board PCIe contract property unavailable: $prop"
    }
    dict set board_pcie_contract $prop [get_property $prop $board_pcie_ip]
}
"""

RESTORE_PCIE_CONTRACT_TCL = r"""
# Do not force IS_LOCKED false or silently accept regeneration failures.
foreach ip [get_ips] {
    if {[get_property IS_LOCKED $ip] || [get_property UPGRADE_VERSIONS $ip] ne ""} {
        upgrade_ip $ip
    }
}
set board_pcie_ip [get_ips pcie_7x_0]
if {[catch {set_property -dict $board_pcie_contract $board_pcie_ip} contract_error]} {
    error "Cannot preserve the board PCIe interface on this FPGA part/tool: $contract_error"
}
"""

VERIFY_PCIE_CONTRACT_TCL = r"""
dict for {prop expected} $board_pcie_contract {
    set actual [get_property $prop [get_ips pcie_7x_0]]
    if {![string equal -nocase $actual $expected]} {
        error "Board PCIe contract changed: $prop expected=$expected actual=$actual"
    }
}
report_ip_status -file ip_status_final.txt
"""
