"""Offline fixtures are synthetic test data, never collected production inputs."""

import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from pcileechfwgenerator.host_collect.snapshot import SnapshotError

import pcileech
from tests.snapshot_helpers import make_snapshot, offline_fixture


def test_explicit_offline_build_parser(tmp_path):
    args = pcileech.create_parser().parse_args(
        [
            "build",
            "--from-capture",
            str(tmp_path),
            "--board",
            "pcileech_35t484_x1",
            "--templates-only",
            "--local",
        ]
    )
    assert args.from_capture == str(tmp_path)
    assert args.bdf is None


def test_inconsistent_bar_length_rejected(tmp_path):
    from pcileechfwgenerator.host_collect.offline import load_offline_capture

    offline_fixture(tmp_path, size=4095)
    with pytest.raises(SnapshotError, match="BAR"):
        load_offline_capture(tmp_path)


def test_inconsistent_msix_metadata_rejected(tmp_path):
    from pcileechfwgenerator.host_collect.offline import load_offline_capture

    offline_fixture(tmp_path, msix=True)
    path = tmp_path / "msix_data.json"
    data = json.loads(path.read_text())
    data["msix_info"]["table_size"] = 5
    path.write_text(json.dumps(data))
    with pytest.raises(SnapshotError, match="MSI-X"):
        load_offline_capture(tmp_path)


@pytest.mark.parametrize("legacy", [None, "context", "msix"])
def test_offline_render_without_any_hardware_access(tmp_path, monkeypatch, legacy):
    import builtins
    import io
    import os
    import subprocess

    from pcileechfwgenerator.build import (
        ConfigurationManager,
        FirmwareBuilder,
        parse_args,
    )
    from pcileechfwgenerator.exceptions import ConfigurationError

    source = tmp_path / "capture"
    offline_fixture(source, size=16384, msix=True)
    inputs = {p.name: p.read_bytes() for p in source.iterdir()}
    output = tmp_path / "rendered"
    accesses = []

    def guarded(original):
        def wrapped(path, *args, **kwargs):
            value = (
                os.fspath(path) if isinstance(path, (str, bytes, os.PathLike)) else ""
            )
            if isinstance(value, bytes):
                value = value.decode()
            if value.startswith(("/sys/", "/dev/vfio", "/proc/", "/sys")):
                accesses.append(value)
                raise AssertionError("offline path touched hardware")
            return original(path, *args, **kwargs)

        return wrapped

    for module, name in (
        (builtins, "open"),
        (io, "open"),
        (os, "open"),
        (os, "stat"),
        (os, "lstat"),
        (os, "listdir"),
    ):
        monkeypatch.setattr(module, name, guarded(getattr(module, name)))
    original_process = subprocess.Popen

    def forbidden_process(*args, **kwargs):
        # setuptools-scm reads local Git metadata for the package version.
        if args and isinstance(args[0], (list, tuple)) and args[0][0] == "git":
            return original_process(*args, **kwargs)
        accesses.append(str(args))
        raise AssertionError("offline renderer launched a subprocess")

    monkeypatch.setattr(subprocess, "Popen", forbidden_process)
    source_args = ["--from-capture", str(source), "--accept-offline-risk"]
    if legacy:
        key, name = (
            ("DEVICE_CONTEXT_PATH", "device_context.json")
            if legacy == "context"
            else ("MSIX_DATA_PATH", "msix_data.json")
        )
        monkeypatch.setenv(key, str(source / name))
        source_args = ["--host-context-only", "--profile", "0", "--bdf", "0000:03:00.0"]
    args = parse_args(
        [*source_args, "--board", "pcileech_35t484_x1", "--output", str(output)]
    )
    config = ConfigurationManager().create_from_args(args)
    if legacy:
        # Outside the build container the legacy aliases are refused, before
        # any hardware access, instead of silently bypassing --from-capture.
        import pcileechfwgenerator.build as build

        monkeypatch.setattr(build, "_in_container", lambda: False)
        with pytest.raises(ConfigurationError, match="--from-capture"):
            FirmwareBuilder(config)
        assert not accesses and not output.exists()
        assert {p.name: p.read_bytes() for p in source.iterdir()} == inputs
        return
    artifacts = FirmwareBuilder(config).build()
    assert artifacts
    assert any(path.suffix == ".coe" for path in output.rglob("*"))
    provenance = json.loads((output / "device_info.json").read_text())["input_capture"]
    assert (
        provenance["capture_id"]
        == json.loads(inputs["device_context.json"])["capture"]["capture_id"]
    )
    assert provenance["bar_content_source"] == "derived, not sampled"
    assert provenance["msix_table_entries_captured"] is False
    assert not accesses
    assert {p.name: p.read_bytes() for p in source.iterdir()} == inputs


def rewrite_config(directory, mutate):
    """Re-sign fixture bytes so structural checks, rather than SHA mismatch, run."""
    path = directory / "device_context.json"
    context = json.loads(path.read_text())
    config = bytearray.fromhex(context["config_space_hex"])
    mutate(config)
    sidecar = json.loads((directory / "msix_data.json").read_text())
    return make_snapshot(
        directory,
        bytes(config),
        context={
            "offline_resources": context["offline_resources"],
            "host_binding": context["host_binding"],
        },
        msix_info=sidecar["msix_info"],
    )


@pytest.mark.parametrize("size", [-1, True, "4096", 3, 4095, 1 << 33])
def test_invalid_bar_lengths_fail_before_output(tmp_path, size):
    from pcileechfwgenerator.host_collect.offline import import_capture

    source, target = tmp_path / "source", tmp_path / "imported"
    offline_fixture(source, size=size)
    with pytest.raises(SnapshotError):
        import_capture(source, target, "0000:03:00.0")
    assert not target.exists()


@pytest.mark.parametrize("length", [64, 128, 255, 257, 1024])
def test_nonstandard_config_lengths_rejected(tmp_path, length):
    from pcileechfwgenerator.host_collect.offline import load_offline_capture

    offline_fixture(tmp_path)

    def resize(config):
        config[:] = config[:length] + bytes(max(0, length - len(config)))

    rewrite_config(tmp_path, resize)
    with pytest.raises(SnapshotError, match="256 or 4096"):
        load_offline_capture(tmp_path)


