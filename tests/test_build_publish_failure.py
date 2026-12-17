"""A refused post-build publication is diagnosable and never looks published."""

import copy
import io
import json
import logging
import pickle
from pathlib import Path
from types import SimpleNamespace

import pytest
from pcileechfwgenerator import telemetry
from pcileechfwgenerator.exceptions import (
    BitstreamOutputError,
    BuildPublishError,
    VivadoIntegrationError,
)
from pcileechfwgenerator.vivado_handling import (
    build_evidence,
)
from pcileechfwgenerator.vivado_handling import pcileech_build_integration as pbi
from pcileechfwgenerator.vivado_handling import (
    vivado_error_reporter,
    vivado_runner,
    vivado_utils,
)
from pcileechfwgenerator.vivado_handling.build_evidence import (
    record_build_success,
    write_build_manifest,
)
from pcileechfwgenerator.vivado_handling.requester_qualification import (
    unqualified_vivado_message,
)
from pcileechfwgenerator.vivado_handling.vivado_diagnostics import VivadoDiagnostics


def _project(tmp_path, *, bitstream=True, tool_version=True):
    script = tmp_path / "build_all.tcl"
    script.write_text("# test input\n")
    write_build_manifest(
        tmp_path, board="pcileech_100t484_x1", part="xc7a100tfgg484-1", inputs=[script]
    )
    (tmp_path / "output").mkdir()
    if bitstream:
        (tmp_path / "output" / "pcileech_top.bit").write_bytes(b"image")
    if tool_version:
        (tmp_path / "reports").mkdir()
        (tmp_path / "reports" / "tool_version.txt").write_text("2026.1\n")
    return script


def test_clean_project_publishes(tmp_path):
    script = _project(tmp_path)
    record_build_success(script)
    record = json.loads((tmp_path / "output" / "build_result.json").read_text())
    assert record["bitstream"] == "pcileech_top.bit"


def test_script_system_exit_becomes_typed_error_with_its_reason(tmp_path):
    script = _project(tmp_path)
    script.write_text("# changed while Vivado ran\n")

    with pytest.raises(BuildPublishError) as caught:
        record_build_success(script)

    error = caught.value
    assert isinstance(error, VivadoIntegrationError)
    assert error.reason == "Build input digest mismatch: build_all.tcl"
    assert str(error) == (
        "Post-build verification failed: Build input digest mismatch: build_all.tcl"
    )
    assert error.returncode == 1
    assert error.bitstreams == (tmp_path / "output" / "pcileech_top.bit",)
    # Not raised from the subprocess error: no command line in the cause.
    assert error.__cause__ is None and error.__context__ is None
    assert not (tmp_path / "output" / "build_result.json").exists()


def test_missing_bitstream_reason_and_no_images(tmp_path):
    script = _project(tmp_path, bitstream=False)
    with pytest.raises(BuildPublishError) as caught:
        record_build_success(script)
    assert caught.value.reason == "Expected one nonempty qualified bitstream"
    assert caught.value.bitstreams == ()


def test_unexpected_script_traceback_reports_its_final_line(tmp_path):
    script = _project(tmp_path, tool_version=False)
    with pytest.raises(BuildPublishError) as caught:
        record_build_success(script)
    assert caught.value.reason.startswith("FileNotFoundError: ")
    assert "Traceback" not in caught.value.reason
    assert not (tmp_path / "output" / "build_result.json").exists()


def _qualified_project(tmp_path, tool_version):
    from pcileechfwgenerator.device_clone.requester_tracking import (
        startup_qualification_for,
    )

    qualification = startup_qualification_for("pcileech_100t484_x1").model_dump(
        mode="json"
    )
    policy = {
        "cpl_timeout_ranges": "ABCD",
        "cpl_timeout_disable_supported": True,
        "extended_tag_supported": False,
        "drp_ready_timeout_cycles": 64,
        "startup_qualification": qualification,
    }
    script = tmp_path / "build_all.tcl"
    script.write_text("# test input\n")
    (tmp_path / "requester_policy.json").write_text(json.dumps(policy))
    write_build_manifest(
        tmp_path,
        board="pcileech_100t484_x1",
        part="xc7a100tfgg484-1",
        inputs=[script, tmp_path / "requester_policy.json"],
    )
    (tmp_path / "output").mkdir()
    (tmp_path / "output" / "top.bit").write_bytes(b"image")
    (tmp_path / "reports").mkdir()
    (tmp_path / "reports" / "tool_version.txt").write_text(tool_version + "\n")
    (tmp_path / "requester_plan_resolved.json").write_text(
        json.dumps(
            policy
            | {
                "clk_pcie_hz": 62500000,
                "trim_tlp_digest": False,
                "ecrc_check_enabled": False,
                "flow_control_interface_enabled": True,
                "ip_initial_cpl_timeout_disable_supported": False,
                "startup_verified": False,
            }
        )
    )
    return script


