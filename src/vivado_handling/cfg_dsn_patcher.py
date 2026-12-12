"""Patch the donor Device Serial Number into the staged pcileech_pcie_cfg_a7.sv.

On 7-series boards pcie_7x has no DSN value parameter. The hard DSN capability
at 0x100 reports whatever drives the core cfg_dsn port, and the board RTL
drives that from the RW register block. Upstream resets it to the stock
PCILeech value 64'h0000000101000A35 (ufrisk's build.md calls out this line as
the place to set a custom DSN), so without this patch every clone reports that
serial instead of the donor's. ``device_clone.dsn_policy`` picks the value.
"""

from __future__ import annotations

import re
from pathlib import Path

from pcileechfwgenerator.device_clone.dsn_policy import CloneDsn, resolve_clone_dsn

from .fifo_donor_patcher import DonorIDs, _coerce_int

CFG_A7_SV = "pcileech_pcie_cfg_a7.sv"

# Matches the reset assignment only, never ``assign ctx.cfg_dsn = rw[127:64]``.
_CFG_DSN_RESET = re.compile(
    r"(rw\[127:64\]\s*<=\s*)64'h[0-9A-Fa-f]{16}(\s*;\s*//[^\n]*cfg_dsn)"
)


class CfgDsnPatchError(RuntimeError):
    """Raised when the staged cfg source does not have the expected DSN reset."""


def patch_cfg_dsn(text: str, dsn: int) -> str:
    """Return ``text`` with the cfg_dsn reset value set to ``dsn``.

    Raises CfgDsnPatchError unless the reset assignment occurs exactly once.
    """
    if not 0 <= dsn <= 0xFFFFFFFFFFFFFFFF:
        raise CfgDsnPatchError(f"DSN 0x{dsn:X} does not fit in 64 bits")
    hits = len(_CFG_DSN_RESET.findall(text))
    if hits != 1:
        raise CfgDsnPatchError(
            f"{CFG_A7_SV}: expected exactly one cfg_dsn reset assignment, "
            f"found {hits}"
        )
    literal = f"64'h{dsn:016X}"
    return _CFG_DSN_RESET.sub(lambda m: m.group(1) + literal + m.group(2), text)


def apply_cfg_dsn_patch(src_dir: Path, dsn: int) -> dict:
    """Patch ``<src_dir>/pcileech_pcie_cfg_a7.sv`` in place.

    Returns a summary like ``apply_fifo_donor_patch``: ``processed`` is False
    with ``reason`` when the board did not stage the file. A staged file
    without exactly one cfg_dsn reset assignment raises CfgDsnPatchError.
    """
    path = Path(src_dir) / CFG_A7_SV
    if not path.is_file():
        return {"processed": False, "changed": False, "reason": "cfg_not_found"}
    text = path.read_text()
    new_text = patch_cfg_dsn(text, dsn)
    changed = new_text != text
    if changed:
        path.write_text(new_text)
    return {"processed": True, "changed": changed, "cfg_path": path}


def clone_dsn_for_donor(template_context: dict, donor: DonorIDs) -> CloneDsn:
    """Resolve the hard DSN policy from the build's ``template_context``.

    The override emitter and the cfg_dsn patch both call this, so the IP
    DSN_Enabled setting and the cfg_dsn value always agree.
    """
    context = template_context or {}
    donor_dsn = _coerce_int(context.get("device_serial_number_int"))
    has_caps = context.get("donor_has_user_ext_caps")
    return resolve_clone_dsn(
        donor_dsn,
        has_user_ext_caps=None if has_caps is None else bool(has_caps),
        vendor_id=donor.vendor_id,
        device_id=donor.device_id,
        subsystem_vendor_id=donor.subsystem_vendor_id,
        subsystem_id=donor.subsystem_id,
    )
