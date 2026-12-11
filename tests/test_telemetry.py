"""Anonymous error reporting: controls, the allowlisted payload, and scrubbing."""

import io
import json
import logging
import re
import stat
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from pcileechfwgenerator import telemetry
from pcileechfwgenerator.exceptions import ConfigurationError

# Mirrors the request schema enforced by the Worker's src/validate.ts
# (VoltCyclone/pcileech-telemetry-worker). Change both together.
TOP_LEVEL_KEYS = {
    "schema",
    "kind",
    "install_id",
    "outcome",
    "vivado",
    "version",
    "python",
    "os_id",
    "os_version",
    "arch",
    "command",
    "stage",
    "board",
    "mode",
    "in_container",
    "env",
    "paths",
    "options",
    "error",
}
ENV_KEYS = {
    "install",
    "venv",
    "root",
    "tui_extra",
    "kernel",
    "container_runtime",
    "container_runtime_version",
    "vivado",
    "vivado_license",
    "vfio_dev",
    "vfio_pci_loaded",
    "iommu_enabled",
    "boards",
    "disk_free_gb",
    "mem_gb",
}
PATHS_KEYS = {"cwd", "package", "python", "entry", "sudo", "checkout_git"}
OPTIONS_KEYS = {
    "container_mode",
    "from_capture",
    "templates_only",
    "host_collect_only",
    "mmio_learning",
    "datastore",
}
ERROR_KEYS = {"kind", "cause_kind", "message", "cause_message", "frames"}
FRAME_KEYS = {"module", "function", "line"}


