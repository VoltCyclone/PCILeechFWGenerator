"""Tests for the expanded PCIe IP donor override (gaps A4/A6/A7/A8/C1/C2/C3/D2).

The original five-ID override is covered by test_pcie_ip_donor_override.py.
This module tests the additional CONFIG.* keys we emit when the donor profile
exposes class code, MPS, MSI-X layout, link speed/width, AER, ARI,
completion-timeout, and DSN values.
"""

import sys
import textwrap
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

project_root = Path(__file__).parent.parent.resolve()
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

from pcileechfwgenerator.device_clone.msix_subsystem import plan_msix_subsystem
from pcileechfwgenerator.vivado_handling import pcie_ip_donor_override as override
from pcileechfwgenerator.vivado_handling.fifo_donor_patcher import DonorIDs
from pcileechfwgenerator.vivado_handling.pcie_ip_donor_override import (
    DonorPCIeIPConfig,
    generate_pcie_ip_override_tcl,
)


def _intel_donor() -> DonorIDs:
    return DonorIDs(
        vendor_id=0x8086,
        device_id=0x1533,
        subsystem_vendor_id=0x8086,
        subsystem_id=0x0001,
        revision_id=0x03,
    )


def _decide(result, generated):
    """Record the generation-time decision, as the generator does."""
    if generated:
        plan = plan_msix_subsystem(result, board_error=None)
        result["template_context"]["msix_subsystem"] = plan.to_context()
        # A real generated build emits the MSI-X controller RTL; the IP
        # override requires it before advertising the capability.
        result.setdefault("systemverilog_modules", {}).update(
            {
                "pcileech_tlps128_bar_controller.sv": "// controller",
                "pcileech_msix_bar_router.sv": "// router",
                "pcie_msix.v": "// core",
            }
        )
    return result


def _msix_result(enabled=False, source="parsed"):
    fields = dict(
        enabled=enabled,
        is_valid=True,
        table_size=65,
        table_bir=2,
        table_offset=0x2000,
        pba_bir=2,
        pba_offset=0x3000,
    )
    result = {
        "msix_data": fields,
        "template_context": {
            "bar_config": {
                "primary_bar": 1,
                "served_bar_index": 2,
                "bars": [
                    {"index": 0, "size": 0x1000, "is_memory": True},
                    {"index": 2, "size": 0x4000, "is_memory": True, "is_64bit": True},
                ],
            },
        },
    }
    if source != "parsed":
        raw = bytearray(256)
        raw[6], raw[0x34], raw[0x40] = 0x10, 0x40, 0x11
        raw[0x42:0x44] = (64 | (int(enabled) << 15)).to_bytes(2, "little")
        raw[0x44:0x48] = (0x2002).to_bytes(4, "little")
        raw[0x48:0x4C] = (0x3002).to_bytes(4, "little")
        if source == "result":
            result["config_space_data"] = {"config_space_hex": raw.hex()}
        else:
            result["template_context"]["config_space"] = {"raw_data": raw.hex()}
    return result


@pytest.mark.parametrize("source", ["parsed", "result", "context"])
@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("generated", [True, False])
def test_msix_advertisement_depends_on_generation_not_capture(
    monkeypatch, caplog, source, enabled, generated
):
    cfg = override.donor_pcie_ip_config_from_result(
        _decide(_msix_result(enabled, source), generated)
    )
    lines = override._format_extra_config_lines(cfg)
    assert cfg.msix_enabled is generated
    if generated:
        assert set(line for line in lines if "MSIx_" in line) == {
            "CONFIG.MSIx_Enabled true",
            "CONFIG.MSIx_Table_Size 41",
            "CONFIG.MSIx_Table_BIR BAR_3:2",
            "CONFIG.MSIx_Table_Offset 2000",
            "CONFIG.MSIx_PBA_BIR BAR_3:2",
            "CONFIG.MSIx_PBA_Offset 3000",
        }
        assert not caplog.records
    else:
        assert [line for line in lines if "MSIx_" in line] == [
            "CONFIG.MSIx_Enabled false"
        ]
        warnings = [r for r in caplog.records if r.levelname == "WARNING"]
        assert len(warnings) == 1
        assert (
            "MSI-X capability is not advertised because the MSI-X subsystem is not generated"
            in warnings[0].message
        )


@pytest.mark.parametrize(
    "changes,reason",
    [
        ({"pba_offset": None}, "malformed MSI-X layout"),
        ({"pba_offset": 0x2000}, "overlaps"),
        ({"pba_offset": 0x3FF8}, "exceeds"),
        ({"table_bir": 0}, "must share that BAR"),
        ({"table_bir": 3}, "upper half"),
        ({"pba_bir": 6}, "reserved"),
        ({"pba_offset": 0x3004}, "aligned"),
        ({"table_size": 2049}, "malformed MSI-X layout"),
        ({"is_valid": False}, "failed validation"),
    ],
)
def test_msix_invalid_layout_disables_without_partial_fields(
    monkeypatch, caplog, changes, reason
):
    result = _msix_result()
    result["msix_data"].update(changes)
    cfg = override.donor_pcie_ip_config_from_result(_decide(result, True))
    assert cfg.msix_enabled is False
    assert all(
        getattr(cfg, field) is None
        for field in (
            "msix_table_size",
            "msix_table_bir",
            "msix_table_offset",
            "msix_pba_bir",
            "msix_pba_offset",
        )
    )
    assert [
        line for line in override._format_extra_config_lines(cfg) if "MSIx_" in line
    ] == ["CONFIG.MSIx_Enabled false"]
    assert reason in caplog.text


@pytest.mark.parametrize("generated", [True, False])
@pytest.mark.parametrize("raw", [None, bytes(256).hex()])
def test_absent_msix_emits_no_properties(monkeypatch, caplog, generated, raw):
    result = _decide(
        {"config_space_data": {"config_space_hex": raw}, "template_context": {}},
        generated,
    )
    cfg = override.donor_pcie_ip_config_from_result(result)
    assert cfg.msix_enabled is None
    assert not any("MSIx_" in line for line in override._format_extra_config_lines(cfg))
    assert not caplog.records


def test_msix_prefers_captured_bytes_over_parsed_runtime_fields(monkeypatch):
    result = _msix_result(source="result")
    result["msix_data"].update(table_size=1, pba_offset=0, enabled=True)
    cfg = override.donor_pcie_ip_config_from_result(_decide(result, True))
    assert cfg.msix_enabled is True
    assert cfg.msix_table_size == 65
    assert cfg.msix_pba_offset == 0x3000