@pytest.mark.parametrize("offset,value", [(0, 0), (0, 0xFFFF), (2, 0), (2, 0xFFFF)])
def test_invalid_device_ids_rejected(tmp_path, offset, value):
    from pcileechfwgenerator.host_collect.offline import load_offline_capture

    offline_fixture(tmp_path)

    def mutate(config):
        config[offset : offset + 2] = value.to_bytes(2, "little")

    rewrite_config(tmp_path, mutate)
    with pytest.raises(SnapshotError, match="device IDs"):
        load_offline_capture(tmp_path)


@pytest.mark.parametrize(
    "kind", ["misaligned", "reserved_type", "last_64", "upper_occupied"]
)
def test_inconsistent_bar_layout_rejected(tmp_path, kind):
    from pcileechfwgenerator.host_collect.offline import load_offline_capture

    offline_fixture(tmp_path)

    def mutate(config):
        value = {
            "misaligned": 0x80000010,
            "reserved_type": 0x80000002,
            "last_64": 0x80000004,
            "upper_occupied": 0x80000004,
        }[kind]
        offset = 36 if kind == "last_64" else 16
        config[offset : offset + 4] = value.to_bytes(4, "little")

    rewrite_config(tmp_path, mutate)
    if kind in ("last_64", "upper_occupied"):
        path = tmp_path / "device_context.json"
        data = json.loads(path.read_text())
        data["offline_resources"]["bar_sizes"][5 if kind == "last_64" else 1] = 4096
        path.write_text(json.dumps(data))
    with pytest.raises(SnapshotError, match="BAR"):
        load_offline_capture(tmp_path)


@pytest.mark.parametrize("size", [256, 4096])
def test_valid_capture_and_64bit_bar(tmp_path, size):
    from pcileechfwgenerator.host_collect.offline import (
        captured_bars,
        load_offline_capture,
    )

    offline_fixture(tmp_path, size=16384)

    def mutate(config):
        config.extend(bytes(size - len(config)))
        config[16:20] = (0x80000004).to_bytes(4, "little")
        config[20:24] = (1).to_bytes(4, "little")

    rewrite_config(tmp_path, mutate)
    snapshot = load_offline_capture(tmp_path)
    bar = captured_bars(snapshot)[0]
    assert bar.is_64bit and bar.address == 0x180000000 and bar.size == 16384


@pytest.mark.parametrize(
    "change",
    [
        "table_overrun",
        "pba_overrun",
        "overlap",
        "invalid_bir",
        "cycle",
        "unaligned",
        "truncated",
    ],
)
def test_invalid_msix_layout(tmp_path, change):
    from pcileechfwgenerator.device_clone.msix_capability import parse_msix_capability
    from pcileechfwgenerator.host_collect.offline import load_offline_capture

    offline_fixture(tmp_path, size=16384, msix=True)

    def mutate(config):
        if change == "table_overrun":
            config[0x44:0x48] = (16384 - 8).to_bytes(4, "little")
        elif change == "pba_overrun":
            config[0x48:0x4C] = (16384).to_bytes(4, "little")
        elif change == "overlap":
            config[0x48:0x4C] = (0x1000).to_bytes(4, "little")
        elif change == "invalid_bir":
            config[0x44:0x48] = (0x1006).to_bytes(4, "little")
        elif change == "cycle":
            config[0x41] = 0x40
        elif change == "unaligned":
            config[0x34] = 0x41
        else:
            config[0x34] = 0xFC
            config[0xFC] = 0x11

    rewrite_config(tmp_path, mutate)
    if change in ("table_overrun", "pba_overrun", "overlap", "invalid_bir"):
        context = json.loads((tmp_path / "device_context.json").read_text())
        path = tmp_path / "msix_data.json"
        data = json.loads(path.read_text())
        data["msix_info"] = parse_msix_capability(context["config_space_hex"])
        path.write_text(json.dumps(data))
    with pytest.raises(SnapshotError, match="MSI-X|capability"):
        load_offline_capture(tmp_path)


@pytest.mark.parametrize("legacy", ["unversioned", "identity_only", "missing_sidecar"])
def test_legacy_capture_errors_are_actionable_and_do_not_create_outputs(
    tmp_path, legacy
):
    from pcileechfwgenerator.host_collect.offline import import_capture

    source, output = tmp_path / "source", tmp_path / "output"
    if legacy == "identity_only":
        make_snapshot(source)
    else:
        offline_fixture(source)
        if legacy == "unversioned":
            (source / "device_context.json").write_text('{"config_space_hex": "00"}')
        else:
            (source / "msix_data.json").unlink()
    with pytest.raises(SnapshotError, match="Collect|capture collect"):
        import_capture(source, output, "0000:03:00.0")
    assert not output.exists()


def test_import_preserves_capture_identity_and_source_and_refuses_overwrite(tmp_path):
    from pcileechfwgenerator.host_collect.offline import (
        import_capture,
        load_offline_capture,
    )

    source, target = tmp_path / "source", tmp_path / "target with spaces"
    offline_fixture(source, size=16384, msix=True)
    before = {path.name: path.read_bytes() for path in source.iterdir()}
    first = load_offline_capture(source)
    copied = import_capture(source, target, "0000:03:00.0")
    assert first.identity == copied.identity == load_offline_capture(target).identity
    assert before == {path.name: path.read_bytes() for path in source.iterdir()}
    assert first.context == json.loads((target / "device_context.json").read_text())
    after = {path.name: path.read_bytes() for path in target.iterdir()}
    with pytest.raises(SnapshotError, match="already contains"):
        import_capture(source, target, "0000:03:00.0")
    assert after == {path.name: path.read_bytes() for path in target.iterdir()}