@pytest.fixture(autouse=True)
def clean_state(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    for var in ("PCILEECH_TELEMETRY", "PCILEECH_TELEMETRY_URL", "DO_NOT_TRACK"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(telemetry, "_cli_opt_out", False)
    monkeypatch.setattr(
        telemetry,
        "_context",
        {"command": "unknown", "stage": "startup", "board": None, "mode": "unknown"},
    )
    monkeypatch.setattr(telemetry, "_options", dict(telemetry._options))
    monkeypatch.setattr(telemetry, "_datastore", None)
    monkeypatch.setattr(telemetry, "_requester", None)

    def no_network(*_a, **_k):
        raise AssertionError("network call not expected")

    monkeypatch.setattr(telemetry.urllib.request, "urlopen", no_network)


def _raise_from_donor_path(tmp_path: Path) -> BaseException:
    """An error whose message carries exactly what must never leave the host."""
    datastore = tmp_path / "alice" / "pcileech_datastore"
    try:
        raise ConfigurationError(
            f"Cannot reuse capture in {datastore}: device 0000:03:00.0 "
            "(10ec:8168, subsys 0x1458) rev 15 serial 00e04c680001 "
            "owner alice@example.com"
        )
    except ConfigurationError as exc:
        return exc


class TestConsent:
    def test_on_by_default(self):
        assert telemetry.is_enabled()

    @pytest.mark.parametrize("value", ["1", "true", "YES", "on", "preview"])
    def test_env_opt_in(self, monkeypatch, value):
        monkeypatch.setenv("PCILEECH_TELEMETRY", value)
        assert telemetry.is_enabled()

    @pytest.mark.parametrize("value", ["0", "false", "NO", " off "])
    def test_env_opt_out(self, monkeypatch, value):
        """Accept each documented false value."""
        monkeypatch.setenv("PCILEECH_TELEMETRY", value)
        assert not telemetry.is_enabled()

    def test_cli_opt_out(self, monkeypatch):
        monkeypatch.setenv("PCILEECH_TELEMETRY", "preview")
        telemetry.configure(opt_out=True)
        assert not telemetry.is_enabled()

    def test_do_not_track_wins(self, monkeypatch):
        monkeypatch.setenv("PCILEECH_TELEMETRY", "1")
        monkeypatch.setenv("DO_NOT_TRACK", "1")
        assert not telemetry.is_enabled()

    def test_disabled_sends_nothing(self, tmp_path):
        telemetry.configure(opt_out=True)
        assert telemetry.report_exception(_raise_from_donor_path(tmp_path)) is None


class TestScrub:
    @pytest.mark.parametrize(
        ("raw", "leaked"),
        [
            ("bind failed for 0000:03:00.0", "0000:03:00.0"),
            ("bind failed for 03:00.0", "03:00.0"),
            ("open /home/alice/pcileech_datastore/x.json", "alice"),
            ("donor 10ec:8168 rejected", "10ec:8168"),
            ("vendor 0x10EC", "0x10EC"),
            ("device id 8168 unsupported", "8168"),
            ("serial 00e04c680001", "00e04c680001"),
            ("mac 00:e0:4c:68:00:01", "00:e0:4c:68:00:01"),
            ("host 192.168.3.252 unreachable", "192.168.3.252"),
            ("contact alice@example.com", "alice@example.com"),
            ("fetch https://internal.example/x?token=s3cret", "s3cret"),
        ],
    )
    def test_removes_identifiers(self, raw, leaked):
        assert leaked not in telemetry.scrub_message(raw)

    @pytest.mark.parametrize(
        "message",
        [
            "No module named 'textual'",
            "Unknown board type",
            "Vivado run failed in synth_1",
            "face the dead feed",
        ],
    )
    def test_keeps_useful_text(self, message):
        assert telemetry.scrub_message(message) == message

    def test_truncates(self):
        assert len(telemetry.scrub_message("x" * 5000)) == 300


class TestReport:
    def test_schema_matches_worker(self, tmp_path):
        report = telemetry.build_report(_raise_from_donor_path(tmp_path))
        assert set(report) == TOP_LEVEL_KEYS
        assert report["schema"] == 3
        assert report["kind"] == "error"
        assert report["outcome"] is None
        assert re.fullmatch(r"[0-9a-f]{32}", report["install_id"])
        assert report["vivado"] is None
        assert set(report["error"]) == ERROR_KEYS
        assert set(report["env"]) == ENV_KEYS
        assert set(report["paths"]) == PATHS_KEYS
        assert set(report["options"]) == OPTIONS_KEYS
        assert report["error"]["frames"]
        for frame in report["error"]["frames"]:
            assert set(frame) == FRAME_KEYS

    def test_no_identifiers_or_paths_anywhere(self, tmp_path):
        report = telemetry.build_report(_raise_from_donor_path(tmp_path))
        blob = json.dumps(report)
        for leaked in (
            "alice",
            "0000:03:00.0",
            "10ec",
            "8168",
            "1458",
            "00e04c680001",
            str(tmp_path),
            str(Path.home()),
            str(Path(__file__).parent),
        ):
            assert leaked not in blob, leaked
        for frame in report["error"]["frames"]:
            assert "/" not in frame["module"] and "\\" not in frame["module"]

    def test_kind_and_cause(self):
        try:
            try:
                raise KeyError("x")
            except KeyError as inner:
                raise ConfigurationError("outer") from inner
        except ConfigurationError as exc:
            report = telemetry.build_report(exc)
        assert (
            report["error"]["kind"]
            == "pcileechfwgenerator.exceptions.ConfigurationError"
        )
        assert report["error"]["cause_kind"] == "KeyError"
        assert report["error"]["cause_message"] == "'x'"

    def test_package_frames_named_by_module(self):
        # _send({}) raises KeyError inside the package, giving a package frame.
        with pytest.raises(KeyError) as caught:
            telemetry._send({})
        report = telemetry.build_report(caught.value)
        modules = {f["module"] for f in report["error"]["frames"]}
        assert "pcileechfwgenerator.telemetry" in modules, modules

    def test_context_is_allowlisted(self, tmp_path):
        telemetry.configure(command="build", board="pcileech_35t325_x1")
        telemetry.set_stage("template")
        telemetry.set_mode("container")
        report = telemetry.build_report(_raise_from_donor_path(tmp_path))
        assert (
            report["command"],
            report["stage"],
            report["mode"],
            report["board"],
        ) == (
            "build",
            "template",
            "container",
            "pcileech_35t325_x1",
        )
        telemetry.configure(command="rm -rf /", board="../../etc/passwd")
        telemetry.set_stage("whatever")
        report = telemetry.build_report(_raise_from_donor_path(tmp_path))
        assert report["command"] == "unknown"
        assert report["board"] is None
        assert report["stage"] == "unknown"


class TestSend:
    def test_preview_prints_and_does_not_send(self, monkeypatch, tmp_path, capsys):
        monkeypatch.setenv("PCILEECH_TELEMETRY", "preview")
        assert telemetry.report_exception(_raise_from_donor_path(tmp_path)) is None
        printed = json.loads(capsys.readouterr().err)
        assert set(printed) == TOP_LEVEL_KEYS

    def test_sends_and_returns_id(self, monkeypatch, tmp_path):
        seen = {}

        class FakeResponse(io.BytesIO):
            status = 202

            def __enter__(self):
                return self

            def __exit__(self, *_exc) -> None:
                return None

        def fake_urlopen(request, timeout):
            seen["url"] = request.full_url
            seen["body"] = json.loads(request.data)
            seen["timeout"] = timeout
            return FakeResponse(b'{"id": "r-123"}')

        monkeypatch.setattr(telemetry.urllib.request, "urlopen", fake_urlopen)
        assert telemetry.report_exception(_raise_from_donor_path(tmp_path)) == "r-123"
        assert seen["url"] == telemetry.DEFAULT_ENDPOINT
        assert set(seen["body"]) == TOP_LEVEL_KEYS
        assert seen["timeout"] <= 5

    def test_refuses_non_https_endpoint(self, monkeypatch, tmp_path):
        monkeypatch.setenv("PCILEECH_TELEMETRY_URL", "file:///etc/passwd")
        assert telemetry.report_exception(_raise_from_donor_path(tmp_path)) is None

    def test_network_failure_never_raises(self, monkeypatch, tmp_path):

        def boom(*_a, **_k):
            raise OSError("no route to host")

        monkeypatch.setattr(telemetry.urllib.request, "urlopen", boom)
        assert telemetry.report_exception(_raise_from_donor_path(tmp_path)) is None

    def test_interrupt_is_not_reported(self):
        assert telemetry.report_exception(KeyboardInterrupt()) is None


class TestPaths:
    @pytest.mark.parametrize(
        ("raw", "shape"),
        [
            (
                "/home/alice/Downloads/PCILeechFWGenerator",
                "~/Downloads/PCILeechFWGenerator",
            ),
            (
                "/Users/alice/code/acme/PCILeechFWGenerator/src",
                "~/code/<dir>/PCILeechFWGenerator/src",
            ),
            ("/home/alice/acme-client/fw", "~/<dir>/<dir>"),
            ("/root/PCILeechFWGenerator", "/root/PCILeechFWGenerator"),
            ("/home/bob/.pcileech-venv/bin/python3", "~/.pcileech-venv/bin/python3"),
            ("/usr/bin/python3.12", "/usr/bin/python3.12"),
            ("/tools/Xilinx/Vivado/2024.2", "/tools/Xilinx/Vivado/2024.2"),
            ("/", "/"),
        ],
    )
    def test_redact_path(self, raw, shape):
        assert telemetry.redact_path(raw) == shape

    def test_redact_path_caps_depth(self):
        shape = telemetry.redact_path("/" + "/".join(["tmp"] * 40))
        assert shape is not None and shape.endswith("/...")

    def test_report_paths_have_no_literal_locations(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        report = telemetry.build_report(_raise_from_donor_path(tmp_path))
        for value in report["paths"].values():
            if isinstance(value, str):
                assert str(tmp_path) not in value
                assert Path.home().name not in value


class TestOptions:
    def test_datastore_states(self, tmp_path):
        store = tmp_path / "pcileech_datastore"
        args = type("Args", (), {"datastore": str(store), "container_mode": "auto"})()
        telemetry.record_options(args)
        assert telemetry._datastore_state() == "absent"
        store.mkdir()
        assert telemetry._datastore_state() == "empty"
        (store / "partial.json").write_text("{}")
        assert telemetry._datastore_state() == "partial"
        (store / "device_context.json").write_text("{}")
        assert telemetry._datastore_state() == "has_context"

    def test_local_flag_wins(self):
        args = type("Args", (), {"local": True, "container_mode": "auto"})()
        telemetry.record_options(args)
        assert telemetry._options["container_mode"] == "local"

    def test_probe_failure_is_contained(self, monkeypatch, tmp_path):
        def boom():
            raise RuntimeError("probe exploded")

        monkeypatch.setattr(telemetry, "_board_count", boom)
        monkeypatch.setattr(telemetry, "_container_runtime", boom)
        report = telemetry.build_report(_raise_from_donor_path(tmp_path))
        assert report["env"]["boards"] is None
        assert report["env"]["container_runtime"] == "none"


class TestReviewRegressions:
    """Leaks and hangs found in review; each case must stay fixed."""

    @pytest.mark.parametrize(
        ("raw", "leaked"),
        [
            ("donor serial SN-AZ19 on labnode.internal", "AZ19"),
            ("donor serial SN-AZ19 on labnode.internal", "labnode"),
            ("open '/home/alice/Private Lab/capture.json'", "Lab"),
            ("Permission denied for user bob", "bob"),
            ("pci_0000_03_00_0 missing", "0000_03"),
            ("id 10EC_8168", "8168"),
            ("vendor_10de device_2204", "2204"),
            ("PCI\\VEN_10EC&DEV_8168&SUBSYS_86771043&REV_15", "8168"),
            ("MODALIAS=pci:v000010ECd00008168sv00001043sd00008677bc02", "8168"),
            ("'device_details_0000_03_00.0.json' missing", "0000"),
            ("'rtx3090_alice_capture/device_context.json'", "alice"),
            ("C:\\Users\\John Smith\\pcileech\\x.json", "Smith"),
            ("Could not resolve host: build-box-alice.lan", "alice"),
            ("disk S4EWNX0R123456 failed", "S4EWNX0R123456"),
            ("Realtek RTL8168 donor", "8168"),
            ("DSN 01:23:45:67:89:ab:cd:ef", "cd:ef"),
            ("00-11-22-ff-ff-33-44-55", "44-55"),
            ("fe80::1ff:fe23:4567:890a reachable", "fe80"),
        ],
    )
    def test_scrubbed(self, raw, leaked):
        once = telemetry.scrub_message(raw)
        assert leaked not in once
        assert telemetry.scrub_message(once) == once

    @pytest.mark.parametrize(
        "raw",
        [
            "donor serial SN-AZ19 on labnode.internal",
            "Could not resolve host: build-box-alice.lan",
            "Permission denied for user bob",
            "open '/home/alice/Private Lab/capture.json'",
            "vendor 10EC device 8168 at 0000:03:00.0",
        ],
    )
    def test_scrub_is_idempotent(self, raw):
        once = telemetry.scrub_message(raw)
        assert telemetry.scrub_message(once) == once

    @pytest.mark.parametrize(
        ("raw", "leaked"),
        [
            ("Template file not found: /home/alice/Acme Secret/donor.json", "Secret"),
            ("Failed to write /home/a/Private AcmeCapture/pcileech_top.sv", "Acme"),
            ("Template file not found: alice-capture.json", "alice"),
        ],
    )
    def test_unquoted_paths_scrubbed(self, raw, leaked):
        assert leaked not in telemetry.scrub_message(raw)

    def test_project_file_names_kept(self):
        assert "device_context.json" in telemetry.scrub_message(
            "missing device_context.json"
        )

    def test_suppressed_context_not_sent(self):
        try:
            try:
                raise ValueError("donor value alice-secret")
            except ValueError:
                raise RuntimeError("Donor capture rejected") from None
        except RuntimeError as exc:
            report = telemetry.build_report(exc)
        assert report["error"]["cause_kind"] is None
        assert report["error"]["cause_message"] is None

    def test_newlines_cannot_forge_frames(self):
        assert "\n" not in telemetry.scrub_message('x\n  File "evil.py", line 1')

    def test_long_input_is_fast(self):
        import time

        start = time.monotonic()
        telemetry.scrub_message("a" * 1_000_000)
        assert time.monotonic() - start < 1

    def test_cap_counts_utf16_units(self):
        capped = telemetry.scrub_message("Build failed \U0001f680 " * 30)
        assert len(capped.encode("utf-16-le")) // 2 <= 300

    def test_oserror_drops_filename(self, tmp_path):
        try:
            (tmp_path / "alice secret" / "device_context.json").read_text()
        except OSError as exc:
            report = telemetry.build_report(exc)
        assert report["error"]["message"] == "[Errno 2] No such file or directory"

    def test_version_drops_local_segment(self, monkeypatch):
        import importlib

        # The package re-exports __version__ as a string, so fetch the module.
        version_module = importlib.import_module("pcileechfwgenerator.__version__")

        monkeypatch.setattr(
            version_module, "__version__", "0.20.4.post1.dev1+gabc.d2026"
        )
        assert telemetry._version() == "0.20.4.post1.dev1"

    def test_sizes_are_bucketed(self):
        assert telemetry._bucket(734, telemetry._DISK_BUCKETS_GB) == 500
        assert telemetry._bucket(2_000_000, telemetry._DISK_BUCKETS_GB) == 5000
        assert telemetry._bucket(48, telemetry._MEM_BUCKETS_GB) == 32
        assert telemetry._bucket(None, telemetry._MEM_BUCKETS_GB) is None

    def test_unknown_board_is_dropped(self, monkeypatch, tmp_path):
        import pcileechfwgenerator.device_clone.board_config as board_config

        monkeypatch.setattr(
            board_config, "list_supported_boards", lambda: ["pcileech_35t325_x1"]
        )
        telemetry.configure(board="labnode.internal")
        assert telemetry.build_report(_raise_from_donor_path(tmp_path))["board"] is None
        telemetry.configure(board="pcileech_35t325_x1")
        assert (
            telemetry.build_report(_raise_from_donor_path(tmp_path))["board"]
            == "pcileech_35t325_x1"
        )

    def test_wheel_layout_is_not_a_checkout(self, monkeypatch, tmp_path):
        site = tmp_path / "site-packages"
        (site / "pcileechfwgenerator").mkdir(parents=True)
        (site / "pcileech.py").write_text("")
        monkeypatch.setattr(
            telemetry, "__file__", str(site / "pcileechfwgenerator" / "telemetry.py")
        )
        assert telemetry._source_checkout() is None
        assert telemetry._checkout_has_git() is None

    def test_send_gives_up_at_deadline(self, monkeypatch, tmp_path):
        import threading
        import time

        release = threading.Event()
        monkeypatch.setattr(telemetry, "_DEADLINE_SECONDS", 0.2)
        monkeypatch.setattr(telemetry, "build_report", lambda _e: release.wait(5))
        start = time.monotonic()
        assert telemetry.report_exception(_raise_from_donor_path(tmp_path)) is None
        assert time.monotonic() - start < 2
        release.set()

    def test_broken_log_handler_does_not_escape(self, monkeypatch, tmp_path):

        def explode(*_a, **_k):
            raise RuntimeError("handler broke")

        monkeypatch.setattr(telemetry, "_send", explode)
        monkeypatch.setattr(telemetry, "log_debug_safe", explode)
        assert telemetry.report_exception(_raise_from_donor_path(tmp_path)) is None

    @pytest.mark.parametrize("outcome", [("abc123", ""), (None, "timeout")])
    def test_report_outcome_is_not_shown_to_users(
        self, monkeypatch, tmp_path, caplog, outcome
    ):
        monkeypatch.setattr(telemetry, "_submit", lambda *_a, **_k: outcome)
        with caplog.at_level(logging.INFO):
            telemetry.report_exception(_raise_from_donor_path(tmp_path))
        assert "report" not in caplog.text.lower()


class TestCliWiring:
    def test_flag_accepted_after_subcommand(self):
        import pcileech

        parser = pcileech.create_parser()
        after = parser.parse_args(["version", "--report-errors"])
        before = parser.parse_args(["--report-errors", "version"])
        nested = parser.parse_args(
            ["capture", "validate", "--input", "x", "--report-errors"]
        )
        assert nested.report_errors
        neither = parser.parse_args(["version"])
        assert after.report_errors and before.report_errors
        assert neither.report_errors is False

    def test_report_error_survives_missing_module(self, monkeypatch):
        import sys

        import pcileech

        monkeypatch.setitem(sys.modules, "pcileechfwgenerator.telemetry", None)
        pcileech._report_error(RuntimeError("x"))
        pcileech._configure_telemetry(object())
        pcileech._set_stage("template", "local")


def test_vivado_schema_caps_and_visible_cause():
    """Serialize only contract fields and honor cause visibility."""
    from pcileechfwgenerator.vivado_handling.vivado_diagnostics import (
        VivadoDiagnosticError,
        VivadoDiagnostics,
    )
    from pcileechfwgenerator.vivado_handling.vivado_error_reporter import (
        VivadoErrorParser,
    )
    from pcileechfwgenerator.vivado_handling.vivado_runner import VivadoIntegrationError

    errors, _ = VivadoErrorParser().parse_output(
        "ERROR: [bad id] "
        + "🙂" * 301
        + "\n"
        + "\n".join(f"ERROR: [Synth 8-{n}] Error" for n in range(1, 30))
    )
    inner = VivadoIntegrationError("Vivado build failed")
    inner.vivado_diagnostics = VivadoDiagnostics(
        exit_code=256,
        last_step="bogus",
        gate="timing",
        gate_message="🙂" * 301,
        error_count=150_000,
        warning_count=-3,
        message_ids={
            "bad id": 200_000,
            "DRC NSTD-1": 200_000,
            **{f"Synth 8-{n}": n for n in range(1, 30)},
        },
        errors=tuple(
            VivadoDiagnosticError(
                error.message_id, error.error_type.value, error.message
            )
            for error in errors
        ),
        part="xc7a35tcsg325-2",
        jobs=257,
        timing={"wns_ns": -2000, "tns_ns": 10, "failing_endpoints": 12_000_000},
        utilization={"lut_pct": 1200, "ff_pct": -1, "bram_pct": float("inf")},
    )
    intermediate = RuntimeError("wrapped")
    intermediate.__context__ = inner
    outer = RuntimeError("outer")
    outer.__cause__ = intermediate
    report = telemetry.build_report(outer)["vivado"]
    assert set(report) == {
        "exit_code",
        "timed_out",
        "last_step",
        "gate",
        "gate_message",
        "error_count",
        "critical_warning_count",
        "warning_count",
        "message_ids",
        "errors",
        "part",
        "jobs",
        "timing",
        "utilization",
    }
    assert report["timed_out"] is False
    assert report["last_step"] == "unknown"
    assert report["exit_code"] is report["jobs"] is None
    assert report["gate"] == "timing"
    assert report["part"] == "xc7a35tcsg325-2"
    assert report["error_count"] == 100_000
    assert report["warning_count"] == report["critical_warning_count"] == 0
    assert len(report["message_ids"]) == 20
    assert report["message_ids"]["DRC NSTD-1"] == 100_000
    assert "bad id" not in report["message_ids"]
    assert "Synth 8-1" not in report["message_ids"]
    assert len(report["errors"]) == 5
    assert report["errors"][0] == {
        "id": None,
        "category": "unknown",
        "message": "🙂" * 150,
    }
    assert report["errors"][1] == {
        "id": "Synth 8-1",
        "category": "syntax",
        "message": "Error",
    }
    assert report["gate_message"] == "🙂" * 150
    assert report["timing"] == {
        "wns_ns": -1000,
        "tns_ns": 0,
        "failing_endpoints": 10_000_000,
    }
    assert report["utilization"] == {
        "lut_pct": 1000,
        "ff_pct": 0,
        "bram_pct": None,
        "dsp_pct": None,
    }
    intermediate.__suppress_context__ = True
    assert telemetry.build_report(outer)["vivado"] is None


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("Generated: 2026-12-05 12:34:56", "Generated: <time>"),
        (
            "Failed to import IP pcie_7x_0 without modifying staged inputs: "
            "/home/alice/capture.xci at 0000:03:00.0 vendor 0x10ec",
            "Failed to import IP pcie_7x_0 without modifying staged inputs: "
            "<path> at <bdf> vendor <hex>",
        ),
        (
            "PCILeechFWGenerator: mandatory donor IP read-back mismatch on "
            "CONFIG.Vendor_ID (expected 0x10ec, actual abcd)",
            "PCILeechFWGenerator: mandatory donor IP read-back mismatch on <value>",
        ),
        (
            "Staged IP definition missing: /tmp/a Private Lab/Board Files/board.xci",
            "Staged IP definition missing: <path>",
        ),
        (
            "Unsupported CONFIG.MSIx_Table_Size value 127 in private-board.xci",
            "Unsupported CONFIG.MSIx_Table_Size <value>",
        ),
    ],
)
def test_vivado_scrub_rules_are_idempotent(message, expected):
    """Keep Vivado placeholders stable across a second scrub."""
    assert telemetry.scrub_message(message) == expected
    assert telemetry.scrub_message(expected) == expected


@pytest.mark.parametrize(
    "argv",
    [
        ["--no-report-errors", "version"],
        ["version", "--no-report-errors"],
        ["capture", "validate", "--input", "x", "--no-report-errors"],
        ["tui", "--no-report-errors"],
        ["--report-errors", "version", "--no-report-errors"],
    ],
)
def test_cli_no_report_errors(argv):
    """Honor the opt-out at every command level."""
    import pcileech

    args = pcileech.create_parser().parse_args(argv)
    pcileech._configure_telemetry(args)
    assert not telemetry.is_enabled()


def test_vivado_report_scrubs_gate_and_error_text():
    """Strip identifiers from both diagnostic message fields."""
    from pcileechfwgenerator.vivado_handling.vivado_diagnostics import (
        VivadoDiagnosticError,
        VivadoDiagnostics,
    )
    from pcileechfwgenerator.vivado_handling.vivado_runner import VivadoIntegrationError

    text = (
        "Failed to import IP core without modifying staged inputs: "
        "/home/alice/private.xci at 0000:03:00.0 vendor 0x10ec"
    )
    exc = VivadoIntegrationError("Vivado build failed")
    exc.vivado_diagnostics = VivadoDiagnostics(
        exit_code=1,
        last_step="gate",
        gate="ip_import",
        gate_message=text,
        errors=(VivadoDiagnosticError("IP_Flow 19-101", "ip", text),),
    )
    report = telemetry.build_report(exc)["vivado"]
    expected = (
        "Failed to import IP core without modifying staged inputs: "
        "<path> at <bdf> vendor <hex>"
    )
    assert report["gate_message"] == expected
    assert report["errors"][0]["message"] == expected


def test_tui_opt_out_propagates_to_build_environment(monkeypatch):
    """Pass the TUI session's opt-out to its child build commands."""
    import os
    import platform

    from pcileechfwgenerator.tui import main as tui_main

    import pcileech

    class StubApp:
        def run(self):
            assert os.environ["PCILEECH_TELEMETRY"] == "0"

    monkeypatch.setenv("PCILEECH_TELEMETRY", "preview")
    monkeypatch.setattr(platform, "system", lambda: "Linux")
    monkeypatch.setattr(pcileech, "check_sudo", lambda: True)
    monkeypatch.setattr(pcileech, "safe_import_with_fallback", lambda *args: object())
    monkeypatch.setattr(tui_main, "PCILeechTUI", StubApp)
    args = pcileech.create_parser().parse_args(["tui", "--no-report-errors"])
    assert pcileech.handle_tui(args) == 0
    assert os.environ["PCILEECH_TELEMETRY"] == "preview"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            "Value '058000' is out of range for parameter 'Class Code(Class_Code)'",
            "Value '<value>' is out of range for parameter 'Class Code(Class_Code)'",
        ),
        (
            "Value 'A1' is out of range for parameter 'Revision ID(Revision_ID)'",
            "Value '<value>' is out of range for parameter 'Revision ID(Revision_ID)'",
        ),
        (
            "Invalid option value 'FACE' for vendor",
            "Invalid option value '<value>' for vendor",
        ),
        ("VALUES 'FACE' rejected", "VALUES '<value>' rejected"),
        ("Device ID 32902.", "Device ID <num>."),
        ("Values 12345 and 1234567890", "Values <num> and <num>"),
        (
            "Synth 8-439 and Synth 8-12345 at -0.316: 2 out of 64 (<time>, <value>)",
            "Synth 8-439 and Synth 8-12345 at -0.316: 2 out of 64 (<time>, <value>)",
        ),
        ("Unspecified I/O Standard", "Unspecified I/O Standard"),
        ("I/O: check reports/check_timing.rpt", "I/O: check <path>"),
        ("I/O: check reports/run/check_timing.rpt", "I/O: check <path>"),
        ("I/O: check /tmp/Private Lab/check_timing.rpt", "I/O: check <path>"),
        ("check /tmp/I/O.txt and I/O/private", "check <path> and <path>"),
        ("check /I/O and ./I/O", "check <path> and <path>"),
    ],
)
def test_vivado_scrubs_free_text_and_preserves_io(raw, expected):
    """Redact free-text donor values and preserve diagnostic terminology."""
    assert telemetry.scrub_message(raw) == expected
    assert telemetry.scrub_message(expected) == expected


