"""Donor-side PCIe capability extraction for the IP override pipeline.

Reads raw config-space bytes (as a hex string) and returns structured donor
capabilities. Pure functions, no I/O, no logging — easy to unit-test against
crafted fixtures.

The keys this module produces are consumed by the override extractor
``donor_pcie_ip_config_from_result`` in
``src/vivado_handling/pcie_ip_donor_override.py``. The override module reads
specific paths in template_context; this module's job is to make sure those
paths exist with real donor values.
"""

from __future__ import annotations

from typing import Optional

from pcileechfwgenerator.pci_capability.constants import \
    TWO_BYTE_HEADER_CAPABILITIES
from pcileechfwgenerator.pci_capability.core import (CapabilityWalker,
                                                     ConfigSpace)

_EXT_CAP_ID_AER = 0x0001
_EXT_CAP_ID_DSN = 0x0003
_EXT_CAP_ID_ARI = 0x000E


def _safe_config_space(hex_data: str) -> Optional[ConfigSpace]:
    """Build a ConfigSpace from hex, returning None on any parse failure."""
    if not isinstance(hex_data, str) or not hex_data:
        return None
    try:
        return ConfigSpace(hex_data)
    except (ValueError, TypeError):
        return None


def extract_dsn_value(hex_data: str) -> Optional[int]:
    """Return the 64-bit Device Serial Number, or None if no DSN cap."""
    cs = _safe_config_space(hex_data)
    if cs is None:
        return None
    try:
        walker = CapabilityWalker(cs)
        for cap in walker.walk_extended_capabilities():
            if cap.cap_id == _EXT_CAP_ID_DSN:
                if not cs.has_data(cap.offset + 12, 0):
                    return None
                lower = cs.read_dword(cap.offset + 4)
                upper = cs.read_dword(cap.offset + 8)
                return (upper << 32) | lower
    except (IndexError, ValueError):
        return None
    return None


def _has_ext_cap(hex_data: str, cap_id: int) -> Optional[bool]:
    """Return True/False if the ext cap is present, None on parse failure."""
    cs = _safe_config_space(hex_data)
    if cs is None:
        return None
    try:
        walker = CapabilityWalker(cs)
        for cap in walker.walk_extended_capabilities():
            if cap.cap_id == cap_id:
                return True
        return False
    except (IndexError, ValueError):
        return None


def extract_aer_supported(hex_data: str) -> Optional[bool]:
    """Return True if AER (ext cap 0x0001) is in the donor's cap chain."""
    return _has_ext_cap(hex_data, _EXT_CAP_ID_AER)


def extract_ari_supported(hex_data: str) -> Optional[bool]:
    """Return True if ARI (ext cap 0x000E) is in the donor's cap chain."""
    return _has_ext_cap(hex_data, _EXT_CAP_ID_ARI)


_PCIE_STD_CAP_ID = 0x10
_DEVCAP2_OFFSET_FROM_CAP_BASE = 0x24

_CTRS_BITS_TO_TOKEN = {
    0b0000: "none",
    0b0001: "A",
    0b0010: "B",
    0b0100: "C",
    0b1000: "D",
    0b0011: "AB",
    0b0110: "BC",
    0b0111: "ABC",
    0b1110: "BCD",
    0b1111: "ABCD",
}


def _find_pcie_cap_offset(cs: ConfigSpace) -> Optional[int]:
    """Return the offset of the PCIe Express standard cap (0x10), or None."""
    try:
        walker = CapabilityWalker(cs)
        for cap in walker.walk_standard_capabilities():
            if cap.cap_id == _PCIE_STD_CAP_ID:
                return cap.offset
    except (IndexError, ValueError):
        return None
    return None