def test_capture_cli_validate_import_and_offline_build_skip_host_checks(
    tmp_path, monkeypatch
):
    import platform
    import sys
    from unittest.mock import Mock

    source, target, output = (
        tmp_path / "source",
        tmp_path / "target",
        tmp_path / "output",
    )
    offline_fixture(source)
    for name in (
        "check_sudo",
        "check_vfio_requirements",
        "check_and_install_requirements",
        "run_host_collect",
    ):
        monkeypatch.setattr(
            pcileech, name, Mock(side_effect=AssertionError("hardware path"))
        )
    # Offline use still needs the collecting Linux host (see the host binding),
    # so run as on that host: Linux, but without root or VFIO.
    monkeypatch.setattr(platform, "system", lambda: "Linux")
    monkeypatch.setattr(platform, "release", lambda: "6.8.0-45-generic")
    monkeypatch.setattr(
        sys, "argv", ["pcileech", "capture", "validate", "--input", str(source)]
    )
    assert pcileech.main() == 0
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "pcileech",
            "capture",
            "import",
            "--bdf",
            "0000:03:00.0",
            "--input",
            str(source),
            "--output",
            str(target),
        ],
    )
    assert pcileech.main() == 0
    render = Mock(return_value=0)
    vivado = Mock(return_value=0)
    monkeypatch.setattr(pcileech, "run_local_templating", render)
    monkeypatch.setattr(pcileech, "run_host_vivado", vivado)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "pcileech",
            "build",
            "--from-capture",
            str(target),
            "--board",
            "pcileech_35t484_x1",
            "--templates-only",
            "--accept-offline-risk",
            "--output",
            str(output),
        ],
    )
    assert pcileech.main() == 0
    assert render.call_args.args[0].bdf == "0000:03:00.0"
    vivado.assert_not_called()
    for name in (
        "check_sudo",
        "check_vfio_requirements",
        "check_and_install_requirements",
        "run_host_collect",
    ):
        getattr(pcileech, name).assert_not_called()


@pytest.mark.parametrize(
    "extra",
    [["--profile", "1", "--local"], ["--host-collect-only"], ["--force-recapture"]],
)
def test_conflicting_offline_options_fail_before_output(tmp_path, monkeypatch, extra):
    from unittest.mock import Mock

    source = tmp_path / "source"
    offline_fixture(source)
    render = Mock()
    monkeypatch.setattr(pcileech, "run_local_templating", render)
    args = pcileech.create_parser().parse_args(
        [
            "build",
            "--from-capture",
            str(source),
            "--board",
            "pcileech_35t484_x1",
            "--templates-only",
            *extra,
        ]
    )
    assert pcileech.handle_build(args) == 1
    render.assert_not_called()


def test_complete_collector_reads_resources_and_publishes_valid_pair(
    tmp_path, monkeypatch
):
    from pathlib import Path

    from pcileechfwgenerator.host_collect.collector import HostCollector
    from pcileechfwgenerator.host_collect.offline import load_offline_capture

    fixture_path = offline_fixture(tmp_path / "fixture")
    config = bytes.fromhex(json.loads(fixture_path.read_text())["config_space_hex"])
    monkeypatch.setattr(HostCollector, "_read_config_space", lambda self: config)
    original = Path.read_text

    def resource(path, *args, **kwargs):
        if str(path) == "/sys/bus/pci/devices/0000:03:00.0/resource":
            return "80000000 80000fff 200\n" + "0 0 0\n" * 5
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", resource)
    target = tmp_path / "collected"
    assert HostCollector("0000:03:00.0", target, complete_capture=True).run() == 0
    assert (
        load_offline_capture(target).context["offline_resources"]["bar_sizes"][0]
        == 4096
    )


@pytest.mark.parametrize("entry", ["unified", "stage2"])
@pytest.mark.parametrize(
    "conflict",
    [
        "output_is_capture",
        "template_in_capture",
        "large_bar",
        "no_memory_bar",
        "wrong_bdf",
    ],
)
def test_render_preflight_preserves_input_and_creates_no_output(
    tmp_path, entry, conflict
):
    from pcileechfwgenerator.build import (
        ConfigurationManager,
        FirmwareBuilder,
        parse_args,
    )
    from pcileechfwgenerator.exceptions import ConfigurationError

    source, output = tmp_path / "source", tmp_path / "output"
    offline_fixture(
        source, size=(32 * 1024 * 1024 if conflict == "large_bar" else 4096)
    )
    if conflict == "no_memory_bar":
        rewrite_config(
            source,
            lambda config: config.__setitem__(
                slice(16, 20), (0x80000001).to_bytes(4, "little")
            ),
        )
    if conflict == "output_is_capture":
        output = source
    extra = []
    if conflict == "template_in_capture":
        extra = [
            "--generate-donor-template" if entry == "unified" else "--output-template",
            str(source / "new.json"),
        ]
    if conflict == "wrong_bdf":
        extra = ["--bdf", "0000:04:00.0"]
    before = {path.name: path.read_bytes() for path in source.iterdir()}
    argv = [
        "--from-capture",
        str(source),
        "--board",
        "pcileech_35t484_x1",
        "--output",
        str(output),
        *extra,
    ]
    if entry == "unified":
        args = pcileech.create_parser().parse_args(["build", "--templates-only", *argv])
        assert pcileech.handle_build(args) == 1
    else:
        with pytest.raises(ConfigurationError):
            FirmwareBuilder(ConfigurationManager().create_from_args(parse_args(argv)))
    assert conflict == "output_is_capture" or not output.exists()
    assert before == {path.name: path.read_bytes() for path in source.iterdir()}


def test_render_request_allows_output_inside_capture(tmp_path):
    """The default <datastore>/output layout must render offline."""
    from pcileechfwgenerator.exceptions import ConfigurationError
    from pcileechfwgenerator.host_collect.offline import (
        load_offline_capture,
        validate_render_request,
    )

    source = tmp_path / "source"
    offline_fixture(source)
    snapshot = load_offline_capture(source)
    validate_render_request(snapshot, source, source / "output")
    with pytest.raises(ConfigurationError, match="contain it"):
        validate_render_request(snapshot, source / "sub", source)