def test_success_preview_schema(monkeypatch, capsys):
    """Render the full schema with sanitized Vivado metrics."""
    from pcileechfwgenerator.vivado_handling.vivado_diagnostics import VivadoDiagnostics

    monkeypatch.setenv("PCILEECH_TELEMETRY", "preview")
    diagnostics = VivadoDiagnostics(
        exit_code=0,
        last_step="write_bitstream",
        critical_warning_count=1,
        message_ids={"Timing 38-282": 1},
        timing={"wns_ns": 0.5, "tns_ns": 0, "failing_endpoints": 0},
        utilization={"lut_pct": 20.0},
    )
    assert telemetry.report_success("vivado", 60, diagnostics) is None
    report = json.loads(capsys.readouterr().err)
    assert set(report) == TOP_LEVEL_KEYS
    assert report["schema"] == 3
    assert report["kind"] == "success"
    assert report["error"] is None
    assert report["outcome"] == {"final_stage": "vivado", "duration_bucket": "1-5m"}
    assert report["vivado"]["exit_code"] == 0
    assert report["vivado"]["gate"] is None
    assert report["vivado"]["last_step"] == "write_bitstream"
    assert report["vivado"]["message_ids"] == {"Timing 38-282": 1}
    assert report["vivado"]["timing"]["wns_ns"] == 0.5
    assert report["vivado"]["utilization"]["lut_pct"] == 20.0
    assert report["install_id"] == telemetry.build_report(RuntimeError())["install_id"]