@pytest.mark.parametrize(
    "tool_version", ["2025.2", "2024.2", "2026.0", "2026.1_AR1", "v2026.1", ""]
)
def test_qualified_plan_on_older_or_unparseable_vivado_names_the_scope_gate(
    tmp_path, tool_version
):
    """Hypothesis (b): reached only if the Tcl version guard did not run."""
    script = _qualified_project(tmp_path, tool_version)
    with pytest.raises(BuildPublishError) as caught:
        record_build_success(script)
    assert caught.value.reason == (
        "Requester plan is outside startup qualification scope"
    )


@pytest.mark.parametrize("tool_version", ["2026.1", "2026.1.1", "2026.2", "2027.1"])
def test_qualified_plan_publishes_on_vivado_2026_1_or_newer(tmp_path, tool_version):
    """2026.1 and every newer release publish a startup-qualified build."""
    script = _qualified_project(tmp_path, tool_version)
    record_build_success(script)
    record = json.loads((tmp_path / "output" / "build_result.json").read_text())
    assert record["tool_version"] == tool_version
    assert record["requester"]["model_evidence"]


def test_telemetry_reports_the_reason_not_the_command_line():
    error = BuildPublishError(
        "Build input digest mismatch: ip/pcie_7x_0.xci", returncode=1
    )
    report = telemetry.build_report(error)["error"]
    assert report["kind"] == "pcileechfwgenerator.exceptions.BuildPublishError"
    assert report["message"].startswith(
        "Post-build verification failed: Build input digest mismatch:"
    )
    assert "-c" not in report["message"] and "import" not in report["message"]
    assert report["cause_kind"] is None


def test_telemetry_messages_group_by_reason():
    first = telemetry.build_report(
        BuildPublishError("Expected one nonempty qualified bitstream")
    )["error"]["message"]
    second = telemetry.build_report(
        BuildPublishError("Expected one nonempty qualified bitstream")
    )["error"]["message"]
    other = telemetry.build_report(
        BuildPublishError("Incomplete resolved requester plan")
    )["error"]["message"]
    assert first == second != other


def _runner_reaching_publish(tmp_path, monkeypatch, script):
    runner = vivado_runner.VivadoRunner("pcileech_100t484_x1", tmp_path, "/opt/Vivado")
    monkeypatch.setattr(runner, "_prepare_ip_artifacts", lambda: None)
    monkeypatch.setattr(runner, "_is_running_in_container", lambda: False)
    monkeypatch.setattr(pbi, "integrate_pcileech_build", lambda *a, **k: script)
    monkeypatch.setattr(
        vivado_error_reporter,
        "run_vivado_with_error_reporting",
        lambda *a, **k: SimpleNamespace(exit_code=0, timed_out=False),
    )
    return runner


def test_runner_names_the_unqualified_bitstream_and_reason(
    tmp_path, monkeypatch, caplog
):
    script = _project(tmp_path)
    runner = _runner_reaching_publish(tmp_path, monkeypatch, script)
    # The input changes after the pre-run check, as if Vivado rewrote it.
    original = vivado_error_reporter.run_vivado_with_error_reporting

    def vivado(*args, **kwargs):
        script.write_text("# rewritten during the run\n")
        return original(*args, **kwargs)

    monkeypatch.setattr(
        vivado_error_reporter, "run_vivado_with_error_reporting", vivado
    )

    with caplog.at_level(logging.INFO), pytest.raises(BuildPublishError) as caught:
        runner.run()

    assert caught.value.reason == "Build input digest mismatch: build_all.tcl"
    text = caplog.text
    assert "post-build verification failed: Build input digest mismatch" in text
    assert str(tmp_path / "output" / "pcileech_top.bit") in text
    assert "Unqualified bitstream" in text and "Do not flash it" in text
    assert "finished successfully" not in text


def test_runner_says_when_no_bitstream_was_left(caplog):
    runner = vivado_runner.VivadoRunner("pcileech_100t484_x1", "/tmp", "/opt/Vivado")
    error = BuildPublishError("Expected one nonempty qualified bitstream")
    with caplog.at_level(logging.INFO):
        runner._report_unpublished_build(error)
    assert "No bitstream was found" in caplog.text
    assert "Unqualified bitstream" not in caplog.text


def test_telemetry_scrubs_host_path_from_traceback_reason():
    error = BuildPublishError(
        "FileNotFoundError: [Errno 2] No such file or directory: "
        "'/home/alice/proj/reports/tool_version.txt'"
    )
    message = telemetry.build_report(error)["error"]["message"]
    assert "alice" not in message and "/home" not in message
    assert message.startswith("Post-build verification failed: FileNotFoundError")


