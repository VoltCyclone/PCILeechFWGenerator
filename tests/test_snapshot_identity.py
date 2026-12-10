"""Donor snapshots must be positively identified before they reach a build."""

import io
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from pcileechfwgenerator.build import FirmwareBuilder
from pcileechfwgenerator.exceptions import ConfigurationError
from pcileechfwgenerator.host_collect.collector import HostCollector
from pcileechfwgenerator.host_collect.snapshot import (
    CaptureIdentity,
    SnapshotError,
    _validate_payload,
    device_identity,
    load_configured_snapshot,
    load_snapshot,
    normalize_bdf,
    verify_current_device,
    write_snapshot,
)

from tests.snapshot_helpers import (
    config_bytes,
    make_config,
    make_snapshot,
    msix_config,
)


def read_snapshot(directory, bdf="0000:03:00.0"):
    return load_snapshot(
        directory / "device_context.json", directory / "msix_data.json", bdf
    )


def edit_json(path, change):
    payload = json.loads(path.read_text())
    change(payload)
    path.write_text(json.dumps(payload))


def test_build_rejects_wrong_donor_before_templating(tmp_path, monkeypatch):
    import pcileech

    (tmp_path / "device_context.json").write_text(
        json.dumps({"bdf": "0000:63:00.0", "config_space_hex": config_bytes().hex()})
    )
    monkeypatch.setattr(pcileech, "get_available_boards", lambda: ["pcileech_100t484_x1"])
    collect, template, vivado = (Mock(return_value=0) for _ in range(3))
    monkeypatch.setattr(pcileech, "run_host_collect", collect)
    monkeypatch.setattr(pcileech, "run_local_templating", template)
    monkeypatch.setattr(pcileech, "run_host_vivado", vivado)
    args = SimpleNamespace(
        board="pcileech_100t484_x1", bdf="0000:03:00.0", datastore=str(tmp_path), local=True
    )
    assert pcileech.handle_build(args) != 0
    collect.assert_not_called()
    template.assert_not_called()
    vivado.assert_not_called()


def test_config_loader_rejects_unidentified_legacy_capture(tmp_path, monkeypatch):
    path = tmp_path / "device_context.json"
    path.write_text(json.dumps({"config_space_hex": config_bytes().hex()}))
    monkeypatch.setenv("DEVICE_CONTEXT_PATH", str(path))
    builder = FirmwareBuilder.__new__(FirmwareBuilder)
    builder.config = SimpleNamespace(bdf="0000:03:00.0")
    builder.logger = Mock()
    with pytest.raises(ConfigurationError):
        builder._load_preloaded_config_space()


def test_collector_records_shared_capture_identity(tmp_path, monkeypatch):
    collector = HostCollector("03:00.0", tmp_path)
    monkeypatch.setattr(collector, "_read_config_space", config_bytes)
    assert collector.run() == 0
    context = json.loads((tmp_path / "device_context.json").read_text())
    sidecar = json.loads((tmp_path / "msix_data.json").read_text())
    assert context["capture"]["bdf"] == "0000:03:00.0"
    assert context["capture"] == sidecar["capture"]
    assert context["capture"]["vendor_id"] == 0x1912
    assert context["capture"]["device_id"] == 0x0014


@pytest.mark.parametrize("bdf", ["0000:03:00.0", "03:00.0"])
def test_matching_snapshot_loads_without_hardware(tmp_path, monkeypatch, bdf):
    context = make_snapshot(tmp_path)
    monkeypatch.setenv("DEVICE_CONTEXT_PATH", str(context))
    snapshot = load_configured_snapshot(bdf)
    assert snapshot.config_space == config_bytes()
    assert snapshot.context["vendor_id"] == 0x1912


@pytest.mark.parametrize("bdf", ["0000:03:20.0", "03:00.8", "../config", "", None])
def test_invalid_bdf_rejected(bdf):
    with pytest.raises(SnapshotError, match="PCI address"):
        normalize_bdf(bdf)