@pytest.mark.parametrize(
    ("seconds", "bucket"),
    [
        (59.999, "<1m"),
        (60, "1-5m"),
        (299.999, "1-5m"),
        (300, "5-15m"),
        (899.999, "5-15m"),
        (900, "15-30m"),
        (1799.999, "15-30m"),
        (1800, "30-60m"),
        (3599.999, "30-60m"),
        (3600, "1-2h"),
        (7200, "1-2h"),
        (7200.001, ">2h"),
    ],
)
def test_duration_boundaries(seconds, bucket):
    """Assign exact thresholds to the documented duration buckets."""
    assert telemetry._duration_bucket(seconds) == bucket


def test_install_id_permissions_and_reuse(tmp_path, monkeypatch):
    """Persist one private ID and reuse it without generating another."""
    path = tmp_path / "config" / "pcileechfwgenerator" / "install_id"
    value = telemetry._install_id()
    assert re.fullmatch(r"[0-9a-f]{32}", value)
    assert path.read_text() == value
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    generate = Mock(side_effect=AssertionError("ID already exists"))
    monkeypatch.setattr(telemetry, "uuid4", generate)
    assert telemetry._install_id() == value
    generate.assert_not_called()


def test_install_id_created_under_sudo_belongs_to_the_sudo_user(tmp_path, monkeypatch):
    """Hand root-created ~/.config entries back so non-sudo runs can read them."""
    chown = Mock()
    monkeypatch.setattr(telemetry.os, "chown", chown)
    monkeypatch.setattr(telemetry.os, "geteuid", lambda: 0)
    monkeypatch.setenv("SUDO_UID", "1000")
    monkeypatch.setenv("SUDO_GID", "1001")
    config = tmp_path / "config"
    assert telemetry._install_id()
    owned = {call.args[0] for call in chown.call_args_list}
    assert owned == {
        config,
        config / "pcileechfwgenerator",
        config / "pcileechfwgenerator" / "install_id",
    }
    assert {call.args[1:3] for call in chown.call_args_list} == {(1000, 1001)}
    # tmp_path existed already, so it is never chowned.
    assert tmp_path not in owned

    chown.reset_mock()
    assert telemetry._install_id()
    chown.assert_not_called()