def test_runner_logs_reasons_and_paths_containing_braces(caplog):
    runner = vivado_runner.VivadoRunner("pcileech_100t484_x1", "/tmp", "/opt/Vivado")
    error = BuildPublishError(
        "JSONDecodeError: Expecting ',' delimiter near {key}",
        bitstreams=("/builds/{run}/output/top.bit",),
    )
    with caplog.at_level(logging.INFO):
        runner._report_unpublished_build(error)
    assert "near {key}" in caplog.text
    assert "/builds/{run}/output/top.bit" in caplog.text


def test_runner_passes_the_vivado_timeout(tmp_path, monkeypatch):
    script = _project(tmp_path)
    runner = _runner_reaching_publish(tmp_path, monkeypatch, script)
    runner.vivado_timeout = 7200
    seen = {}

    def vivado(*args, **kwargs):
        seen["timeout"] = kwargs.get("vivado_timeout")
        raise RuntimeError("stop after the call")

    monkeypatch.setattr(
        vivado_error_reporter, "run_vivado_with_error_reporting", vivado
    )
    with pytest.raises(RuntimeError, match="stop after the call"):
        runner.run()
    assert seen["timeout"] == 7200


def test_requester_version_gate_says_what_to_install():
    from pcileechfwgenerator.device_clone.requester_tracking import (
        startup_qualification_for,
    )
    from pcileechfwgenerator.vivado_handling.requester_qualification import (
        startup_qualification_guard_tcl,
    )

    qualification = startup_qualification_for("pcileech_100t484_x1")
    tcl = startup_qualification_guard_tcl(qualification, ip_variable="$ip")
    # The found version is interpolated, and the gate classifier still matches.
    assert "Unqualified requester Vivado version $_startup_vivado:" in tcl
    assert "Build with Vivado 2026.1 or newer." in tcl
    assert "package vcompare $_startup_vivado 2026.1" in tcl
    assert "get_property CORE_REVISION $_startup_ip" in tcl


def test_missing_vivado_binary_reports_the_launch_error(tmp_path):
    tcl = tmp_path / "build_all.tcl"
    tcl.write_text("# test input\n")
    result = vivado_error_reporter.run_vivado_with_error_reporting(
        tcl, tmp_path, str(tmp_path / "no-such-vivado" / "bin" / "vivado")
    )
    assert result.exit_code is None
    assert result.launch_error == "No such file or directory (vivado)"


def test_runner_says_why_vivado_could_not_start(tmp_path, monkeypatch):
    script = _project(tmp_path)
    runner = _runner_reaching_publish(tmp_path, monkeypatch, script)
    monkeypatch.setattr(
        vivado_error_reporter,
        "run_vivado_with_error_reporting",
        lambda *a, **k: vivado_error_reporter.VivadoRunResult(
            None, [], [], launch_error="No such file or directory"
        ),
    )

    with pytest.raises(vivado_runner.VivadoIntegrationError) as caught:
        runner.run()

    message = str(caught.value)
    assert "Vivado could not be started: No such file or directory" in message
    assert "--vivado-path" in message
    assert "rc=None" not in message


# Vivado exited 0 but output/ does not hold exactly one nonempty image. The
# runner names the cause before publishing; publication itself stays strict.


def _refuse_publish(monkeypatch):
    def publish(script):
        raise AssertionError("must not reach post-build verification")

    monkeypatch.setattr(vivado_runner, "record_build_success", publish)


def _clean_exit(tmp_path, *lines, copied=False):
    """Return an exit-0 result whose stdout and batch log both hold *lines*."""
    log = tmp_path / "vivado_build.log"
    log.write_text("".join(f"{line}\n" for line in lines))
    errors, warnings = vivado_error_reporter.VivadoErrorParser().parse_output(
        log.read_text()
    )
    commands = vivado_error_reporter.COMMAND_LINE.findall(log.read_text())
    return vivado_error_reporter.VivadoRunResult(
        0,
        errors,
        warnings,
        started_at_ns=0,
        reported_bitstream_copy=copied,
        stdout_errors=errors,
        stdout_warnings=warnings,
        stdout_last_command=commands[-1] if commands else None,
    )


def test_publish_refuses_two_bitstreams(tmp_path):
    """The publish script refuses an output/ holding two images."""
    script = _project(tmp_path)
    (tmp_path / "output" / "old_top.bit").write_bytes(b"older image")
    with pytest.raises(BuildPublishError) as caught:
        record_build_success(script)
    assert caught.value.reason == "Expected one nonempty qualified bitstream"
    assert not (tmp_path / "output" / "build_result.json").exists()