def test_msix_without_served_bar_is_disabled(monkeypatch, caplog):
    result = _msix_result()
    result["template_context"].pop("bar_config")
    assert (
        override.donor_pcie_ip_config_from_result(_decide(result, True)).msix_enabled
        is False
    )
    assert "served BAR aperture is unavailable" in caplog.text


class TestDonorPCIeIPConfigDataclass:
    def test_all_fields_default_to_none(self):
        cfg = DonorPCIeIPConfig()
        # Every field must default to None so a partial donor profile is
        # safe — None means "don't emit a CONFIG.<key> line for this".
        assert cfg.class_code is None
        assert cfg.max_payload_size is None
        assert cfg.link_speed is None
        assert cfg.link_width is None
        assert cfg.msix_enabled is None
        assert cfg.msix_table_size is None
        assert cfg.msix_table_bir is None
        assert cfg.msix_table_offset is None
        assert cfg.msix_pba_bir is None
        assert cfg.msix_pba_offset is None
        assert cfg.ari_forwarding_supported is None
        assert cfg.cpl_timeout_ranges is None
        assert cfg.cpl_timeout_disable_supported is None
        assert cfg.dsn_enabled is None

    def test_is_frozen(self):
        cfg = DonorPCIeIPConfig()
        with pytest.raises(FrozenInstanceError):
            cfg.class_code = 0x020000  # type: ignore[misc]


class TestGenerateTclWithEmptyExtra:
    """An all-None extra must produce exactly the same output as no extra at all."""

    def test_none_extra_matches_baseline(self):
        baseline = generate_pcie_ip_override_tcl(_intel_donor())
        with_empty = generate_pcie_ip_override_tcl(
            _intel_donor(), extra=DonorPCIeIPConfig()
        )
        assert baseline == with_empty


class TestExtraEmissionMechanism:
    """The TCL builder emits one CONFIG.<key> line per non-None extra field."""

    def test_omits_keys_for_none_fields(self):
        # An extra with every field None adds no donor CONFIG.* lines; only the
        # five IDs and the always-off hard AER remain.
        tcl = generate_pcie_ip_override_tcl(_intel_donor(), extra=DonorPCIeIPConfig())
        config_lines = [
            line.strip()
            for line in tcl.splitlines()
            if line.strip().startswith("CONFIG.")
        ]
        assert len(config_lines) == 6  # Vendor, Device, SVID, SID, Rev, AER off
        assert config_lines[-1] == "CONFIG.AER_Enabled false"

    def test_applies_properties_resiliently_not_atomically(self):
        # Each CONFIG.* is applied under its own catch, not as one atomic
        # set_property -dict. The CONFIG.* names a core exposes vary by IP
        # version and between cores, so an atomic dict would abort the whole
        # override — losing the donor IDs — on the first name the core doesn't
        # define.
        tcl = generate_pcie_ip_override_tcl(_intel_donor())
        assert "set_property -dict" not in tcl
        assert "catch {set_property" in tcl
        # CONFIG.* are foreach {key value} tokens, so no continuation backslash.
        for line in tcl.splitlines():
            stripped = line.rstrip()
            if stripped.startswith("CONFIG."):
                assert not stripped.endswith(
                    "\\"
                ), f"stray line-continuation backslash: {line!r}"
                assert (
                    len(stripped.split()) == 2
                ), f"CONFIG line must be a 'key value' token pair: {line!r}"

    def test_identity_failure_aborts_but_optional_failure_only_warns(self):
        # A failed identity set_property must abort (error) so the build never
        # ships stock Xilinx IDs; optional/version-variant params only warn.
        extra = DonorPCIeIPConfig(class_code=0x020000, link_width=1)
        tcl = generate_pcie_ip_override_tcl(_intel_donor(), extra=extra)
        # The five identity fields collect into the fatal list; optional ones
        # into the warn list, and only the fatal list raises a Tcl error.
        assert "_pcileech_id_failed" in tcl
        assert 'error "PCILeechFWGenerator: mandatory donor IP override failed' in tcl
        assert 'puts "WARNING: PCILeechFWGenerator donor override skipped' in tcl
        # Identity fields appear before the error branch; optional ones feed the
        # warn-only list.
        id_idx = tcl.index("CONFIG.Vendor_ID")
        extra_idx = tcl.index("CONFIG.Class_Code_Base")
        err_idx = tcl.index("refusing to build firmware with stock Xilinx IDs")
        assert id_idx < extra_idx < err_idx

    def test_preflights_each_key_against_the_ip_property_list(self):
        # The hard pcie_7x core exposes neither LINK_CAP_MAX_LINK_SPEED/WIDTH
        # on some versions. Setting a name the core doesn't define makes Vivado
        # log ERROR [Vivado 12-4371/12-1342], which the post-build reporter
        # then escalates even though the catch keeps it non-fatal. The override
        # must skip a property the IP doesn't list rather than attempt it.
        extra = DonorPCIeIPConfig(
            class_code=0x020000,
            bar_aperture_size=0x1000,
            bar_is_memory=True,
            link_speed=3,
            link_width=1,
        )
        tcl = generate_pcie_ip_override_tcl(_intel_donor(), extra=extra)
        # The IP's own property list is read once and consulted per key.
        assert "list_property $_pcileech_ip" in tcl
        assert "lsearch -exact $_pcileech_ip_props $_pcileech_k" in tcl

    def test_absent_optional_key_is_skipped_quietly_not_set(self):
        # An optional field the core doesn't expose lands on the skipped list
        # (INFO, left at default), never the mandatory-abort path.
        tcl = generate_pcie_ip_override_tcl(_intel_donor())
        skip_branch = tcl.index("lappend _pcileech_skipped")
        guard = tcl.index("lsearch -exact $_pcileech_ip_props")
        continue_idx = tcl.index("continue", skip_branch)
        # The skip is inside the preflight guard and short-circuits with
        # continue, so set_property never runs for an absent optional key.
        assert guard < skip_branch < continue_idx
        assert 'puts "INFO: PCILeechFWGenerator donor override left' in tcl

    def test_absent_mandatory_key_still_aborts(self):
        # A mandatory identity key the IP doesn't list must feed the fatal
        # list, not be silently skipped — the build must never ship stock IDs.
        tcl = generate_pcie_ip_override_tcl(_intel_donor())
        # Inside the preflight guard, the mandatory branch records a fatal.
        guard_idx = tcl.index("lsearch -exact $_pcileech_ip_props")
        tail = tcl[guard_idx:]
        assert (
            'lappend _pcileech_id_failed "$_pcileech_k (not exposed by this IP)"'
            in tail
        )
        assert 'error "PCILeechFWGenerator: mandatory donor IP override failed' in tcl

    def test_suppresses_benign_config_errors_around_the_write_loop(self):
        # The presence preflight skips an ABSENT param (12-4371), but a param
        # that is present-but-read-only (e.g. LINK_CAP_MAX_LINK_WIDTH on Vivado
        # 2023's pcie_7x) is listed, so the preflight can't skip it and
        # set_property still logs [Vivado 12-4372]/[12-1342]. The override must
        # suppress those benign IDs around the loop so the post-build reporter
        # does not escalate a non-fatal CONFIG mismatch, then reset them.
        tcl = generate_pcie_ip_override_tcl(_intel_donor())
        for msg_id in ("12-4371", "12-4372", "12-1342"):
            assert msg_id in tcl
        suppress = tcl.index("set_msg_config -id $_pcileech_msg -suppress")
        write_loop = tcl.index("foreach {_pcileech_k _pcileech_v}")
        reset = tcl.index("reset_msg_config -id $_pcileech_msg -suppress")
        abort = tcl.index(
            'error "PCILeechFWGenerator: mandatory donor IP override failed'
        )
        # Suppress before the loop, reset after it, and reset before the
        # mandatory abort so our own clear error is the only one that survives.
        assert suppress < write_loop < reset < abort
        # Best-effort: a version that lacks the message-config form must not
        # abort the source, so the calls are wrapped in catch.
        assert "catch {set_msg_config -id $_pcileech_msg -suppress}" in tcl
        assert "catch {reset_msg_config -id $_pcileech_msg -suppress}" in tcl