@pytest.mark.parametrize(
    "field,value",
    [
        ("schema_version", 2),
        ("schema_version", True),
        ("capture_id", "invalid"),
        ("collected_at", "2026-10-24T00:00:00"),
        ("vendor_id", "6418"),
        ("device_id", 0x0015),
        ("bdf", "0000:04:00.0"),
        ("config_space_size", 128),
        ("config_space_sha256", "0" * 64),
    ],
)
def test_invalid_identity_rejected(tmp_path, field, value):
    path = make_snapshot(tmp_path)
    edit_json(path, lambda p: p["capture"].update({field: value}))
    with pytest.raises(SnapshotError):
        read_snapshot(tmp_path)


@pytest.mark.parametrize("contents", ["{bad json", "[]", "{}", "null"])
def test_malformed_or_legacy_capture_rejected(tmp_path, contents):
    path = make_snapshot(tmp_path)
    path.write_text(contents)
    with pytest.raises(SnapshotError):
        read_snapshot(tmp_path)


def test_validation_error_keeps_recovery_message_and_omits_input(tmp_path):
    from pcileechfwgenerator.error_utils import extract_root_cause

    path = make_snapshot(tmp_path)
    marker = "private-donor-data-marker"
    edit_json(path, lambda p: p["capture"].update({"capture_id": marker}))
    with pytest.raises(SnapshotError) as error:
        read_snapshot(tmp_path)
    message = extract_root_cause(error.value)
    assert "new --datastore" in message
    assert marker not in message


@pytest.mark.parametrize(
    "field,value",
    [
        ("vendor_id", 1),
        ("config_space_hex", "xyz"),
        ("config_space_hex", "00" * 256),
        ("template_context", {"device_config": {"vendor_id": "8086"}}),
    ],
)
def test_conflicting_payload_rejected(tmp_path, field, value):
    path = make_snapshot(tmp_path)
    edit_json(path, lambda p: p.update({field: value}))
    with pytest.raises(SnapshotError):
        read_snapshot(tmp_path)