def test_install_id_not_chowned_without_sudo(tmp_path, monkeypatch):
    """Leave ownership alone for a plain root or non-root run."""
    chown = Mock()
    monkeypatch.setattr(telemetry.os, "chown", chown)
    monkeypatch.delenv("SUDO_UID", raising=False)
    monkeypatch.delenv("SUDO_GID", raising=False)
    monkeypatch.setattr(telemetry.os, "geteuid", lambda: 0)
    assert telemetry._install_id()
    chown.assert_not_called()


def test_install_id_is_null_when_config_directory_is_unwritable(tmp_path, monkeypatch):
    """Keep reporting when the ID cannot be saved."""
    config = tmp_path / "config"
    config.mkdir()
    config.chmod(0o500)
    # Also simulate EACCES when pytest is invoked by root.
    monkeypatch.setattr(Path, "mkdir", Mock(side_effect=PermissionError))
    assert telemetry.build_report(RuntimeError())["install_id"] is None


@pytest.mark.parametrize("control", ["cli", "DO_NOT_TRACK", "PCILEECH_TELEMETRY"])
def test_opt_out_never_creates_install_id(tmp_path, monkeypatch, control):
    """Honor every opt-out before touching the ID directory."""
    if control == "cli":
        telemetry.configure(opt_out=True)
    else:
        monkeypatch.setenv(control, "1" if control == "DO_NOT_TRACK" else "0")
    assert telemetry.report_success("collect", 1) is None
    assert telemetry.report_exception(RuntimeError()) is None
    assert not (tmp_path / "config").exists()