class TestClassCodeEmission:
    def test_emits_three_class_code_keys_when_set(self):
        # 0x020000 = Ethernet controller (Intel 82574L donor)
        extra = DonorPCIeIPConfig(class_code=0x020000)
        tcl = generate_pcie_ip_override_tcl(_intel_donor(), extra=extra)
        # Xilinx wants two-hex-digit strings, no 0x prefix.
        assert "CONFIG.Class_Code_Base 02" in tcl
        assert "CONFIG.Class_Code_Sub 00" in tcl
        assert "CONFIG.Class_Code_Interface 00" in tcl

    def test_nvme_class_code_unpacks_correctly(self):
        # 0x010802 = NVMe (base=01 mass storage, sub=08 NVM, interface=02 NVMe)
        extra = DonorPCIeIPConfig(class_code=0x010802)
        tcl = generate_pcie_ip_override_tcl(_intel_donor(), extra=extra)
        assert "CONFIG.Class_Code_Base 01" in tcl
        assert "CONFIG.Class_Code_Sub 08" in tcl
        assert "CONFIG.Class_Code_Interface 02" in tcl

    def test_class_code_none_emits_nothing(self):
        tcl = generate_pcie_ip_override_tcl(_intel_donor(), extra=DonorPCIeIPConfig())
        assert "Class_Code_Base" not in tcl
        assert "Class_Code_Sub" not in tcl
        assert "Class_Code_Interface" not in tcl

    def test_class_code_out_of_range_raises(self):
        # 24-bit field; values that don't fit must surface, not silently truncate.
        with pytest.raises(ValueError):
            generate_pcie_ip_override_tcl(
                _intel_donor(),
                extra=DonorPCIeIPConfig(class_code=0x1000000),
            )


class TestMaxPayloadSizeEmission:
    @pytest.mark.parametrize(
        "mps,token",
        [
            (128, "128_bytes"),
            (256, "256_bytes"),
            (512, "512_bytes"),
            (1024, "1024_bytes"),
            (2048, "2048_bytes"),
            (4096, "4096_bytes"),
        ],
    )
    def test_emits_valid_mps_token(self, mps, token):
        extra = DonorPCIeIPConfig(max_payload_size=mps)
        tcl = generate_pcie_ip_override_tcl(_intel_donor(), extra=extra)
        assert f"CONFIG.Max_Payload_Size {token}" in tcl

    def test_invalid_mps_raises(self):
        # Anything not in the Xilinx-accepted set must fail loudly rather
        # than silently emitting a token Vivado will reject during IP elab.
        with pytest.raises(ValueError):
            generate_pcie_ip_override_tcl(
                _intel_donor(), extra=DonorPCIeIPConfig(max_payload_size=384)
            )

    def test_none_emits_nothing(self):
        tcl = generate_pcie_ip_override_tcl(_intel_donor(), extra=DonorPCIeIPConfig())
        assert "Max_Payload_Size" not in tcl