def test_sidecar_from_another_capture_at_same_address_rejected(tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    make_snapshot(first)
    make_snapshot(second)
    (first / "msix_data.json").write_bytes((second / "msix_data.json").read_bytes())
    with pytest.raises(SnapshotError, match="different captures"):
        read_snapshot(first)


@pytest.mark.parametrize("missing", ["device_context.json", "msix_data.json"])
def test_incomplete_capture_rejected(tmp_path, missing, monkeypatch):
    path = make_snapshot(tmp_path)
    (tmp_path / missing).unlink()
    monkeypatch.setenv("DEVICE_CONTEXT_PATH", str(path))
    with pytest.raises(SnapshotError, match="missing or unreadable"):
        load_configured_snapshot("03:00.0")


@pytest.mark.parametrize("offset", [0, 2, 8, 9, 44, 46])
def test_reused_address_changed_identity_rejected(tmp_path, monkeypatch, offset):
    make_snapshot(tmp_path)
    snapshot = read_snapshot(tmp_path)
    changed = bytearray(config_bytes())
    changed[offset] ^= 1
    monkeypatch.setattr(Path, "open", lambda *a, **kw: io.BytesIO(changed))
    with pytest.raises(SnapshotError, match="changed identity"):
        verify_current_device(snapshot)


def test_live_check_ignores_mutable_command_and_bar_registers(tmp_path, monkeypatch):
    make_snapshot(tmp_path)
    snapshot = read_snapshot(tmp_path)
    changed = bytearray(config_bytes())
    changed[4:8] = b"\xff" * 4
    changed[16:40] = b"\xff" * 24
    monkeypatch.setattr(Path, "open", lambda *a, **kw: io.BytesIO(changed))
    verify_current_device(snapshot)


def test_live_check_requires_readable_header(tmp_path, monkeypatch):
    make_snapshot(tmp_path)
    snapshot = read_snapshot(tmp_path)
    monkeypatch.setattr(Path, "open", Mock(side_effect=PermissionError))
    with pytest.raises(SnapshotError, match="cannot verify"):
        verify_current_device(snapshot)


@pytest.mark.parametrize(
    "manager_module",
    ["pcileechfwgenerator.build", "pcileechfwgenerator.device_clone.msix"],
)
@pytest.mark.parametrize("offline", [True, False])
def test_msix_consumers_reject_wrong_capture_without_live_fallback(
    tmp_path, monkeypatch, manager_module, offline
):
    import importlib

    make_snapshot(tmp_path, bdf="0000:63:00.0", msix_info={"table_size": 8})
    monkeypatch.setenv("MSIX_DATA_PATH", str(tmp_path / "msix_data.json"))
    monkeypatch.setenv("PCILEECH_DISABLE_VFIO", "1" if offline else "0")
    manager = importlib.import_module(manager_module).MSIXManager("0000:03:00.0")
    live_read = Mock(side_effect=AssertionError("unexpected live read"))
    monkeypatch.setattr(manager, "_read_config_space", live_read)
    with pytest.raises(SnapshotError, match="requested donor"):
        manager.preload_data()
    live_read.assert_not_called()


@pytest.mark.parametrize(
    "method", ["_load_preloaded_config_space", "_check_host_collected_context"]
)
def test_builder_consumers_reject_wrong_capture(tmp_path, monkeypatch, method):
    path = make_snapshot(tmp_path, bdf="0000:63:00.0")
    monkeypatch.setenv("DEVICE_CONTEXT_PATH", str(path))
    builder = FirmwareBuilder.__new__(FirmwareBuilder)
    builder.config = SimpleNamespace(bdf="0000:03:00.0")
    with pytest.raises(SnapshotError, match="requested donor"):
        getattr(builder, method)()


@pytest.mark.parametrize(
    "existing", ["device_context.json", "msix_data.json", "register_learning.json"]
)
def test_collection_never_overwrites_or_probes_occupied_destination(
    tmp_path, monkeypatch, existing
):
    path = tmp_path / existing
    path.write_bytes(b"previous capture")
    read = Mock(side_effect=AssertionError("unexpected donor read"))
    collector = HostCollector("03:00.0", tmp_path)
    monkeypatch.setattr(collector, "_read_config_space", read)
    assert collector.run() == 1
    read.assert_not_called()
    assert path.read_bytes() == b"previous capture"


def test_interrupted_pair_publication_is_rejected_and_preserved(tmp_path, monkeypatch):
    link = os.link

    def interrupt_second(source, destination):
        if destination.name == "device_context.json":
            raise OSError("simulated interruption")
        link(source, destination)

    monkeypatch.setattr(os, "link", interrupt_second)
    with pytest.raises(SnapshotError, match="publication"):
        write_snapshot(tmp_path, "03:00.0", config_bytes(), {})
    assert not list(tmp_path.glob(".capture-*"))
    assert not (tmp_path / "device_context.json").exists()
    sidecar = (tmp_path / "msix_data.json").read_bytes()
    with pytest.raises(SnapshotError):
        read_snapshot(tmp_path)
    with pytest.raises(SnapshotError, match="already contains"):
        write_snapshot(tmp_path, "03:00.0", config_bytes(), {})
    assert (tmp_path / "msix_data.json").read_bytes() == sidecar


def test_concurrent_destination_creation_cannot_overwrite_capture(
    tmp_path, monkeypatch
):
    link = os.link

    def racing_link(source, destination):
        destination.write_bytes(b"another writer won")
        link(source, destination)

    monkeypatch.setattr(os, "link", racing_link)
    with pytest.raises(SnapshotError, match="publication"):
        write_snapshot(tmp_path, "03:00.0", config_bytes(), {})
    assert (tmp_path / "msix_data.json").read_bytes() == b"another writer won"
    assert not list(tmp_path.glob(".capture-*"))


def test_published_capture_is_readable_and_consistent(tmp_path):
    write_snapshot(tmp_path, "03:00.0", config_bytes(), {})
    snapshot = read_snapshot(tmp_path)
    assert snapshot.config_space == config_bytes()
    assert snapshot.identity.bdf == "0000:03:00.0"
    assert not list(tmp_path.glob(".capture-*"))
    assert (tmp_path / "device_context.json").stat().st_mode & 0o444 == 0o444


def test_bar_context_does_not_swallow_rejected_capture(tmp_path, monkeypatch):
    from pcileechfwgenerator.device_clone.pcileech_context import PCILeechContextBuilder

    path = make_snapshot(tmp_path, bdf="0000:63:00.0")
    monkeypatch.setenv("DEVICE_CONTEXT_PATH", str(path))
    builder = PCILeechContextBuilder.__new__(PCILeechContextBuilder)
    builder.device_bdf = "0000:03:00.0"
    builder.logger = Mock()
    bar = SimpleNamespace(index=0, size=4096, size_mb=4096 / 1024**2, is_memory=True)
    for method, result in [
        ("_analyze_bars", [bar]),
        ("_select_primary_bar", bar),
        ("_build_bar_config_dict", {}),
    ]:
        monkeypatch.setattr(builder, method, Mock(return_value=result))
    with pytest.raises(SnapshotError, match="requested donor"):
        builder._build_bar_config({"bars": [], "device_signature": "fixture"}, None)


@pytest.mark.parametrize("changed", [True, False])
def test_host_reuse_checks_live_identity_before_templating(
    tmp_path, monkeypatch, changed
):
    import pcileech

    make_snapshot(tmp_path)
    live = bytearray(config_bytes())
    if changed:
        live[2] ^= 1
    original_open = Path.open

    def open_with_fake_header(path, *args, **kwargs):
        if str(path).startswith("/sys/bus/pci/devices/"):
            return io.BytesIO(live)
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_with_fake_header)
    monkeypatch.setattr(pcileech, "get_available_boards", lambda: ["pcileech_100t484_x1"])
    collect, template, vivado = (Mock(return_value=0) for _ in range(3))
    monkeypatch.setattr(pcileech, "run_host_collect", collect)
    monkeypatch.setattr(pcileech, "run_local_templating", template)
    monkeypatch.setattr(pcileech, "run_host_vivado", vivado)
    args = SimpleNamespace(
        board="pcileech_100t484_x1", bdf="0000:03:00.0", datastore=str(tmp_path), local=True
    )
    assert pcileech.handle_build(args) == (1 if changed else 0)
    collect.assert_not_called()
    assert template.call_count == (0 if changed else 1)
    assert vivado.call_count == (0 if changed else 1)