def test_container_offline_capture_is_read_only_and_uses_real_parser(
    tmp_path, monkeypatch
):
    import logging
    from unittest.mock import Mock

    from pcileechfwgenerator.build import parse_args

    source, output = tmp_path / "source", tmp_path / "output"
    args = pcileech.create_parser().parse_args(
        [
            "build",
            "--from-capture",
            str(source),
            "--bdf",
            "0000:03:00.0",
            "--board",
            "pcileech_35t484_x1",
            "--templates-only",
            "--container-mode",
            "container",
        ]
    )
    run = Mock(return_value=Mock(returncode=1))
    monkeypatch.setattr(
        pcileech, "_ensure_container_image", lambda *args, **kwargs: True
    )
    monkeypatch.setattr(pcileech.subprocess, "run", run)
    assert (
        pcileech._run_in_container(
            args, "podman", source, output, logging.getLogger(__name__)
        )
        == 1
    )
    command = run.call_args.args[0]
    assert f"{source}:/datastore:ro" in command
    parsed = parse_args(command[command.index("src.build") + 1 :])
    assert parsed.from_capture == "/datastore"
    assert parsed.profile == 0


def _reuse_build(tmp_path, monkeypatch, sysfs_config):
    from pcileechfwgenerator.host_collect import snapshot as snapshot_mod

    datastore = tmp_path / "datastore"
    fixture = offline_fixture(datastore)
    root = tmp_path / "sys"
    if sysfs_config:
        config = bytes.fromhex(json.loads(fixture.read_text())["config_space_hex"])
        (root / "0000:03:00.0").mkdir(parents=True)
        (root / "0000:03:00.0" / "config").write_bytes(config)
    monkeypatch.setattr(snapshot_mod, "SYSFS_PCI_ROOT", root)
    seen = []
    monkeypatch.setattr(
        pcileech, "run_local_templating", lambda args: seen.append(args) or 0
    )
    monkeypatch.setattr(pcileech, "run_host_collect", lambda args: 1)
    args = pcileech.create_parser().parse_args(
        [
            "build",
            "--bdf",
            "0000:03:00.0",
            "--board",
            "pcileech_35t484_x1",
            "--datastore",
            str(datastore),
            "--templates-only",
            "--accept-offline-risk",
            "--local",
        ]
    )
    assert pcileech.handle_build(args) == 0
    return datastore, seen[0]


def test_reuse_with_absent_donor_routes_through_from_capture(tmp_path, monkeypatch):
    datastore, args = _reuse_build(tmp_path, monkeypatch, sysfs_config=False)
    assert Path(args.from_capture) == datastore.resolve()


def test_reuse_with_present_donor_stays_live(tmp_path, monkeypatch):
    _, args = _reuse_build(tmp_path, monkeypatch, sysfs_config=True)
    assert not getattr(args, "from_capture", None)


@pytest.mark.parametrize(
    ("state", "message"),
    [
        ("valid", "Capture already present, reusing"),
        ("different-bdf", "not the requested donor"),
        ("partial", "partial capture"),
        ("invalid", "missing or unreadable msix_data.json"),
    ],
)
def test_host_collect_only_existing_capture(tmp_path, monkeypatch, state, message):
    """Reuse a valid capture and preserve files when validation fails."""
    from pcileechfwgenerator.host_collect import snapshot as snapshot_mod

    datastore = tmp_path / "datastore"
    context = offline_fixture(datastore)
    bdf = "0000:04:00.0" if state == "different-bdf" else "0000:03:00.0"
    if state == "partial":
        context.unlink()
    if state == "invalid":
        (datastore / "msix_data.json").unlink()
    contents = {path.name: path.read_bytes() for path in datastore.iterdir()}
    monkeypatch.setattr(snapshot_mod, "SYSFS_PCI_ROOT", tmp_path / "sys")
    collect = Mock()
    template = Mock()
    log = Mock()
    monkeypatch.setattr(pcileech, "run_host_collect", collect)
    monkeypatch.setattr(pcileech, "run_local_templating", template)
    valid = state == "valid"
    monkeypatch.setattr(pcileech, "log_info_safe" if valid else "log_error_safe", log)
    args = pcileech.create_parser().parse_args(
        [
            "build",
            "--bdf",
            bdf,
            "--board",
            "pcileech_35t484_x1",
            "--datastore",
            str(datastore),
            "--host-collect-only",
            "--local",
        ]
    )

    assert pcileech.handle_build(args) == (0 if valid else 1)
    collect.assert_not_called()
    template.assert_not_called()
    output = log.call_args.args[1]
    assert message in output
    if state in ("different-bdf", "invalid"):
        # A rejected capture is named once, and the advice never says to delete it.
        assert output.count(str(datastore)) == 1
        assert "remove that directory" not in output
        assert "new --datastore" in output
    assert {path.name: path.read_bytes() for path in datastore.iterdir()} == contents


def _placeholder_capture(directory, msix=False):
    """A capture whose IDs are the synthetic generic placeholder (8086:1234)."""
    offline_fixture(directory, msix=msix)

    def mutate(config):
        # vendor 0x8086, device 0x1234, little-endian: 86 80 34 12
        config[0:4] = bytes.fromhex("86803412")

    rewrite_config(directory, mutate)
    return directory


def test_live_write_snapshot_accepts_placeholder_pair_donor(tmp_path):
    from pcileechfwgenerator.host_collect.snapshot import write_snapshot

    source = _placeholder_capture(tmp_path / "fixture")
    context = json.loads((source / "device_context.json").read_text())
    write_snapshot(
        tmp_path / "live",
        "0000:03:00.0",
        bytes.fromhex(context["config_space_hex"]),
        {},
        {"offline_resources": context["offline_resources"]},
    )


def _rtl8168_capture(directory, msix=False):
    """A genuine Realtek RTL8168 donor (10EC:8168), a common real donor card."""
    offline_fixture(directory, msix=msix)

    def mutate(config):
        # vendor 0x10EC, device 0x8168, little-endian: EC 10 68 81
        config[0:4] = bytes.fromhex("ec106881")

    rewrite_config(directory, mutate)
    return directory


def test_offline_real_rtl8168_accepted_without_escape_hatch(tmp_path, monkeypatch):
    # Regression: the real RTL8168 is no longer blocklisted (tcl_builder default
    # is now the synthetic 0x8086:0x1234), so it must load with no escape hatch.
    from pcileechfwgenerator.host_collect.offline import load_offline_capture

    monkeypatch.delenv("PCILEECH_ALLOW_PLACEHOLDER_IDS", raising=False)
    snapshot = load_offline_capture(_rtl8168_capture(tmp_path))
    assert snapshot.identity.vendor_id == 0x10EC
    assert snapshot.identity.device_id == 0x8168


