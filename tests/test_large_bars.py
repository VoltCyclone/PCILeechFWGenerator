"""Donors with a 64-bit BAR of 4 GiB or more build, and serve a register BAR."""

import json
import logging
import re
from types import SimpleNamespace

import pytest
from pcileechfwgenerator.device_clone.bar_size_converter import (
    BarSizeConverter,
    extract_bar_size,
)
from pcileechfwgenerator.device_clone.pcileech_context import (
    BarConfiguration,
    PCILeechContextBuilder,
)
from pcileechfwgenerator.exceptions import ConfigurationError, ContextError
from pcileechfwgenerator.vivado_handling.pcie_ip_donor_override import (
    _bytes_to_xilinx_scale_size,
)

from tests.snapshot_helpers import offline_fixture
from tests.test_cfgspace_bar_index import (
    _bar_dwords,
    _ctx_with_served,
    _render_cfgspace_coe,
)
from tests.test_offline_capture import rewrite_config

MIB = 1 << 20
GIB = 1 << 30


def _bar(index, size, *, is_64bit=True, prefetchable=None):
    return BarConfiguration(
        index=index,
        base_address=0,
        size=size,
        bar_type=1 if is_64bit else 0,
        prefetchable=is_64bit if prefetchable is None else prefetchable,
        is_memory=True,
        is_io=False,
        is_64bit=is_64bit,
    )


def _builder(register_bar=None):
    builder = object.__new__(PCILeechContextBuilder)
    builder.logger = logging.getLogger("large-bars")
    builder.config = SimpleNamespace(register_bar=register_bar)
    return builder


@pytest.mark.parametrize("size", [4 * GIB, 8 * GIB, 256 * GIB])
def test_64bit_bar_may_be_4_gib_or_larger(size):
    assert _bar(0, size).size == size
    assert extract_bar_size({"size": size}) == size


def test_32bit_bar_may_not_reach_4_gib():
    with pytest.raises(ContextError, match="32-bit"):
        _bar(0, 4 * GIB, is_64bit=False)


def test_zero_bar_size_is_still_refused():
    with pytest.raises(ContextError):
        extract_bar_size({"size": 0})


def test_vfio_reported_large_bar_is_kept():
    builder = _builder()
    builder._vfio_manager = SimpleNamespace(
        get_region_info=lambda index: {"size": 8 * GIB}
    )
    record = {"type": "memory", "address": 0, "is_64bit": True, "size": 8 * GIB}
    assert builder._get_vfio_bar_info(1, record).size == 8 * GIB


@pytest.mark.parametrize(
    "size,low,high",
    [
        (2 * GIB, 0x80000004, 0xFFFFFFFF),
        (4 * GIB, 0x00000004, 0xFFFFFFFF),
        (8 * GIB, 0x00000004, 0xFFFFFFFE),
        (256 * GIB, 0x00000004, 0xFFFFFFC0),
    ],
)
def test_upper_half_carries_the_size_of_a_large_bar(size, low, high):
    from pcileechfwgenerator.device_clone.bar_size_converter import (
        create_bar_size_mask,
    )

    bar = {"size": size, "type": "memory", "is_64bit": True}
    assert BarSizeConverter.convert_bars_to_size_encoding([bar]) == {
        0x10: low,
        0x14: high,
    }
    assert create_bar_size_mask(bar, 0) == (low, high)
    # Single served BAR, then the served_bars path used by real builds.
    single = _ctx_with_served(2, size, is_64bit=True)
    assert [int(w, 16) for w in _bar_dwords(_render_cfgspace_coe(single))[2:4]] == [
        low,
        high,
    ]
    descriptor = dict(index=2, size=size, is_memory=True, is_64bit=True)
    descriptor.update(prefetchable=False, role="registers")
    context = _ctx_with_served(2, size, is_64bit=True)
    context["bar_config"] = {"served_bars": [descriptor], "bars": [descriptor]}
    assert [int(w, 16) for w in _bar_dwords(_render_cfgspace_coe(context))[2:4]] == [
        low,
        high,
    ]


