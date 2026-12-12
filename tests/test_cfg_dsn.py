"""Clone DSN: the dsn_policy branches, the cfg_dsn patch and the build hook."""

import logging
import re
from pathlib import Path

import pytest
from pcileechfwgenerator.device_clone.dsn_policy import (
    deterministic_dsn,
    resolve_clone_dsn,
)
from pcileechfwgenerator.vivado_handling.cfg_dsn_patcher import (
    CFG_A7_SV,
    CfgDsnPatchError,
    apply_cfg_dsn_patch,
    clone_dsn_for_donor,
    patch_cfg_dsn,
)
from pcileechfwgenerator.vivado_handling.fifo_donor_patcher import DonorIDs
from pcileechfwgenerator.vivado_handling.pcie_ip_donor_override import (
    donor_pcie_ip_config_from_result,
)

PROJECT_ROOT = Path(__file__).parent.parent.resolve()
BOARD_CFG_FILES = sorted((PROJECT_ROOT / "lib" / "voltcyclone-fpga").rglob(CFG_A7_SV))
STOCK_RESET = "rw[127:64]  <= 64'h0000000101000A35;"
DONOR_DSN = (0xDEADBEEF << 32) | 0x01001B21
# 8086:10D3 (Intel 82574L) is a real donor pair the placeholder gate accepts.
DONOR = DonorIDs(0x8086, 0x10D3, 0x8086, 0x0001, 0x03)
DEVICE_CONFIG = {
    "class_code": 0x020000,
    "vendor_id_int": 0x8086,
    "device_id_int": 0x10D3,
    "subsystem_vendor_id_int": 0x8086,
    "subsystem_device_id_int": 0x0001,
    "revision_id_int": 0x03,
}


def _ids():
    return dict(
        vendor_id=0x8086, device_id=0x10D3, subsystem_vendor_id=0x8086, subsystem_id=1
    )


class TestPolicy:
    def test_donor_dsn_keeps_hard_dsn(self):
        clone = resolve_clone_dsn(DONOR_DSN, has_user_ext_caps=False, **_ids())
        assert (clone.enabled, clone.value, clone.source) == (True, DONOR_DSN, "donor")

    def test_donor_dsn_of_zero_is_still_the_donor(self):
        clone = resolve_clone_dsn(0, has_user_ext_caps=True, **_ids())
        assert (clone.enabled, clone.value, clone.source) == (True, 0, "donor")

    def test_no_dsn_no_ext_caps_disables(self):
        clone = resolve_clone_dsn(None, has_user_ext_caps=False, **_ids())
        assert (clone.enabled, clone.value, clone.source) == (False, 0, "disabled")

    @pytest.mark.parametrize(
        "has_caps,source", [(True, "deterministic"), (None, "unverified")]
    )
    def test_no_dsn_with_ext_caps_uses_deterministic(self, has_caps, source):
        clone = resolve_clone_dsn(None, has_user_ext_caps=has_caps, **_ids())
        assert clone.enabled is True
        assert clone.source == source
        assert clone.value == deterministic_dsn(0x8086, 0x10D3, 0x8086, 1)
        assert clone.value != 0

    def test_oversized_donor_dsn_raises(self):
        with pytest.raises(ValueError):
            resolve_clone_dsn(1 << 64, has_user_ext_caps=True, **_ids())

    def test_deterministic_is_stable_and_id_specific(self):
        a = deterministic_dsn(0x8086, 0x10D3, 0x8086, 1)
        assert a == deterministic_dsn(0x8086, 0x10D3, 0x8086, 1)
        assert a != deterministic_dsn(0x8086, 0x10D3, 0x8086, 2)
        assert a & 0xFFFFFF == 0x8086  # vendor ID in the low OUI bits

    def test_context_resolution_reads_both_keys(self):
        ctx = {"device_serial_number_int": DONOR_DSN, "donor_has_user_ext_caps": False}
        assert clone_dsn_for_donor(ctx, DONOR).source == "donor"
        ctx = {"donor_has_user_ext_caps": False}
        assert clone_dsn_for_donor(ctx, DONOR).source == "disabled"
        ctx = {"donor_has_user_ext_caps": True}
        assert clone_dsn_for_donor(ctx, DONOR).source == "deterministic"
        assert clone_dsn_for_donor({}, DONOR).source == "unverified"