class TestLinkCapEmission:
    @pytest.mark.parametrize(
        "gen,encoded",
        [
            (1, 1),  # Gen1 -> 2.5 GT/s -> encoding 1
            (2, 2),  # Gen2 -> 5.0 GT/s -> encoding 2
            (3, 4),  # Gen3 -> 8.0 GT/s -> encoding 4
            (4, 8),  # Gen4 -> 16.0 GT/s -> encoding 8
        ],
    )
    def test_emits_link_speed_per_pcie_encoding(self, gen, encoded):
        extra = DonorPCIeIPConfig(link_speed=gen)
        tcl = generate_pcie_ip_override_tcl(_intel_donor(), extra=extra)
        assert f"CONFIG.LINK_CAP_MAX_LINK_SPEED {encoded}" in tcl

    def test_invalid_link_speed_raises(self):
        with pytest.raises(ValueError):
            generate_pcie_ip_override_tcl(
                _intel_donor(), extra=DonorPCIeIPConfig(link_speed=6)
            )

    def test_emits_link_speed_code_directly_when_set(self):
        # Direct spec-encoded value (skips the generation→encoding map).
        extra = DonorPCIeIPConfig(link_speed_code=4)
        tcl = generate_pcie_ip_override_tcl(_intel_donor(), extra=extra)
        assert "CONFIG.LINK_CAP_MAX_LINK_SPEED 4" in tcl

    def test_raises_if_both_link_speed_and_link_speed_code_set(self):
        with pytest.raises(ValueError, match=r"link_speed.*link_speed_code"):
            generate_pcie_ip_override_tcl(
                _intel_donor(),
                extra=DonorPCIeIPConfig(link_speed=3, link_speed_code=4),
            )

    @pytest.mark.parametrize("bad_code", [3, 5, 6, 7, 9, 17])
    def test_invalid_link_speed_code_raises(self, bad_code):
        # Spec-encoded value must be one of {1, 2, 4, 8, 16}.
        with pytest.raises(ValueError):
            generate_pcie_ip_override_tcl(
                _intel_donor(),
                extra=DonorPCIeIPConfig(link_speed_code=bad_code),
            )

    @pytest.mark.parametrize("width", [1, 2, 4, 8, 16])
    def test_emits_link_width_as_integer(self, width):
        extra = DonorPCIeIPConfig(link_width=width)
        tcl = generate_pcie_ip_override_tcl(_intel_donor(), extra=extra)
        assert f"CONFIG.LINK_CAP_MAX_LINK_WIDTH {width}" in tcl

    def test_invalid_link_width_raises(self):
        with pytest.raises(ValueError):
            generate_pcie_ip_override_tcl(
                _intel_donor(), extra=DonorPCIeIPConfig(link_width=3)
            )

    def test_none_emits_neither(self):
        tcl = generate_pcie_ip_override_tcl(_intel_donor(), extra=DonorPCIeIPConfig())
        # Assert on the emitted CONFIG.* setter, not the bare name — the
        # preflight comment mentions these parameters by name.
        assert "CONFIG.LINK_CAP_MAX_LINK_SPEED" not in tcl
        assert "CONFIG.LINK_CAP_MAX_LINK_WIDTH" not in tcl


class TestMsixBundleEmission:
    def test_emits_full_bundle_when_enabled(self):
        extra = DonorPCIeIPConfig(
            msix_enabled=True,
            msix_table_size=16,
            msix_table_bir=2,
            msix_table_offset=0x2000,
            msix_pba_bir=2,
            msix_pba_offset=0x3000,
        )
        tcl = generate_pcie_ip_override_tcl(_intel_donor(), extra=extra)
        assert "CONFIG.MSIx_Enabled true" in tcl
        # The IP reads these as hex: 16 vectors, offsets 0x2000 / 0x3000.
        assert "CONFIG.MSIx_Table_Size 10" in tcl
        assert "CONFIG.MSIx_Table_BIR BAR_2" in tcl
        assert "CONFIG.MSIx_Table_Offset 2000" in tcl
        assert "CONFIG.MSIx_PBA_BIR BAR_2" in tcl
        assert "CONFIG.MSIx_PBA_Offset 3000" in tcl

    def test_emits_disabled_when_explicit_false(self):
        # An explicit msix_enabled=False asserts the donor has no MSI-X; emit
        # only the enable=false line and skip the layout fields.
        extra = DonorPCIeIPConfig(msix_enabled=False)
        tcl = generate_pcie_ip_override_tcl(_intel_donor(), extra=extra)
        assert "CONFIG.MSIx_Enabled false" in tcl
        assert "MSIx_Table_Size" not in tcl
        assert "MSIx_Table_BIR" not in tcl

    def test_raises_when_enabled_but_layout_missing(self):
        # Match pins the actual contract — the error must enumerate the
        # missing fields via "missing: ..." (UX win for partial donor profiles).
        with pytest.raises(ValueError, match=r"missing: msix_table_size"):
            generate_pcie_ip_override_tcl(
                _intel_donor(),
                extra=DonorPCIeIPConfig(msix_enabled=True),
            )

    @pytest.mark.parametrize("bad_bir", [-1, 6, 8])
    def test_raises_on_invalid_bir(self, bad_bir):
        with pytest.raises(ValueError):
            generate_pcie_ip_override_tcl(
                _intel_donor(),
                extra=DonorPCIeIPConfig(
                    msix_enabled=True,
                    msix_table_size=4,
                    msix_table_bir=bad_bir,
                    msix_table_offset=0,
                    msix_pba_bir=0,
                    msix_pba_offset=0x1000,
                ),
            )

    def test_raises_on_zero_table_size(self):
        # The PCIe spec encodes MSI-X table size as N-1, so size=0 means a
        # single-vector device. We expect callers to feed the post-decoded
        # vector count (>=1); zero is meaningless and likely a bug.
        with pytest.raises(ValueError):
            generate_pcie_ip_override_tcl(
                _intel_donor(),
                extra=DonorPCIeIPConfig(
                    msix_enabled=True,
                    msix_table_size=0,
                    msix_table_bir=0,
                    msix_table_offset=0,
                    msix_pba_bir=0,
                    msix_pba_offset=0,
                ),
            )

    def test_none_emits_nothing(self):
        tcl = generate_pcie_ip_override_tcl(_intel_donor(), extra=DonorPCIeIPConfig())
        assert "MSIx_Enabled" not in tcl


class TestAerAndAriEmission:
    def test_hard_aer_is_always_disabled(self):
        tcl = generate_pcie_ip_override_tcl(_intel_donor(), extra=DonorPCIeIPConfig())
        assert "CONFIG.AER_Enabled false" in tcl
        assert "CONFIG.AER_Enabled true" not in tcl

    @pytest.mark.parametrize("value,token", [(True, "true"), (False, "false")])
    def test_emits_ari_forwarding(self, value, token):
        extra = DonorPCIeIPConfig(ari_forwarding_supported=value)
        tcl = generate_pcie_ip_override_tcl(_intel_donor(), extra=extra)
        assert f"CONFIG.ARI_Forwarding_Supported {token}" in tcl

    def test_none_emits_no_ari(self):
        tcl = generate_pcie_ip_override_tcl(_intel_donor(), extra=DonorPCIeIPConfig())
        assert "ARI_Forwarding_Supported" not in tcl


