"""The hard AER stays off and the donor's AER is served from the shadow (RAM-130).

With ``EXT_PCI_CFG_Space_Addr=0x043`` (every board XCI), pcie_7x v3.3 on
Vivado 2026.1 generates, per a probe of the real core:

* ``AER_Enabled=false``: ``DSN_BASE_PTR=0x100``, ``DSN_CAP_NEXTPTR=0x10C``,
  ``AER_CAP_ON=FALSE``.
* ``AER_Enabled=true``: the same DSN, plus ``AER_BASE_PTR=0x10C`` and
  ``AER_CAP_NEXTPTR=0x10C``, so a host's extended walk loops at 0x10C.

The models below use those values. Donor bytes are synthetic and built in-test.
"""

from typing import Dict, List

import pytest
from pcileechfwgenerator.device_clone.extended_config import (
    USER_EXT_CAP_START,
    build_relocated_extended_config,
)
from pcileechfwgenerator.device_clone.writemask_constants import (
    AER_COR_STATUS_RW1C_MASK,
    AER_UNCOR_STATUS_RW1C_MASK,
)
from pcileechfwgenerator.device_clone.writemask_generator import WritemaskGenerator
from pcileechfwgenerator.vivado_handling.fifo_donor_patcher import DonorIDs
from pcileechfwgenerator.vivado_handling.pcie_ip_donor_override import (
    HARD_AER_DISABLED_LINE,
    donor_pcie_ip_config_from_result,
    generate_pcie_ip_override_tcl,
)

AER_ID = 0x0001
DSN_ID = 0x0003
LTR_ID = 0x0018

# Hard DSN as the probe generated it: 0x100-0x10B, next pointer 0x10C.
HARD_DSN_NEXT = 0x10C


def _donor() -> DonorIDs:
    return DonorIDs(
        vendor_id=0x8086,
        device_id=0x1533,
        subsystem_vendor_id=0x8086,
        subsystem_id=0x0001,
        revision_id=0x03,
    )


def _ext_header(cap_id: int, nxt: int, version: int = 1) -> bytes:
    return (cap_id | (version << 16) | (nxt << 20)).to_bytes(4, "little")


def _aer_donor_image(*, aer_terminal: bool = False) -> bytes:
    """Synthetic 4 KiB image: AER@0x100 -> DSN@0x148 -> LTR@0x154.

    With ``aer_terminal`` the donor exposes AER alone (next pointer 0).
    """
    img = bytearray(4096)
    img[0x06] = 0x10  # Status: capabilities list
    if aer_terminal:
        img[0x100:0x104] = _ext_header(AER_ID, 0)
    else:
        img[0x100:0x104] = _ext_header(AER_ID, 0x148)
        img[0x148:0x14C] = _ext_header(DSN_ID, 0x154)
        img[0x154:0x158] = _ext_header(LTR_ID, 0)
        img[0x158:0x15C] = (0x10031003).to_bytes(4, "little")
    # Distinct AER register contents so relocation can be checked byte-for-byte.
    for rel in range(4, 0x2C, 4):
        img[0x100 + rel : 0x104 + rel] = (0xA0000000 | rel).to_bytes(4, "little")
    return bytes(img)


def _scrubbed_aer_body(body: bytes) -> bytes:
    """AER bytes +0x04..+0x2B as relocation leaves them: runtime state cleared.

    Status registers, First Error Pointer, the ECRC/multi-header enables and
    the Header Log reset to 0; masks, severity and capability bits survive.
    """
    out = bytearray(body)

    def dword(rel: int) -> int:
        return int.from_bytes(out[rel - 4 : rel], "little")

    def put(rel: int, value: int) -> None:
        out[rel - 4 : rel] = value.to_bytes(4, "little")

    put(0x04, 0)
    put(0x10, 0)
    put(0x18, dword(0x18) & ~0xD5F)
    out[0x1C - 4 :] = bytes(len(out) - (0x1C - 4))
    return bytes(out)


def _relocated(image: bytes) -> bytes:
    return bytes.fromhex(build_relocated_extended_config(image.hex()))


def _host_view(shadow: bytes, *, hard_aer: bool) -> Dict[int, int]:
    """DWORDs the host reads in 0x100-0xFFF: hard core below 0x10C, shadow above.

    ``hard_aer`` overlays the hard AER the core generates with AER_Enabled=true.
    """
    view = {
        off: int.from_bytes(shadow[off : off + 4], "little")
        for off in range(0x100, 0x1000, 4)
    }
    view[0x100] = int.from_bytes(_ext_header(DSN_ID, HARD_DSN_NEXT), "little")
    if hard_aer:
        view[0x10C] = int.from_bytes(_ext_header(AER_ID, 0x10C), "little")
    return view


def _host_walk(view: Dict[int, int], max_steps: int = 1024) -> List[int]:
    """Walk extended caps from 0x100 like Linux; raise on a revisited offset."""
    seen: List[int] = []
    off = 0x100
    for _ in range(max_steps):
        header = view.get(off, 0)
        if header in (0, 0xFFFFFFFF):
            return seen
        if off in seen:
            raise AssertionError(f"extended capability loop at 0x{off:03X}")
        seen.append(off)
        off = (header >> 20) & 0xFFC
        if off < 0x100:
            return seen
    raise AssertionError("extended walk did not terminate")