def test_publish_refuses_an_empty_bitstream(tmp_path):
    """The publish script refuses a zero-byte image."""
    script = _project(tmp_path, bitstream=False)
    (tmp_path / "output" / "pcileech_top.bit").write_bytes(b"")
    with pytest.raises(BuildPublishError) as caught:
        record_build_success(script)
    assert caught.value.reason == "Expected one nonempty qualified bitstream"
    assert not (tmp_path / "output" / "build_result.json").exists()


def test_clean_exit_without_bitstream_names_the_vivado_error(
    tmp_path, monkeypatch, caplog
):
    """A gate that stopped the build is named instead of the verifier's refusal."""
    script = _project(tmp_path, bitstream=False)
    runner = _runner_reaching_publish(tmp_path, monkeypatch, script)
    result = _clean_exit(
        tmp_path,
        "Command: generate_target",
        "ERROR: " + unqualified_vivado_message("2023.2"),
    )
    monkeypatch.setattr(
        vivado_error_reporter, "run_vivado_with_error_reporting", lambda *a, **k: result
    )
    _refuse_publish(monkeypatch)

    with caplog.at_level(logging.INFO), pytest.raises(BitstreamOutputError) as caught:
        runner.run()

    error = caught.value
    assert isinstance(error, VivadoIntegrationError)
    assert not isinstance(error, BuildPublishError)
    assert error.problem == "missing" and error.bitstreams == ()
    message = str(error)
    assert message.startswith(
        "Vivado exited with status 0 and no bitstream is in output/: "
        "the requester gate stopped the build: Unqualified requester Vivado "
        "version 2023.2"
    )
    assert "Expected one nonempty qualified bitstream" not in message
    assert error.vivado_diagnostics.gate == "requester"
    assert error.vivado_diagnostics.exit_code == 0
    assert str(tmp_path / "vivado_build.log") in caplog.text
    assert "finished successfully" not in caplog.text
    report = telemetry.build_report(error)
    assert report["error"]["kind"] == (
        "pcileechfwgenerator.exceptions.BitstreamOutputError"
    )
    assert report["vivado"]["gate"] == "requester"


def test_clean_exit_without_bitstream_reports_the_first_tool_error(
    tmp_path, monkeypatch
):
    """With no gate, the first Vivado error and its step explain the missing image."""
    script = _project(tmp_path, bitstream=False)
    runner = _runner_reaching_publish(tmp_path, monkeypatch, script)
    result = _clean_exit(
        tmp_path,
        "Command: synth_design",
        "ERROR: [Synth 8-439] module 'missing_core' not found",
    )
    monkeypatch.setattr(
        vivado_error_reporter, "run_vivado_with_error_reporting", lambda *a, **k: result
    )
    _refuse_publish(monkeypatch)

    with pytest.raises(BitstreamOutputError) as caught:
        runner.run()

    assert str(caught.value) == (
        "Vivado exited with status 0 and no bitstream is in output/: it "
        "stopped at synth_design after 1 error(s); first: [Synth 8-439] "
        "module 'missing_core' not found"
    )


def test_clean_exit_without_bitstream_or_logged_error(tmp_path, monkeypatch, caplog):
    """With nothing on this run's stdout, the cause is left unknown."""
    script = _project(tmp_path, bitstream=False)
    runner = _runner_reaching_publish(tmp_path, monkeypatch, script)
    _refuse_publish(monkeypatch)

    # The default stub result has no log fields, so diagnostics fall back.
    with caplog.at_level(logging.INFO), pytest.raises(BitstreamOutputError) as caught:
        runner.run()

    assert caught.value.problem == "missing"
    assert str(caught.value) == (
        "Vivado exited with status 0 and no bitstream is in output/: this run "
        "printed no error and no bitstream-copy message (last step: unknown), "
        "so the cause is unknown"
    )
    assert "Unqualified bitstream" not in caplog.text


def test_bitstream_removed_after_a_completed_run_is_not_blamed_on_vivado(
    tmp_path, monkeypatch
):
    """An image Vivado reported copying, then lost, is not blamed on a tool error."""
    script = _project(tmp_path, bitstream=False)
    runner = _runner_reaching_publish(tmp_path, monkeypatch, script)
    result = _clean_exit(
        tmp_path,
        "ERROR: [IP_Flow 19-3461] Value '0x10EE' is out of the range",
        "Build completed successfully!",
        "Bitstream location: ./output/pcileech_top.bit",
        copied=True,
    )
    monkeypatch.setattr(
        vivado_error_reporter, "run_vivado_with_error_reporting", lambda *a, **k: result
    )
    _refuse_publish(monkeypatch)

    with pytest.raises(BitstreamOutputError) as caught:
        runner.run()

    assert caught.value.problem == "missing"
    assert str(caught.value) == (
        "Vivado exited with status 0 and no bitstream is in output/: Vivado "
        "reported copying one there, so something moved or deleted it after "
        "the build, such as another build using the same output directory"
    )


