"""Real parser and stage-boundary checks; no VFIO, container or Vivado needed."""

import logging
import subprocess
from unittest.mock import Mock

import pytest
from pcileechfwgenerator import build

import pcileech


def parsed(*extra):
    return pcileech.create_parser().parse_args(
        ["build", "--bdf", "0000:03:00.0", "--board", "pcileech_100t484_x1", *extra]
    )


@pytest.mark.parametrize("runtime", ["podman", "docker"])
def test_container_command_is_accepted_by_actual_stage_two_parser(
    tmp_path, monkeypatch, runtime
):
    capture = tmp_path / "capture files"
    output = tmp_path / "artifact files"
    donor = tmp_path / "donor template.json"
    donor.write_text("{}")
    export = tmp_path / "template exports" / "export.json"
    args = parsed(
        "--container-mode",
        "container",
        "--datastore",
        str(capture),
        "--output",
        str(output),
        "--donor-template",
        str(donor),
        "--generate-donor-template",
        str(export),
        "--no-mmio-learning",
        "--force-recapture",
        "--enable-error-injection",
        "--writable-bar-fallback",
        "--register-bar",
        "0",
        "--ft601-legacy-phy",
    )
    monkeypatch.setattr(pcileech, "_ensure_container_image", lambda *a, **kw: True)
    run = Mock(return_value=subprocess.CompletedProcess([], 0))
    monkeypatch.setattr(pcileech.subprocess, "run", run)
    assert (
        pcileech._run_in_container(args, runtime, capture, output, logging.getLogger())
        == 0
    )
    command = run.call_args.args[0]
    stage_two = build.parse_args(command[command.index("src.build") + 1 :])
    assert stage_two.output == "/artifacts"
    assert stage_two.profile == 0
    assert stage_two.donor_template == "/donor/template.json"
    assert stage_two.output_template == "/template-output/export.json"
    assert stage_two.no_mmio_learning and stage_two.force_recapture
    assert stage_two.enable_error_injection
    assert stage_two.writable_bar_fallback
    assert stage_two.register_bar == 0
    assert stage_two.ft601_legacy_phy
    assert f"{output}:/artifacts" in command
    assert f"{donor}:/donor/template.json:ro" in command
    assert f"{export.parent}:/template-output" in command
    assert not any(
        arg.startswith("--device") or arg == "--privileged" for arg in command
    )


def test_selected_output_profile_and_mmio_options_reach_local_builder_and_vivado(
    tmp_path, monkeypatch
):
    from pcileechfwgenerator import vivado_handling

    output = tmp_path / "selected output"
    donor = tmp_path / "template.json"
    donor.write_text("{}")
    args = parsed(
        "--local",
        "--datastore",
        str(tmp_path / "capture"),
        "--output",
        str(output),
        "--profile",
        "45.5",
        "--donor-template",
        str(donor),
        "--no-mmio-learning",
        "--force-recapture",
    )
    monkeypatch.setattr(
        build,
        "make_vfio_decision",
        lambda *a, **kw: type("Decision", (), {"enabled": True})(),
    )
    monkeypatch.delenv("PCILEECH_PRODUCTION_DEFAULTS", raising=False)
    builder = Mock()
    builder.return_value.build.return_value = []
    monkeypatch.setattr(build, "FirmwareBuilder", builder)
    assert pcileech.run_local_templating(args) == 0
    cfg = builder.call_args.args[0]
    assert cfg.output_dir == output
    assert cfg.profile_duration == 45.5 and cfg.enable_profiling
    assert cfg.donor_template == str(donor)
    assert not cfg.enable_mmio_learning and cfg.force_recapture
    runner = Mock()
    monkeypatch.setattr(vivado_handling, "VivadoRunner", runner)
    args.vivado_path = str(tmp_path / "Vivado")
    assert pcileech.run_host_vivado(args) == 0
    assert runner.call_args.kwargs["output_dir"] == output
    runner.return_value.run.assert_called_once()


def test_local_profile_request_is_not_silently_disabled_by_environment(
    tmp_path, monkeypatch
):
    args = parsed("--local", "--output", str(tmp_path), "--profile", "45.5")
    monkeypatch.setattr(
        build,
        "make_vfio_decision",
        lambda *a, **kw: type("Decision", (), {"enabled": False})(),
    )
    builder = Mock()
    monkeypatch.setattr(build, "FirmwareBuilder", builder)
    with pytest.raises(ValueError, match="Effective profiling differs"):
        pcileech.run_local_templating(args)
    builder.assert_not_called()


@pytest.mark.parametrize("flag", ["--output", "--build-dir"])
def test_output_alias_and_default(tmp_path, flag):
    args = parsed(flag, str(tmp_path / "artifacts"))
    assert pcileech.build_output_directory(args) == tmp_path / "artifacts"
    assert (
        pcileech.build_output_directory(parsed("--datastore", str(tmp_path)))
        == tmp_path / "output"
    )


