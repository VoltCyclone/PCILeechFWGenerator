"""Exercise upgrade preservation and ignored-property detection in Tcl."""

import shutil
import subprocess
from pathlib import Path

import pytest
from pcileechfwgenerator.vivado_handling.ip_build_contract import (
    CAPTURE_PCIE_CONTRACT_TCL,
    RESTORE_PCIE_CONTRACT_TCL,
    VERIFY_PCIE_CONTRACT_TCL,
)


@pytest.mark.parametrize(
    "ignored", ["", "CONFIG.en_ext_clk", "CONFIG.PCI_CFG_Space", "CONFIG.cfg_fc_if"]
)
def test_upgrade_preserves_board_wiring_or_fails(tmp_path, ignored):
    tcl = shutil.which("tclsh")
    if not tcl:
        pytest.skip("Tcl interpreter required")
    harness = r"""
set values [dict create]
foreach key {mode_selection en_ext_clk shared_logic_in_core cfg_fc_if Interface_Width User_Clk_Freq Ref_Clk_Freq Maximum_Link_Width Link_Speed PCI_CFG_Space EXT_PCI_CFG_Space PCI_CFG_Space_Addr EXT_PCI_CFG_Space_Addr} {
 dict set values CONFIG.$key original
}
proc get_ips {args} {return pcie_7x_0}
proc list_property {ip} {return [dict keys $::values]}
proc get_property {key ip} {
 if {$key eq "IS_LOCKED"} {return 1}
 if {$key eq "UPGRADE_VERSIONS"} {return new_version}
 return [dict get $::values $key]
}
proc upgrade_ip {ip} {dict for {k v} $::values {dict set ::values $k changed}}
proc set_property {flag data ip} {
 dict for {k v} $data {if {$k ne $::ignored} {dict set ::values $k $v}}
}
proc report_ip_status {args} {}
"""
    script = tmp_path / "contract.tcl"
    script.write_text(
        f"set ignored {{{ignored}}}\n"
        + harness
        + "\nif {[catch {\n"
        + CAPTURE_PCIE_CONTRACT_TCL
        + RESTORE_PCIE_CONTRACT_TCL
        + VERIFY_PCIE_CONTRACT_TCL
        + "\n} why]} {puts stderr $why; exit 1}\n"
    )
    result = subprocess.run([tcl, str(script)], capture_output=True, text=True)
    assert (result.returncode == 0) is (not ignored), result.stderr
    if ignored:
        assert ignored in result.stderr


_BOARDS = Path(__file__).resolve().parents[1] / "lib" / "voltcyclone-fpga"


def test_detects_cfg_err_connections(tmp_path):
    """Only live HDL port connections count, not comments or other files."""
    from pcileechfwgenerator.vivado_handling.ip_build_contract import (
        hdl_connects_err_reporting,
    )

    tied = tmp_path / "tied.sv"
    tied.write_text(".cfg_err_ecrc               ( 1'b0 ),  // <-\n")
    commented = tmp_path / "commented.sv"
    commented.write_text("//.cfg_err_ecrc ( 1'b0 ),\n// uses .cfg_err_ur ( x )\n")
    split = tmp_path / "split.sv"
    split.write_text(".cfg_err_ur\n    ( 1'b0 ),\n")
    blocked = tmp_path / "blocked.sv"
    blocked.write_text("/* old wiring:\n  .cfg_err_ecrc ( 1'b0 ),\n*/\n")
    other = tmp_path / "notes.txt"
    other.write_text(".cfg_err_ecrc ( 1'b0 )\n")

    assert hdl_connects_err_reporting([tied])
    assert hdl_connects_err_reporting([split])
    assert not hdl_connects_err_reporting([commented, blocked, other])


@pytest.mark.skipif(
    not (_BOARDS / "CaptainDMA").is_dir(), reason="board submodule not checked out"
)
def test_only_hardened_captaindma_wrappers_need_err_reporting():
    """The real board wrappers: the 100T and its 75T copy tie cfg_err_*."""
    from pcileechfwgenerator.vivado_handling.ip_build_contract import (
        hdl_connects_err_reporting,
    )

    for board in ("100t484-1", "75t484_x1"):
        assert hdl_connects_err_reporting(
            (_BOARDS / "CaptainDMA" / board / "src").glob("*.sv")
        )
    assert not hdl_connects_err_reporting(
        (_BOARDS / "CaptainDMA" / "35t484_x1" / "src").glob("*.sv")
    )


@pytest.mark.parametrize("ignored", ["", "CONFIG.err_reporting_if"])
def test_err_reporting_requirement_survives_upgrade_or_fails(tmp_path, ignored):
    """A stored false is restored to true, or the build fails naming it."""
    from pcileechfwgenerator.vivado_handling.ip_build_contract import (
        REQUIRE_ERR_REPORTING_IF_TCL,
    )

    tcl = shutil.which("tclsh")
    if not tcl:
        pytest.skip("Tcl interpreter required")
    # The board XCI stores err_reporting_if=false, as CaptainDMA 100T did.
    harness = r"""
set values [dict create CONFIG.err_reporting_if false]
foreach key {mode_selection en_ext_clk shared_logic_in_core cfg_fc_if Interface_Width User_Clk_Freq Ref_Clk_Freq Maximum_Link_Width Link_Speed PCI_CFG_Space EXT_PCI_CFG_Space PCI_CFG_Space_Addr EXT_PCI_CFG_Space_Addr} {
 dict set values CONFIG.$key original
}
proc get_ips {args} {return pcie_7x_0}
proc list_property {ip} {return [dict keys $::values]}
proc get_property {key ip} {
 if {$key eq "IS_LOCKED"} {return 0}
 if {$key eq "UPGRADE_VERSIONS"} {return ""}
 return [dict get $::values $key]
}
proc set_property {flag data ip} {
 dict for {k v} $data {if {$k ne $::ignored} {dict set ::values $k $v}}
}
proc report_ip_status {args} {}
"""
    script = tmp_path / "contract.tcl"
    script.write_text(
        f"set ignored {{{ignored}}}\n"
        + harness
        + "\nif {[catch {\n"
        + CAPTURE_PCIE_CONTRACT_TCL
        + REQUIRE_ERR_REPORTING_IF_TCL
        + RESTORE_PCIE_CONTRACT_TCL
        + VERIFY_PCIE_CONTRACT_TCL
        + "\n} why]} {puts stderr $why; exit 1}\n"
        + "puts [dict get $values CONFIG.err_reporting_if]\n"
    )
    result = subprocess.run([tcl, str(script)], capture_output=True, text=True)
    if ignored:
        assert result.returncode == 1
        assert "CONFIG.err_reporting_if expected=true" in result.stderr
    else:
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip().endswith("true")