def test_copy_message_in_a_shared_log_does_not_hide_this_runs_error(
    tmp_path, monkeypatch
):
    """Only this process's stdout says whether it copied a bitstream."""
    script = _project(tmp_path, bitstream=False)
    runner = _runner_reaching_publish(tmp_path, monkeypatch, script)
    result = _clean_exit(
        tmp_path,
        "ERROR: Unqualified requester Vivado version 2023.2: build with 2026.1",
        "Build completed successfully!",
    )
    monkeypatch.setattr(
        vivado_error_reporter, "run_vivado_with_error_reporting", lambda *a, **k: result
    )
    _refuse_publish(monkeypatch)

    with pytest.raises(BitstreamOutputError) as caught:
        runner.run()

    assert "the requester gate stopped the build" in str(caught.value)
    assert "moved or deleted" not in str(caught.value)


def test_missing_bitstream_ignores_another_runs_gate_in_the_shared_log(
    tmp_path, monkeypatch
):
    """Errors read back from vivado_build.log are not blamed on this run."""
    script = _project(tmp_path, bitstream=False)
    runner = _runner_reaching_publish(tmp_path, monkeypatch, script)
    shared = _clean_exit(
        tmp_path,
        "ERROR: Unqualified requester Vivado version 2023.2: build with 2026.1",
    )
    own = vivado_error_reporter.VivadoRunResult(
        0,
        shared.errors,
        shared.warnings,
        started_at_ns=0,
        stdout_errors=[],
        stdout_warnings=[],
    )
    monkeypatch.setattr(
        vivado_error_reporter, "run_vivado_with_error_reporting", lambda *a, **k: own
    )
    _refuse_publish(monkeypatch)

    with pytest.raises(BitstreamOutputError) as caught:
        runner.run()

    assert "requester" not in str(caught.value)
    assert caught.value.vivado_diagnostics.gate is None
    assert "the cause is unknown" in str(caught.value)


def test_missing_bitstream_reports_this_runs_step_not_the_shared_logs(
    tmp_path, monkeypatch
):
    """Another run's step and errors in shared logs are not reported as ours."""
    script = _project(tmp_path, bitstream=False)
    runner = _runner_reaching_publish(tmp_path, monkeypatch, script)
    other = (
        "Command: write_bitstream\n"
        "ERROR: [DRC 23-20] Rule violation (NSTD-1) from the other build\n"
        "ERROR: Bitstream generation failed\n"
    )
    (tmp_path / "vivado_build.log").write_text(other)
    runs = tmp_path / "vivado_project" / "pcileech_pcileech_100t484_x1.runs"
    (runs / "impl_1").mkdir(parents=True)
    (runs / "impl_1" / "runme.log").write_text(other)
    shared_errors, shared_warnings = (
        vivado_error_reporter.VivadoErrorParser().parse_output(other)
    )
    own_errors, _ = vivado_error_reporter.VivadoErrorParser().parse_output(
        "ERROR: [Synth 8-439] module 'missing_core' not found\n"
    )
    result = vivado_error_reporter.VivadoRunResult(
        0,
        shared_errors,
        shared_warnings,
        started_at_ns=0,
        stdout_errors=own_errors,
        stdout_warnings=[],
        stdout_last_command="synth_design",
    )
    monkeypatch.setattr(
        vivado_error_reporter, "run_vivado_with_error_reporting", lambda *a, **k: result
    )
    _refuse_publish(monkeypatch)

    with pytest.raises(BitstreamOutputError) as caught:
        runner.run()

    assert str(caught.value) == (
        "Vivado exited with status 0 and no bitstream is in output/: it "
        "stopped at synth_design after 1 error(s); first: [Synth 8-439] "
        "module 'missing_core' not found"
    )
    diagnostics = caught.value.vivado_diagnostics
    assert diagnostics.last_step == "synth_design"
    assert [e.id for e in diagnostics.errors] == ["Synth 8-439"]
    assert "DRC 23-20" not in diagnostics.message_ids


def test_monitor_records_the_last_command_on_stdout():
    """The reporter keeps the last step this process itself printed."""

    class Process:
        stdout = io.StringIO(
            "Command: synth_design -top pcileech_top\n"
            "Command: opt_design\n"
            "Finished.\n"
        )

    reporter = vivado_error_reporter.VivadoErrorReporter(use_colors=False)
    reporter.monitor_vivado_process(Process(), poll=lambda: 0)
    assert reporter.last_command == "opt_design"


