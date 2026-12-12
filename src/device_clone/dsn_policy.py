"""Decide which Device Serial Number the clone's hard DSN capability reports.

On 7-series the pcie_7x hard DSN at 0x100 reports the core cfg_dsn port. The
user extended config space (0x10C+) only exists while that capability is on,
so the policy trades DSN fidelity against keeping the donor's relocated
extended chain.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Optional

DSN_MASK = 0xFFFFFFFFFFFFFFFF


@dataclass(frozen=True)
class CloneDsn:
    """Hard DSN state for a clone.

    ``source`` is ``donor`` (the donor's own DSN), ``deterministic`` (the donor
    has none, but the capability stays on to keep its extended chain),
    ``unverified`` (the capture did not say whether the donor has extended
    caps, so the capability stays on with the deterministic value) or
    ``disabled`` (the capability is off and ``value`` is 0).
    """

    enabled: bool
    value: int
    source: str


def deterministic_dsn(
    vendor_id: int, device_id: int, subsystem_vendor_id: int, subsystem_id: int
) -> int:
    """Derive a stable DSN from the donor IDs for a donor that has none.

    The same IDs always give the same value. The lower dword holds the vendor
    ID in bits [23:0] and a hash byte in bits [31:24]. The upper dword is hash.
    """
    seed = (
        f"PCILeech_DSN_{vendor_id:04X}_{device_id:04X}_"
        f"{subsystem_vendor_id:04X}_{subsystem_id:04X}"
    )
    digest = hashlib.sha256(seed.encode()).digest()
    upper = int.from_bytes(digest[0:4], byteorder="big")
    oui = vendor_id & 0xFFFF
    lower = ((digest[9] & 0xFF) << 24) | (oui & 0xFFFFFF)
    value = (upper << 32) | lower
    if value == 0:
        value = 0x0001000000000001
    return value


def resolve_clone_dsn(
    donor_dsn: Optional[int],
    *,
    has_user_ext_caps: Optional[bool],
    vendor_id: int,
    device_id: int,
    subsystem_vendor_id: int,
    subsystem_id: int,
) -> CloneDsn:
    """Pick the hard DSN state and the cfg_dsn value for a clone.

    A donor DSN keeps the capability and reports that value. No DSN and no
    extended caps to serve turns the capability off and reports 0. No DSN with
    extended caps to serve keeps the capability, because turning it off drops
    the whole relocated chain, and reports the deterministic value. An unknown
    ``has_user_ext_caps`` (None) counts as having caps, so the chain is kept.
    """
    if donor_dsn is not None:
        if not 0 <= donor_dsn <= DSN_MASK:
            raise ValueError(f"donor DSN 0x{donor_dsn:X} does not fit in 64 bits")
        return CloneDsn(enabled=True, value=donor_dsn, source="donor")
    if has_user_ext_caps is False:
        return CloneDsn(enabled=False, value=0, source="disabled")
    return CloneDsn(
        enabled=True,
        value=deterministic_dsn(
            vendor_id, device_id, subsystem_vendor_id, subsystem_id
        ),
        source="unverified" if has_user_ext_caps is None else "deterministic",
    )
