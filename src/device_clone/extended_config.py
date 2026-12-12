#!/usr/bin/env python3
"""Relocate a donor's extended capability chain behind the core's hard DSN.

The FPGA PCIe core owns a hard Device Serial Number capability at
0x100-0x10B whose next-pointer targets 0x10C.  The donor's remaining
extended capabilities are therefore re-laid contiguously from 0x10C with
rewritten next-pointers.

The donor's AER is relocated like any other capability and served from the
shadow BRAM. The hard AER is always disabled (see
``vivado_handling.pcie_ip_donor_override.HARD_AER_DISABLED_LINE``) because the
core would otherwise place it at 0x10C with a next-pointer to itself.
"""

from __future__ import annotations

from typing import List

from pcileechfwgenerator.pci_capability.constants import (
    EXT_CAP_SIZE_DEFAULT,
    PCI_EXT_CAP_NEXT_PTR_SHIFT,
    PCI_EXT_CAP_START,
    PCI_EXT_CAP_VERSION_SHIFT,
    PCI_EXT_CONFIG_SPACE_END,
)
from pcileechfwgenerator.pci_capability.core import CapabilityWalker, ConfigSpace
from pcileechfwgenerator.pci_capability.types import CapabilityInfo

# First offset available to the relocated user chain (core DSN owns 0x100-0x10B).
USER_EXT_CAP_START = 0x10C

_AER_CAP_ID = 0x0001
_DSN_CAP_ID = 0x0003
_ARI_CAP_ID = 0x000E
_L1SS_CAP_ID = 0x001E

# AER registers that only hold runtime state. The donor capture is taken from
# a running host, so they carry errors that host logged (and, in the Header
# and TLP Prefix Logs, a TLP with its requester ID and address). A device
# powers on with all of them clear, so the clone must too. Masks and severity
# are kept as captured. Offsets are relative to the capability header.
_AER_UNCOR_STATUS = 0x04
_AER_COR_STATUS = 0x10
_AER_CAP_CTRL = 0x18
# First Error Pointer (4:0), ECRC Generation/Check Enable (6, 8), Multiple
# Header Recording Enable (10), TLP Prefix Log Present (11).
_AER_CAP_CTRL_RUNTIME_BITS = 0x1F | (1 << 6) | (1 << 8) | (1 << 10) | (1 << 11)
# Header Log (0x1C-0x2B), Root Error Command/Status and Error Source ID
# (0x2C-0x37, root ports only) and TLP Prefix Log (0x38-0x47).
_AER_LOG_START = 0x1C
_AER_LOG_END = 0x48

# L1 PM Substates Control 1 enables (PCI-PM L1.2/L1.1, ASPM L1.2/L1.1, Link
# Activation Interrupt). The donor's OS set them; they reset to 0.
_L1SS_CTRL1 = 0x08
_L1SS_CTRL1_ENABLE_BITS = 0x1F

# Structure length to copy when the donor's next-pointer cannot size a
# capability (terminal or pointing backwards). AER spans 0x00-0x47 when every
# optional block is present (Root Port registers, TLP Prefix Log); the generic
# EXT_CAP_SIZE_DEFAULT would cut its Header Log short and let the next
# relocated capability overlap it.
_EXT_CAP_LENGTH_FALLBACK = {_AER_CAP_ID: 0x48}

# Donor capabilities replaced by the core's hard IP.
EXT_CAP_DROP = frozenset({_DSN_CAP_ID})

# Donor capabilities the generated core cannot honour; omitted rather than
# half-cloned: SR-IOV (0x0010), ATS (0x000F), PRI (0x0013), PASID (0x001B),
# Resizable BAR (0x0015), DPC (0x001D), and Multi-Function VC (0x0008, 0x0009;
# a single-function clone must not advertise multi-function VC topology).
EXT_CAP_OMIT = frozenset(
    {0x0008, 0x0009, 0x0010, 0x000F, 0x0013, 0x001B, 0x0015, 0x001D}
)

_HEADER_MASK = 0x000FFFFF  # id + version; clears next-pointer bits 31:20


def _body_length(cap: CapabilityInfo, limit: int) -> int:
    """Bytes to copy for a capability, clamped so offset + length <= limit."""
    if cap.next_ptr > cap.offset:
        length = cap.next_ptr - cap.offset
    else:
        # Terminal (or non-monotonic pointer): conservative fixed length.
        length = max(EXT_CAP_SIZE_DEFAULT, _EXT_CAP_LENGTH_FALLBACK.get(cap.cap_id, 0))
    return max(4, min(length, limit - cap.offset))