def test_monitor_notes_the_copy_message_on_stdout():
    """Only the printed copy message counts, not Vivado's echo of the command."""

    class Process:
        stdout = io.StringIO(
            '# puts "Build completed successfully!"\n' "Build completed successfully!\n"
        )

    reporter = vivado_error_reporter.VivadoErrorReporter(use_colors=False)
    reporter.monitor_vivado_process(Process(), poll=lambda: 0)
    assert reporter.bitstream_copied is True

    echoed_only = vivado_error_reporter.VivadoErrorReporter(use_colors=False)
    Process.stdout = io.StringIO('# puts "Build completed successfully!"\n')
    echoed_only.monitor_vivado_process(Process(), poll=lambda: 0)
    assert echoed_only.bitstream_copied is False


def test_unreadable_bitstream_is_not_reported_missing(tmp_path, monkeypatch, caplog):
    """An image that cannot be stat'ed is reported unreadable, not missing."""
    script = _project(tmp_path)
    runner = _runner_reaching_publish(tmp_path, monkeypatch, script)
    _refuse_publish(monkeypatch)

    class Unreadable(type(tmp_path)):
        def stat(self, *args, **kwargs):
            raise PermissionError(13, "Permission denied")

    image = Unreadable(tmp_path / "output" / "pcileech_top.bit")
    monkeypatch.setattr(vivado_runner, "bitstream_candidates", lambda root: (image,))

    with caplog.at_level(logging.INFO), pytest.raises(BitstreamOutputError) as caught:
        runner.run()

    assert caught.value.problem == "unreadable"
    assert caught.value.bitstreams == (image,)
    assert str(caught.value) == (
        "Vivado exited with status 0 but the bitstream in output/ cannot be "
        "inspected: Permission denied"
    )
    assert str(image) in caplog.text and "permissions" in caplog.text


def test_unlistable_output_directory_is_not_reported_missing(tmp_path, monkeypatch):
    """An output/ that cannot be listed is reported unreadable, not missing."""
    script = _project(tmp_path)
    runner = _runner_reaching_publish(tmp_path, monkeypatch, script)
    _refuse_publish(monkeypatch)
    real_scandir = build_evidence.os.scandir

    def scandir(path):
        if Path(path) == tmp_path / "output":
            raise PermissionError(13, "Permission denied")
        return real_scandir(path)

    monkeypatch.setattr(build_evidence.os, "scandir", scandir)

    with pytest.raises(BitstreamOutputError) as caught:
        runner.run()

    assert caught.value.problem == "unreadable"
    assert caught.value.bitstreams == ()
    assert "cannot be inspected: Permission denied" in str(caught.value)


def test_bitstream_candidates_reports_a_read_error_while_listing(tmp_path, monkeypatch):
    """A listing that fails part-way raises instead of looking empty."""
    (tmp_path / "output").mkdir()
    (tmp_path / "output" / "pcileech_top.bit").write_bytes(b"image")
    real_scandir = build_evidence.os.scandir

    class FailingListing:
        def __init__(self, path):
            self._entries = real_scandir(path)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self._entries.close()

        def __iter__(self):
            raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(build_evidence.os, "scandir", FailingListing)
    with pytest.raises(PermissionError):
        build_evidence.bitstream_candidates(tmp_path)


def test_bitstream_candidates_without_an_output_directory(tmp_path):
    """Only a missing output/, or a file in its place, has no candidates."""
    assert build_evidence.bitstream_candidates(tmp_path) == ()
    (tmp_path / "output").write_text("not a directory")
    assert build_evidence.bitstream_candidates(tmp_path) == ()
    other = tmp_path / "other"
    (other / "output").mkdir(parents=True)
    (other / "output" / "b.bit").write_bytes(b"b")
    (other / "output" / "a.bit").write_bytes(b"a")
    (other / "output" / "notes.txt").write_text("x")
    assert build_evidence.bitstream_candidates(other) == (
        other / "output" / "a.bit",
        other / "output" / "b.bit",
    )


def test_bitstream_vanishing_during_the_check_is_reported_missing(
    tmp_path, monkeypatch
):
    """An image deleted between listing and stat is reported missing."""
    script = _project(tmp_path)
    runner = _runner_reaching_publish(tmp_path, monkeypatch, script)
    _refuse_publish(monkeypatch)
    image = tmp_path / "output" / "pcileech_top.bit"
    monkeypatch.setattr(vivado_runner, "bitstream_candidates", lambda root: (image,))
    image.unlink()

    with pytest.raises(BitstreamOutputError) as caught:
        runner.run()

    assert caught.value.problem == "missing"