class TestPatcher:
    def test_all_fourteen_boards_are_found(self):
        assert len(BOARD_CFG_FILES) == 14

    @pytest.mark.parametrize(
        "path", BOARD_CFG_FILES, ids=lambda p: str(p.parent.parent.name)
    )
    def test_board_file_patches_only_the_reset_line(self, path):
        text = path.read_text()
        patched = patch_cfg_dsn(text, DONOR_DSN)
        old_lines = text.splitlines()
        new_lines = patched.splitlines()
        assert len(old_lines) == len(new_lines)
        changed = [(o, n) for o, n in zip(old_lines, new_lines) if o != n]
        assert len(changed) == 1
        old, new = changed[0]
        assert STOCK_RESET in old
        assert new == old.replace("0000000101000A35", "DEADBEEF01001B21")
        assert re.search(r"assign ctx\.cfg_dsn\s*= rw\[127:64\];", patched)

    def test_zero_dsn(self):
        patched = patch_cfg_dsn(BOARD_CFG_FILES[0].read_text(), 0)
        assert "rw[127:64]  <= 64'h0000000000000000;" in patched

    def test_max_dsn_and_bound(self):
        text = BOARD_CFG_FILES[0].read_text()
        assert "64'hFFFFFFFFFFFFFFFF;" in patch_cfg_dsn(text, (1 << 64) - 1)
        with pytest.raises(CfgDsnPatchError):
            patch_cfg_dsn(text, 1 << 64)
        with pytest.raises(CfgDsnPatchError):
            patch_cfg_dsn(text, -1)

    def test_no_match_raises(self):
        text = re.sub(r".*// \+008: cfg_dsn.*\n", "", BOARD_CFG_FILES[0].read_text())
        with pytest.raises(CfgDsnPatchError, match="found 0"):
            patch_cfg_dsn(text, DONOR_DSN)

    def test_multiple_matches_raise(self):
        text = BOARD_CFG_FILES[0].read_text()
        line = next(ln for ln in text.splitlines() if STOCK_RESET in ln)
        with pytest.raises(CfgDsnPatchError, match="found 2"):
            patch_cfg_dsn(text + line + "\n", DONOR_DSN)

    def test_assign_alone_is_not_a_match(self):
        with pytest.raises(CfgDsnPatchError):
            patch_cfg_dsn("    assign ctx.cfg_dsn = rw[127:64];\n", DONOR_DSN)

    def test_apply_writes_file(self, tmp_path):
        (tmp_path / CFG_A7_SV).write_text(BOARD_CFG_FILES[0].read_text())
        summary = apply_cfg_dsn_patch(tmp_path, DONOR_DSN)
        assert summary["processed"] and summary["changed"]
        assert "64'hDEADBEEF01001B21" in (tmp_path / CFG_A7_SV).read_text()

    def test_apply_missing_file_reports_like_fifo(self, tmp_path):
        summary = apply_cfg_dsn_patch(tmp_path, DONOR_DSN)
        assert summary == {
            "processed": False,
            "changed": False,
            "reason": "cfg_not_found",
        }


class TestOverrideExtractor:
    @pytest.mark.parametrize(
        "ctx,expected",
        [
            ({"device_serial_number_int": DONOR_DSN}, True),
            ({"donor_has_user_ext_caps": True}, True),
            ({"donor_has_user_ext_caps": False}, False),
        ],
    )
    def test_dsn_enabled_follows_policy(self, ctx, expected):
        result = {"template_context": {"device_config": DEVICE_CONFIG, **ctx}}
        assert donor_pcie_ip_config_from_result(result).dsn_enabled is expected