BDF = "0000:03:00.0"


def identity_for(config):
    import hashlib
    from datetime import datetime, timezone
    from uuid import uuid4

    return CaptureIdentity(
        schema_version=1,
        capture_id=uuid4(),
        collected_at=datetime.now(timezone.utc),
        bdf=BDF,
        config_space_size=len(config),
        config_space_sha256=hashlib.sha256(config).hexdigest(),
        **device_identity(config),
    )


def test_type1_header_identity_ignores_prefetch_upper_bits():
    a = make_config(header_type=0x01)
    b = bytearray(a)
    b[0x2C:0x30] = b"\x01\x00\x00\x00"
    assert device_identity(bytes(a)) == device_identity(bytes(b))
    assert "subsystem_vendor_id" not in device_identity(bytes(a))


def test_type1_capture_round_trips(tmp_path):
    cfg = make_config(header_type=0x01)
    write_snapshot(tmp_path, BDF, cfg, {})
    assert read_snapshot(tmp_path).identity.subsystem_vendor_id is None


def test_type1_capture_with_subsystem_identity_rejected(tmp_path):
    path = make_snapshot(tmp_path, make_config(header_type=0x01))
    edit_json(path, lambda p: p["capture"].update({"subsystem_vendor_id": 0x8086}))
    with pytest.raises(SnapshotError):
        read_snapshot(tmp_path)


def test_device_info_with_substituted_subsystem_is_not_a_conflict(tmp_path):
    cfg = make_config(subsystem_vendor_id=0xFFFF, subsystem_device_id=0xFFFF)
    ctx = {"device_info": {"subsystem_vendor_id": 0x8086}}
    write_snapshot(tmp_path, BDF, cfg, {}, ctx)  # must not raise
    assert read_snapshot(tmp_path).context["device_info"] == ctx["device_info"]


