"""A refused post-build publication is diagnosable and never looks published."""

import json
import logging
from types import SimpleNamespace

import pytest
from pcileechfwgenerator import telemetry
from pcileechfwgenerator.exceptions import BuildPublishError, VivadoIntegrationError
from pcileechfwgenerator.vivado_handling import pcileech_build_integration as pbi
from pcileechfwgenerator.vivado_handling import vivado_error_reporter
from pcileechfwgenerator.vivado_handling import vivado_runner
from pcileechfwgenerator.vivado_handling.build_evidence import (
    record_build_success,
    write_build_manifest,
)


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


def test_qualified_plan_on_other_vivado_names_the_scope_gate(tmp_path):
    """Hypothesis (b): reached only if the Tcl version guard did not run."""
    from pcileechfwgenerator.device_clone.requester_tracking import (
        QUALIFIED_STARTUP_MODEL_SHA256,
        QUALIFIED_STARTUP_SOURCE_SHA256,
        RequesterStartupQualification,
    )

    qualification = RequesterStartupQualification(
        qualification_id="captaindma100t-gen1-abcd-drp64-v1",
        scope="controller_model_only",
        board="pcileech_100t484_x1",
        source_sha256=dict(QUALIFIED_STARTUP_SOURCE_SHA256),
        model_evidence_sha256=dict(QUALIFIED_STARTUP_MODEL_SHA256),
    ).model_dump(mode="json")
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
    (tmp_path / "reports" / "tool_version.txt").write_text("2026.2\n")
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
    with pytest.raises(BuildPublishError) as caught:
        record_build_success(script)
    assert caught.value.reason == (
        "Requester plan is outside startup qualification scope"
    )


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


def test_runner_says_when_no_bitstream_was_left(tmp_path, monkeypatch, caplog):
    script = _project(tmp_path, bitstream=False)
    runner = _runner_reaching_publish(tmp_path, monkeypatch, script)
    with caplog.at_level(logging.INFO), pytest.raises(BuildPublishError):
        runner.run()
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
        QUALIFIED_STARTUP_MODEL_SHA256,
        QUALIFIED_STARTUP_SOURCE_SHA256,
        RequesterStartupQualification,
    )
    from pcileechfwgenerator.vivado_handling.requester_qualification import (
        startup_qualification_guard_tcl,
    )

    qualification = RequesterStartupQualification(
        qualification_id="captaindma100t-gen1-abcd-drp64-v1",
        scope="controller_model_only",
        board="pcileech_100t484_x1",
        source_sha256=dict(QUALIFIED_STARTUP_SOURCE_SHA256),
        model_evidence_sha256=dict(QUALIFIED_STARTUP_MODEL_SHA256),
    )
    tcl = startup_qualification_guard_tcl(qualification, ip_variable="$ip")
    # The found version is interpolated, and the gate classifier still matches.
    assert "Unqualified requester Vivado version [version -short]:" in tcl
    assert "Build with Vivado 2026.1." in tcl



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