def test_offline_placeholder_honors_escape_hatch(tmp_path, monkeypatch):
    from pcileechfwgenerator.host_collect.offline import load_offline_capture

    monkeypatch.setenv("PCILEECH_ALLOW_PLACEHOLDER_IDS", "1")
    load_offline_capture(_placeholder_capture(tmp_path))


def test_offline_placeholder_rejected_by_default(tmp_path, monkeypatch):
    from pcileechfwgenerator.host_collect.offline import load_offline_capture

    monkeypatch.delenv("PCILEECH_ALLOW_PLACEHOLDER_IDS", raising=False)
    with pytest.raises(SnapshotError, match="placeholder"):
        load_offline_capture(_placeholder_capture(tmp_path))


def test_msix_extra_keys_are_ignored(tmp_path):
    from pcileechfwgenerator.host_collect.offline import load_offline_capture

    offline_fixture(tmp_path, size=16384, msix=True)
    load_offline_capture(tmp_path)  # valid before the extra field is added
    edit = json.loads((tmp_path / "msix_data.json").read_text())
    edit["msix_info"]["vector_count"] = 8
    (tmp_path / "msix_data.json").write_text(json.dumps(edit))
    load_offline_capture(tmp_path)


def test_absent_msix_extra_keys_are_ignored(tmp_path):
    from pcileechfwgenerator.host_collect.offline import load_offline_capture

    offline_fixture(tmp_path)
    edit = json.loads((tmp_path / "msix_data.json").read_text())
    edit["msix_info"] = {"table_size": 0, "vector_count": 0}
    (tmp_path / "msix_data.json").write_text(json.dumps(edit))
    load_offline_capture(tmp_path)


def test_oversized_capture_rejected(tmp_path):
    from pcileechfwgenerator.host_collect.offline import load_offline_capture
    from pcileechfwgenerator.host_collect.snapshot import MAX_CAPTURE_FILE_BYTES

    offline_fixture(tmp_path)
    path = tmp_path / "device_context.json"
    payload = json.loads(path.read_text())
    payload["padding"] = "x" * MAX_CAPTURE_FILE_BYTES
    path.write_text(json.dumps(payload))
    with pytest.raises(SnapshotError, match="too large"):
        load_offline_capture(tmp_path)


@pytest.mark.parametrize("name", ["device_context.json", "msix_data.json"])
def test_symlinked_capture_rejected(tmp_path, name):
    from pcileechfwgenerator.host_collect.offline import load_offline_capture

    real = tmp_path / "real"
    offline_fixture(real)
    linked = tmp_path / "linked"
    linked.mkdir()
    for file in ("device_context.json", "msix_data.json"):
        target = linked / file
        if file == name:
            target.symlink_to(real / file)
        else:
            target.write_bytes((real / file).read_bytes())
    with pytest.raises(SnapshotError, match="symlink"):
        load_offline_capture(linked)


def test_import_requires_bdf(tmp_path):
    with pytest.raises(SystemExit) as error:
        pcileech.create_parser().parse_args(
            [
                "capture",
                "import",
                "--input",
                str(tmp_path),
                "--output",
                str(tmp_path / "o"),
            ]
        )
    assert error.value.code == 2


def test_import_rejects_capture_for_other_bdf(tmp_path):
    offline_fixture(tmp_path / "src")
    args = pcileech.create_parser().parse_args(
        [
            "capture",
            "import",
            "--bdf",
            "0000:04:00.0",
            "--input",
            str(tmp_path / "src"),
            "--output",
            str(tmp_path / "dst"),
        ]
    )
    assert pcileech.handle_capture(args) == 1
    assert not (tmp_path / "dst").exists()


def test_validate_bdf_is_optional(tmp_path):
    offline_fixture(tmp_path)
    parser = pcileech.create_parser()
    assert (
        pcileech.handle_capture(
            parser.parse_args(["capture", "validate", "--input", str(tmp_path)])
        )
        == 0
    )
    assert (
        pcileech.handle_capture(
            parser.parse_args(
                [
                    "capture",
                    "validate",
                    "--input",
                    str(tmp_path),
                    "--bdf",
                    "0000:04:00.0",
                ]
            )
        )
        == 1
    )


def test_unassigned_bar_zero_range_is_unimplemented():
    from pcileechfwgenerator.host_collect.offline import capture_bar_sizes

    assert capture_bar_sizes("0x0 0x0 0x200\n" + "0x0 0x0 0x0\n" * 5) == [0] * 6


def _container_render(tmp_path, monkeypatch, **fixture):
    import builtins
    import io
    import os
    import subprocess

    import pcileechfwgenerator.build as build

    capture = tmp_path / "capture"
    offline_fixture(capture, size=16384, msix=True, **fixture)
    monkeypatch.setenv("DEVICE_CONTEXT_PATH", str(capture / "device_context.json"))
    monkeypatch.setenv("MSIX_DATA_PATH", str(capture / "msix_data.json"))
    monkeypatch.setenv("PCILEECH_HOST_CONTEXT_ONLY", "1")
    monkeypatch.setattr(build, "_in_container", lambda: True)
    touched = []

    def guarded(original):
        def wrapped(path, *args, **kwargs):
            value = (
                os.fspath(path) if isinstance(path, (str, bytes, os.PathLike)) else ""
            )
            value = value.decode() if isinstance(value, bytes) else value
            if value.startswith(("/sys", "/dev/vfio", "/proc/bus")):
                touched.append(value)
                raise AssertionError("container render touched hardware")
            return original(path, *args, **kwargs)

        return wrapped

    for module, name in ((builtins, "open"), (io, "open"), (os, "open")):
        monkeypatch.setattr(module, name, guarded(getattr(module, name)))
    real_popen = subprocess.Popen

    def only_git(*args, **kwargs):
        if args and isinstance(args[0], (list, tuple)) and args[0][0] == "git":
            return real_popen(*args, **kwargs)
        raise AssertionError("container render launched a subprocess")

    monkeypatch.setattr(subprocess, "Popen", only_git)
    output = tmp_path / "out"
    args = build.parse_args(
        [
            "--host-context-only",
            "--bdf",
            "0000:03:00.0",
            "--board",
            "pcileech_35t484_x1",
            "--output",
            str(output),
            "--profile",
            "0",
        ]
    )
    build.FirmwareBuilder(build.ConfigurationManager().create_from_args(args)).build()
    assert not touched
    return output