class TestBuildHook:
    @pytest.fixture(autouse=True)
    def _enforce_production_donor_policy(self, monkeypatch):
        monkeypatch.delenv("PCILEECH_ALLOW_PLACEHOLDER_IDS", raising=False)

    def _run(self, tmp_path, extra_ctx, *, stage_cfg=True):
        from pcileechfwgenerator.build import FirmwareBuilder

        from tests.test_fifo_donor_patcher import ENIGMAX1_FIFO  # noqa: PLC0415

        src_dir = tmp_path / "src"
        src_dir.mkdir()
        (src_dir / "pcileech_fifo.sv").write_text(ENIGMAX1_FIFO)
        if stage_cfg:
            (src_dir / CFG_A7_SV).write_text(BOARD_CFG_FILES[0].read_text())
        builder = FirmwareBuilder.__new__(FirmwareBuilder)
        builder.config = type("C", (), {"output_dir": tmp_path, "board": "75t"})()
        builder.logger = logging.getLogger("test_cfg_dsn")
        builder._patch_fifo_with_donor_ids(
            {
                "template_context": {
                    "bar_config": {
                        "bars": [{"index": 0, "size": 4096, "is_memory": True}]
                    },
                    "device_config": DEVICE_CONFIG,
                    **extra_ctx,
                }
            }
        )
        override = (tmp_path / "pcileech_donor_ip_overrides.tcl").read_text()
        cfg = (src_dir / CFG_A7_SV).read_text() if stage_cfg else None
        return override, cfg

    def test_donor_dsn(self, tmp_path, caplog):
        with caplog.at_level(logging.INFO):
            override, cfg = self._run(
                tmp_path,
                {
                    "device_serial_number_int": DONOR_DSN,
                    "donor_has_user_ext_caps": True,
                },
            )
        assert "64'hDEADBEEF01001B21" in cfg
        assert "CONFIG.DSN_Enabled" not in override
        assert "Patched cfg_dsn with the donor DSN" in caplog.text
        # The serial is a per-unit identifier: never in the build log.
        assert "DEADBEEF01001B21" not in caplog.text.upper()

    def test_no_dsn_no_ext_caps(self, tmp_path, caplog):
        with caplog.at_level(logging.INFO):
            override, cfg = self._run(tmp_path, {"donor_has_user_ext_caps": False})
        assert "rw[127:64]  <= 64'h0000000000000000;" in cfg
        assert "CONFIG.DSN_Enabled false" in override
        assert "dict set board_pcie_contract CONFIG.EXT_PCI_CFG_Space false" in override
        assert "hard DSN disabled" in caplog.text

    def test_no_dsn_with_ext_caps(self, tmp_path, caplog):
        with caplog.at_level(logging.INFO):
            override, cfg = self._run(tmp_path, {"donor_has_user_ext_caps": True})
        value = deterministic_dsn(0x8086, 0x10D3, 0x8086, 1)
        assert f"64'h{value:016X}" in cfg
        assert "CONFIG.DSN_Enabled" not in override
        assert any(
            rec.levelno == logging.WARNING
            and "deterministic DSN the donor lacks" in rec.getMessage()
            for rec in caplog.records
        )

    def test_capture_without_ext_cap_info_says_so(self, tmp_path, caplog):
        with caplog.at_level(logging.INFO):
            override, cfg = self._run(tmp_path, {})
        value = deterministic_dsn(0x8086, 0x10D3, 0x8086, 1)
        assert f"64'h{value:016X}" in cfg
        warnings = [
            r.getMessage() for r in caplog.records if r.levelno == logging.WARNING
        ]
        assert any("does not record whether" in m for m in warnings)
        assert not any(m.startswith("Donor has no DSN but") for m in warnings)

    def test_missing_cfg_only_warns(self, tmp_path, caplog):
        with caplog.at_level(logging.INFO):
            self._run(tmp_path, {"donor_has_user_ext_caps": False}, stage_cfg=False)
        assert "cfg_dsn not patched: cfg_not_found" in caplog.text

    def test_unpatchable_cfg_raises(self, tmp_path):
        from pcileechfwgenerator.build import FirmwareBuilder

        from tests.test_fifo_donor_patcher import ENIGMAX1_FIFO  # noqa: PLC0415

        src_dir = tmp_path / "src"
        src_dir.mkdir()
        (src_dir / "pcileech_fifo.sv").write_text(ENIGMAX1_FIFO)
        (src_dir / CFG_A7_SV).write_text("module x; endmodule\n")
        builder = FirmwareBuilder.__new__(FirmwareBuilder)
        builder.config = type("C", (), {"output_dir": tmp_path, "board": "75t"})()
        builder.logger = logging.getLogger("test_cfg_dsn")
        with pytest.raises(CfgDsnPatchError):
            builder._patch_fifo_with_donor_ids(
                {"template_context": {"device_config": DEVICE_CONFIG}}
            )