def _clear_bits(out: bytearray, off: int, end: int, mask: int) -> None:
    """Clear ``mask`` in the little-endian DWORD at ``off`` if it fits."""
    if off + 4 > end:
        return
    reg = int.from_bytes(out[off : off + 4], "little")
    out[off : off + 4] = (reg & ~mask & 0xFFFFFFFF).to_bytes(4, "little")


def _clear_runtime_state(out: bytearray, cap_id: int, start: int, length: int) -> None:
    """Reset the runtime-only registers of a relocated capability."""
    end = start + length
    if cap_id == _AER_CAP_ID:
        _clear_bits(out, start + _AER_UNCOR_STATUS, end, 0xFFFFFFFF)
        _clear_bits(out, start + _AER_COR_STATUS, end, 0xFFFFFFFF)
        _clear_bits(out, start + _AER_CAP_CTRL, end, _AER_CAP_CTRL_RUNTIME_BITS)
        log_start = start + _AER_LOG_START
        log_end = min(end, start + _AER_LOG_END)
        if log_end > log_start:
            out[log_start:log_end] = bytes(log_end - log_start)
    elif cap_id == _L1SS_CAP_ID:
        _clear_bits(out, start + _L1SS_CTRL1, end, _L1SS_CTRL1_ENABLE_BITS)


def _plan_relocation(cs: ConfigSpace) -> "List[tuple] | None":
    """Return ``(cap, length, new_offset)`` placements, or None without ext space.

    Caps that no longer fit are dropped rather than overflowing the 4KB space.
    """
    size = len(cs)
    limit = min(size, PCI_EXT_CONFIG_SPACE_END)
    if size <= PCI_EXT_CAP_START or limit < USER_EXT_CAP_START + 4:
        return None
    kept: List[CapabilityInfo] = [
        c
        for c in CapabilityWalker(cs).walk_extended_capabilities()
        if c.cap_id not in EXT_CAP_DROP and c.cap_id not in EXT_CAP_OMIT
    ]
    placements = []
    cursor = USER_EXT_CAP_START
    for cap in kept:
        length = _body_length(cap, limit)
        length = min(length, size - cap.offset)
        if cursor + length > limit:
            break
        placements.append((cap, length, cursor))
        cursor += (length + 3) & ~3  # keep DWORD alignment
    return placements


def has_user_extended_caps(config_hex: str) -> bool:
    """Return True if relocation would place any donor capability at 0x10C+.

    Captures of 256 bytes or less have no extended space and return False.
    The DSN (replaced by the hard IP) and the omitted capabilities do not count.
    """
    return bool(_plan_relocation(ConfigSpace(config_hex)))


def build_relocated_extended_config(config_hex: str) -> str:
    """Return a config-space image with the extended chain relocated to 0x10C.

    Inputs of 256 bytes or fewer (no extended space) are returned unchanged.
    """
    cs = ConfigSpace(config_hex)
    placements = _plan_relocation(cs)
    if placements is None:
        return config_hex
    size = len(cs)

    donor = bytes(cs[0:size])
    out = bytearray(size)
    out[:PCI_EXT_CAP_START] = donor[:PCI_EXT_CAP_START]
    dsn_hdr = (
        _DSN_CAP_ID
        | (1 << PCI_EXT_CAP_VERSION_SHIFT)
        | (USER_EXT_CAP_START << PCI_EXT_CAP_NEXT_PTR_SHIFT)
    )
    out[PCI_EXT_CAP_START : PCI_EXT_CAP_START + 4] = dsn_hdr.to_bytes(4, "little")

    for i, (cap, length, new_off) in enumerate(placements):
        out[new_off : new_off + length] = donor[cap.offset : cap.offset + length]
        nxt = placements[i + 1][2] if i + 1 < len(placements) else 0
        hdr = int.from_bytes(donor[cap.offset : cap.offset + 4], "little")
        hdr = (hdr & _HEADER_MASK) | (nxt << PCI_EXT_CAP_NEXT_PTR_SHIFT)
        out[new_off : new_off + 4] = hdr.to_bytes(4, "little")
        if cap.cap_id == _ARI_CAP_ID and length >= 8:
            reg = int.from_bytes(out[new_off + 4 : new_off + 8], "little")
            reg &= ~0xFF00  # clear Next Function Number (bits 15:8)
            out[new_off + 4 : new_off + 8] = reg.to_bytes(4, "little")
        _clear_runtime_state(out, cap.cap_id, new_off, length)

    return out.hex()