def test_container_build_renders_donor_modules_from_capture(tmp_path, monkeypatch):
    """The live container stage renders the donor, not board defaults."""
    from tests.snapshot_helpers import config_bytes

    output = _container_render(tmp_path, monkeypatch)
    coe = (output / "src" / "pcileech_cfgspace.coe").read_text()
    # Shadow-BRAM word order: config byte +0 is the most significant byte, so
    # the first COE word reads as the donor's raw config bytes in order.
    donor_dw0 = config_bytes()[:4].hex()
    assert donor_dw0 in coe.lower()
    assert list((output / "src").glob("*.sv")), "generator SV modules missing"
    info = json.loads((output / "device_info.json").read_text())
    assert info["input_capture"]["mode"] == "container"
    assert not (output / "OFFLINE_BUILD_WARNING.txt").exists()


def test_identity_capture_does_not_skip_generator(tmp_path, monkeypatch):
    import pcileechfwgenerator.build as build

    offline_fixture(tmp_path)
    monkeypatch.setenv("DEVICE_CONTEXT_PATH", str(tmp_path / "device_context.json"))
    builder = object.__new__(build.FirmwareBuilder)
    builder.offline_capture = None
    builder.config = build.BuildConfiguration(
        bdf="0000:03:00.0", board="b", output_dir=tmp_path / "out"
    )
    assert builder._check_host_collected_context() is None


@pytest.mark.parametrize("size,ok", [(64, False), (128, True)])
def test_render_requires_memory_bar_of_min_size(tmp_path, size, ok):
    from pcileechfwgenerator.exceptions import ConfigurationError
    from pcileechfwgenerator.host_collect.offline import (
        load_offline_capture,
        validate_render_request,
    )

    offline_fixture(tmp_path / "capture", size=size)
    snapshot = load_offline_capture(tmp_path / "capture")
    if ok:
        validate_render_request(snapshot, tmp_path / "capture", tmp_path / "out")
    else:
        with pytest.raises(ConfigurationError, match="at least 128 bytes"):
            validate_render_request(snapshot, tmp_path / "capture", tmp_path / "out")


@pytest.mark.parametrize("strict", [True, False])
def test_malformed_resource_fails_only_strict_collection(tmp_path, monkeypatch, strict):
    from pathlib import Path

    from pcileechfwgenerator.host_collect.collector import HostCollector

    fixture_path = offline_fixture(tmp_path / "fixture")
    config = bytes.fromhex(json.loads(fixture_path.read_text())["config_space_hex"])
    monkeypatch.setattr(HostCollector, "_read_config_space", lambda self: config)
    original = Path.read_text

    def resource(path, *args, **kwargs):
        if str(path).endswith("/resource"):
            return "not a resource file\n"
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", resource)
    target = tmp_path / "collected"
    collector = HostCollector(
        "0000:03:00.0",
        target,
        complete_capture=True,
        strict_offline_resources=strict,
    )
    assert collector.run() == (1 if strict else 0)
    if not strict:
        context = json.loads((target / "device_context.json").read_text())
        assert "offline_resources" not in context


def test_offline_msix_preload_passes_only_layout_fields(tmp_path):
    """A hand-edited sidecar must not smuggle table contents into the build (#682)."""
    from pcileechfwgenerator.device_clone.pcileech_generator import (
        PCILeechGenerator,
    )
    from pcileechfwgenerator.host_collect.offline import load_offline_capture

    offline_fixture(tmp_path, size=16384, msix=True)
    edit = json.loads((tmp_path / "msix_data.json").read_text())
    edit["msix_info"].update(
        table_entries=[{"vector": 0, "data": "00" * 16}],
        table_init_hex="deadbeef",
        vector_count=8,
    )
    (tmp_path / "msix_data.json").write_text(json.dumps(edit))
    generator = object.__new__(PCILeechGenerator)
    generator.offline_capture = load_offline_capture(tmp_path)

    data = generator._preload_msix_data_early()

    layout = {
        "table_size",
        "table_bir",
        "table_offset",
        "pba_bir",
        "pba_offset",
        "enabled",
        "function_mask",
    }
    assert set(data["capability_info"]) == layout
    assert set(data) == layout | {
        "capability_info",
        "is_valid",
        "validation_errors",
        "preloaded",
    }