@pytest.mark.parametrize(
    "extra",
    [
        ["--advanced-sv"],
        ["--enable-variance"],
        ["--device-type", "network"],
        ["--container-mode", "container", "--profile", "1"],
    ],
)
def test_unsupported_cli_requests_fail_before_collection(monkeypatch, extra):
    collect = Mock()
    monkeypatch.setattr(pcileech, "run_host_collect", collect)
    assert pcileech.handle_build(parsed(*extra)) == 1
    collect.assert_not_called()


def test_profile_duration_reaches_generator_and_profile_artifact(tmp_path, monkeypatch):
    from pcileechfwgenerator.device_clone import behavior_profiler, pcileech_generator

    generator = Mock()
    profiler = Mock()
    monkeypatch.setattr(pcileech_generator, "PCILeechGenerator", generator)
    monkeypatch.setattr(behavior_profiler, "BehaviorProfiler", profiler)
    builder = object.__new__(build.FirmwareBuilder)
    builder.config = build.BuildConfiguration(
        bdf="0000:03:00.0",
        board="pcileech_75t484_x1",
        output_dir=tmp_path,
        profile_duration=45.5,
        enable_profiling=True,
    )
    builder.logger = logging.getLogger()
    builder.file_manager = Mock()
    builder._load_preloaded_config_space = Mock(return_value=None)
    builder._init_components()
    assert generator.call_args.args[0].behavior_capture_duration == 45.5
    builder._generate_profile()
    profiler.return_value.capture_behavior_profile.assert_called_once_with(
        duration=45.5
    )
    builder.file_manager.write_json.assert_called_once_with(
        "behavior_profile.json",
        profiler.return_value.capture_behavior_profile.return_value,
    )


@pytest.mark.parametrize("duration", ["nan", "inf", "-inf"])
def test_stage_two_rejects_nonfinite_duration_before_vfio(duration, monkeypatch):
    decision = Mock()
    monkeypatch.setattr(build, "make_vfio_decision", decision)
    args = build.parse_args(
        [
            "--bdf",
            "0000:03:00.0",
            "--board",
            "pcileech_75t484_x1",
            "--profile=" + duration,
        ]
    )
    with pytest.raises(build.ConfigurationError, match="finite"):
        build.ConfigurationManager().create_from_args(args)
    decision.assert_not_called()


@pytest.mark.parametrize("explicit", [True, False])
@pytest.mark.parametrize("production_profiling", [True, False])
def test_production_defaults_respects_explicit_profile_zero(
    monkeypatch, explicit, production_profiling
):
    from pcileechfwgenerator.utils.vfio_decision import VFIODecision

    monkeypatch.setenv("PCILEECH_PRODUCTION_DEFAULTS", "1")
    monkeypatch.setitem(
        build.PRODUCTION_DEFAULTS, "BEHAVIOR_PROFILING", production_profiling
    )
    monkeypatch.setattr(
        build, "make_vfio_decision", lambda *a, **kw: VFIODecision(True, [], "enabled")
    )
    args = build.parse_args(
        ["--bdf", "0000:03:00.0", "--board", "pcileech_75t484_x1"]
        + (["--profile", "0"] if explicit else [])
    )
    assert args.profile_explicit is explicit
    config = build.ConfigurationManager().create_from_args(args)
    assert config.enable_profiling is (False if explicit else production_profiling)


@pytest.mark.parametrize("opted", [False, True])
def test_writable_bar_fallback_reaches_build_configuration(opted):
    """Read-only is the default; only the explicit flag opts out."""
    extra = ("--writable-bar-fallback",) if opted else ()
    top = parsed(*extra)
    assert getattr(top, "writable_bar_fallback", False) is opted
    stage2 = build.parse_args(
        ["--bdf", "0000:03:00.0", "--board", "pcileech_100t484_x1", *extra]
    )
    config = build.ConfigurationManager().create_from_args(stage2)
    assert config.writable_bar_fallback is opted


def test_container_forwards_writable_bar_fallback():
    from pcileechfwgenerator.cli.container import BuildConfig

    base = dict(bdf="0000:03:00.0", board="pcileech_35t325_x4")
    assert "--writable-bar-fallback" not in BuildConfig(**base).cmd_args()
    assert (
        "--writable-bar-fallback"
        in BuildConfig(**base, writable_bar_fallback=True).cmd_args()
    )


@pytest.mark.parametrize("value", [None, 0, 3])
def test_register_bar_reaches_every_build_path(value, tmp_path, monkeypatch):
    """BAR0 is a real choice, so it must not be lost as a falsy value."""
    from types import SimpleNamespace

    from pcileechfwgenerator.cli.cli import get_parser
    from pcileechfwgenerator.cli.container import BuildConfig

    extra = () if value is None else ("--register-bar", str(value))
    base = ("--bdf", "0000:03:00.0", "--board", "pcileech_100t484_x1")
    stage_two = build.parse_args([*base, *extra])
    assert (
        build.ConfigurationManager().create_from_args(stage_two).register_bar == value
    )
    assert get_parser().parse_args(["build", *base, *extra]).register_bar == value
    forwarded = BuildConfig(bdf=base[1], board=base[3], register_bar=value).cmd_args()
    assert forwarded[len(forwarded) - len(extra) :] == list(extra)
    assert ("--register-bar" in forwarded) is (value is not None)

    args = parsed("--local", "--datastore", str(tmp_path), *extra)
    monkeypatch.setattr(
        build,
        "make_vfio_decision",
        lambda *a, **kw: SimpleNamespace(enabled=False),
    )
    builder = Mock()
    builder.return_value.build.return_value = []
    monkeypatch.setattr(build, "FirmwareBuilder", builder)
    assert pcileech.run_local_templating(args) == 0
    assert builder.call_args.args[0].register_bar == value


