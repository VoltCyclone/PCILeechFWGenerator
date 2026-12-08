"""RW1C shadow mask (RAM-129): derivation, writemask coverage, word order,
SV rendering and Stage 2 staging.

Images are synthetic DWORD maps built here; they model capability layouts,
not any particular device.
"""

import logging
import re
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from pcileechfwgenerator.build import FirmwareBuilder
from pcileechfwgenerator.vivado_handling.pcileech_build_integration import (
    CFGSPACE_COE,
    WRITEMASK_COE,
)
from pcileechfwgenerator.device_clone.coe_word_order import bswap32
from pcileechfwgenerator.device_clone.overlay_mapper import PCIeRegisterDefinitions
from pcileechfwgenerator.device_clone.writemask_constants import (
    AER_COR_STATUS_RW1C_MASK,
    AER_ROOT_ERR_STATUS_RW1C_MASK,
    AER_UNCOR_STATUS_RW1C_MASK,
    PCIE_DEVSTA_RW1C_MASK,
    PCIE_LNKSTA_RW1C_MASK,
    PCIE_RTSTA_RW1C_MASK,
    PCIE_SLTSTA_RW1C_MASK,
    PM_PMCSR_RW1C_MASK,
    TYPE0_STATUS_RW1C_MASK,
)
from pcileechfwgenerator.device_clone.writemask_generator import (
    RW1C_MASK_MODULE,
    RW1C_MASK_SV,
    SHADOW_CFG_WINDOWS,
    WritemaskGenerator,
    in_shadow_window,
)
from pcileechfwgenerator.file_management.file_manager import FileManager
from pcileechfwgenerator.file_management.repo_manager import RepoManager
from pcileechfwgenerator.templating.sv_overlay_generator import SVOverlayGenerator
from pcileechfwgenerator.templating.template_renderer import TemplateRenderer
from pcileechfwgenerator.vivado_handling.pcileech_build_integration import (
    BuildArtifactError,
    reconcile_rw1c_mask_source,
)

ENDPOINT = 0x0
ROOT_PORT = 0x4

PME_SUPPORT_ALL = 0xF8000000  # PMC PME_Support D0..D3cold
LINK_BW_NOTIFY = 1 << 21  # LinkCap Link Bandwidth Notification Capability
SLOT_IMPLEMENTED = 1 << 24  # PCIe Capabilities bit 8, in the header DWORD