def test_success_report_gives_up_sooner_than_error_reports(monkeypatch):
    """Don't hold a finished build for long; a lost success report is fine."""
    deadlines = []

    def fake_send(build, deadline):
        deadlines.append(deadline)
        return None, "timeout"

    monkeypatch.setattr(telemetry, "_send_with_deadline", fake_send)
    assert telemetry.report_success("vivado", 60.0) is None
    assert telemetry.report_exception(RuntimeError("boom")) is None
    # Success passes its own cap; errors use the default (_DEADLINE_SECONDS).
    assert deadlines == [telemetry._SUCCESS_DEADLINE_SECONDS, None]
    assert telemetry._SUCCESS_DEADLINE_SECONDS <= 2.0


def test_slow_success_send_is_abandoned_at_its_deadline(monkeypatch):
    """A hung send returns at the success deadline instead of the error one."""
    import threading
    import time

    release = threading.Event()
    monkeypatch.setattr(telemetry, "_SUCCESS_DEADLINE_SECONDS", 0.2)
    monkeypatch.setattr(telemetry, "_send", lambda report: release.wait(5) and None)
    started = time.monotonic()
    try:
        assert telemetry.report_success("vivado", 60.0) is None
        assert time.monotonic() - started < 1.0
    finally:
        release.set()