def test_terabyte_bar_uses_the_terabyte_scale():
    assert _bytes_to_xilinx_scale_size(512 * GIB) == ("Gigabytes", 512)
    assert _bytes_to_xilinx_scale_size(1024 * GIB) == ("Terabytes", 1)


def test_largest_bar_is_still_the_default_below_4_gib():
    bars = [_bar(0, 16 * MIB, is_64bit=False), _bar(1, 256 * MIB)]
    assert _builder()._select_primary_bar(bars).index == 1


NVIDIA_LIKE = [_bar(0, 16 * MIB, is_64bit=False), _bar(1, 8 * GIB), _bar(3, 32 * MIB)]
AMD_LIKE = [_bar(0, 16 * GIB), _bar(2, 256 * MIB), _bar(5, MIB, is_64bit=False)]
ALL_PREFETCHABLE = [_bar(0, 8 * GIB), _bar(2, 16 * MIB), _bar(4, 32 * MIB)]


@pytest.mark.parametrize(
    "bars,large,expected",
    [
        (NVIDIA_LIKE, "BAR1", 0),
        (AMD_LIKE, "BAR0", 5),
        (ALL_PREFETCHABLE, "BAR0", 4),
    ],
)
def test_large_bar_is_passed_over_for_a_register_bar(caplog, bars, large, expected):
    """Registers have read side effects, so their BAR is not prefetchable."""
    with caplog.at_level(logging.WARNING):
        assert _builder()._select_primary_bar(bars).index == expected
    assert large in caplog.text and "--register-bar" in caplog.text


def test_prefetchable_bar_can_still_win_without_a_large_bar():
    bars = [_bar(0, 16 * MIB, is_64bit=False), _bar(1, 256 * MIB), _bar(3, 32 * MIB)]
    assert _builder()._select_primary_bar(bars).index == 1


def test_large_bar_is_served_when_it_is_the_only_one():
    assert _builder()._select_primary_bar([_bar(0, 8 * GIB)]).index == 0


def test_requested_register_bar_wins():
    bars = [_bar(0, 16 * MIB, is_64bit=False), _bar(1, 8 * GIB), _bar(3, 32 * MIB)]
    assert _builder(0)._select_primary_bar(bars).index == 0
    assert _builder(1)._select_primary_bar(bars).index == 1


def test_requested_register_bar_must_be_an_implemented_memory_bar():
    bars = [_bar(0, 16 * MIB, is_64bit=False), _bar(1, 8 * GIB)]
    with pytest.raises(ContextError, match=r"--register-bar 2.*BAR0.*BAR1"):
        _builder(2)._select_primary_bar(bars)


@pytest.mark.parametrize("stored,ok", [(0, True), (1, False)])
def test_register_bar_cannot_contradict_a_stored_context(monkeypatch, stored, ok):
    from pcileechfwgenerator import build

    builder = object.__new__(build.FirmwareBuilder)
    builder.logger = logging.getLogger("large-bars")
    builder.config = SimpleNamespace(bdf="0000:03:00.0", register_bar=0)
    context = {"bar_config": {"served_bar_index": stored, "bars": []}}
    snapshot = SimpleNamespace(context={"template_context": context}, learning=None)
    monkeypatch.setattr(build, "load_configured_snapshot", lambda bdf: snapshot)
    monkeypatch.setattr(build, "_rederive_bar_models", lambda c, *a, **k: c)
    if ok:
        assert builder._check_host_collected_context() == context
    else:
        with pytest.raises(ConfigurationError, match="--register-bar 0.*BAR1"):
            builder._check_host_collected_context()


def test_register_bar_is_refused_when_the_stored_context_does_not_name_one(
    monkeypatch,
):
    from pcileechfwgenerator import build

    builder = object.__new__(build.FirmwareBuilder)
    builder.config = SimpleNamespace(bdf="0000:03:00.0", register_bar=0)
    context = {"bar_config": {"primary_bar": 1, "bars": [{"index": 0}, {"index": 2}]}}
    snapshot = SimpleNamespace(context={"template_context": context}, learning=None)
    monkeypatch.setattr(build, "load_configured_snapshot", lambda bdf: snapshot)
    with pytest.raises(ConfigurationError, match="--register-bar 0"):
        builder._check_host_collected_context()