class TestOverrideDisablesHardAer:
    @pytest.mark.parametrize("supports_aer", [True, False, None])
    def test_override_emits_aer_disabled(self, supports_aer):
        result = {"template_context": {"device_config": {"supports_aer": supports_aer}}}
        extra = donor_pcie_ip_config_from_result(result)
        tcl = generate_pcie_ip_override_tcl(_donor(), extra=extra)
        assert HARD_AER_DISABLED_LINE == "CONFIG.AER_Enabled false"
        assert "CONFIG.AER_Enabled false" in tcl
        assert "CONFIG.AER_Enabled true" not in tcl

    def test_aer_disable_is_mandatory_without_extra(self):
        tcl = generate_pcie_ip_override_tcl(_donor())
        assert "CONFIG.AER_Enabled false" in tcl
        assert "dict set _pcileech_required CONFIG.AER_Enabled bool" in tcl


class TestRelocatedAer:
    def test_donor_aer_starts_the_user_chain(self):
        donor = _aer_donor_image()
        out = _relocated(donor)
        header = int.from_bytes(
            out[USER_EXT_CAP_START : USER_EXT_CAP_START + 4], "little"
        )
        assert header & 0xFFFF == AER_ID
        assert (header >> 16) & 0xF == 1
        # DSN is dropped (the core owns it), so AER points straight at LTR.
        # The donor's forward pointer (0x148) sizes AER at 0x48 bytes.
        ltr = USER_EXT_CAP_START + 0x48
        assert header >> 20 == ltr
        assert int.from_bytes(out[ltr : ltr + 4], "little") & 0xFFFF == LTR_ID
        assert int.from_bytes(out[ltr : ltr + 4], "little") >> 20 == 0
        # Masks and severity are copied; runtime error state starts clear.
        assert out[USER_EXT_CAP_START + 4 : USER_EXT_CAP_START + 0x2C] == (
            _scrubbed_aer_body(donor[0x104:0x12C])
        )

    def test_terminal_aer_keeps_its_header_log(self):
        donor = _aer_donor_image(aer_terminal=True)
        out = _relocated(donor)
        header = int.from_bytes(
            out[USER_EXT_CAP_START : USER_EXT_CAP_START + 4], "little"
        )
        assert header == AER_ID | (1 << 16)
        # The full 0x48 bytes are placed; the Header Log (to +0x2B) is cleared.
        assert out[USER_EXT_CAP_START + 4 : USER_EXT_CAP_START + 0x2C] == (
            _scrubbed_aer_body(donor[0x104:0x12C])
        )

    def test_backward_pointing_aer_is_not_overlapped(self):
        # LTR@0x100 -> AER@0x180 -> ACS@0x140 (backwards): AER's pointer cannot
        # size it, so ACS must land after AER's full 0x48 bytes.
        img = bytearray(4096)
        img[0x06] = 0x10
        img[0x100:0x104] = _ext_header(LTR_ID, 0x180)
        img[0x180:0x184] = _ext_header(AER_ID, 0x140)
        img[0x140:0x144] = _ext_header(0x000D, 0)
        for rel in range(4, 0x2C, 4):
            img[0x180 + rel : 0x184 + rel] = (0xA0000000 | rel).to_bytes(4, "little")
        out = _relocated(bytes(img))
        aer = USER_EXT_CAP_START + 0x80  # LTR's forward pointer sizes it at 0x80
        header = int.from_bytes(out[aer : aer + 4], "little")
        assert header & 0xFFFF == AER_ID
        assert header >> 20 == aer + 0x48
        assert out[aer + 4 : aer + 0x2C] == _scrubbed_aer_body(bytes(img[0x184:0x1AC]))


class TestHostWalk:
    @pytest.mark.parametrize("aer_terminal", [False, True])
    def test_walk_from_0x100_terminates_with_hard_aer_off(self, aer_terminal):
        shadow = _relocated(_aer_donor_image(aer_terminal=aer_terminal))
        view = _host_view(shadow, hard_aer=False)
        walk = _host_walk(view)
        assert walk[0] == 0x100
        assert walk[1] == USER_EXT_CAP_START
        assert view[USER_EXT_CAP_START] & 0xFFFF == AER_ID
        assert len(walk) == len(set(walk))
        ids = [view[off] & 0xFFFF for off in walk]
        assert ids.count(AER_ID) == 1
        assert ids.count(DSN_ID) == 1

    def test_hard_aer_on_loops_at_0x10c(self):
        # Negative control for _host_walk: it models (rather than exercises)
        # the probed hard-AER self-loop. The production guard is the mandatory
        # CONFIG.AER_Enabled false read-back in the override Tcl.
        shadow = _relocated(_aer_donor_image())
        with pytest.raises(AssertionError, match="loop at 0x10C"):
            _host_walk(_host_view(shadow, hard_aer=True))


class TestRelocatedAerRw1c:
    def test_rw1c_mask_covers_relocated_aer_status(self):
        out = _relocated(_aer_donor_image())
        dword_map = {
            i: int.from_bytes(out[i * 4 : i * 4 + 4], "little") for i in range(1024)
        }
        mask = WritemaskGenerator().build_rw1c_mask(dword_map)
        base = USER_EXT_CAP_START // 4
        assert mask[base + 1] == AER_UNCOR_STATUS_RW1C_MASK
        assert mask[base + 4] == AER_COR_STATUS_RW1C_MASK
        # Masks, severity and control stay plain (non-RW1C).
        for rel in (0, 2, 3, 5, 6):
            assert mask[base + rel] == 0