def test_leftover_bitstreams_are_listed_and_refused(tmp_path, monkeypatch, caplog):
    """Extra images are logged by path and refused, and none are deleted."""
    script = _project(tmp_path)
    leftover = tmp_path / "output" / "other_build.bit"
    leftover.write_bytes(b"someone else's image")
    runner = _runner_reaching_publish(tmp_path, monkeypatch, script)
    _refuse_publish(monkeypatch)

    with caplog.at_level(logging.INFO), pytest.raises(BitstreamOutputError) as caught:
        runner.run()

    error = caught.value
    assert error.problem == "multiple"
    assert error.bitstreams == (leftover, tmp_path / "output" / "pcileech_top.bit")
    assert str(error) == (
        "Found 2 bitstreams in output/ after Vivado exited; expected exactly "
        "one from this run. The output directory has leftover images from "
        "another build"
    )
    # Names stay out of the message (and telemetry) but are logged locally.
    assert "other_build" not in str(error)
    assert str(leftover) in caplog.text
    assert str(tmp_path / "output" / "pcileech_top.bit") in caplog.text
    # Refusing is not cleaning: nothing is deleted.
    assert leftover.read_bytes() == b"someone else's image"
    assert not (tmp_path / "output" / "build_result.json").exists()


def test_empty_bitstream_is_refused(tmp_path, monkeypatch, caplog):
    """A zero-byte image is refused before post-build verification."""
    script = _project(tmp_path, bitstream=False)
    image = tmp_path / "output" / "pcileech_top.bit"
    image.write_bytes(b"")
    runner = _runner_reaching_publish(tmp_path, monkeypatch, script)
    _refuse_publish(monkeypatch)

    with caplog.at_level(logging.INFO), pytest.raises(BitstreamOutputError) as caught:
        runner.run()

    assert caught.value.problem == "empty"
    assert caught.value.bitstreams == (image,)
    assert "empty or not a regular file" in str(caught.value)
    assert str(image) in caplog.text and "Do not flash it" in caplog.text


def test_one_good_bitstream_still_goes_through_publication(tmp_path, monkeypatch):
    """A single nonempty image still reaches post-build verification."""
    script = _project(tmp_path)
    runner = _runner_reaching_publish(tmp_path, monkeypatch, script)
    published = []
    monkeypatch.setattr(vivado_runner, "record_build_success", published.append)
    monkeypatch.setattr(telemetry, "is_enabled", lambda: False)

    runner.run()

    assert published == [script]


def test_bitstream_output_error_survives_pickle_and_copy():
    """Every field comes back, so the error crosses process boundaries intact."""
    image = Path("output/pcileech_top.bit")
    error = BitstreamOutputError("two images", problem="multiple", bitstreams=[image])
    error.vivado_diagnostics = VivadoDiagnostics(exit_code=0, gate="requester")

    for clone in (pickle.loads(pickle.dumps(error)), copy.copy(error)):
        assert type(clone) is BitstreamOutputError
        assert str(clone) == "two images"
        assert clone.problem == "multiple"
        assert clone.bitstreams == (image,)
        assert clone.vivado_diagnostics == error.vivado_diagnostics


def _preflight_runner(tmp_path, monkeypatch, script, executable_version, path=None):
    """Return a runner whose Vivado reports *executable_version*, and launches."""
    runner = _runner_reaching_publish(tmp_path, monkeypatch, script)
    if path is not None:
        runner = vivado_runner.VivadoRunner("pcileech_100t484_x1", tmp_path, path)
        monkeypatch.setattr(runner, "_prepare_ip_artifacts", lambda: None)
        monkeypatch.setattr(runner, "_is_running_in_container", lambda: False)
    monkeypatch.setattr(
        vivado_utils, "get_vivado_version", lambda exe, cwd=None: executable_version
    )
    launches = []

    def vivado(*args, **kwargs):
        launches.append(args)
        return SimpleNamespace(exit_code=0, timed_out=False)

    monkeypatch.setattr(
        vivado_error_reporter, "run_vivado_with_error_reporting", vivado
    )
    return runner, launches


@pytest.mark.parametrize("version", ["2024.2", "2025.2", "2023.2"])
def test_runner_refuses_older_vivado_before_launch(tmp_path, monkeypatch, version):
    """A known Vivado older than 2026.1 stops before Vivado launches."""
    script = _qualified_project(tmp_path, "2026.1")
    runner, launches = _preflight_runner(tmp_path, monkeypatch, script, version)
    with pytest.raises(vivado_runner.VivadoIntegrationError) as caught:
        runner.run()
    message = str(caught.value)
    assert message.startswith(f"Unqualified requester Vivado version {version}:")
    assert "Build with Vivado 2026.1 or newer." in message
    assert launches == []