def _large_capture(directory, layout, msix_bir=None):
    """Synthetic capture; layout maps BAR index to (size, is_64bit, address)."""
    offline_fixture(directory, size=16384, msix=msix_bir is not None)

    def mutate(config):
        config[0x10:0x28] = bytes(24)
        for index, (_, is_64bit, address) in layout.items():
            low = (address & 0xFFFFFFF0) | (0xC if is_64bit else 0)
            at = 0x10 + index * 4
            config[at : at + 4] = low.to_bytes(4, "little")
            if is_64bit:
                config[at + 4 : at + 8] = (address >> 32).to_bytes(4, "little")
        if msix_bir is not None:
            config[0x44] |= msix_bir
            config[0x48] |= msix_bir
        # PCIe v2 endpoint capability, Gen2 x1 with extended tags, ahead of MSI-X.
        config[0x60:0x9C] = bytes(0x3C)
        config[0x60:0x64] = bytes([0x10, config[0x34], 0x02, 0x00])
        config[0x64:0x68] = (0x8021).to_bytes(4, "little")
        config[0x6C:0x70] = (0x12).to_bytes(4, "little")
        config[0x72:0x74] = (0x1012).to_bytes(2, "little")
        config[0x06] |= 0x10
        config[0x34] = 0x60

    rewrite_config(directory, mutate)
    path = directory / "device_context.json"
    context = json.loads(path.read_text())
    context["offline_resources"]["bar_sizes"] = [
        layout[i][0] if i in layout else 0 for i in range(6)
    ]
    path.write_text(json.dumps(context))
    if msix_bir is not None:
        path = directory / "msix_data.json"
        data = json.loads(path.read_text())
        data["msix_info"].update(table_bir=msix_bir, pba_bir=msix_bir)
        path.write_text(json.dumps(data))


def _render(tmp_path, layout, *extra, msix_bir=None):
    from pcileechfwgenerator.build import (
        ConfigurationManager,
        FirmwareBuilder,
        parse_args,
    )

    source, output = tmp_path / "capture", tmp_path / "rendered"
    _large_capture(source, layout, msix_bir)
    args = ["--from-capture", str(source), "--accept-offline-risk"]
    args += ["--board", "pcileech_100t484_x1", "--output", str(output), *extra]
    FirmwareBuilder(ConfigurationManager().create_from_args(parse_args(args))).build()
    (override,) = {
        p.read_text() for p in output.rglob("pcileech_donor_ip_overrides.tcl")
    }
    enabled = set(re.findall(r"CONFIG\.(Bar\d)_Enabled true", override))
    sources = "\n".join(p.read_text() for p in output.rglob("*.sv"))
    return enabled, sources


GPU = {0: (16 * MIB, False, 0xF0000000), 1: (8 * GIB, True, 0x4000000000)}


def test_gpu_like_donor_serves_its_register_bar(tmp_path):
    enabled, _ = _render(tmp_path, GPU)
    assert enabled == {"Bar0"}


@pytest.mark.parametrize("msix_bir", [None, 1])
def test_served_large_bar_renders_rtl_vivado_accepts(tmp_path, msix_bir):
    enabled, rtl = _render(tmp_path, GPU, "--register-bar", "1", msix_bir=msix_bir)
    assert enabled == {"Bar1"}
    # Vivado reads a bare decimal as a 32-bit signed integer and refuses
    # anything larger (Synth 8-10631).
    code = re.sub(r"//.*", "", rtl)
    assert not [
        n for n in re.findall(r"(?<![\w'.])\d{10,}\b", code) if int(n) >= 1 << 31
    ]
    # The register implementation and, with MSI-X, the router are both told 4 GiB.
    owners = re.findall(r"(\w+) #\(\s*\.BAR_SIZE\s*\( 33'h100000000 \)", code)
    expected = {"pcileech_bar_impl_device"}
    if msix_bir is not None:
        expected.add("pcileech_msix_bar_router")
    assert set(owners) == expected