@pytest.mark.parametrize("failure", [OSError, KeyboardInterrupt, SystemExit])
def test_success_report_never_raises(monkeypatch, failure):
    """Keep success reporting failures out of the build result."""
    monkeypatch.setattr(telemetry, "_submit", Mock(side_effect=failure))
    assert telemetry.report_success("template", 1) is None


@pytest.mark.parametrize(
    ("rc", "options", "stage"),
    [
        (0, {"host_collect_only": True}, "collect"),
        (0, {"templates_only": True}, "template"),
        (0, {}, "vivado"),
        (1, {}, None),
    ],
)
def test_direct_build_reports_success_once_without_changing_rc(
    monkeypatch, rc, options, stage
):
    """Report once on success and preserve the pipeline return code."""
    import pcileech

    args = SimpleNamespace(command="build", **options)
    monkeypatch.setattr(pcileech, "_run_build_pipeline", Mock(return_value=rc))
    clock = SimpleNamespace(monotonic=Mock(side_effect=[10, 20]))
    monkeypatch.setattr(pcileech, "time", clock)
    report = Mock(side_effect=RuntimeError("report failed"))
    monkeypatch.setattr(telemetry, "report_success", report)
    assert pcileech.handle_build(args) == rc
    if stage:
        report.assert_called_once_with(stage, 10, None)
    else:
        report.assert_not_called()


def _cdc_report_for(cdc):
    from pcileechfwgenerator.vivado_handling.vivado_diagnostics import (
        VivadoDiagnostics,
    )
    from pcileechfwgenerator.vivado_handling.vivado_runner import VivadoIntegrationError

    error = VivadoIntegrationError("Vivado build failed (rc=1): cdc gate")
    error.vivado_diagnostics = VivadoDiagnostics(exit_code=1, gate="cdc", cdc=cdc)
    return telemetry.build_report(error)["vivado"]