@pytest.mark.parametrize("value", ["6", "-1", "x"])
def test_register_bar_must_be_a_standard_bar(value):
    with pytest.raises(SystemExit):
        parsed("--register-bar", value)


@pytest.mark.parametrize(
    "opted,mode", [(False, "readonly_zero"), (True, "generic_ram")]
)
def test_context_records_fallback_mode(opted, mode):
    from types import SimpleNamespace

    from pcileechfwgenerator.device_clone.pcileech_context import (
        PCILeechContextBuilder,
    )

    builder = PCILeechContextBuilder.__new__(PCILeechContextBuilder)
    builder.logger = logging.getLogger("fallback")
    builder.config = SimpleNamespace(writable_bar_fallback=opted)
    config = {"served_bar_index": 0}
    # Exercise the same assignment _build_bar_config performs.
    config["bar_fallback"] = (
        "generic_ram"
        if getattr(builder.config, "writable_bar_fallback", False)
        else "readonly_zero"
    )
    builder._record_served_bar_fidelity(config)
    assert config["served_bar_fidelity"] == mode


@pytest.mark.parametrize(
    "extra, refused",
    [
        ((), True),
        (("--templates-only",), False),
        (("--host-collect-only",), False),
    ],
)
def test_full_build_refuses_board_without_qualified_cdc(extra, refused):
    """Only Stage 3 needs a qualified CDC check; earlier stages stay allowed."""
    args = pcileech.create_parser().parse_args(
        ["build", "--bdf", "0000:03:00.0", "--board", "pcileech_35t484_x1", *extra]
    )
    if refused:
        with pytest.raises(ValueError, match="pcileech_35t484_x1 cannot produce"):
            pcileech.validate_build_options(args)
    else:
        pcileech.validate_build_options(args)


@pytest.mark.parametrize("board", ["pcileech_100t484_x1", "pcileech_75t484_x1"])
def test_full_build_allows_qualified_board(board):
    args = pcileech.create_parser().parse_args(
        ["build", "--bdf", "0000:03:00.0", "--board", board]
    )
    pcileech.validate_build_options(args)


@pytest.mark.parametrize("bdf", ["03:00.0", "0000:03:00.0", "0A:00.0"])
def test_stage_two_accepts_every_bdf_stage_one_accepts(bdf):
    """A capture collected with --bdf 03:00.0 must also render with it."""
    from pcileechfwgenerator.build import ConfigurationManager, parse_args
    from pcileechfwgenerator.host_collect.snapshot import normalize_bdf

    args = parse_args(["--bdf", bdf, "--board", "pcileech_100t484_x1"])
    config = ConfigurationManager().create_from_args(args)
    assert config.bdf == normalize_bdf(bdf)


def test_stage_two_still_rejects_a_malformed_bdf():
    from pcileechfwgenerator.build import ConfigurationManager, parse_args
    from pcileechfwgenerator.exceptions import ConfigurationError

    args = parse_args(["--bdf", "3:0.0", "--board", "pcileech_100t484_x1"])
    with pytest.raises(ConfigurationError, match="Invalid BDF format"):
        ConfigurationManager().create_from_args(args)


def _container_run(tmp_path, monkeypatch, export):
    capture, output = tmp_path / "capture", tmp_path / "capture" / "output"
    output.mkdir(parents=True)
    args = pcileech.create_parser().parse_args(
        [
            "build",
            "--bdf",
            "0000:03:00.0",
            "--board",
            "pcileech_100t484_x1",
            "--container-mode",
            "container",
            "--datastore",
            str(capture),
            "--generate-donor-template",
            export,
        ]
    )
    monkeypatch.setattr(pcileech, "_ensure_container_image", lambda *a, **kw: True)
    run = Mock(return_value=subprocess.CompletedProcess([], 0))
    monkeypatch.setattr(pcileech.subprocess, "run", run)
    pcileech._run_in_container(args, "podman", capture, output, logging.getLogger())
    return output, run.call_args.args[0]


def test_container_template_export_cannot_replace_the_capture(tmp_path, monkeypatch):
    """Only the host knows the real path; the container sees /template-output."""
    from pcileechfwgenerator.exceptions import ConfigurationError

    with pytest.raises(ConfigurationError, match="input capture"):
        _container_run(tmp_path, monkeypatch, "../device_context.json")
    pcileech.subprocess.run.assert_not_called()


def test_container_writes_a_relative_template_beside_the_artifacts(
    tmp_path, monkeypatch
):
    """Match local mode, which resolves it against the output directory."""
    output, command = _container_run(tmp_path, monkeypatch, "exports/donor.json")
    assert f"{output / 'exports'}:/template-output" in command
