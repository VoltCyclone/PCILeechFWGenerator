"""Tests for the synthetic/placeholder donor-ID rejection helper.

The project rejects synthetic donor data (CONTRIBUTING.md). The fail-fast guards
historically only caught missing/zero IDs; ``is_placeholder_donor_id`` closes
the gap for populated-but-fabricated *pairs* (e.g. the generic fallback
0x8086:0x1234) without rejecting a vendor on its own. Only purely synthetic
sentinels belong in the set — never a real device ID (see constants.py history).
"""

import pytest
from pcileechfwgenerator.device_clone.constants import (
    KNOWN_PLACEHOLDER_IDS,
    is_placeholder_donor_id,
)


class TestIsPlaceholderDonorId:
    @pytest.mark.parametrize(
        "vid,did",
        [
            (0x8086, 0x1234),  # generic fallback
            (0x10EE, 0x0666),  # Xilinx FIFO default
            (0x10EE, 0x0007),  # Xilinx FIFO default
        ],
    )
    def test_known_placeholders_rejected(self, vid, did):
        assert is_placeholder_donor_id(vid, did) is True

    @pytest.mark.parametrize(
        "vid,did",
        [
            (0x1AF4, 0x1041),  # real virtio-net
            (0x8086, 0x10D3),  # real Intel 82574L (not a synthetic default)
            (0x10EC, 0x8139),  # real Realtek RTL8139
            (0x10EC, 0x8168),  # real Realtek RTL8168 — common donor, must NOT be
            #                    blocklisted (tcl_builder default is now 0x8086:0x1234)
            (0x8086, 0x1533),  # real Intel I210 — fallback no longer fabricates it
            (0x10DE, 0x2204),  # real NVIDIA — fallback no longer fabricates it
            (0x8086, 0x2522),  # real Intel NVMe controller — not a fabricated default
            (0x10DE, 0x1B80),  # real NVIDIA GTX 1080
            (0x10EE, 0x7024),  # real Xilinx device
        ],
    )
    def test_real_pairs_accepted(self, vid, did):
        assert is_placeholder_donor_id(vid, did) is False

    def test_vendor_alone_is_not_a_placeholder(self):
        # A real vendor paired with an unrelated device must never be rejected.
        assert is_placeholder_donor_id(0x8086, 0x9999) is False
        assert is_placeholder_donor_id(0x10EC, 0x1234) is False

    def test_accepts_int_and_enum_inputs(self):
        # The set is built from VendorID enum members coerced to int; the
        # function must work for plain ints regardless.
        assert is_placeholder_donor_id(int(0x10EE), int(0x0666)) is True

    def test_tcl_builder_permissive_default_stays_blocklisted(self):
        # SAFETY INVARIANT: tcl_builder's permissive (strict=False) fallback
        # identity must remain a known placeholder, so firmware accidentally
        # built from the default is still rejected by every donor-ID gate. If
        # someone changes the tcl_builder default to a real pair (as the old
        # 0x10EC:0x8168 was), this test fails loudly. tcl_builder does not import
        # from constants, so nothing else couples the two values.
        from pcileechfwgenerator.templating.tcl_builder import (
            DEFAULT_DEVICE_ID,
            DEFAULT_VENDOR_ID,
        )

        assert is_placeholder_donor_id(DEFAULT_VENDOR_ID, DEFAULT_DEVICE_ID) is True

    def test_set_contains_only_pairs(self):
        assert all(
            isinstance(entry, tuple) and len(entry) == 2
            for entry in KNOWN_PLACEHOLDER_IDS
        )


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
