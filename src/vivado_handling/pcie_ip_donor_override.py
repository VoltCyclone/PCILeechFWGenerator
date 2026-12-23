"""Override Vivado PCIe IP CONFIG with donor IDs and capabilities (issue #593).

The board ships ``pcie_7x_0.xci`` with Xilinx default values (Vendor_ID=10EE,
Device_ID=0666, Class_Code_Base=02, MSIx_Enabled=false, AER_Enabled=false,
LINK_CAP_MAX_LINK_WIDTH=1, etc.). Without an override the host sees those
defaults during PCIe enumeration -- even when the cfgspace shadow has the
donor's real bytes -- because the hard PCIe block emits IP-baked values
during the window between LTSSM up and the first cfg-read.

This module emits a TCL fragment that ``set_property -dict`` the donor's
collected values onto the staged IP, then re-runs ``generate_target`` so the
change reaches the synthesizable HDL. The unified Stage 3 script
(``build_all.tcl``) verifies its hash against the Stage 2 manifest and sources
it. Board project scripts are not staged.

Coverage:

- closed end-to-end: Class_Code (A4), LinkCap (A7), MPS (A8),
  ARI (C3), Cpl_Timeout (D2), served BAR aperture (A5)
- DSN (C2): pcie_7x has no DSN value parameter. The hard DSN reports the
  board's cfg_dsn port, which ``cfg_dsn_patcher`` sets in the staged RTL. This
  module only turns the hard DSN off when ``dsn_policy`` says to.
- AER (C1) is never taken from the donor: the hard AER is always disabled
  and the donor's AER is served from the shadow extended space instead (see
  ``HARD_AER_DISABLED_LINE``).
- MSI-X (A6) is advertised only with a validated layout and generated subsystem.
- A5/C scope: the primary register BAR and optionally a separate MSI-X BAR are
  mirrored at their real donor indices, with exact independent apertures.
  Other slots are disabled. Additional register BARs and split table/PBA BARs
  remain outside the supported served set.
- not yet implemented: UltraScale+ IP property names. The emitter targets the
  Xilinx 7-series IP property schema only.

"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Optional, cast

from pcileechfwgenerator.device_clone.msix_layout import (
    MsixLayoutError,
    pcie_7x_unrepresentable,
)
from pcileechfwgenerator.device_clone.msix_subsystem import (
    MsixSubsystemPlan,
    plan_msix_subsystem,
)
from pcileechfwgenerator.device_clone.requester_tracking import RequesterTrackingPolicy
from pcileechfwgenerator.device_clone.served_bar import (
    ServedBar,
    served_bars_from_config,
)
from pcileechfwgenerator.log_config import get_logger
from pcileechfwgenerator.string_utils import log_warning_safe, safe_format
from pcileechfwgenerator.utils.validators import get_bar_size_validator

from .cfg_dsn_patcher import clone_dsn_for_donor
from .fifo_donor_patcher import DonorIDs, _coerce_int, donor_ids_from_template_context
from .requester_qualification import startup_qualification_guard_tcl

logger = get_logger(__name__)


class PcieIpOverrideError(RuntimeError):
    """Raised when the donor IP override cannot be produced for the build."""


class CplTimeoutRangeUnrepresentableError(ValueError):
    """The donor's completion-timeout range mask has no 7-series IP enum.

    Distinct from a malformed token: the donor value is genuine (or a reserved
    encoding the donor actually reports), but the core offers no setting that
    advertises it, so emitting any enum would misstate the donor.
    """


def _disable_sup_is_drp_qualified(
    extra: "DonorPCIeIPConfig | None",
    requester_policy: Optional[RequesterTrackingPolicy],
) -> bool:
    """Report whether a qualified DRP path makes Disable Supported=true honest.

    True when a reset-held DRP startup controller faithfully sets Disable
    Supported=true for this build (the qualified requester path). Only then is
    an advertised Disable Supported=true behaviorally honest, so only then does
    it stay a mandatory override rather than an unrepresentable fidelity gap.
    """
    return (
        requester_policy is not None
        and requester_policy.startup_qualification is not None
        and bool(requester_policy.cpl_timeout_disable_supported)
    )


def cpl_timeout_fidelity_gaps(
    extra: "DonorPCIeIPConfig | None",
    requester_policy: Optional[RequesterTrackingPolicy],
) -> "list[dict]":
    """Donor completion-timeout capabilities this board's IP cannot represent.

    Two DevCap2 bits can be unrepresentable on the 7-series pcie_7x hard IP:

    * Completion Timeout Ranges Supported = 0000b ("none") or a reserved
      encoding — the core has no ``Cpl_Timeout_Range`` enum for it, and no DRP
      mechanism writes the ranges field, so it is inherently unrepresentable.
    * Completion Timeout Disable Supported = true — the core ignores the CONFIG
      write (IP_Flow 19-3374); only the qualified reset-held DRP startup
      controller makes it true, and that is available for one board. Without it
      the bit is unrepresentable on this build.

    Each gap names the donor value, the value the host will actually read, and
    whether a faithful fix exists. These bits are advisory to the PCI core and
    not read by function-class drivers, so a gap is a clone-fingerprint
    difference, not a functional failure. Identity, BAR and MSI-X are never
    treated as fidelity gaps; they stay on the mandatory-abort path.
    """
    if extra is None:
        return []
    gaps: "list[dict]" = []
    if extra.cpl_timeout_ranges is not None:
        try:
            cpl_timeout_range_enum(extra.cpl_timeout_ranges)
        except CplTimeoutRangeUnrepresentableError as exc:
            gaps.append(
                {
                    "capability": "DevCap2.CompletionTimeoutRangesSupported",
                    "donor": extra.cpl_timeout_ranges,
                    "emitted": "ip-default",
                    "reason": str(exc),
                    "faithful_fix": None,
                }
            )
        except ValueError:
            # Malformed token is a bug, not a fidelity gap; let the emitter raise.
            pass
    if extra.cpl_timeout_disable_supported and not _disable_sup_is_drp_qualified(
        extra, requester_policy
    ):
        gaps.append(
            {
                "capability": "DevCap2.CompletionTimeoutDisableSupported",
                "donor": True,
                "emitted": False,
                "reason": (
                    "the core ignores the Cpl_Timeout_Disable_Sup write "
                    "(IP_Flow 19-3374) and no qualified reset-held DRP startup "
                    "controller is available for this board"
                ),
                "faithful_fix": "a qualified requester DRP startup path for this board",
            }
        )
    return gaps


def _strip_unrepresentable_cpl_timeout(
    extra: "DonorPCIeIPConfig | None",
    requester_policy: Optional[RequesterTrackingPolicy],
) -> "DonorPCIeIPConfig | None":
    """Drop only the completion-timeout overrides this board cannot represent.

    Clearing them leaves the IP default, so the build proceeds with a logged
    fidelity gap instead of aborting. Only the unrepresentable fields are
    cleared; a representable range the core should honor stays mandatory, and
    the qualified DRP Disable-Supported path is untouched.
    """
    if extra is None:
        return None
    changes: "dict" = {}
    for gap in cpl_timeout_fidelity_gaps(extra, requester_policy):
        if gap["capability"].endswith("RangesSupported"):
            changes["cpl_timeout_ranges"] = None
        elif gap["capability"].endswith("DisableSupported"):
            changes["cpl_timeout_disable_supported"] = None
    return replace(extra, **changes) if changes else extra


@dataclass(frozen=True)
class DonorPCIeIPConfig:
    """Optional donor PCIe IP CONFIG values beyond the five identification IDs.

    Every field is optional. A ``None`` value means "the donor profile did not
    expose this; leave the Xilinx IP default in place." That keeps the override
    safe when the donor profile is partial (e.g. an older capture without ARI).

    Field labels (A4, A5, ...) match the coverage list in the module docstring.
    """

    # A4 — Class Code (24-bit, packed base/sub/interface)
    class_code: Optional[int] = None

    # A8 — Max Payload Size (DevCap.MPS in bytes: 128/256/512/1024/2048/4096)
    max_payload_size: Optional[int] = None

    # A7 — LinkCap negotiated ceiling
    link_speed: Optional[int] = None  # PCIe gen: 1, 2, 3, 4, 5 (mapped to spec)
    link_speed_code: Optional[int] = None  # Spec-encoded value 1/2/4/8/16 (direct)
    link_width: Optional[int] = None  # Lane count 1/2/4/8/16

    # A6 — MSI-X capability advertisement, independent of capture-time Enable
    msix_enabled: Optional[bool] = None
    msix_table_size: Optional[int] = None  # number of vectors (1..2048)
    msix_table_bir: Optional[int] = None  # 0..5
    msix_table_offset: Optional[int] = None
    msix_pba_bir: Optional[int] = None  # 0..5
    msix_pba_offset: Optional[int] = None

    # A9: MSI capability shape. None leaves the board default (MSI on, 64-bit,
    # 1 vector). The MMC encoding is 0..5 for 1..32 vectors. Reserved 6 and 7
    # are refused, never approximated.
    msi_enabled: Optional[bool] = None
    msi_64bit: Optional[bool] = None
    msi_multiple_message_capable: Optional[int] = None

    # C3 — Capability enables. There is no AER enable: the hard AER is always
    # off (see HARD_AER_DISABLED_LINE).
    ari_forwarding_supported: Optional[bool] = None

    # D2 — Completion-timeout policy (DevCap2 bits 3:0, as a range-letter token).
    # Representable: "A", "B", "AB", "BC", "ABC", "BCD", "ABCD" (see
    # _CPL_TIMEOUT_RANGE_ENUMS). "none" (0000b) and the reserved "C"/"D"
    # encodings have no Vivado enum and are rejected, never approximated.
    cpl_timeout_ranges: Optional[str] = None
    cpl_timeout_disable_supported: Optional[bool] = None
    extended_tag_supported: Optional[bool] = None

    # C2: hard DSN capability state from dsn_policy. Only False is emitted.
    # True leaves the board default (on). The value itself goes to cfg_dsn.
    dsn_enabled: Optional[bool] = None

    # A5 — served BAR aperture, presented as config-space BAR0 (the only window
    # the PCILeech controller services). Setting bar_aperture_size enables the
    # block; the rest default sensibly.
    bar_aperture_size: Optional[int] = None  # bytes, power of 2
    bar_is_memory: Optional[bool] = None  # True=Memory (default), False=IO
    bar_is_64bit: Optional[bool] = None  # memory only; consumes the next slot
    bar_prefetchable: Optional[bool] = None  # memory only
    bar_index: Optional[int] = None  # donor PCI BAR index N the device serves
    # Explicit register/MSI-X served set. Scalars above remain the register BAR
    # compatibility view; empty keeps the historical single-BAR path.
    served_bars: tuple[ServedBar, ...] = ()


_OVERRIDE_FILENAME = "pcileech_donor_ip_overrides.tcl"

# The hard AER is always off, whatever the donor reports. Every board XCI sets
# EXT_PCI_CFG_Space_Addr=0x043, so the user extended space starts at 0x10C,
# right after the hard DSN at 0x100. With AER_Enabled=true, pcie_7x v3.3
# (Vivado 2026.1) places the hard AER at that same 0x10C and points it at
# itself (DSN_CAP_NEXTPTR=0x10C, AER_BASE_PTR=0x10C, AER_CAP_NEXTPTR=0x10C), so
# a host walking the extended chain loops at 0x10C and never reaches the
# relocated donor chain. With AER off the core's chain is DSN@0x100 -> 0x10C.
# A donor's AER is relocated to 0x10C+ by extended_config and served from the
# shadow BRAM, whose RW1C mask covers the AER status registers. Mandatory, so
# a core that ignores the write cannot bring the loop back.
HARD_AER_DISABLED_LINE = "CONFIG.AER_Enabled false"

# Emitted when the donor has no DSN and no extended caps to serve (dsn_policy).
# pcie_7x forces EXT_PCI_CFG_Space=false and EXT_PCI_CFG_Space_Addr=3FF
# whenever DSN_Enabled is false (Vivado 2026.1 probe). The board contract pins
# both, so the override amends the contract, or VERIFY would fail on the change
# the override itself made.
HARD_DSN_DISABLED_LINE = "CONFIG.DSN_Enabled false"
HARD_DSN_DISABLED_CONTRACT_TCL = (
    "if {[info exists board_pcie_contract]} {\n"
    "    dict set board_pcie_contract CONFIG.EXT_PCI_CFG_Space false\n"
    "    dict set board_pcie_contract CONFIG.EXT_PCI_CFG_Space_Addr 3FF\n"
    "}\n"
)


def generate_pcie_ip_override_tcl(
    donor: DonorIDs,
    *,
    ip_name: str = "pcie_7x_0",
    extra: "DonorPCIeIPConfig | None" = None,
    requester_policy: Optional[RequesterTrackingPolicy] = None,
    strict_cpl_timeout: bool = True,
) -> str:
    """Render the donor-ID CONFIG override as a Vivado TCL string.

    Exactly one IP must match ``ip_name``; a missing or ambiguous IP raises a
    Tcl error instead of building with stock Xilinx values. Optional ``extra``
    contributes additional ``CONFIG.<key> <value>`` lines for fields the
    donor profile exposed (class code, MPS, MSI-X, LinkCap, ARI,
    cpl-timeout, hard DSN off, see ``DonorPCIeIPConfig``). ``CONFIG.AER_Enabled false``
    is always written after them (see ``HARD_AER_DISABLED_LINE``).

    Identity, ``CONFIG.Bar*``, ``CONFIG.MSIx_*``, the MSI shape keys,
    ``CONFIG.Cpl_Timeout_*``, ``CONFIG.AER_Enabled`` and ``CONFIG.DSN_Enabled``
    are mandatory: a setter failure raises, and after
    every write their effective values are read back with ``get_property`` so
    an ignored or later-reverted value also raises. Other fields only warn when the core
    does not expose them.

    A source-bound qualified requester policy may establish the donor's final
    Disable Supported=true through reset-held DRP when IP-initial readback is
    false. Only that mismatch is delegated; setters and all other readbacks stay
    mandatory. The exact live target and selected source hashes are checked.
    """
    # The 7-series PCIe core stores these ID fields as bare hexadecimal strings
    # (the stock .xci holds "10EE"/"0666", and Vivado 2026.1 rejects a 0x
    # prefix: "Entered invalid Hexadecimal value 0x1E4B"). Emit bare uppercase
    # hex, matching the GUI and the other hex fields (Class_Code_*).
    #
    # Identity-critical fields: if any of these fail to apply, the IP would
    # regenerate with the stock Xilinx identity (10EE:0666). That is the
    # placeholder-donor-ID anti-pattern the project forbids, so a failure here
    # must abort the build rather than warn — the rest of the fields may be
    # skipped (see below), but identity never silently falls back.
    #
    # Completion-timeout fidelity: when strict_cpl_timeout is False (the build
    # default), drop the two DevCap2 completion-timeout overrides this board's
    # IP provably cannot represent (ranges=none/reserved; Disable Supported=true
    # without a qualified DRP path) so the build proceeds with a logged gap
    # instead of aborting. In strict mode nothing is dropped and the emitter
    # raises / the readback aborts exactly as before. Only these two
    # driver-invisible bits relax; identity, BAR and MSI-X stay mandatory.
    if not strict_cpl_timeout:
        extra = _strip_unrepresentable_cpl_timeout(extra, requester_policy)
    id_lines: list[str] = [
        f"CONFIG.Vendor_ID {donor.vendor_id:04X}",
        f"CONFIG.Device_ID {donor.device_id:04X}",
        f"CONFIG.Subsystem_Vendor_ID {donor.subsystem_vendor_id:04X}",
        f"CONFIG.Subsystem_ID {donor.subsystem_id:04X}",
        f"CONFIG.Revision_ID {donor.revision_id:02X}",
    ]
    extra_lines = _format_extra_config_lines(extra) if extra is not None else []
    extra_lines.append(HARD_AER_DISABLED_LINE)
    contract_amend = (
        HARD_DSN_DISABLED_CONTRACT_TCL if HARD_DSN_DISABLED_LINE in extra_lines else ""
    )

    # Apply each property individually under catch rather than one atomic
    # set_property -dict: the CONFIG.* names a core exposes vary by IP version
    # and between cores (pcie_7x vs UltraScale pcie4), and an atomic dict aborts
    # the whole override — including the critical donor IDs — on the first name
    # the core doesn't define. The loop below also preflights each key against
    # the IP's own property list, so an optional field this core version doesn't
    # expose is left at its default silently instead of making Vivado log an
    # ERROR; an absent mandatory field still aborts, and the identity block
    # above is mandatory.
    id_block = "\n".join(f"        {line}" for line in id_lines)
    extra_block = "\n".join(f"        {line}" for line in extra_lines)
    check_block = "\n".join(
        f"dict set _pcileech_required {key} {kind}"
        for key, kind in _mandatory_checks(id_lines + extra_lines, extra)
    )
    mismatch = (
        "        lappend _pcileech_mismatch "
        '"$_pcileech_k (expected $_pcileech_v, got $_pcileech_actual)"\n'
    )
    if requester_policy is not None:
        requester_policy = RequesterTrackingPolicy.model_validate(
            requester_policy.model_dump()
        )
        qualification = requester_policy.startup_qualification
        if qualification is not None:
            if extra is None or (
                extra.cpl_timeout_ranges != requester_policy.cpl_timeout_ranges
                or extra.cpl_timeout_disable_supported
                != requester_policy.cpl_timeout_disable_supported
                or extra.extended_tag_supported
                != requester_policy.extended_tag_supported
            ):
                raise ValueError(
                    "Qualified requester policy disagrees with donor override"
                )
            guard = startup_qualification_guard_tcl(
                qualification, ip_variable="$_pcileech_ip"
            )
            mismatch = (
                "        if {$_pcileech_k eq {CONFIG.Cpl_Timeout_Disable_Sup} && "
                "[_pcileech_value_matches bool true $_pcileech_v] && "
                "[_pcileech_value_matches bool false $_pcileech_actual]} {\n"
                + guard
                + "        } else {\n"
                + mismatch
                + "        }\n"
            )

    return (
        "# === PCILeechFWGenerator donor-ID override (issue #593) ===\n"
        f"{_VALUE_MATCH_PROC}"
        f"set _pcileech_ips [get_ips -quiet {ip_name}]\n"
        "if {[llength $_pcileech_ips] != 1} {\n"
        f'    error "PCILeechFWGenerator: expected exactly one PCIe IP named '
        f"{ip_name}, found [llength $_pcileech_ips] — refusing to build "
        'firmware without the donor IP override"\n'
        "}\n"
        "set _pcileech_ip [lindex $_pcileech_ips 0]\n"
        "# Mandatory keys and how their read-back value is compared.\n"
        "set _pcileech_required [dict create]\n"
        f"{check_block}\n"
        "set _pcileech_expected [dict create]\n"
        "set _pcileech_failed {}\n"
        "set _pcileech_id_failed {}\n"
        "set _pcileech_skipped {}\n"
        "# A set_property on a CONFIG.* name the core won't accept makes Vivado\n"
        "# log an ERROR; the catch keeps it non-fatal, but the log reads as a\n"
        "# failure and the post-build reporter escalates it. There are two\n"
        "# distinct failure modes, each with its own defense:\n"
        "#  1. Name absent: a renamed/removed param (LINK_CAP_MAX_LINK_SPEED,\n"
        "#     on some pcie_7x versions) -> [Vivado 12-4371] 'cannot\n"
        "#     find parameter'. list_property omits it, so the preflight below\n"
        "#     skips it before set_property ever runs.\n"
        "#  2. Name present but read-only / not-configurable (e.g.\n"
        "#     LINK_CAP_MAX_LINK_WIDTH on Vivado 2023's pcie_7x) -> [Vivado\n"
        "#     12-4372] 'is not configurable'. list_property still lists it, so\n"
        "#     the presence preflight can't catch this one; we suppress the\n"
        "#     benign message IDs around the loop instead (set_property still\n"
        "#     fails under the catch and feeds our own reporting/abort below).\n"
        "set _pcileech_ip_props [list_property $_pcileech_ip]\n"
        "# Identity first, then the donor fields in emission order. Mandatory\n"
        "# setter failures abort; optional fields the core doesn't expose are\n"
        "# skipped (INFO), and optional setter failures only warn.\n"
        "# Silence the benign CONFIG-mismatch errors (see above) for the loop;\n"
        "# our INFO/WARNING/abort reporting below is the real signal. Best-effort\n"
        "# and reset immediately after, so no other build stage is affected.\n"
        "foreach _pcileech_msg {{Vivado 12-4371} {Vivado 12-4372} {Vivado 12-1342}} {\n"
        "    catch {set_msg_config -id $_pcileech_msg -suppress}\n"
        "}\n"
        "foreach {_pcileech_k _pcileech_v} {\n"
        f"{id_block}\n"
        f"{extra_block}\n"
        "} {\n"
        "    dict set _pcileech_expected $_pcileech_k $_pcileech_v\n"
        "    if {[lsearch -exact $_pcileech_ip_props $_pcileech_k] < 0} {\n"
        "        if {[dict exists $_pcileech_required $_pcileech_k]} {\n"
        "            lappend _pcileech_id_failed "
        '"$_pcileech_k (not exposed by this IP)"\n'
        "        } else {\n"
        "            lappend _pcileech_skipped $_pcileech_k\n"
        "        }\n"
        "        continue\n"
        "    }\n"
        "    if {[catch {set_property $_pcileech_k $_pcileech_v "
        "$_pcileech_ip} _pcileech_err]} {\n"
        "        if {[dict exists $_pcileech_required $_pcileech_k]} {\n"
        '            lappend _pcileech_id_failed "$_pcileech_k ($_pcileech_err)"\n'
        "        } else {\n"
        '            lappend _pcileech_failed "$_pcileech_k ($_pcileech_err)"\n'
        "        }\n"
        "    }\n"
        "}\n"
        "foreach _pcileech_msg {{Vivado 12-4371} {Vivado 12-4372} {Vivado 12-1342}} {\n"
        "    catch {reset_msg_config -id $_pcileech_msg -suppress}\n"
        "}\n"
        "if {[llength $_pcileech_skipped] > 0} {\n"
        '    puts "INFO: PCILeechFWGenerator donor override left '
        "[llength $_pcileech_skipped] field(s) at the IP default (not exposed "
        'by this core version): [join $_pcileech_skipped {, }]"\n'
        "}\n"
        "if {[llength $_pcileech_failed] > 0} {\n"
        '    puts "WARNING: PCILeechFWGenerator donor override skipped '
        "[llength $_pcileech_failed] unsupported IP parameter(s): "
        '[join $_pcileech_failed {; }]"\n'
        "}\n"
        "if {[llength $_pcileech_id_failed] > 0} {\n"
        '    error "PCILeechFWGenerator: mandatory donor IP override failed on '
        "[join $_pcileech_id_failed {; }] — refusing to build firmware with "
        'stock Xilinx IDs or layout"\n'
        "}\n"
        "# Read back after ALL writes: catches a value the core accepted but\n"
        "# ignored, or one a later optional write reverted.\n"
        "set _pcileech_mismatch {}\n"
        "dict for {_pcileech_k _pcileech_kind} $_pcileech_required {\n"
        "    set _pcileech_v [dict get $_pcileech_expected $_pcileech_k]\n"
        "    if {[catch {get_property $_pcileech_k $_pcileech_ip} "
        "_pcileech_actual]} {\n"
        "        lappend _pcileech_mismatch "
        '"$_pcileech_k (read-back failed: $_pcileech_actual)"\n'
        "    } elseif {![_pcileech_value_matches $_pcileech_kind $_pcileech_v "
        "$_pcileech_actual]} {\n"
        f"{mismatch}"
        "    }\n"
        "}\n"
        "if {[llength $_pcileech_mismatch] > 0} {\n"
        '    error "PCILeechFWGenerator: mandatory donor IP read-back mismatch '
        "on [join $_pcileech_mismatch {; }] — refusing to build firmware with "
        'stock Xilinx IDs or layout"\n'
        "}\n"
        f"{contract_amend}"
        f"generate_target -force all [get_ips {ip_name}]\n"
    )


_IDENTITY_KEYS = frozenset(
    {
        "CONFIG.Vendor_ID",
        "CONFIG.Device_ID",
        "CONFIG.Subsystem_Vendor_ID",
        "CONFIG.Subsystem_ID",
        "CONFIG.Revision_ID",
        "CONFIG.Class_Code_Base",
        "CONFIG.Class_Code_Sub",
        "CONFIG.Class_Code_Interface",
    }
)
_MSIX_BIR_KEYS = frozenset({"CONFIG.MSIx_Table_BIR", "CONFIG.MSIx_PBA_BIR"})
# Written as hex digits (see msix_ip_hex_fields), so read back as hex too.
_MSIX_HEX_KEYS = frozenset(
    {"CONFIG.MSIx_Table_Size", "CONFIG.MSIx_Table_Offset", "CONFIG.MSIx_PBA_Offset"}
)


def validate_donor_ip_build_config(extra: "DonorPCIeIPConfig | None") -> None:
    """Reject incomplete production configuration before emitting an override.

    Low-level rendering supports partial fragments for tooling, but a firmware
    build must never interpret absent class/BAR values as stock defaults.
    """
    if extra is None or extra.class_code is None:
        raise PcieIpOverrideError("Donor class code is missing or invalid")
    if not 0 <= extra.class_code <= 0xFFFFFF:
        raise PcieIpOverrideError("Donor class code is outside its 24-bit range")
    if extra.bar_aperture_size is None:
        raise PcieIpOverrideError(
            "Served BAR is missing or has an unsupported aperture"
        )
    reason = _bar_aperture_error(
        extra.bar_aperture_size, extra.bar_is_memory is not False
    )
    if reason:
        raise PcieIpOverrideError(reason)


_BAR_PAIR = re.compile(r"BAR_(\d):(\d)")


def _bar64_lower_indices(extra: "DonorPCIeIPConfig") -> "set[int]":
    """Return the enabled BARs that are the lower half of a 64-bit pair."""
    if extra.served_bars:
        served = served_bars_from_config({"served_bars": extra.served_bars}) or ()
        return {bar.index for bar in served if bar.is_memory and bar.is_64bit}
    if extra.bar_aperture_size is None:
        return set()
    is_memory = extra.bar_is_memory is None or bool(extra.bar_is_memory)
    if not (is_memory and extra.bar_is_64bit):
        return set()
    return {0 if extra.bar_index is None else extra.bar_index}


def _msix_bir_token(bir: int, bar64_lowers: "set[int]") -> str:
    """MSI-X BIR value as the pcie_7x core spells it.

    The core lists a 64-bit BAR only as its pair, BAR_<N+1>:<N>; Vivado 2026.2
    rejects the bare BAR_<N> for one (IP_Flow 19-3461, "Valid values are -
    BAR_3:2, BAR_5:4").
    """
    return f"BAR_{bir + 1}:{bir}" if bir in bar64_lowers else f"BAR_{bir}"


def msix_ip_hex_fields(
    table_size: int, table_offset: int, pba_offset: int
) -> "dict[str, str]":
    """Spell the MSI-X layout the way the 7-series pcie_7x IP reads it.

    The IP treats MSIx_Table_Size (vector count), MSIx_Table_Offset and
    MSIx_PBA_Offset as hex (its GUI says "Table Size (Hex)" and its model
    proc runs ConvertHexToDec), so decimal 8192 became PBA offset 0x8192 and
    10 vectors became 16. The parameters are still declared long, though:
    Vivado 2026.1 refuses any value with a hex letter (IP_Flow 19-3452). So
    the layout is written as uppercase hex, and callers must check
    msix_ip_unrepresentable before advertising it.
    """
    return {
        "CONFIG.MSIx_Table_Size": f"{table_size:X}",
        "CONFIG.MSIx_Table_Offset": f"{table_offset:X}",
        "CONFIG.MSIx_PBA_Offset": f"{pba_offset:X}",
    }


def msix_ip_unrepresentable(
    table_size: int, table_offset: int, pba_offset: int
) -> "list[str]":
    """Name the MSI-X fields the pcie_7x IP cannot take (letters, range)."""
    return pcie_7x_unrepresentable(table_size, table_offset, pba_offset)


# Multiple_Message_Capable token for each MMC encoding (Message Control bits
# 3:1). Only 1_vector and 32_vectors were confirmed against Vivado 2026.1. The
# others follow the same spelling.
_MSI_MMC_TOKENS = (
    "1_vector",
    "2_vectors",
    "4_vectors",
    "8_vectors",
    "16_vectors",
    "32_vectors",
)
_MSI_KEYS = frozenset(
    {"CONFIG.MSI_Enabled", "CONFIG.MSI_64b", "CONFIG.Multiple_Message_Capable"}
)


def _format_msi_lines(extra: "DonorPCIeIPConfig") -> "list[str]":
    """Emit the donor MSI shape. A donor without MSI gets MSI_Enabled false.

    MSI_Vec_Mask and Legacy_Interrupt are not emitted: Vivado 2026.1 accepts
    the write and then reads back the stock value.
    """
    if extra.msi_enabled is None:
        return []
    if not extra.msi_enabled:
        return ["CONFIG.MSI_Enabled false"]
    out = ["CONFIG.MSI_Enabled true"]
    if extra.msi_64bit is not None:
        out.append(f"CONFIG.MSI_64b {_tcl_bool(extra.msi_64bit)}")
    mmc = extra.msi_multiple_message_capable
    if mmc is not None:
        if not 0 <= mmc < len(_MSI_MMC_TOKENS):
            raise ValueError(
                f"MSI Multiple Message Capable encoding {mmc} is reserved "
                "(valid 0..5 for 1..32 vectors)"
            )
        out.append(f"CONFIG.Multiple_Message_Capable {_MSI_MMC_TOKENS[mmc]}")
    return out


def _is_mandatory_key(key: str) -> bool:
    return (
        key in _IDENTITY_KEYS
        or key.startswith("CONFIG.Bar")
        or key.startswith("CONFIG.MSIx_")
        or key in _MSI_KEYS
        # Emitted only when the donor reports a representable policy, so a
        # rejected or ignored write is a fidelity failure, not a version skew.
        or key.startswith("CONFIG.Cpl_Timeout_")
        or key == "CONFIG.Extended_Tag_Field"
        or key == "CONFIG.AER_Enabled"
        or key == "CONFIG.DSN_Enabled"
    )


def _mandatory_checks(
    lines: "list[str]", extra: "DonorPCIeIPConfig | None"
) -> "list[tuple[str, str]]":
    """Return ``(key, kind)`` for each mandatory key, in first-write order.

    ``kind`` selects the read-back comparison: ``hex`` (bare-hex IDs), ``bool``,
    ``dec`` (integers), ``bar`` / ``bar64`` (MSI-X BIR tokens) or ``token``.
    """
    checks: "dict[str, str]" = {}
    for line in lines:
        key, value = line.split(None, 1)
        if not _is_mandatory_key(key) or key in checks:
            continue
        if key in _IDENTITY_KEYS or key in _MSIX_HEX_KEYS:
            kind = "hex"
        elif key in _MSIX_BIR_KEYS:
            # A 64-bit pair is written as BAR_<N+1>:<N>; the read-back may use
            # either spelling, so only the lower BAR of the pair is verified.
            kind = "bar64" if _BAR_PAIR.fullmatch(value) else "bar"
        elif value in ("true", "false"):
            kind = "bool"
        elif value.isdigit():
            kind = "dec"
        else:
            kind = "token"
        checks[key] = kind
    return list(checks.items())


# Tcl comparison for mandatory read-back. Accepts case/spelling-normalized
# booleans, numerically equal values (with or without 0x / leading zeros), and
# the 64-bit MSI-X BIR pair form BAR_<hi>:<lo> whose lower BAR is expected.
_VALUE_MATCH_PROC = r"""proc _pcileech_parse_int {text radix} {
    set text [string trim $text]
    if {[regexp -nocase {^0x([0-9a-f]+)$} $text -> digits]} {
        return [scan $digits %x]
    }
    if {$radix eq "hex" && [regexp -nocase {^[0-9a-f]+$} $text]} {
        return [scan $text %x]
    }
    if {[regexp {^[0-9]+$} $text]} {
        return [scan $text %d]
    }
    return {}
}
proc _pcileech_value_matches {kind expected actual} {
    set actual [string trim $actual]
    if {[string equal -nocase $expected $actual]} {
        return 1
    }
    switch -- $kind {
        hex - dec {
            set e [_pcileech_parse_int $expected $kind]
            set a [_pcileech_parse_int $actual $kind]
            return [expr {$e ne {} && $a ne {} && $e == $a}]
        }
        bool {
            if {![string is boolean -strict $actual]} {
                return 0
            }
            return [expr {[string is true $expected] == [string is true $actual]}]
        }
        bar64 {
            if {[regexp -nocase {^BAR_([0-9]+):([0-9]+)$} $expected -> hi want] &&
                ([regexp -nocase {^BAR_[0-9]+:([0-9]+)$} $actual -> lower] ||
                 [regexp -nocase {^BAR_([0-9]+)$} $actual -> lower])} {
                return [expr {[scan $lower %d] == [scan $want %d]}]
            }
            return 0
        }
        default {
            return 0
        }
    }
}
"""


_XILINX_BAR_SCALES = (
    ("Terabytes", 1024 * 1024 * 1024 * 1024),
    ("Gigabytes", 1024 * 1024 * 1024),
    ("Megabytes", 1024 * 1024),
    ("Kilobytes", 1024),
    ("Bytes", 1),
)


def _bytes_to_xilinx_scale_size(size_bytes: int) -> "tuple[str, int]":
    """Map a byte size to the 7-series IP's ``(Scale, Size)`` token pair.

    Picks the largest scale that divides ``size_bytes`` evenly so the numeric
    multiplier stays below 1024 — the same Scale/Size split the Vivado IP GUI
    uses (e.g. 2 MiB is ``Megabytes 2``, never ``Kilobytes 2048``).
    """
    for scale, unit in _XILINX_BAR_SCALES:
        if size_bytes % unit == 0:
            return (scale, size_bytes // unit)
    # Unreachable: the ("Bytes", 1) tier divides every integer.
    raise ValueError(f"cannot encode BAR size {size_bytes} bytes")


_MPS_TOKENS = {
    128: "128_bytes",
    256: "256_bytes",
    512: "512_bytes",
    1024: "1024_bytes",
    2048: "2048_bytes",
    4096: "4096_bytes",
}

_LINK_SPEED_ENCODING = {1: 1, 2: 2, 3: 4, 4: 8, 5: 16}
_VALID_LINK_WIDTHS = (1, 2, 4, 8, 16)

# DevCap2 Completion Timeout Ranges Supported (bits 3:0; bit0=A .. bit3=D) ->
# the exact Cpl_Timeout_Range enum the 7-series core accepts. Spellings are
# taken verbatim from Vivado 2026.1's own rejection message (IP_Flow 19-3461):
#   Range_A, Range_B, Ranges_A_&_B, Ranges_B_&_C, Ranges_A,_B_&_C,
#   Ranges_B,_C_&_D, Ranges_A,_B,_C_&_D
# These are exactly the non-zero, non-reserved encodings the PCIe Base Spec
# defines for this field.
_CPL_TIMEOUT_RANGE_ENUMS = {
    "A": "Range_A",  # 0001b
    "B": "Range_B",  # 0010b
    "AB": "Ranges_A_&_B",  # 0011b
    "BC": "Ranges_B_&_C",  # 0110b
    "ABC": "Ranges_A,_B_&_C",  # 0111b
    "BCD": "Ranges_B,_C_&_D",  # 1110b
    "ABCD": "Ranges_A,_B,_C_&_D",  # 1111b
}
# Genuine donor encodings the core has no enum for. Emitting any enum here
# would advertise ranges the donor does not report.
_CPL_TIMEOUT_RANGE_UNREPRESENTABLE = {
    "none": "0000b (ranges not supported) has no Cpl_Timeout_Range enum",
    "C": "0100b is a reserved DevCap2 encoding with no Cpl_Timeout_Range enum",
    "D": "1000b is a reserved DevCap2 encoding with no Cpl_Timeout_Range enum",
    **{
        f"reserved:{bits:04b}": (
            f"{bits:04b} is a reserved DevCap2 encoding with no Cpl_Timeout_Range enum"
        )
        for bits in (5, 9, 10, 11, 12, 13)
    },
}


def cpl_timeout_range_enum(token: str) -> str:
    """Map a donor range token to its Vivado ``Cpl_Timeout_Range`` enum.

    Raises ``CplTimeoutRangeUnrepresentableError`` for a genuine donor encoding
    the core cannot advertise, and plain ``ValueError`` for a malformed token.
    """
    enum = _CPL_TIMEOUT_RANGE_ENUMS.get(token)
    if enum is not None:
        return enum
    reason = _CPL_TIMEOUT_RANGE_UNREPRESENTABLE.get(token)
    if reason is not None:
        raise CplTimeoutRangeUnrepresentableError(
            f"cpl_timeout_ranges {token!r} cannot be represented on the "
            f"7-series PCIe IP: {reason}"
        )
    raise ValueError(
        f"cpl_timeout_ranges {token!r} is not a PCIe completion-timeout range "
        f"token (supported: {sorted(_CPL_TIMEOUT_RANGE_ENUMS)}; "
        f"unrepresentable: {sorted(_CPL_TIMEOUT_RANGE_UNREPRESENTABLE)})"
    )


def cpl_timeout_ranges_from_enum(enum: str) -> str:
    """Map a Vivado ``Cpl_Timeout_Range`` enum back to its range token."""
    for token, value in _CPL_TIMEOUT_RANGE_ENUMS.items():
        if value.lower() == enum.strip().lower():
            return token
    raise ValueError(f"Unknown Cpl_Timeout_Range enum {enum!r}")


def _tcl_bool(value: bool) -> str:
    return "true" if value else "false"


def _format_extra_config_lines(extra: "DonorPCIeIPConfig") -> list[str]:
    """Return one ``CONFIG.<key> <value>`` string per non-None field in *extra*."""
    out: list[str] = []

    if extra.class_code is not None:
        if not (0 <= extra.class_code <= 0xFFFFFF):
            raise ValueError(
                f"class_code 0x{extra.class_code:X} does not fit in 24 bits"
            )
        base = (extra.class_code >> 16) & 0xFF
        sub = (extra.class_code >> 8) & 0xFF
        interface = extra.class_code & 0xFF
        out.append(f"CONFIG.Class_Code_Base {base:02X}")
        out.append(f"CONFIG.Class_Code_Sub {sub:02X}")
        out.append(f"CONFIG.Class_Code_Interface {interface:02X}")

    if extra.max_payload_size is not None:
        token = _MPS_TOKENS.get(extra.max_payload_size)
        if token is None:
            raise ValueError(
                f"max_payload_size {extra.max_payload_size} is not one of "
                f"{sorted(_MPS_TOKENS)}"
            )
        out.append(f"CONFIG.Max_Payload_Size {token}")

    if extra.link_speed is not None and extra.link_speed_code is not None:
        raise ValueError(
            "set exactly one of link_speed (generation) or "
            "link_speed_code (spec-encoded), not both"
        )
    if extra.link_speed is not None:
        encoded = _LINK_SPEED_ENCODING.get(extra.link_speed)
        if encoded is None:
            raise ValueError(
                f"link_speed {extra.link_speed} is not a valid PCIe generation "
                f"(supported: {sorted(_LINK_SPEED_ENCODING)})"
            )
        out.append(f"CONFIG.LINK_CAP_MAX_LINK_SPEED {encoded}")
    elif extra.link_speed_code is not None:
        if extra.link_speed_code not in _LINK_SPEED_ENCODING.values():
            raise ValueError(
                f"link_speed_code {extra.link_speed_code} is not a valid PCIe "
                f"spec encoding (supported: {sorted(_LINK_SPEED_ENCODING.values())})"
            )
        out.append(f"CONFIG.LINK_CAP_MAX_LINK_SPEED {extra.link_speed_code}")

    if extra.link_width is not None:
        if extra.link_width not in _VALID_LINK_WIDTHS:
            raise ValueError(
                f"link_width {extra.link_width} is not one of {_VALID_LINK_WIDTHS}"
            )
        out.append(f"CONFIG.LINK_CAP_MAX_LINK_WIDTH {extra.link_width}")

    # BAR apertures before the MSI-X layout: the core only accepts
    # MSIx_Table_BIR/MSIx_PBA_BIR values naming an enabled BAR, so a table in
    # BAR3 must follow Bar3_Enabled (IP_Flow 19-3461 otherwise).
    out.extend(_format_bar_aperture_lines(extra))

    if extra.msix_enabled is not None:
        if not extra.msix_enabled:
            out.append("CONFIG.MSIx_Enabled false")
        else:
            # When enabled, the full layout must be present — partial state
            # makes the IP synthesize with default offsets and the donor's
            # advertised offsets disagree → driver mmap mismatch.
            required = {
                "msix_table_size": extra.msix_table_size,
                "msix_table_bir": extra.msix_table_bir,
                "msix_table_offset": extra.msix_table_offset,
                "msix_pba_bir": extra.msix_pba_bir,
                "msix_pba_offset": extra.msix_pba_offset,
            }
            missing = [name for name, value in required.items() if value is None]
            if missing:
                raise ValueError(
                    "msix_enabled=True requires the full MSI-X layout; missing: "
                    + ", ".join(missing)
                )
            # `missing` above proves every required field is set.
            table_size = cast(int, extra.msix_table_size)
            if table_size < 1 or table_size > 2048:
                raise ValueError(
                    f"msix_table_size {table_size} outside spec range 1..2048"
                )
            for label, bir in (
                ("msix_table_bir", cast(int, extra.msix_table_bir)),
                ("msix_pba_bir", cast(int, extra.msix_pba_bir)),
            ):
                if not (0 <= bir <= 5):
                    raise ValueError(f"{label} {bir} is not a valid BAR index (0..5)")

            fields = msix_ip_hex_fields(
                table_size,
                cast(int, extra.msix_table_offset),
                cast(int, extra.msix_pba_offset),
            )
            unrepresentable = msix_ip_unrepresentable(
                table_size,
                cast(int, extra.msix_table_offset),
                cast(int, extra.msix_pba_offset),
            )
            if unrepresentable:
                raise ValueError(
                    "the pcie_7x IP cannot take this MSI-X layout: "
                    + ", ".join(unrepresentable)
                )
            out.append("CONFIG.MSIx_Enabled true")
            out.append(f"CONFIG.MSIx_Table_Size {fields['CONFIG.MSIx_Table_Size']}")
            if extra.served_bars:
                served = served_bars_from_config({"served_bars": extra.served_bars})
                served_indices = {bar.index for bar in served or ()}
                for label, bir in (
                    ("msix_table_bir", cast(int, extra.msix_table_bir)),
                    ("msix_pba_bir", cast(int, extra.msix_pba_bir)),
                ):
                    if bir not in served_indices:
                        raise ValueError(
                            f"{label} {bir} does not name a served BAR "
                            f"(served: {sorted(served_indices)})"
                        )
            bar64_lowers = _bar64_lower_indices(extra)
            table_bir = _msix_bir_token(cast(int, extra.msix_table_bir), bar64_lowers)
            pba_bir = _msix_bir_token(cast(int, extra.msix_pba_bir), bar64_lowers)
            out.append(f"CONFIG.MSIx_Table_BIR {table_bir}")
            out.append(f"CONFIG.MSIx_Table_Offset {fields['CONFIG.MSIx_Table_Offset']}")
            out.append(f"CONFIG.MSIx_PBA_BIR {pba_bir}")
            out.append(f"CONFIG.MSIx_PBA_Offset {fields['CONFIG.MSIx_PBA_Offset']}")

    out.extend(_format_msi_lines(extra))

    if extra.ari_forwarding_supported is not None:
        out.append(
            f"CONFIG.ARI_Forwarding_Supported {_tcl_bool(extra.ari_forwarding_supported)}"
        )

    if extra.cpl_timeout_ranges is not None:
        enum = cpl_timeout_range_enum(extra.cpl_timeout_ranges)
        out.append(f"CONFIG.Cpl_Timeout_Range {enum}")

    if extra.cpl_timeout_disable_supported is not None:
        out.append(
            f"CONFIG.Cpl_Timeout_Disable_Sup {_tcl_bool(extra.cpl_timeout_disable_supported)}"
        )

    if extra.extended_tag_supported is not None:
        out.append(
            f"CONFIG.Extended_Tag_Field {_tcl_bool(extra.extended_tag_supported)}"
        )

    if extra.dsn_enabled is False:
        out.append(HARD_DSN_DISABLED_LINE)

    return out


def _bar_aperture_error(size: int, is_memory: bool) -> "str | None":
    """Return an error string if *size* can't be a valid BAR aperture, else None.

    Shared by the emitter (which raises on explicit misuse) and the extractor
    (which skips defensively, leaving the IP default rather than failing a build).
    """
    bar_type = "memory" if is_memory else "io"
    result = get_bar_size_validator(bar_type=bar_type).validate(size)
    if not result.valid:
        return (
            f"BAR aperture size {size} is invalid for a {bar_type} BAR: "
            + "; ".join(result.errors)
        )
    # Sub-page memory apertures wrap in the hard block; PCILeech's own guidance
    # is to never go below 4 KiB for the served memory BAR.
    if is_memory and size < 4096:
        return f"BAR aperture size {size} below the 4 KiB floor for a memory BAR"
    return None


_NUM_STANDARD_BARS = 6  # BAR0..BAR5


def _format_bar_aperture_lines(extra: "DonorPCIeIPConfig") -> list[str]:
    """Emit exact apertures for the register BAR and optional MSI-X BAR.

    The device register window is served at the donor's REAL PCI BAR index N
    (``bar_index``) — the controller gates its impl on rd_req_bar[N]/wr_bar[N]
    to match. IO BARs cannot be 64-bit or prefetchable, so those flags are
    coerced off. Every other standard BAR index is force-disabled (including the
    .xci default BAR0 when N != 0) so the host enumerates exactly the one served
    window — no phantom BARs, and no BAR the controller answers with ``none``
    (which would hang reads). A 64-bit BAR consumes index N+1, which falls into
    the disabled set automatically.
    """
    if extra.served_bars:
        served = served_bars_from_config({"served_bars": extra.served_bars}) or ()
        lines: list[str] = []
        for bar in served:
            single = replace(
                extra,
                served_bars=(),
                bar_index=bar.index,
                bar_aperture_size=bar.size,
                bar_is_memory=bar.is_memory,
                bar_is_64bit=bar.is_64bit,
                bar_prefetchable=bar.prefetchable,
            )
            lines.extend(
                line
                for line in _format_bar_aperture_lines(single)
                if not line.endswith("_Enabled false")
            )
        enabled = {bar.index for bar in served}
        lines.extend(
            f"CONFIG.Bar{k}_Enabled false"
            for k in range(_NUM_STANDARD_BARS)
            if k not in enabled
        )
        return lines
    if extra.bar_aperture_size is None:
        return []

    size = extra.bar_aperture_size
    is_memory = True if extra.bar_is_memory is None else bool(extra.bar_is_memory)

    error = _bar_aperture_error(size, is_memory)
    if error is not None:
        raise ValueError(error)

    n = 0 if extra.bar_index is None else extra.bar_index
    if not (0 <= n < _NUM_STANDARD_BARS):
        raise ValueError(f"bar_index {n} is not a standard BAR index (0..5)")

    is_64bit = bool(extra.bar_is_64bit) and is_memory
    if is_64bit and n == _NUM_STANDARD_BARS - 1:
        # The upper half would land on BAR6 (Expansion ROM), not a standard
        # BAR — electrically invalid PCI.
        raise ValueError(
            f"bar_index {n} cannot be 64-bit: the upper-half partner would be "
            "BAR6 (Expansion ROM), not a standard BAR"
        )
    prefetchable = bool(extra.bar_prefetchable) and is_memory
    scale, multiplier = _bytes_to_xilinx_scale_size(size)

    lines = [
        f"CONFIG.Bar{n}_Enabled true",
        f"CONFIG.Bar{n}_Type {'Memory' if is_memory else 'IO'}",
    ]
    # The top BAR can never be a 64-bit lower half (its partner would be BAR6 /
    # Expansion ROM), so the 7-series pcie_7x core exposes Bar0_64bit..Bar4_64bit
    # only — there is no Bar5_64bit parameter in any board .xci. Emitting it (a
    # mandatory key) aborts a 32-bit BAR served at index 5 with "Cannot find
    # parameter". A 64-bit request at this index already raised above, so the
    # omitted value is always the no-op false.
    if n < _NUM_STANDARD_BARS - 1:
        lines.append(f"CONFIG.Bar{n}_64bit {_tcl_bool(is_64bit)}")
    lines.extend(
        [
            f"CONFIG.Bar{n}_Prefetchable {_tcl_bool(prefetchable)}",
            f"CONFIG.Bar{n}_Scale {scale}",
            f"CONFIG.Bar{n}_Size {multiplier}",
        ]
    )
    # Disable every other standard BAR (incl. the 64-bit partner at N+1).
    lines.extend(
        f"CONFIG.Bar{k}_Enabled false" for k in range(_NUM_STANDARD_BARS) if k != n
    )
    return lines


def apply_pcie_ip_donor_override(
    staging_dir: Path,
    donor: DonorIDs,
    *,
    ip_name: str = "pcie_7x_0",
    extra: "DonorPCIeIPConfig | None" = None,
    requester_policy: Optional[RequesterTrackingPolicy] = None,
    strict_cpl_timeout: bool = True,
) -> dict:
    """Write the override TCL into the Stage 2 output.

    Returns a summary dict with ``override_path`` (the emitted override TCL) and
    ``cpl_timeout_fidelity_gaps`` (donor completion-timeout bits this board's IP
    cannot represent). When ``strict_cpl_timeout`` is False the gaps are dropped
    from the override and reported; when True they abort the build as before, so
    the list is advisory only.
    """
    override_path = Path(staging_dir) / _OVERRIDE_FILENAME
    override_path.write_text(
        generate_pcie_ip_override_tcl(
            donor,
            ip_name=ip_name,
            extra=extra,
            requester_policy=requester_policy,
            strict_cpl_timeout=strict_cpl_timeout,
        )
    )
    return {
        "override_path": override_path,
        "cpl_timeout_fidelity_gaps": cpl_timeout_fidelity_gaps(extra, requester_policy),
    }


def _coerce_bool(value) -> Optional[bool]:
    """Best-effort bool coercion: accept True/False/1/0/"true"/"false"."""
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return bool(value)
    if isinstance(value, str):
        s = value.strip().lower()
        if s in ("true", "1", "yes"):
            return True
        if s in ("false", "0", "no"):
            return False
    return None


def donor_pcie_ip_config_from_result(result: dict) -> "DonorPCIeIPConfig":
    """Build a DonorPCIeIPConfig from the build's ``result`` dict.

    Missing optional fields leave IP defaults unchanged. MSI-X is different:
    a present capability is explicitly disabled unless the generation-time
    decision (``template_context["msix_subsystem"]``, see
    ``device_clone.msix_subsystem``) generated the subsystem. Capture-time
    Enable is runtime state.
    """
    template_context = (result or {}).get("template_context") or {}
    device_config = template_context.get("device_config") or {}

    class_code = _coerce_int(device_config.get("class_code"))
    # Canonical producer path: template_context["pcileech_config"]["max_payload_size"]
    # (see src/device_clone/pcileech_context.py:2323). Fall back to top-level for
    # legacy callers that pre-populate it directly.
    pcileech_config = template_context.get("pcileech_config") or {}
    max_payload_size = _coerce_int(
        pcileech_config.get("max_payload_size")
    ) or _coerce_int(template_context.get("max_payload_size"))
    # The producer writes the PCIe generation number (1..5) at top level — see
    # src/pci_capability/processor.py:452 (LinkCap bits[3:0]) and
    # src/device_clone/pcileech_context.py:912-918 (sysfs fallback maps
    # 2.5/5.0/8.0/16.0/32.0 GT/s to codes 1..5). Pass it as ``link_speed`` so
    # the emitter converts via _LINK_SPEED_ENCODING — passing it as
    # ``link_speed_code`` would reject Gen3 (3) and silently mis-emit Gen4 (4).
    link_speed = _coerce_int(template_context.get("pcie_max_link_speed"))
    link_width = _coerce_int(template_context.get("pcie_max_link_width"))
    ari_forwarding_supported = _coerce_bool(device_config.get("ari_capable"))
    msi_enabled = _coerce_bool(device_config.get("msi_supported"))
    msi_64bit = msi_mmc = None
    if msi_enabled:
        msi_64bit = _coerce_bool(device_config.get("msi_64bit_capable"))
        msi_mmc = _coerce_int(device_config.get("msi_multiple_message_capable"))

    cpl_ranges = device_config.get("cpl_timeout_ranges")
    if not isinstance(cpl_ranges, str) or not cpl_ranges:
        cpl_ranges = None
    # Preserve unsupported values so the emitter refuses the build. Dropping
    # them here would silently retain an unrelated IP default.
    cpl_disable = _coerce_bool(device_config.get("cpl_timeout_disable_sup"))

    donor_ids = donor_ids_from_template_context(template_context)
    dsn_enabled = (
        clone_dsn_for_donor(template_context, donor_ids).enabled
        if donor_ids is not None
        else None
    )

    (
        bar_aperture_size,
        bar_is_memory,
        bar_is_64bit,
        bar_prefetchable,
        bar_index,
    ) = _served_bar_from_context(template_context)
    served_bars = served_bars_from_config(template_context.get("bar_config")) or ()

    msix_enabled = msix_table_size = msix_table_bir = None
    msix_table_offset = msix_pba_bir = msix_pba_offset = None
    reason = None
    plan = _msix_plan(result or {}, template_context)
    if plan.present:
        msix_enabled = False
        reason = plan.reason
        layout = plan.layout
        if layout is not None:
            aperture_matches = (
                any(
                    bar.index == layout.served_bar.index
                    and bar.size == layout.served_bar.size
                    for bar in served_bars
                )
                if served_bars
                else bar_index == layout.served_bar.index
                and bar_aperture_size == layout.served_bar.size
            )
            unrepresentable = msix_ip_unrepresentable(
                layout.vectors, layout.table_start, layout.pba_start
            )
            if not aperture_matches:
                # The generated RTL serves this layout; refuse rather than
                # advertise a capability at a different BAR or size.
                reason = "the MSI-X BAR disagrees with the IP aperture"
            elif unrepresentable:
                # Advertising a nearby value would point the host driver at
                # the wrong table or PBA, so leave MSI-X out instead.
                reason = (
                    "the pcie_7x IP cannot take this MSI-X layout ("
                    + ", ".join(unrepresentable)
                    + ")"
                )
            else:
                msix_enabled = True
                msix_table_size = layout.vectors
                msix_table_bir = layout.capability.table_bir
                msix_table_offset = layout.table_start
                msix_pba_bir = layout.capability.pba_bir
                msix_pba_offset = layout.pba_start
    if reason:
        log_warning_safe(
            logger,
            safe_format(
                "MSI-X capability is not advertised because {reason}", reason=reason
            ),
            prefix="MSIX",
        )

    return DonorPCIeIPConfig(
        class_code=class_code,
        max_payload_size=max_payload_size,
        link_speed=link_speed,
        link_width=link_width,
        msix_enabled=msix_enabled,
        msix_table_size=msix_table_size,
        msix_table_bir=msix_table_bir,
        msix_table_offset=msix_table_offset,
        msix_pba_bir=msix_pba_bir,
        msix_pba_offset=msix_pba_offset,
        msi_enabled=msi_enabled,
        msi_64bit=msi_64bit,
        msi_multiple_message_capable=msi_mmc,
        ari_forwarding_supported=ari_forwarding_supported,
        cpl_timeout_ranges=cpl_ranges,
        cpl_timeout_disable_supported=cpl_disable,
        extended_tag_supported=_coerce_bool(
            template_context.get("pcie_extended_tag_supported")
        ),
        dsn_enabled=dsn_enabled,
        bar_aperture_size=bar_aperture_size,
        bar_is_memory=bar_is_memory,
        bar_is_64bit=bar_is_64bit,
        bar_prefetchable=bar_prefetchable,
        bar_index=bar_index,
        served_bars=served_bars,
    )


# Emitted by sv_overlay_generator when the MSI-X subsystem is generated; its
# presence in a build's systemverilog_modules proves the controller RTL that
# implements the plan was produced in THIS build.
_MSIX_RTL_MARKER = "pcileech_msix_bar_router.sv"


def _msix_rtl_emitted(result: dict) -> bool:
    modules = (result or {}).get("systemverilog_modules") or {}
    return _MSIX_RTL_MARKER in modules


def _msix_plan(result: dict, template_context: dict) -> MsixSubsystemPlan:
    """The stored generation decision, or a refusal when there is none."""
    stored = template_context.get("msix_subsystem")
    if stored is not None:
        try:
            plan = MsixSubsystemPlan.from_context(template_context)
        except (MsixLayoutError, ValueError, TypeError):
            return plan_msix_subsystem(
                result, board_error="the stored MSI-X decision is malformed"
            )
        if plan.generated and not _msix_rtl_emitted(result):
            # A stored generated decision must only advertise MSI-X when this
            # build actually emitted the controller RTL. The host-context path
            # reuses the static board controller with systemverilog_modules == {},
            # so honoring a saved plan there would advertise a table that the
            # firmware does not implement.
            return MsixSubsystemPlan(
                present=True,
                reason="the MSI-X controller RTL was not generated for this build",
            )
        return plan
    return plan_msix_subsystem(
        result, board_error="the MSI-X subsystem is not generated"
    )


def _attr_or_key(obj, name, default=None):
    """Read ``name`` from an object attribute or a mapping key (defensive)."""
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _served_bar_from_context(template_context: dict):
    """Extract the served BAR's (size, is_memory, is_64bit, prefetchable).

    Anchors on the SAME entry the BAR controller serves —
    ``bars[primary_bar|default(0)]`` (see pcileech_tlps128_bar_controller.sv.j2)
    — so the emitted IP aperture is guaranteed to match the controller's
    ``BAR_SIZE``. Returns all-None when the served BAR can't be read, leaving
    the Xilinx IP default in place rather than emitting a bad aperture.
    """
    none5 = (None, None, None, None, None)
    bar_config = template_context.get("bar_config") or {}
    descriptors = served_bars_from_config(bar_config)
    if descriptors is not None:
        register = next(
            bar for bar in descriptors if bar.role in ("registers", "registers+msix")
        )
        return (
            register.size,
            register.is_memory,
            register.is_64bit,
            register.prefetchable,
            register.index,
        )
    bars = _attr_or_key(bar_config, "bars") or []
    # ``primary_bar`` is the list position of the served BAR within ``bars``;
    # the controller indexes the same way (bars[primary_bar]).
    index = _coerce_int(_attr_or_key(bar_config, "primary_bar", 0)) or 0
    if index >= len(bars):
        return none5

    served = bars[index]
    size = _coerce_int(_attr_or_key(served, "size"))
    if not size:
        return none5

    is_io = bool(_attr_or_key(served, "is_io", False))
    is_memory = _attr_or_key(served, "is_memory", None)
    if is_memory is None:
        is_memory = not is_io
    is_memory = bool(is_memory)

    # Defensive: don't propagate an aperture the emitter would reject — leave
    # the Xilinx IP default in place instead of failing the build.
    if _bar_aperture_error(size, is_memory) is not None:
        return none5

    # Served donor PCI index N: prefer the explicit bar_config key, else the
    # served BAR's own .index. This is the slot the controller gates on and the
    # IP enables (CONFIG.Bar{N}_*).
    served_index = _coerce_int(_attr_or_key(bar_config, "served_bar_index", None))
    if served_index is None:
        served_index = _coerce_int(_attr_or_key(served, "index", 0)) or 0

    return (
        size,
        is_memory,
        bool(_attr_or_key(served, "is_64bit", False)),
        bool(_attr_or_key(served, "prefetchable", False)),
        served_index,
    )