def extract_cpl_timeout_caps(hex_data: str) -> dict:
    """Return cpl_timeout_ranges and cpl_timeout_disable_supported from DevCap2."""
    none_result = {
        "cpl_timeout_ranges": None,
        "cpl_timeout_disable_supported": None,
    }
    cs = _safe_config_space(hex_data)
    if cs is None:
        return none_result

    pcie_cap_off = _find_pcie_cap_offset(cs)
    if pcie_cap_off is None:
        return none_result

    devcap2_off = pcie_cap_off + _DEVCAP2_OFFSET_FROM_CAP_BASE
    try:
        if not cs.has_data(devcap2_off, 4):
            return none_result
        devcap2 = cs.read_dword(devcap2_off)
    except (IndexError, ValueError):
        return none_result

    ctrs_bits = devcap2 & 0x0F
    disable_sup = bool(devcap2 & 0x10)

    return {
        "cpl_timeout_ranges": _CTRS_BITS_TO_TOKEN.get(
            ctrs_bits, f"reserved:{ctrs_bits:04b}"
        ),
        "cpl_timeout_disable_supported": disable_sup,
    }


_STD_CAP_ID_MSI = 0x05


def extract_msi_caps(hex_data: str) -> dict:
    """Return the donor MSI capability shape for the IP override.

    ``msi_supported`` is False when the chain walks cleanly without an MSI cap
    (05h). ``msi_64bit_capable`` is Message Control bit 7, and
    ``msi_multiple_message_capable`` is bits 3:1 (the MMC encoding, 0..5 for
    1..32 vectors). All three are None when the capture does not parse.
    """
    result: dict = {
        "msi_supported": None,
        "msi_64bit_capable": None,
        "msi_multiple_message_capable": None,
    }
    cs = _safe_config_space(hex_data)
    if cs is None:
        return result
    try:
        for cap in CapabilityWalker(cs).walk_standard_capabilities():
            if cap.cap_id != _STD_CAP_ID_MSI:
                continue
            if not cs.has_data(cap.offset + 2, 2):
                return result
            control = cs.read_word(cap.offset + 2)
            return {
                "msi_supported": True,
                "msi_64bit_capable": bool(control & 0x0080),
                "msi_multiple_message_capable": (control >> 1) & 0x7,
            }
    except (IndexError, ValueError):
        return result
    # The walker stops quietly on a looping or out-of-range pointer, so only a
    # list that reaches its terminating 0 proves the donor has no MSI.
    if _std_cap_list_terminates(cs):
        result["msi_supported"] = False
    return result


def _std_cap_list_terminates(cs: ConfigSpace) -> bool:
    """Return True if the standard capability list ends cleanly at a 0 pointer.

    A device without the Capabilities List status bit has an empty list, which
    also counts as clean.
    """
    try:
        if not cs.has_data(0x06, 2) or not cs.read_word(0x06) & 0x0010:
            return True
        if not cs.has_data(0x34, 1):
            return False
        # Same next-pointer rules as CapabilityWalker.walk_standard_capabilities.
        ptr = cs.read_byte(0x34)
        visited = set()
        while ptr:
            if ptr < 0x40 or ptr in visited or not cs.has_data(ptr, 2):
                return False
            visited.add(ptr)
            if cs.read_byte(ptr) in TWO_BYTE_HEADER_CAPABILITIES:
                if not cs.has_data(ptr, 3):
                    return False
                ptr = cs.read_byte(ptr + 2)
            else:
                ptr = cs.read_byte(ptr + 1)
    except (IndexError, ValueError):
        return False
    return True


def extract_donor_capabilities(hex_data: str) -> dict:
    """Extract all donor capabilities relevant to the IP override.

    Keys match what the override extractor reads from template_context
    (for ``dsn_value``) and device_config (for the others). Pure function,
    never raises — caller can splat into device_config.
    """
    cpl = extract_cpl_timeout_caps(hex_data)
    msi = extract_msi_caps(hex_data)
    return {
        "dsn_value": extract_dsn_value(hex_data),
        "supports_aer": extract_aer_supported(hex_data),
        "ari_capable": extract_ari_supported(hex_data),
        "cpl_timeout_ranges": cpl["cpl_timeout_ranges"],
        "cpl_timeout_disable_sup": cpl["cpl_timeout_disable_supported"],
        **msi,
    }