class TestCplTimeoutEmission:
    # Every non-reserved, non-zero DevCap2 encoding, mapped to the spelling
    # Vivado 2026.1 lists as valid in IP_Flow 19-3461 (the stock core rejects
    # e.g. "Range_ABCD").
    @pytest.mark.parametrize(
        "token,enum",
        [
            ("A", "Range_A"),
            ("B", "Range_B"),
            ("AB", "Ranges_A_&_B"),
            ("BC", "Ranges_B_&_C"),
            ("ABC", "Ranges_A,_B_&_C"),
            ("BCD", "Ranges_B,_C_&_D"),
            ("ABCD", "Ranges_A,_B,_C_&_D"),
        ],
    )
    def test_emits_vivado_enum_spelling(self, token, enum):
        extra = DonorPCIeIPConfig(cpl_timeout_ranges=token)
        tcl = generate_pcie_ip_override_tcl(_intel_donor(), extra=extra)
        assert f"CONFIG.Cpl_Timeout_Range {enum}\n" in tcl
        assert "dict set _pcileech_required CONFIG.Cpl_Timeout_Range token" in tcl
        if len(token) > 1:  # the rejected pre-fix spelling, e.g. Range_ABCD
            assert f"Range_{token}" not in tcl

    def test_every_supported_enum_matches_the_vivado_valid_list(self):
        # Verbatim from the 2026.1 rejection message.
        vivado_valid = (
            "Range_A, Range_B, Ranges_A_&_B, Ranges_B_&_C, Ranges_A,_B_&_C, "
            "Ranges_B,_C_&_D, Ranges_A,_B,_C_&_D"
        ).split(", ")
        assert sorted(override._CPL_TIMEOUT_RANGE_ENUMS.values()) == sorted(
            vivado_valid
        )

    @pytest.mark.parametrize("token", ["none", "C", "D"])
    def test_unrepresentable_range_raises_distinct_error(self, token):
        with pytest.raises(override.CplTimeoutRangeUnrepresentableError):
            generate_pcie_ip_override_tcl(
                _intel_donor(),
                extra=DonorPCIeIPConfig(cpl_timeout_ranges=token),
            )

    @pytest.mark.parametrize("token", ["ZZ", "Range_ABCD", "abcd", "AC"])
    def test_invalid_range_raises(self, token):
        with pytest.raises(ValueError) as excinfo:
            generate_pcie_ip_override_tcl(
                _intel_donor(),
                extra=DonorPCIeIPConfig(cpl_timeout_ranges=token),
            )
        assert not isinstance(
            excinfo.value, override.CplTimeoutRangeUnrepresentableError
        )

    def test_disable_sup_is_mandatory_bool(self):
        extra = DonorPCIeIPConfig(cpl_timeout_disable_supported=True)
        tcl = generate_pcie_ip_override_tcl(_intel_donor(), extra=extra)
        assert "dict set _pcileech_required CONFIG.Cpl_Timeout_Disable_Sup bool" in tcl

    @pytest.mark.parametrize("value,token", [(True, "true"), (False, "false")])
    def test_emits_cpl_timeout_disable(self, value, token):
        extra = DonorPCIeIPConfig(cpl_timeout_disable_supported=value)
        tcl = generate_pcie_ip_override_tcl(_intel_donor(), extra=extra)
        assert f"CONFIG.Cpl_Timeout_Disable_Sup {token}" in tcl

    def test_none_emits_neither(self):
        tcl = generate_pcie_ip_override_tcl(_intel_donor(), extra=DonorPCIeIPConfig())
        assert "Cpl_Timeout_Range" not in tcl
        assert "Cpl_Timeout_Disable_Sup" not in tcl


class TestDsnEmission:
    """pcie_7x has no DSN value parameter. Only the hard DSN on/off is emitted."""

    def test_never_emits_dsn_value_params(self):
        for enabled in (None, True, False):
            tcl = generate_pcie_ip_override_tcl(
                _intel_donor(), extra=DonorPCIeIPConfig(dsn_enabled=enabled)
            )
            assert "DSN_HEX" not in tcl

    @pytest.mark.parametrize("enabled", [None, True])
    def test_enabled_or_unknown_leaves_board_default(self, enabled):
        tcl = generate_pcie_ip_override_tcl(
            _intel_donor(), extra=DonorPCIeIPConfig(dsn_enabled=enabled)
        )
        assert "CONFIG.DSN_Enabled" not in tcl
        assert "board_pcie_contract" not in tcl

    def test_disabled_is_mandatory_and_amends_contract(self):
        tcl = generate_pcie_ip_override_tcl(
            _intel_donor(), extra=DonorPCIeIPConfig(dsn_enabled=False)
        )
        assert "        CONFIG.DSN_Enabled false\n" in tcl
        assert "dict set _pcileech_required CONFIG.DSN_Enabled bool" in tcl
        amend = (
            "if {[info exists board_pcie_contract]} {\n"
            "    dict set board_pcie_contract CONFIG.EXT_PCI_CFG_Space false\n"
            "    dict set board_pcie_contract CONFIG.EXT_PCI_CFG_Space_Addr 3FF\n"
            "}\n"
        )
        assert amend in tcl
        # Only after the read-back passed, and before regeneration.
        assert (
            tcl.index("mandatory donor IP read-back mismatch")
            < tcl.index(amend)
            < tcl.index("generate_target -force all")
        )


_FAKE_GENERATE_PROJECT = textwrap.dedent("""\
    create_project pcileech ./vivado_project -part xc7a75tfgg484-2
    """)