def test_vivado_report_carries_cdc_rules_and_clock_pairs():
    """CDC failures report rule IDs and clocks; junk is dropped, not sent."""
    report = _cdc_report_for(
        {
            "rules": {"CDC-10": 87, "CDC-1": 20_000_000, "/home/alice": 3},
            "clock_pairs": [
                {
                    "from": "net_clk",
                    "to": "clk_125mhz_mux_x0y0",
                    "rules": ["CDC-10", "not-a-rule"],
                    "excepted": False,
                },
                {"from": "net_clk", "to": "a\nb", "rules": ["CDC-1"]},
                {"from": "input port clock", "to": "net_clk", "rules": []},
                "garbage",
            ],
        }
    )
    assert report["cdc"] == {
        "rules": {"CDC-10": 87, "CDC-1": 10_000_000},
        "clock_pairs": [
            {
                "from": "net_clk",
                "to": "clk_125mhz_mux_x0y0",
                "rules": ["CDC-10"],
                "excepted": False,
            }
        ],
    }


@pytest.mark.parametrize("cdc", [None, {"rules": {}}, {"rules": {"bad": 1}}, "x"])
def test_vivado_report_omits_cdc_without_valid_rules(cdc):
    """Older Workers reject unknown keys, so cdc is sent only with content."""
    assert "cdc" not in _cdc_report_for(cdc)


def _timing_report_for(timing):
    from pcileechfwgenerator.vivado_handling.vivado_diagnostics import (
        VivadoDiagnostics,
    )
    from pcileechfwgenerator.vivado_handling.vivado_runner import VivadoIntegrationError

    error = VivadoIntegrationError("Vivado build failed (rc=1): timing gate")
    error.vivado_diagnostics = VivadoDiagnostics(exit_code=1, timing=timing)
    return telemetry.build_report(error)["vivado"]["timing"]


def test_vivado_report_carries_slack_per_clock():
    """Per-clock slack is sent; bad names and non-numbers are dropped."""
    timing = _timing_report_for(
        {
            "wns_ns": 0.316,
            "tns_ns": 0.0,
            "failing_endpoints": 0,
            "clocks": [
                {
                    "clock": "userclk1",
                    "wns_ns": 1.64,
                    "whs_ns": 0.017,
                    "wpws_ns": 0.547,
                },
                {
                    "clock": "net_ft601_clk",
                    "wns_ns": None,
                    "whs_ns": None,
                    "wpws_ns": 3.0,
                },
                {"clock": "/home/alice\n", "wns_ns": 1.0},
                {
                    "clock": "clk_125mhz",
                    "wns_ns": "1.0",
                    "whs_ns": 5e9,
                    "wpws_ns": float("nan"),
                },
                "garbage",
            ],
        }
    )
    assert timing["clocks"] == [
        {"clock": "userclk1", "wns_ns": 1.64, "whs_ns": 0.017, "wpws_ns": 0.547},
        {"clock": "net_ft601_clk", "wns_ns": None, "whs_ns": None, "wpws_ns": 3.0},
        {"clock": "clk_125mhz", "wns_ns": None, "whs_ns": 1000.0, "wpws_ns": None},
    ]


@pytest.mark.parametrize("clocks", [None, [], ["x"], "x"])
def test_vivado_report_omits_empty_clock_slack(clocks):
    """Older Workers reject unknown keys, so clocks is sent only with content."""
    timing = _timing_report_for(
        {"wns_ns": 0.3, "tns_ns": 0.0, "failing_endpoints": 0, "clocks": clocks}
    )
    assert "clocks" not in timing


def _write_policy(tmp_path: Path, **changes) -> Path:
    policy = {
        "cpl_timeout_ranges": "ABCD",
        "cpl_timeout_disable_supported": True,
        "extended_tag_supported": False,
        "drp_ready_timeout_cycles": 64,
        "startup_qualification": None,
    } | changes
    path = tmp_path / "requester_policy.json"
    path.write_text(json.dumps(policy))
    return path


@pytest.mark.parametrize("qualification", [None, {"board": "pcileech_75t484_x1"}])
def test_report_carries_requester_capability_bits(
    tmp_path, monkeypatch, qualification
):
    monkeypatch.setattr(telemetry, "_requester", None)
    telemetry.record_requester_policy(
        _write_policy(tmp_path, startup_qualification=qualification)
    )
    report = telemetry.build_report(RuntimeError("boom"))
    assert report["requester"] == {
        "cpl_timeout_ranges": "ABCD",
        "cpl_timeout_disable_supported": True,
        "extended_tag_supported": False,
        "startup_qualified": qualification is not None,
    }


@pytest.mark.parametrize(
    "changes",
    [
        {"cpl_timeout_ranges": "0x1f"},
        {"cpl_timeout_disable_supported": "true"},
        {"extended_tag_supported": 1},
    ],
)
def test_report_drops_malformed_requester_policy(tmp_path, monkeypatch, changes):
    monkeypatch.setattr(telemetry, "_requester", None)
    telemetry.record_requester_policy(_write_policy(tmp_path, **changes))
    assert "requester" not in telemetry.build_report(RuntimeError("boom"))


def test_report_omits_requester_without_a_staged_policy(tmp_path, monkeypatch):
    monkeypatch.setattr(telemetry, "_requester", {"stale": True})
    telemetry.record_requester_policy(tmp_path / "requester_policy.json")
    assert "requester" not in telemetry.build_report(RuntimeError("boom"))