def test_decimal_string_identity_field_is_rejected_as_invalid_not_misread():
    cfg = make_config(revision_id=0x10)
    with pytest.raises(SnapshotError, match="invalid revision_id"):
        _validate_payload({"revision_id": "16"}, identity_for(cfg), cfg)


def test_hex_string_identity_field_still_accepted():
    cfg = make_config(revision_id=0x10)
    _validate_payload({"revision_id": "0x10"}, identity_for(cfg), cfg)


def test_unserialisable_context_reports_serialisation_error(tmp_path):
    with pytest.raises(SnapshotError, match="not JSON-serialisable"):
        write_snapshot(tmp_path, BDF, make_config(), {}, {"bar_models": object()})
    assert not list(tmp_path.iterdir())


def _sysfs(tmp_path, monkeypatch, config=None):
    from pcileechfwgenerator.host_collect import snapshot as snapshot_mod

    root = tmp_path / "sys"
    if config is not None:
        (root / BDF).mkdir(parents=True)
        (root / BDF / "config").write_bytes(config)
    monkeypatch.setattr(snapshot_mod, "SYSFS_PCI_ROOT", root)


def test_verify_returns_absent_when_device_missing(tmp_path, monkeypatch):
    make_snapshot(tmp_path / "cap")
    _sysfs(tmp_path, monkeypatch)
    assert verify_current_device(read_snapshot(tmp_path / "cap")) == "absent"


def test_verify_raises_on_identity_change(tmp_path, monkeypatch):
    make_snapshot(tmp_path / "cap")
    changed = bytearray(config_bytes())
    changed[2] ^= 1
    _sysfs(tmp_path, monkeypatch, bytes(changed))
    with pytest.raises(SnapshotError, match="changed identity"):
        verify_current_device(read_snapshot(tmp_path / "cap"))


def test_verify_returns_verified_on_match(tmp_path, monkeypatch):
    make_snapshot(tmp_path / "cap")
    _sysfs(tmp_path, monkeypatch, config_bytes())
    assert verify_current_device(read_snapshot(tmp_path / "cap")) == "verified"