def test_preflight_refusal_carries_requester_gate_diagnostics(tmp_path, monkeypatch):
    """Telemetry gets the gate and part, and no exit code from a Vivado never run."""
    script = _qualified_project(tmp_path, "2026.1")
    runner, launches = _preflight_runner(tmp_path, monkeypatch, script, "2025.2")
    with pytest.raises(vivado_runner.VivadoIntegrationError) as caught:
        runner.run()
    assert launches == []
    diagnostics = caught.value.vivado_diagnostics
    assert diagnostics.gate == "requester"
    assert diagnostics.gate_message == str(caught.value)
    assert diagnostics.part == "xc7a100tfgg484-1"
    assert diagnostics.exit_code is None
    report = telemetry.build_report(caught.value)["vivado"]
    assert report["gate"] == "requester"
    assert report["part"] == "xc7a100tfgg484-1"
    assert report["exit_code"] is None
    assert report["last_step"] == "gate"


@pytest.mark.parametrize("version", ["2026.1", "2026.1.1", "2026.2", "unknown"])
def test_runner_launches_newer_or_unknown_vivado(tmp_path, monkeypatch, version):
    """Unknown passes here: the Tcl guard inside Vivado stays authoritative."""
    script = _qualified_project(tmp_path, "2026.2")
    runner, launches = _preflight_runner(tmp_path, monkeypatch, script, version)
    runner.run()
    assert len(launches) == 1


def test_runner_only_warns_on_a_version_guessed_from_the_path(
    tmp_path, monkeypatch, caplog
):
    """A directory name alone never refuses; the Tcl guard decides."""
    script = _qualified_project(tmp_path, "2026.2")
    runner, launches = _preflight_runner(
        tmp_path, monkeypatch, script, "unknown", path="/tools/Xilinx/2025.2/Vivado"
    )
    with caplog.at_level(logging.WARNING):
        runner.run()
    assert len(launches) == 1
    assert "install path suggests 2025.2" in caplog.text


def test_runner_ignores_a_stale_policy_outside_the_manifest(tmp_path, monkeypatch):
    """A policy left by an earlier board's build doesn't apply to this one."""
    script = _project(tmp_path)
    (tmp_path / "requester_policy.json").write_text(
        json.dumps({"startup_qualification": {"qualification_id": "stale"}})
    )
    runner, launches = _preflight_runner(tmp_path, monkeypatch, script, "2024.2")
    runner.run()
    assert len(launches) == 1


def test_runner_treats_a_failing_version_probe_as_unknown(tmp_path, monkeypatch):
    """A probe that raises leaves the launch and Tcl guard to report."""
    script = _qualified_project(tmp_path, "2026.2")
    runner, launches = _preflight_runner(tmp_path, monkeypatch, script, "2026.2")

    def broken(exe, cwd=None):
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad byte")

    monkeypatch.setattr(vivado_utils, "get_vivado_version", broken)
    runner.run()
    assert len(launches) == 1


def test_runner_trusts_a_readable_version_over_the_path(tmp_path, monkeypatch, caplog):
    """A 2026.2 executable under a 2025.2 directory builds without a warning."""
    script = _qualified_project(tmp_path, "2026.2")
    runner, launches = _preflight_runner(
        tmp_path, monkeypatch, script, "2026.2", path="/tools/Xilinx/2025.2/Vivado"
    )
    with caplog.at_level(logging.WARNING):
        runner.run()
    assert len(launches) == 1
    assert "install path suggests" not in caplog.text


@pytest.mark.parametrize("relative_output", [False, True])
def test_runner_probes_a_relative_vivado_from_the_output_dir(
    tmp_path, monkeypatch, relative_output
):
    """The launcher runs Vivado with cwd=output_dir; probe the same file."""
    script = _qualified_project(tmp_path, "2026.2")
    runner, _ = _preflight_runner(
        tmp_path, monkeypatch, script, "2026.2", path="rel/Vivado"
    )
    if relative_output:
        monkeypatch.chdir(tmp_path.parent)
        runner.output_dir = Path(tmp_path.name)
    probed, launched = [], []
    monkeypatch.setattr(
        vivado_utils,
        "get_vivado_version",
        lambda exe, cwd=None: probed.append((exe, cwd)) or "2026.2",
    )
    monkeypatch.setattr(
        vivado_error_reporter,
        "run_vivado_with_error_reporting",
        lambda tcl, out, exe, **k: launched.append((exe, out))
        or SimpleNamespace(exit_code=0, timed_out=False),
    )
    runner.run()
    rel = str(Path("rel") / "Vivado" / "bin" / "vivado")
    assert probed == [(rel, tmp_path.resolve())]
    # The launcher resolves output_dir for cwd and passes the path unchanged.
    [(exe, out)] = launched
    assert Path(probed[0][1]) / probed[0][0] == Path(out).resolve() / exe