def _image(
    *,
    pm=0xC0,
    pcie=0xC8,
    aer=0x10C,
    after_aer=0x150,
    port_type=ENDPOINT,
    pme_support=PME_SUPPORT_ALL,
    linkcap=LINK_BW_NOTIFY,
    slot=False,
):
    """Type-0 image: PM -> PCIe v2, ext DSN@0x100 -> AER -> LTR."""
    d = {i: 0 for i in range(1024)}
    d[1] = 0x00100000  # Status: Capabilities List
    first = pm if pm is not None else pcie
    d[0x34 // 4] = first or 0
    if pm is not None:
        d[pm // 4] = pme_support | 0x0003 << 16 | (pcie or 0) << 8 | 0x01
    if pcie is not None:
        header = 0x10 | (0x2 | port_type << 4) << 16
        if slot:
            header |= SLOT_IMPLEMENTED
        d[pcie // 4] = header
        d[pcie // 4 + 3] = linkcap
    if aer is not None:
        d[0x100 // 4] = 0x00010003 | aer << 20  # DSN, next -> AER
        d[aer // 4] = 0x00020001 | (after_aer or 0) << 20
        if after_aer:
            d[after_aer // 4] = 0x00010018  # LTR, end of chain
    return d


def _bits(mask, offset):
    return mask[offset // 4]


# --------------------------------------------------------------------------
# Spec-derived mask (no reachability filter)
# --------------------------------------------------------------------------


def test_endpoint_spec_bits_follow_the_capability_walk():
    mask = WritemaskGenerator().build_rw1c_mask(_image(), windows=None)

    assert _bits(mask, 0x04) == TYPE0_STATUS_RW1C_MASK == 0xF9000000
    assert _bits(mask, 0xC4) == PM_PMCSR_RW1C_MASK == 0x00008000
    assert _bits(mask, 0xC8 + 0x08) == PCIE_DEVSTA_RW1C_MASK
    assert _bits(mask, 0xC8 + 0x10) == 0  # LBMS/LABS: downstream ports only
    assert _bits(mask, 0xC8 + 0x18) == 0  # no slot on an endpoint
    assert _bits(mask, 0xC8 + 0x20) == 0  # no Root Status on an endpoint
    assert _bits(mask, 0x10C + 0x04) == AER_UNCOR_STATUS_RW1C_MASK
    assert _bits(mask, 0x10C + 0x10) == AER_COR_STATUS_RW1C_MASK
    assert _bits(mask, 0x10C + 0x30) == 0  # Root Error Status: root only
    expected = {0x04, 0xC4, 0xD0, 0x110, 0x11C}
    assert {i * 4 for i, bits in enumerate(mask) if bits} == expected


def test_root_port_adds_slot_root_and_aer_root_status():
    image = _image(port_type=ROOT_PORT, slot=True)
    mask = WritemaskGenerator().build_rw1c_mask(image, windows=None)

    assert _bits(mask, 0xC8 + 0x10) == PCIE_LNKSTA_RW1C_MASK == 0xC0000000
    assert _bits(mask, 0xC8 + 0x18) == PCIE_SLTSTA_RW1C_MASK == 0x011F0000
    assert _bits(mask, 0xC8 + 0x20) == PCIE_RTSTA_RW1C_MASK == 0x00010000
    assert _bits(mask, 0x10C + 0x30) == AER_ROOT_ERR_STATUS_RW1C_MASK == 0x7F


def test_root_port_without_slot_has_no_slot_status():
    mask = WritemaskGenerator().build_rw1c_mask(
        _image(port_type=ROOT_PORT, slot=False), windows=None
    )
    assert _bits(mask, 0xC8 + 0x18) == 0
    assert _bits(mask, 0xC8 + 0x20) == PCIE_RTSTA_RW1C_MASK


def test_pme_status_and_link_status_need_their_capability_bits():
    mask = WritemaskGenerator().build_rw1c_mask(
        _image(port_type=ROOT_PORT, pme_support=0, linkcap=0), windows=None
    )
    assert _bits(mask, 0xC4) == 0
    assert _bits(mask, 0xD8) == 0
    assert _bits(mask, 0xD0) == PCIE_DEVSTA_RW1C_MASK


def test_absent_capabilities_give_no_capability_bits():
    image = _image(pm=None, pcie=None, aer=None)
    full = WritemaskGenerator().build_rw1c_mask(image, windows=None)
    assert [i for i, bits in enumerate(full) if bits] == [1]  # Type-0 Status
    assert WritemaskGenerator().build_rw1c_mask(image) == [0] * 1024


def test_aer_grants_stop_at_the_next_extended_capability():
    # Next capability at AER+0x08: Correctable Error Status (+0x10) would
    # land inside it, so only the Uncorrectable Error Status is granted.
    mask = WritemaskGenerator().build_rw1c_mask(
        _image(aer=0x10C, after_aer=0x114), windows=None
    )
    assert _bits(mask, 0x110) == AER_UNCOR_STATUS_RW1C_MASK
    assert _bits(mask, 0x11C) == 0


def test_status_bits_agree_with_overlay_mapper_definitions():
    defs = PCIeRegisterDefinitions
    assert defs.get_status_rw1c_mask() == TYPE0_STATUS_RW1C_MASK >> 16
    aer = defs.AER_CAPABILITY_REGISTERS
    assert aer[0x04].mask == AER_UNCOR_STATUS_RW1C_MASK
    assert aer[0x10].mask == AER_COR_STATUS_RW1C_MASK


# --------------------------------------------------------------------------
# Reachability: only DWORDs the hard IP forwards to the shadow BRAM
# --------------------------------------------------------------------------


def test_shadow_windows_match_board_ip_routing():
    # PCI_CFG_Space_Addr=0x2A and EXT_PCI_CFG_Space_Addr=0x043 (DWORDs).
    assert SHADOW_CFG_WINDOWS == ((0x2A * 4, 0x100), (0x043 * 4, 0x1000))
    assert not in_shadow_window(1)
    assert not in_shadow_window(0xA4 // 4)
    assert in_shadow_window(0xA8 // 4)
    assert not in_shadow_window(0x108 // 4)
    assert in_shadow_window(0x10C // 4)


def test_hard_ip_owned_registers_get_no_rw1c_bits():
    # PM and PCIe where the hard core answers them (0x40/0x60).
    image = _image(pm=0x40, pcie=0x60, aer=None)
    assert WritemaskGenerator().build_rw1c_mask(image) == [0] * 1024


def test_window_filter_is_per_dword():
    # An AER left at 0x100 straddles the hard DSN slot: 0x104 belongs to the
    # hard core, 0x110 is forwarded. Real images relocate AER to >= 0x10C.
    image = _image(aer=None)
    image[0x100 // 4] = 0x00020001
    mask = WritemaskGenerator().build_rw1c_mask(image)
    assert _bits(mask, 0x104) == 0
    assert _bits(mask, 0x110) == AER_COR_STATUS_RW1C_MASK


def test_windowed_mask_keeps_user_space_bits():
    mask = WritemaskGenerator().build_rw1c_mask(_image())
    assert {i * 4 for i, bits in enumerate(mask) if bits} == {
        0xC4,
        0xD0,
        0x110,
        0x11C,
    }


# --------------------------------------------------------------------------
# Writemask consistency and word order
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "image",
    [
        _image(),
        _image(port_type=ROOT_PORT, slot=True),
        _image(pm=0x40, pcie=0x60),
        _image(pm=None, pcie=None, aer=None),
    ],
)
def test_writemask_grants_every_rw1c_bit(image):
    gen = WritemaskGenerator()
    writemask = gen.build_writemask(image)
    rw1c = gen.build_rw1c_mask(image)
    assert all(r & ~w == 0 for r, w in zip(rw1c, writemask))


def test_extended_writemask_opens_only_aer_rw1c_bits():
    gen = WritemaskGenerator()
    image = _image(port_type=ROOT_PORT, slot=True)
    writemask = gen.build_writemask(image)
    rw1c = gen.build_rw1c_mask(image)
    assert writemask[0x100 // 4 :] == rw1c[0x100 // 4 :]


def _sv_words(sv_text):
    return {
        int(index): int(word, 16)
        for index, word in re.findall(r"10'd(\d+): spo_r = 32'h([0-9a-f]{8});", sv_text)
    }


def _coe_words(coe_text):
    body = coe_text.split("memory_initialization_vector=", 1)[1].split(";", 1)[0]
    return [int(t, 16) for t in re.split(r"[,\s]+", body) if t]


def test_sv_words_use_the_writemask_coe_byte_order():
    gen = WritemaskGenerator()
    image = _image(port_type=ROOT_PORT, slot=True)
    rw1c = gen.build_rw1c_mask(image)
    sv = _sv_words(gen.render_rw1c_mask_sv(image))
    wm_coe = _coe_words(gen.render_writemask_coe(image))

    assert set(sv) == {i for i, bits in enumerate(rw1c) if bits}
    for index, word in sv.items():
        # Same serializer: BRAM order is the byte-swapped logical DWORD ...
        assert word == bswap32(rw1c[index])
        # ... and every RW1C bit sits on a writemask DROM bit lane.
        assert word & ~wm_coe[index] == 0
    # PCIe Device Status CED (logical bit 16) is config byte +2 bit 0.
    assert sv[(0xC8 + 0x08) // 4] == 0x00000F00


# --------------------------------------------------------------------------
# Rendered SystemVerilog
# --------------------------------------------------------------------------


@pytest.mark.parametrize("image", [_image(), _image(pm=None, pcie=None, aer=None)])
def test_rendered_sv_is_well_formed(image):
    sv = WritemaskGenerator().render_rw1c_mask_sv(image)
    assert f"module {RW1C_MASK_MODULE}(" in sv
    assert "input  [9:0]  a" in sv and "output [31:0] spo" in sv
    assert sv.count("default: spo_r = 32'h00000000;") == 1
    assert sv.index("case (a)") < sv.index("default:") < sv.index("endcase")
    assert sv.rstrip().endswith("endmodule")
    assert len(_sv_words(sv)) == sum(
        1 for bits in WritemaskGenerator().build_rw1c_mask(image) if bits
    )


def test_template_renders_with_no_context():
    sv = TemplateRenderer().render_template("sv/pcileech_cfgspace_rw1c_mask.sv.j2", {})
    assert "default: spo_r = 32'h00000000;" in sv
    assert "10'd" not in sv


@pytest.mark.skipif(shutil.which("verilator") is None, reason="verilator missing")
@pytest.mark.parametrize("image", [_image(port_type=ROOT_PORT, slot=True), {}])
def test_rendered_sv_lints_clean(tmp_path, image):
    sv_path = tmp_path / RW1C_MASK_SV
    sv_path.write_text(WritemaskGenerator().render_rw1c_mask_sv(image))
    proc = subprocess.run(
        [shutil.which("verilator"), "--lint-only", "-Wall", str(sv_path)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def test_overlay_generator_renders_from_the_bram_order_image():
    gen = WritemaskGenerator()
    image = _image()
    words = ",\n".join(f"{bswap32(image[i]):08x}" for i in range(1024))
    coe = (
        "; shadow BRAM byte order\n"
        "memory_initialization_radix=16;\n"
        "memory_initialization_vector=\n" + words + ";\n"
    )
    overlay = SVOverlayGenerator(TemplateRenderer(), logging.getLogger("test"))
    assert overlay._generate_rw1c_mask_sv(coe) == {
        RW1C_MASK_SV: gen.render_rw1c_mask_sv(gen.parse_cfg_space(coe))
    }


# --------------------------------------------------------------------------
# Stage 2 staging
# --------------------------------------------------------------------------

_INSTANTIATES = (
    "module pcileech_mem_wrap(input clk);\n"
    "    wire [31:0] rw1c;\n"
    "    pcileech_cfgspace_rw1c_mask i_rw1c(.a(10'd0), .spo(rw1c));\n"
    "endmodule\n"
)
_BOARD_DEFAULT = (
    "module pcileech_cfgspace_rw1c_mask(input [9:0] a, output [31:0] spo);\n"
    "    bit [31:0] spo_r;\n"
    "    always_comb begin case (a) default: spo_r = 32'h00000000; endcase end\n"
    "    assign spo = spo_r;\n"
    "endmodule\n"
)


@pytest.fixture
def board_copy(tmp_path, monkeypatch):
    board = tmp_path / "repo" / "board"
    (board / "src").mkdir(parents=True)
    monkeypatch.setattr(RepoManager, "ensure_repo", lambda: board.parent)
    monkeypatch.setattr(RepoManager, "get_board_path", lambda *a, **k: board)
    monkeypatch.setattr(RepoManager, "get_xdc_files", lambda *a, **k: [])
    out = tmp_path / "output"
    (out / "src").mkdir(parents=True)
    generated = WritemaskGenerator().render_rw1c_mask_sv(_image())
    (out / "src" / RW1C_MASK_SV).write_text(generated)
    return board, out, generated


def _stage(board, out):
    gen = WritemaskGenerator()
    image = _image(port_type=ROOT_PORT, slot=True)
    cfgspace = gen._format_writemask_coe([image[i] for i in range(1024)])
    builder = SimpleNamespace(
        config=SimpleNamespace(output_dir=out),
        _generated_sources={RW1C_MASK_SV},
        _generated_memories={
            CFGSPACE_COE: cfgspace,
            WRITEMASK_COE: gen.render_writemask_coe(image),
        },
    )
    builder._drop_rw1c_writemask_grants = (
        lambda src_dir: FirmwareBuilder._drop_rw1c_writemask_grants(builder, src_dir)
    )
    builder._staged_board_files = FileManager(out).copy_pcileech_sources(
        "board", generated=builder._generated_sources
    )
    FirmwareBuilder._reconcile_rw1c_mask(builder)
    _stage.memories = builder._generated_memories
    staged = set(builder._generated_sources)
    for key in ("systemverilog", "verilog", "packages"):
        staged.update(Path(p).name for p in builder._staged_board_files[key])
    return staged


def test_generated_mask_replaces_board_default_once(board_copy):
    board, out, generated = board_copy
    (board / "src" / "pcileech_tlps128_cfgspace_shadow.sv").write_text(_INSTANTIATES)
    (board / "src" / RW1C_MASK_SV).write_text(_BOARD_DEFAULT)

    staged = _stage(board, out)

    assert (out / "src" / RW1C_MASK_SV).read_text() == generated
    assert RW1C_MASK_SV in staged
    assert not (out / "src" / "pcileech_cfgspace_rw1c_mask_board_modules.sv").exists()
    definitions = [
        name
        for name in staged
        if re.search(
            rf"^\s*module\s+{RW1C_MASK_MODULE}\b",
            (out / "src" / name).read_text(),
            re.MULTILINE,
        )
    ]
    assert definitions == [RW1C_MASK_SV]


def test_older_board_without_rw1c_drops_the_generated_module(board_copy):
    board, out, _ = board_copy
    # Mentioned only in a comment: still not instantiated.
    (board / "src" / "pcileech_tlps128_cfgspace_shadow.sv").write_text(
        "// pcileech_cfgspace_rw1c_mask arrives later\nmodule shadow; endmodule\n"
    )

    staged = _stage(board, out)

    assert RW1C_MASK_SV not in staged
    assert not (out / "src" / RW1C_MASK_SV).exists()
    # Without the RTL module the writemask falls back to read-only status.
    gen = WritemaskGenerator()
    image = _image(port_type=ROOT_PORT, slot=True)
    expected = gen.render_writemask_coe(image, include_rw1c=False)
    assert _stage.memories[WRITEMASK_COE] == expected
    assert (out / "src" / WRITEMASK_COE).read_text() == expected
    assert expected != gen.render_writemask_coe(image)


def test_kept_module_keeps_writemask_grants(board_copy):
    board, out, _ = board_copy
    (board / "src" / "shadow.sv").write_text(_INSTANTIATES)
    _stage(board, out)
    image = _image(port_type=ROOT_PORT, slot=True)
    assert _stage.memories[WRITEMASK_COE] == WritemaskGenerator().render_writemask_coe(
        image
    )


def test_second_definition_of_the_module_is_rejected(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / RW1C_MASK_SV).write_text("module pcileech_cfgspace_rw1c_mask(); endmodule\n")
    (src / "shadow.sv").write_text(_INSTANTIATES + _BOARD_DEFAULT)
    with pytest.raises(BuildArtifactError, match="also defines"):
        reconcile_rw1c_mask_source(src, {RW1C_MASK_SV, "shadow.sv"})


def test_component_fills_in_when_overlay_has_no_rw1c_module(tmp_path, monkeypatch):
    written = {}

    class _FM:
        def write_systemverilog_modules(self, modules):
            written.update(modules)
            return list(modules), []

    builder = SimpleNamespace(
        config=SimpleNamespace(output_dir=tmp_path),
        file_manager=_FM(),
        logger=logging.getLogger("test"),
        _collect_generated_memories=lambda result: {},
    )
    FirmwareBuilder._write_modules(
        builder,
        {
            "systemverilog_modules": {"x.sv": "module x; endmodule\n"},
            "firmware_components": {"rw1c_mask_sv": "module m; endmodule\n"},
        },
    )
    assert written[RW1C_MASK_SV] == "module m; endmodule\n"
    assert RW1C_MASK_SV in builder._generated_sources