@pytest.mark.parametrize(
    "module", ["pcileechfwgenerator.build", "pcileechfwgenerator.device_clone.msix"]
)
def test_msix_preload_with_vfio_requires_present_device(tmp_path, monkeypatch, module):
    import importlib

    MSIXManager = importlib.import_module(module).MSIXManager
    make_snapshot(tmp_path / "cap")
    _sysfs(tmp_path, monkeypatch)
    for name in (
        "DEVICE_CONTEXT_PATH",
        "PCILEECH_DISABLE_VFIO",
        "PCILEECH_HOST_CONTEXT_ONLY",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("MSIX_DATA_PATH", str(tmp_path / "cap" / "msix_data.json"))
    with pytest.raises(SnapshotError, match="not present"):
        MSIXManager(BDF).preload_data()


@pytest.mark.parametrize(
    "svid, ssid", [(0xFFFF, 0xFFFF), (0xFFFF, 0xA01F), (0x8086, 0xFFFF)]
)
def test_live_subsystem_extraction_matches_capture_identity(svid, ssid):
    """Live and offline builds use one rule: raw donor subsystem IDs (#682)."""
    from pcileechfwgenerator.device_clone.config_space_manager import (
        ConfigSpaceManager,
    )
    from pcileechfwgenerator.host_collect.snapshot import device_identity

    cfg = make_config(subsystem_vendor_id=svid, subsystem_device_id=ssid)
    live = ConfigSpaceManager(BDF)._extract_subsystem_info(cfg)
    offline = device_identity(cfg)
    assert live == (svid, ssid)
    assert live == (offline["subsystem_vendor_id"], offline["subsystem_device_id"])


_MSIX = {
    "table_size": 8,
    "table_bir": 2,
    "table_offset": 0x180,
    "pba_bir": 2,
    "pba_offset": 0x400,
    "enabled": True,
    "function_mask": False,
}
_ABSENT = dict.fromkeys(_MSIX, 0) | {"enabled": False, "function_mask": False}


def _load(tmp_path, config, msix_info):
    from pcileechfwgenerator.host_collect.snapshot import load_snapshot

    make_snapshot(tmp_path, config, bdf=BDF, msix_info=msix_info)
    return load_snapshot(
        tmp_path / "device_context.json", tmp_path / "msix_data.json", BDF
    )


@pytest.mark.parametrize(
    "field, value",
    [
        ("table_offset", 0x200),
        ("table_bir", 0),
        ("pba_offset", 0x800),
        ("table_size", 64),
        ("enabled", False),
    ],
)
def test_sidecar_msix_conflicting_with_config_rejected(tmp_path, field, value):
    """An edited sidecar with intact config bytes must not drive injection (#682)."""
    with pytest.raises(SnapshotError, match="MSI-X"):
        _load(tmp_path, msix_config(_MSIX), {**_MSIX, field: value})


@pytest.mark.parametrize(
    "edit",
    [
        {"table_size": True},  # 1 == True
        {"enabled": 1},
        {"table_offset": float(_MSIX["table_offset"])},
        {"function_mask": 0},
    ],
)
def test_sidecar_msix_wrong_types_rejected(tmp_path, edit):
    """Equal-but-mistyped values reach SV/format code; require parser types."""
    layout = {**_MSIX, "table_size": 1} if "table_size" in edit else _MSIX
    with pytest.raises(SnapshotError, match="MSI-X"):
        _load(tmp_path, msix_config(layout), {**layout, **edit})


def test_sidecar_msix_present_requires_every_layout_field(tmp_path):
    partial = {k: v for k, v in _MSIX.items() if k != "table_bir"}
    with pytest.raises(SnapshotError, match="MSI-X table_bir"):
        _load(tmp_path, msix_config({**_MSIX, "table_bir": 0}), partial)


def test_sidecar_msix_without_capability_rejected(tmp_path):
    with pytest.raises(SnapshotError, match="MSI-X"):
        _load(tmp_path, config_bytes(), _MSIX)


@pytest.mark.parametrize(
    "build_config, msix_info",
    [
        (lambda: msix_config(_MSIX), _MSIX),
        (config_bytes, {}),
        (config_bytes, _ABSENT),
        (config_bytes, {"table_size": 0, "vector_count": 0}),  # partial absent
        (lambda: config_bytes()[:64], _ABSENT),  # unprivileged 64-byte read
    ],
)
def test_collector_produced_sidecars_still_load(tmp_path, build_config, msix_info):
    """Whatever parse_msix_capability wrote for these bytes must keep loading."""
    _load(tmp_path, build_config(), msix_info)


def test_live_bridge_has_no_subsystem_ids():
    """Type-1 bytes at 0x2C are prefetch-base fields, not an identity (#682)."""
    from pcileechfwgenerator.device_clone.config_space_manager import (
        ConfigSpaceManager,
    )
    from pcileechfwgenerator.host_collect.snapshot import device_identity

    cfg = bytearray(make_config(header_type=0x01, class_code=0x060400))
    cfg[0x2C:0x30] = bytes.fromhex("f0ffffff")  # prefetchable base upper 32
    manager = ConfigSpaceManager(BDF)
    assert manager._extract_subsystem_info(bytes(cfg)) == (None, None)
    info = manager.extract_device_info(bytes(cfg))  # logging must cope with None
    assert info["subsystem_vendor_id"] is None
    assert "subsystem_vendor_id" not in device_identity(bytes(cfg))


@pytest.mark.parametrize(
    "value, expected",
    [(None, "1912"), ("", "1912"), ("0000", "0000"), ("ffff", "ffff")],
)
def test_normalize_subsystem_keeps_raw_zero(value, expected):
    from pcileechfwgenerator.device_clone.identifier_normalizer import (
        IdentifierNormalizer,
    )

    assert IdentifierNormalizer.normalize_subsystem(value, "1912") == expected


@pytest.mark.parametrize("value", ["0000", "0x0000", "00"])
def test_strict_identity_accepts_raw_zero_fields(value):
    """0 is donor data in strict mode too; only None/"" is missing (#682)."""
    from pcileechfwgenerator.utils.unified_context import UnifiedContextBuilder

    UnifiedContextBuilder(strict_identity=True).create_active_device_config(
        vendor_id="1912",
        device_id="0014",
        subsystem_vendor_id=value,
        subsystem_device_id=value,
        class_code="0c0330",
        revision_id=value,
    )


def test_strict_identity_still_rejects_missing_fields():
    from pcileechfwgenerator.exceptions import ConfigurationError
    from pcileechfwgenerator.utils.unified_context import UnifiedContextBuilder

    with pytest.raises(ConfigurationError):
        UnifiedContextBuilder(strict_identity=True).create_active_device_config(
            vendor_id="1912", device_id="0014", class_code="0c0330", revision_id="00"
        )


def test_short_config_has_no_subsystem_ids():
    """Too-short reads must not invent a 0:0 identity now that 0 is real."""
    from pcileechfwgenerator.device_clone.config_space_manager import (
        ConfigSpaceManager,
    )

    assert ConfigSpaceManager(BDF)._extract_subsystem_info(bytes(40)) == (None, None)


def test_fifo_missing_subsystem_device_falls_back_like_coe_helper():
    from pcileechfwgenerator.vivado_handling.fifo_donor_patcher import (
        donor_ids_from_template_context,
    )

    ctx = {"device_config": {"vendor_id_int": 0x8086, "device_id_int": 0x10D3}}
    assert donor_ids_from_template_context(ctx).subsystem_id == 0x10D3


@pytest.mark.parametrize(
    "ctx, expected",
    [
        ({"subsystem_vendor_id": 0, "subsystem_device_id": 0}, ("0000", "0000")),
        (
            {"subsystem_vendor_id": "1028", "subsystem_device_id": 0x1100},
            ("1028", "1100"),
        ),
        ({}, (None, None)),  # type-1 / not collected: templates use main IDs
    ],
)
def test_build_fallback_subsystem_fields(ctx, expected):
    from pcileechfwgenerator.build import _subsystem_fields

    fields = _subsystem_fields(ctx)
    assert (fields["subsystem_vendor_id"], fields["subsystem_device_id"]) == expected
    if expected[0] is not None:
        assert fields["subsystem_vendor_id_int"] == int(expected[0], 16)


def test_address_mismatch_explains_recovery_and_scrubs_identifiers(
    tmp_path, monkeypatch, caplog
):
    """Show recovery options locally and redact both addresses and datastore."""
    import pcileech
    from pcileechfwgenerator.telemetry import scrub_message

    datastore = tmp_path / 'Saved "donor" capture'
    datastore.mkdir()
    make_snapshot(datastore, bdf="0000:63:00.0")
    with pytest.raises(SnapshotError) as error:
        read_snapshot(datastore, "0000:03:00.0")

    message = str(error.value)
    assert message == (
        "Donor capture rejected: the capture in datastore "
        f"{json.dumps(str(datastore))} is of the device at 0000:63:00.0, not the "
        "requested donor --bdf 0000:03:00.0. If 0000:63:00.0 is the donor you want, rerun "
        "with --bdf 0000:63:00.0. To build a different donor, or if the card "
        "moved to another slot and its address changed, collect it into a new "
        "--datastore directory. Existing captures are never overwritten."
    )
    monkeypatch.setattr(pcileech, "get_available_boards", lambda: ["pcileech_100t484_x1"])
    args = SimpleNamespace(
        board="pcileech_100t484_x1", bdf="0000:03:00.0", datastore=str(datastore), local=True
    )
    assert pcileech.handle_build(args) == 1
    assert f"Build failed: {message}" in caplog.messages

    scrubbed = scrub_message(message)
    assert scrubbed.count("<bdf>") == 4
    assert '"<path>"' in scrubbed
    assert "Saved" not in scrubbed
    assert str(tmp_path) not in scrubbed
    assert "0000:63:00.0" not in scrubbed
    assert "0000:03:00.0" not in scrubbed