class TestMsiEmission:
    """Donor MSI shape (A9). Vec_Mask and Legacy_Interrupt are never emitted."""

    def _tcl(self, **kw):
        return generate_pcie_ip_override_tcl(
            _intel_donor(), extra=DonorPCIeIPConfig(**kw)
        )

    def test_unknown_leaves_board_default(self):
        tcl = self._tcl()
        assert "CONFIG.MSI_" not in tcl
        assert "Multiple_Message_Capable" not in tcl

    def test_absent_msi_disables_only(self):
        tcl = self._tcl(
            msi_enabled=False, msi_64bit=True, msi_multiple_message_capable=5
        )
        assert "        CONFIG.MSI_Enabled false\n" in tcl
        assert "CONFIG.MSI_64b" not in tcl
        assert "Multiple_Message_Capable" not in tcl
        assert "dict set _pcileech_required CONFIG.MSI_Enabled bool" in tcl

    @pytest.mark.parametrize(
        "mmc,token",
        [
            (0, "1_vector"),
            (1, "2_vectors"),
            (2, "4_vectors"),
            (3, "8_vectors"),
            (4, "16_vectors"),
            (5, "32_vectors"),
        ],
    )
    def test_present_msi_clones_shape(self, mmc, token):
        tcl = self._tcl(
            msi_enabled=True, msi_64bit=False, msi_multiple_message_capable=mmc
        )
        assert "        CONFIG.MSI_Enabled true\n" in tcl
        assert "        CONFIG.MSI_64b false\n" in tcl
        assert f"        CONFIG.Multiple_Message_Capable {token}\n" in tcl
        assert "dict set _pcileech_required CONFIG.MSI_64b bool" in tcl
        assert (
            "dict set _pcileech_required CONFIG.Multiple_Message_Capable token" in tcl
        )

    def test_never_emits_ignored_keys(self):
        tcl = self._tcl(
            msi_enabled=True, msi_64bit=True, msi_multiple_message_capable=3
        )
        assert "MSI_Vec_Mask" not in tcl
        assert "Legacy_Interrupt" not in tcl

    @pytest.mark.parametrize("mmc", [6, 7, -1])
    def test_reserved_mmc_refused(self, mmc):
        with pytest.raises(ValueError, match="reserved"):
            self._tcl(msi_enabled=True, msi_multiple_message_capable=mmc)

    @pytest.mark.parametrize(
        "device_config,expected",
        [
            ({}, (None, None, None)),
            ({"msi_supported": False}, (False, None, None)),
            (
                {
                    "msi_supported": False,
                    "msi_64bit_capable": True,
                    "msi_multiple_message_capable": 2,
                },
                (False, None, None),
            ),
            (
                {
                    "msi_supported": True,
                    "msi_64bit_capable": True,
                    "msi_multiple_message_capable": 5,
                },
                (True, True, 5),
            ),
        ],
    )
    def test_extractor_reads_device_config(self, device_config, expected):
        cfg = override.donor_pcie_ip_config_from_result(
            {"template_context": {"device_config": device_config}}
        )
        assert (
            cfg.msi_enabled,
            cfg.msi_64bit,
            cfg.msi_multiple_message_capable,
        ) == expected


class TestApplyWithExtra:
    def test_extra_is_forwarded_to_override_file(self, tmp_path):
        from pcileechfwgenerator.vivado_handling.pcie_ip_donor_override import (
            apply_pcie_ip_donor_override,
        )

        (tmp_path / "vivado_generate_project.tcl").write_text(_FAKE_GENERATE_PROJECT)

        extra = DonorPCIeIPConfig(
            class_code=0x020000,
            link_speed=2,
            link_width=4,
        )
        result = apply_pcie_ip_donor_override(tmp_path, _intel_donor(), extra=extra)

        body = result["override_path"].read_text()
        assert "CONFIG.Class_Code_Base 02" in body
        assert "CONFIG.AER_Enabled false" in body
        assert "CONFIG.LINK_CAP_MAX_LINK_SPEED 2" in body
        assert "CONFIG.LINK_CAP_MAX_LINK_WIDTH 4" in body

    def test_extra_default_none_preserves_original_behavior(self, tmp_path):
        from pcileechfwgenerator.vivado_handling.pcie_ip_donor_override import (
            apply_pcie_ip_donor_override,
        )

        (tmp_path / "vivado_generate_project.tcl").write_text(_FAKE_GENERATE_PROJECT)

        # No `extra=` kwarg — must behave exactly like the pre-change code path.
        result = apply_pcie_ip_donor_override(tmp_path, _intel_donor())
        body = result["override_path"].read_text()
        # The five identification lines plus the always-off hard AER.
        config_lines = [
            line.strip()
            for line in body.splitlines()
            if line.strip().startswith("CONFIG.")
        ]
        assert len(config_lines) == 6
        assert config_lines[-1] == "CONFIG.AER_Enabled false"