@pytest.mark.parametrize(
    "svid, ssid",
    [(0x0000, 0x0000), (0x1AF4, 0x0000), (0x0000, 0x1100), (0xFFFF, 0xFFFF)],
)
def test_render_keeps_raw_subsystem_ids(tmp_path, monkeypatch, svid, ssid):
    """0x0000 / 0xFFFF are donor data, not 'missing'; never swap in VID:DID."""
    import re

    output = _container_render(tmp_path, monkeypatch, subsystem=(svid, ssid))
    coe = (output / "src" / "pcileech_cfgspace.coe").read_text().lower()
    # COE rows are BRAM-order DWORDs; DWORD 0x2C holds config bytes
    # SVID[7:0], SVID[15:8], SSID[7:0], SSID[15:8] (byte +0 most significant).
    dwords = re.findall(r"^([0-9a-f]{8}),", coe, re.MULTILINE)
    raw = svid.to_bytes(2, "little") + ssid.to_bytes(2, "little")
    assert dwords[0x2C // 4] == raw.hex()


# --- Local builds render from the Stage 1 capture ---------------------


def _present_donor(tmp_path, monkeypatch, **fixture):
    from pcileechfwgenerator.host_collect import snapshot as snapshot_mod

    datastore = tmp_path / "datastore"
    context = offline_fixture(datastore, size=16384, msix=True, **fixture)
    config = bytes.fromhex(json.loads(context.read_text())["config_space_hex"])
    root = tmp_path / "sysfs"
    (root / "0000:03:00.0").mkdir(parents=True)
    (root / "0000:03:00.0" / "config").write_bytes(config)
    monkeypatch.setattr(snapshot_mod, "SYSFS_PCI_ROOT", root)
    return datastore


def _local_args(datastore, output, *extra):
    return pcileech.create_parser().parse_args(
        [
            "build",
            "--bdf",
            "0000:03:00.0",
            "--board",
            "pcileech_35t484_x1",
            "--datastore",
            str(datastore),
            "--output",
            str(output),
            "--local",
            *extra,
        ]
    )


def test_local_build_renders_capture_with_hardware_forbidden(tmp_path, monkeypatch):
    """The complete local Stage 2 (context, templates, COE) does no device I/O;
    its only live access is the identity check of the (fake) PCI header."""
    import builtins
    import io
    import os
    import subprocess

    from tests.snapshot_helpers import config_bytes

    datastore = _present_donor(tmp_path, monkeypatch)
    monkeypatch.delenv("PCILEECH_PRODUCTION_DEFAULTS", raising=False)
    touched = []

    def guarded(original):
        def wrapped(path, *args, **kwargs):
            value = (
                os.fspath(path) if isinstance(path, (str, bytes, os.PathLike)) else ""
            )
            value = value.decode() if isinstance(value, bytes) else value
            if value.startswith(("/sys", "/dev/vfio", "/proc/bus")):
                touched.append(value)
                raise AssertionError("local Stage 2 touched hardware: " + value)
            return original(path, *args, **kwargs)

        return wrapped

    for module, name in (
        (builtins, "open"),
        (io, "open"),
        (os, "open"),
        (os, "stat"),
        (os, "lstat"),
        (os, "listdir"),
    ):
        monkeypatch.setattr(module, name, guarded(getattr(module, name)))
    real_popen = subprocess.Popen

    def only_git(*args, **kwargs):
        if args and isinstance(args[0], (list, tuple)) and args[0][0] == "git":
            return real_popen(*args, **kwargs)
        raise AssertionError("local Stage 2 launched a subprocess")

    monkeypatch.setattr(subprocess, "Popen", only_git)
    output = tmp_path / "out"
    assert pcileech.run_local_templating(_local_args(datastore, output)) == 0
    assert not touched
    info = json.loads((output / "device_info.json").read_text())
    assert info["input_capture"]["mode"] == "local"
    coe = (output / "src" / "pcileech_cfgspace.coe").read_text()
    assert config_bytes()[:4].hex() in coe.lower()
    assert not (output / "OFFLINE_BUILD_WARNING.txt").exists()


def test_local_profile_request_keeps_the_live_path(tmp_path, monkeypatch):
    from pcileechfwgenerator import build

    seen = {}

    class Builder:
        def __init__(self, cfg):
            seen["cfg"] = cfg

        def build(self):
            return []

    monkeypatch.setattr(build, "FirmwareBuilder", Builder)
    monkeypatch.setattr(
        build,
        "make_vfio_decision",
        lambda *a, **kw: type("Decision", (), {"enabled": True})(),
    )
    monkeypatch.delenv("PCILEECH_PRODUCTION_DEFAULTS", raising=False)
    datastore = tmp_path / "datastore"
    args = _local_args(datastore, tmp_path / "out")
    assert pcileech.run_local_templating(args) == 0
    assert seen["cfg"].capture_dir == datastore.resolve()
    args = _local_args(datastore, tmp_path / "out", "--profile", "5")
    assert pcileech.run_local_templating(args) == 0
    assert seen["cfg"].capture_dir is None


def _local_builder(tmp_path, datastore, **overrides):
    from pcileechfwgenerator.build import BuildConfiguration, FirmwareBuilder

    values = dict(
        bdf="0000:03:00.0",
        board="pcileech_35t484_x1",
        output_dir=tmp_path / "out",
        enable_profiling=False,
        capture_dir=datastore,
    )
    values.update(overrides)
    return FirmwareBuilder(BuildConfiguration(**values))


def test_local_capture_requires_the_same_present_donor(tmp_path, monkeypatch):
    from pcileechfwgenerator.host_collect import snapshot as snapshot_mod
    from pcileechfwgenerator.host_collect.snapshot import SnapshotError

    datastore = _present_donor(tmp_path, monkeypatch)
    assert _local_builder(tmp_path, datastore).capture_mode == "local"
    monkeypatch.setattr(snapshot_mod, "SYSFS_PCI_ROOT", tmp_path / "empty")
    with pytest.raises(SnapshotError, match="--from-capture"):
        _local_builder(tmp_path, datastore)


def test_local_capture_refuses_profiling(tmp_path, monkeypatch):
    from pcileechfwgenerator.exceptions import ConfigurationError

    datastore = _present_donor(tmp_path, monkeypatch)
    with pytest.raises(ConfigurationError, match="profiling"):
        _local_builder(tmp_path, datastore, enable_profiling=True, profile_duration=5.0)


def test_local_stage_one_records_bar_lengths_strictly(monkeypatch, tmp_path):
    """Every render reads BAR lengths from the capture; Stage 1 must fail
    rather than publish a capture no build can use."""
    from pcileechfwgenerator.host_collect import collector as collector_mod

    seen = {}

    class Collector:
        def __init__(self, *args, **kwargs):
            seen.update(kwargs)

        def run(self):
            return 1

    monkeypatch.setattr(collector_mod, "HostCollector", Collector)
    args = _local_args(tmp_path / "datastore", tmp_path / "out")
    pcileech.run_host_collect(args)
    assert seen["strict_offline_resources"] is True


def _bar_capture(tmp_path, bar0, upper=0):
    from types import SimpleNamespace

    from tests.snapshot_helpers import config_bytes

    config = bytearray(config_bytes())
    config[16:20] = bar0.to_bytes(4, "little")
    config[20:24] = upper.to_bytes(4, "little")
    config[24:28] = (0xF7E00000).to_bytes(4, "little")
    context = {
        "offline_resources": {
            "schema_version": 1,
            "source": "linux_sysfs_resource",
            "bar_sizes": [0, 0, 4096, 0, 0, 0],
        }
    }
    return SimpleNamespace(config_space=bytes(config), context=context)


def test_unassigned_64bit_bar_is_unimplemented_not_refused(tmp_path):
    from pcileechfwgenerator.host_collect.offline import captured_bars

    bars = captured_bars(_bar_capture(tmp_path, 0x0000000C))
    assert [bar.index for bar in bars] == [2]


@pytest.mark.parametrize("bar0,upper", [(0xE000000C, 0), (0x0000000C, 0x1)])
def test_bar_with_an_address_but_no_length_is_still_refused(tmp_path, bar0, upper):
    from pcileechfwgenerator.host_collect.offline import captured_bars

    with pytest.raises(SnapshotError, match="without a measured length"):
        captured_bars(_bar_capture(tmp_path, bar0, upper))


def test_learned_model_on_huge_bar_is_clamped_or_refused():
    import logging

    from pcileechfwgenerator.device_clone.bar_model_loader import (
        BarModel,
        RegisterSpec,
    )
    from pcileechfwgenerator.exceptions import PCILeechGenerationError
    from pcileechfwgenerator.templating.sv_overlay_generator import (
        SVOverlayGenerator,
    )
    from pcileechfwgenerator.templating.template_renderer import TemplateRenderer

    generator = SVOverlayGenerator(TemplateRenderer(), logging.getLogger("t"))
    reg = RegisterSpec(0x10, 4, 0, 0xFF, {})
    generator._select_served_bar_model = lambda c: BarModel(
        size=16 << 30, registers={0x10: reg}
    )
    model, fidelity = generator._served_bar_impl({})
    assert (model.size, fidelity) == (1 << 32, "learned")
    far = RegisterSpec((1 << 32), 4, 0, 0xFF, {})
    generator._select_served_bar_model = lambda c: BarModel(
        size=16 << 30, registers={1 << 32: far}
    )
    with pytest.raises(PCILeechGenerationError, match="4 GiB"):
        generator._served_bar_impl({})
    # A 4 GiB BAR decodes every offset bit (no bit-31 alias).
    generator._select_served_bar_model = lambda c: BarModel(
        size=4 << 30, registers={0x10: reg}
    )
    assert generator._served_bar_impl({})[0].size == 4 << 30


def test_provenance_records_an_applied_donor_template(tmp_path, monkeypatch):
    datastore = _present_donor(tmp_path, monkeypatch)
    template = tmp_path / "donor.json"
    template.write_text("{}")
    builder = _local_builder(tmp_path, datastore, donor_template=str(template))
    written = {}
    builder.file_manager.write_json = lambda name, data: written.update({name: data})
    builder._save_device_info({"config_space_data": {"device_info": {"x": 1}}})
    capture = written["device_info.json"]["input_capture"]
    assert capture["mode"] == "local" and capture["donor_template_applied"] is True


def test_saved_bridge_capture_is_not_blamed_on_the_datastore(tmp_path):
    """Collecting the same bridge again cannot help; ask for another device."""
    from pcileechfwgenerator.host_collect.offline import validate_offline_snapshot
    from pcileechfwgenerator.host_collect.snapshot import SnapshotError, load_snapshot
    from tests.snapshot_helpers import make_config, make_snapshot

    context = make_snapshot(tmp_path, make_config(header_type=0x01))
    snapshot = load_snapshot(context, tmp_path / "msix_data.json", "0000:03:00.0")
    with pytest.raises(SnapshotError, match="PCI bridge") as caught:
        validate_offline_snapshot(snapshot)
    assert "endpoint" in str(caught.value)
    assert "Collect the requested donor" not in str(caught.value)


def test_donor_template_export_may_go_beside_the_default_output(tmp_path):
    """<datastore>/output is allowed for artifacts, so allow the export there."""
    from pcileechfwgenerator.exceptions import ConfigurationError
    from pcileechfwgenerator.host_collect.offline import (
        load_offline_capture,
        validate_render_request,
    )

    source = tmp_path / "source"
    offline_fixture(source)
    snapshot = load_offline_capture(source)
    output = source / "output"
    validate_render_request(snapshot, source, output, output / "donor.json")
    for unsafe in (source, source / "device_context.json", source / "new.json"):
        with pytest.raises(ConfigurationError, match="input capture"):
            validate_render_request(snapshot, source, output, unsafe)


@pytest.mark.parametrize("failing_stage", ["template", "vivado"])
def test_offline_build_failure_is_reported_at_its_own_stage(
    tmp_path, monkeypatch, failing_stage
):
    """Failures used to be reported as "startup" whatever stage they hit."""
    from pcileechfwgenerator import telemetry

    monkeypatch.setitem(telemetry._context, "stage", "startup")
    monkeypatch.setitem(telemetry._context, "mode", "unknown")
    reported = []

    def fail(_args):
        raise RuntimeError("stage failed")

    monkeypatch.setattr(
        pcileech,
        "run_local_templating",
        fail if failing_stage == "template" else lambda _args: 0,
    )
    monkeypatch.setattr(pcileech, "run_host_vivado", fail)
    monkeypatch.setattr(
        pcileech,
        "_report_error",
        lambda _exc: reported.append(telemetry._context["stage"]),
    )
    source = tmp_path / "source"
    offline_fixture(source)
    args = pcileech.create_parser().parse_args(
        [
            "build",
            "--from-capture",
            str(source),
            "--board",
            "pcileech_100t484_x1",
            "--output",
            str(tmp_path / "output"),
            "--accept-offline-risk",
        ]
    )
    assert pcileech.handle_build(args) == 1
    assert reported == [failing_stage]


def test_relative_template_export_is_checked_where_it_is_written(tmp_path, monkeypatch):
    """The export is written relative to the output, not the working directory."""
    from pcileechfwgenerator.exceptions import ConfigurationError
    from pcileechfwgenerator.host_collect.offline import (
        load_offline_capture,
        validate_render_request,
    )

    source = tmp_path / "source"
    offline_fixture(source)
    snapshot = load_offline_capture(source)
    output = source / "output"
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ConfigurationError, match="input capture"):
        validate_render_request(snapshot, source, output, "../device_context.json")
    # Beside the artifacts, even when the command runs inside the capture.
    monkeypatch.chdir(source)
    validate_render_request(snapshot, source, output, "donor.json")