class TestDonorPCIeIPConfigExtractor:
    def test_extracts_all_fields_from_well_formed_result(self):
        from pcileechfwgenerator.vivado_handling.pcie_ip_donor_override import (
            donor_pcie_ip_config_from_result,
        )

        result = {
            "template_context": {
                "max_payload_size": 256,
                "device_serial_number_int": (0xDEADBEEF << 32) | 0x01001B21,
                # Producer writes the PCIe generation number (1..5) at top level.
                # 2 == Gen2 (5.0 GT/s), 4 == x4 lanes.
                "pcie_max_link_speed": 2,
                "pcie_max_link_width": 4,
                "device_config": {
                    "class_code": "0x020000",
                    "supports_aer": True,
                    "ari_capable": False,
                    "cpl_timeout_ranges": "BCD",
                    "cpl_timeout_disable_sup": True,
                },
            },
            "msix_data": {
                "enabled": True,
                "table_size": 16,
                "table_bir": 2,
                "table_offset": 0x2000,
                "pba_bir": 2,
                "pba_offset": 0x3000,
                "is_valid": True,
            },
        }

        cfg = donor_pcie_ip_config_from_result(result)

        assert cfg.class_code == 0x020000
        assert cfg.max_payload_size == 256
        # Extractor populates link_speed (generation), not link_speed_code.
        assert cfg.link_speed == 2
        assert cfg.link_speed_code is None
        assert cfg.link_width == 4
        assert cfg.msix_enabled is False
        assert cfg.msix_table_size is None
        assert cfg.msix_table_bir is None
        assert cfg.msix_table_offset is None
        assert cfg.msix_pba_bir is None
        assert cfg.msix_pba_offset is None
        assert not hasattr(cfg, "aer_enabled")
        assert cfg.ari_forwarding_supported is False
        assert cfg.cpl_timeout_ranges == "BCD"
        assert cfg.cpl_timeout_disable_supported is True
        # No donor IDs in this fixture, so the DSN policy is left unresolved.
        assert cfg.dsn_enabled is None

    @pytest.mark.parametrize(
        "token",
        [
            "none",
            "C",
            "D",
            "reserved:0101",
            "reserved:1001",
            "reserved:1010",
            "reserved:1011",
            "reserved:1100",
            "reserved:1101",
        ],
    )
    def test_unrepresentable_cpl_ranges_reach_emitter_and_refuse_build(self, token):
        result = {
            "template_context": {
                "device_config": {
                    "cpl_timeout_ranges": token,
                    "cpl_timeout_disable_sup": False,
                }
            }
        }
        cfg = override.donor_pcie_ip_config_from_result(result)
        assert cfg.cpl_timeout_ranges == token
        # The independent DevCap2 bit is still carried through.
        assert cfg.cpl_timeout_disable_supported is False
        with pytest.raises(override.CplTimeoutRangeUnrepresentableError):
            generate_pcie_ip_override_tcl(_intel_donor(), extra=cfg)

    def test_malformed_cpl_ranges_still_reach_the_emitter(self):
        result = {"template_context": {"device_config": {"cpl_timeout_ranges": "ZZ"}}}
        cfg = override.donor_pcie_ip_config_from_result(result)
        assert cfg.cpl_timeout_ranges == "ZZ"
        with pytest.raises(ValueError):
            generate_pcie_ip_override_tcl(_intel_donor(), extra=cfg)

    def test_empty_result_returns_all_none_config(self):
        from pcileechfwgenerator.vivado_handling.pcie_ip_donor_override import (
            donor_pcie_ip_config_from_result,
        )

        cfg = donor_pcie_ip_config_from_result({})
        assert cfg.class_code is None
        assert cfg.max_payload_size is None
        assert cfg.msix_enabled is None
        assert cfg.dsn_enabled is None

    def test_invalid_msix_data_disables_capability(self):
        from pcileechfwgenerator.vivado_handling.pcie_ip_donor_override import (
            donor_pcie_ip_config_from_result,
        )

        result = {
            "template_context": {"device_config": {}},
            "msix_data": {
                "enabled": True,
                "table_size": 16,
                "is_valid": False,  # parser flagged it as bad
            },
        }
        cfg = donor_pcie_ip_config_from_result(result)
        assert cfg.msix_enabled is False
        assert cfg.msix_table_size is None

    def test_class_code_accepts_int_or_string(self):
        from pcileechfwgenerator.vivado_handling.pcie_ip_donor_override import (
            donor_pcie_ip_config_from_result,
        )

        for value in (0x020000, "0x020000", "020000", "131072"):
            result = {
                "template_context": {"device_config": {"class_code": value}},
            }
            cfg = donor_pcie_ip_config_from_result(result)
            assert cfg.class_code == 0x020000, f"class_code={value!r}"

    def test_malformed_values_silently_drop(self):
        from pcileechfwgenerator.vivado_handling.pcie_ip_donor_override import (
            donor_pcie_ip_config_from_result,
        )

        # Garbage donor data must not raise — extractor returns None for the
        # bad field and emission skips the corresponding CONFIG line.
        result = {
            "template_context": {
                "device_config": {"class_code": "not-a-number", "link_speed": "x"},
            },
        }
        cfg = donor_pcie_ip_config_from_result(result)
        assert cfg.class_code is None
        assert cfg.link_speed is None

    def test_partial_msix_data_disables_entire_msix_block(self):
        # If is_valid=True but one of the layout fields is non-coercible,
        # the extractor must disable MSI-X rather than producing
        # partial state that the emitter would later reject.
        from pcileechfwgenerator.vivado_handling.pcie_ip_donor_override import (
            donor_pcie_ip_config_from_result,
        )

        result = {
            "template_context": {"device_config": {}},
            "msix_data": {
                "enabled": True,
                "table_size": 16,
                "table_bir": 2,
                "table_offset": 0x2000,
                "pba_bir": 2,
                "pba_offset": "not-a-number",  # parser-unfriendly value
                "is_valid": True,
            },
        }
        cfg = donor_pcie_ip_config_from_result(result)
        # No layout fields accompany the explicit disable.
        assert cfg.msix_enabled is False
        assert cfg.msix_table_size is None
        assert cfg.msix_table_bir is None
        assert cfg.msix_table_offset is None
        assert cfg.msix_pba_bir is None
        assert cfg.msix_pba_offset is None

    def test_link_speed_extracted_from_pcie_max_link_speed_top_level(self):
        from pcileechfwgenerator.vivado_handling.pcie_ip_donor_override import (
            donor_pcie_ip_config_from_result,
        )

        # Producer writes the PCIe generation number (1..5) at the top level —
        # see src/pci_capability/processor.py:452 (LinkCap bits[3:0] is a 1..5
        # code) and the sysfs fallback in pcileech_context.py:912-918.
        # The extractor must pass it as ``link_speed`` (generation), so the
        # emitter encodes via _LINK_SPEED_ENCODING. Treating it as
        # ``link_speed_code`` would reject Gen3 outright.
        result = {
            "template_context": {
                "pcie_max_link_speed": 3,  # Gen3
                "pcie_max_link_width": 8,
                "device_config": {},
            },
        }
        cfg = donor_pcie_ip_config_from_result(result)
        assert cfg.link_speed == 3
        assert cfg.link_width == 8
        assert cfg.link_speed_code is None

    def test_max_payload_size_extracted_from_pcileech_config(self):
        from pcileechfwgenerator.vivado_handling.pcie_ip_donor_override import (
            donor_pcie_ip_config_from_result,
        )

        # Producer writes MPS inside pcileech_config (see pcileech_context.py:2323).
        result = {
            "template_context": {
                "pcileech_config": {"max_payload_size": 512},
                "device_config": {},
            },
        }
        cfg = donor_pcie_ip_config_from_result(result)
        assert cfg.max_payload_size == 512

    def test_max_payload_size_top_level_fallback(self):
        from pcileechfwgenerator.vivado_handling.pcie_ip_donor_override import (
            donor_pcie_ip_config_from_result,
        )

        # Defensive fallback: top-level value still honored for callers that
        # haven't migrated to nesting it under pcileech_config.
        result = {
            "template_context": {
                "max_payload_size": 256,
                "device_config": {},
            },
        }
        cfg = donor_pcie_ip_config_from_result(result)
        assert cfg.max_payload_size == 256

    def test_max_payload_size_pcileech_config_takes_precedence_over_top_level(self):
        from pcileechfwgenerator.vivado_handling.pcie_ip_donor_override import (
            donor_pcie_ip_config_from_result,
        )

        # If both paths are set (shouldn't happen in practice but defensive),
        # pcileech_config wins — it's the canonical producer.
        result = {
            "template_context": {
                "max_payload_size": 128,
                "pcileech_config": {"max_payload_size": 512},
                "device_config": {},
            },
        }
        cfg = donor_pcie_ip_config_from_result(result)
        assert cfg.max_payload_size == 512


class TestCoerceBoolHelperBranches:
    """Direct tests for the _coerce_bool string-form branches."""

    @pytest.mark.parametrize("truthy", ["true", "TRUE", " True ", "1", "yes", "YES"])
    def test_truthy_strings_coerce_to_true(self, truthy):
        from pcileechfwgenerator.vivado_handling.pcie_ip_donor_override import (
            _coerce_bool,
        )

        assert _coerce_bool(truthy) is True

    @pytest.mark.parametrize("falsy", ["false", "FALSE", " False ", "0", "no", "NO"])
    def test_falsy_strings_coerce_to_false(self, falsy):
        from pcileechfwgenerator.vivado_handling.pcie_ip_donor_override import (
            _coerce_bool,
        )

        assert _coerce_bool(falsy) is False

    @pytest.mark.parametrize("invalid", ["maybe", "", "  ", "2", "tru", "y"])
    def test_unparseable_strings_return_none(self, invalid):
        from pcileechfwgenerator.vivado_handling.pcie_ip_donor_override import (
            _coerce_bool,
        )

        assert _coerce_bool(invalid) is None


class TestCplTimeoutFidelity:
    """Warn-by-default when the IP can't represent a donor completion-timeout
    capability (DevCap2 ranges=none / Disable Supported=true without a qualified
    DRP path). Mirrors --strict-bar-fidelity: opt in to abort."""

    def _cfg(self, **kw):
        base = dict(class_code=0x010601, bar_aperture_size=4096, bar_index=0)
        base.update(kw)
        return DonorPCIeIPConfig(**base)

    def test_gaps_for_none_ranges_and_unqualified_disable(self):
        cfg = self._cfg(cpl_timeout_ranges="none", cpl_timeout_disable_supported=True)
        caps = {g["capability"] for g in override.cpl_timeout_fidelity_gaps(cfg, None)}
        assert caps == {
            "DevCap2.CompletionTimeoutRangesSupported",
            "DevCap2.CompletionTimeoutDisableSupported",
        }

    def test_representable_config_has_no_gaps(self):
        cfg = self._cfg(cpl_timeout_ranges="AB", cpl_timeout_disable_supported=False)
        assert override.cpl_timeout_fidelity_gaps(cfg, None) == []

    def test_strict_default_still_raises_on_none(self):
        cfg = self._cfg(cpl_timeout_ranges="none")
        with pytest.raises(override.CplTimeoutRangeUnrepresentableError):
            generate_pcie_ip_override_tcl(_intel_donor(), extra=cfg)

    def test_non_strict_skips_unrepresentable_but_keeps_identity(self):
        cfg = self._cfg(cpl_timeout_ranges="none", cpl_timeout_disable_supported=True)
        tcl = generate_pcie_ip_override_tcl(
            _intel_donor(), extra=cfg, strict_cpl_timeout=False
        )
        assert "Cpl_Timeout" not in tcl
        assert "CONFIG.Device_ID 1533" in tcl

    def test_non_strict_keeps_representable_range_mandatory(self):
        cfg = self._cfg(cpl_timeout_ranges="AB", cpl_timeout_disable_supported=False)
        tcl = generate_pcie_ip_override_tcl(
            _intel_donor(), extra=cfg, strict_cpl_timeout=False
        )
        assert "CONFIG.Cpl_Timeout_Range Ranges_A_&_B" in tcl
        assert "dict set _pcileech_required CONFIG.Cpl_Timeout_Range" in tcl

    def test_malformed_range_still_raises_even_non_strict(self):
        cfg = self._cfg(cpl_timeout_ranges="ZZ")
        with pytest.raises(ValueError):
            generate_pcie_ip_override_tcl(
                _intel_donor(), extra=cfg, strict_cpl_timeout=False
            )

    def test_apply_reports_gaps_in_summary(self, tmp_path):
        cfg = self._cfg(cpl_timeout_ranges="none")
        summary = override.apply_pcie_ip_donor_override(
            tmp_path, _intel_donor(), extra=cfg, strict_cpl_timeout=False
        )
        caps = [g["capability"] for g in summary["cpl_timeout_fidelity_gaps"]]
        assert "DevCap2.CompletionTimeoutRangesSupported" in caps


class TestMsixIpHexSpelling:
    """The pcie_7x IP reads the MSI-X layout as hex but refuses hex letters.

    Checked on Vivado 2026.1: decimal 8192 generated MSIX_CAP_PBA_OFFSET
    29'h8192, 10 vectors generated TABLE_SIZE 11'h00F (16), and 'A', '00A',
    '0xA' and 'A000' all fail with IP_Flow 19-3452.
    """

    def test_layout_is_written_as_hex(self):
        assert override.msix_ip_hex_fields(16, 0x2000, 0x3000) == {
            "CONFIG.MSIx_Table_Size": "10",
            "CONFIG.MSIx_Table_Offset": "2000",
            "CONFIG.MSIx_PBA_Offset": "3000",
        }

    @pytest.mark.parametrize(
        "layout, bad",
        [
            ((10, 0x0, 0x2000), ["MSIx_Table_Size=0xA needs a hex letter"]),
            (
                (32, 0xA000, 0xB000),
                [
                    "MSIx_Table_Offset=0xA000 needs a hex letter",
                    "MSIx_PBA_Offset=0xB000 needs a hex letter",
                ],
            ),
            ((16, 0x0, 0x2000), []),
            (
                (16, 0x0, 0x30000000),
                ["MSIx_PBA_Offset=805306368 is outside 0x0..0x1FFFFFFF"],
            ),
            ((16, 0x4, 0x2000), ["MSIx_Table_Offset=0x4 is not 8-byte aligned"]),
            ((0, 0x0, 0x2000), ["MSIx_Table_Size=0 is outside 0x1..0x800"]),
        ],
    )
    def test_values_needing_hex_letters_are_named(self, layout, bad):
        assert override.msix_ip_unrepresentable(*layout) == bad

    def test_explicit_unrepresentable_layout_is_refused(self):
        extra = DonorPCIeIPConfig(
            msix_enabled=True,
            msix_table_size=10,
            msix_table_bir=2,
            msix_table_offset=0x2000,
            msix_pba_bir=2,
            msix_pba_offset=0x3000,
        )
        with pytest.raises(ValueError, match="MSIx_Table_Size=0xA"):
            generate_pcie_ip_override_tcl(_intel_donor(), extra=extra)
