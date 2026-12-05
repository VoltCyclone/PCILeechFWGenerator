"""Opt-in error reporting: consent, the allowlisted payload, and scrubbing."""

import io
import json
from pathlib import Path

import pytest
from pcileechfwgenerator import telemetry
from pcileechfwgenerator.exceptions import ConfigurationError

# Mirrors the request schema enforced by the Worker's src/validate.ts
# (VoltCyclone/pcileech-telemetry-worker). Change both together.
TOP_LEVEL_KEYS = {
    "schema",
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
def clean_state(monkeypatch):
    for var in ("PCILEECH_TELEMETRY", "PCILEECH_TELEMETRY_URL", "DO_NOT_TRACK"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(telemetry, "_cli_opt_in", False)
    monkeypatch.setattr(telemetry, "_hint_shown", False)
    monkeypatch.setattr(
        telemetry,
        "_context",
        {"command": "unknown", "stage": "startup", "board": None, "mode": "unknown"},
    )
    monkeypatch.setattr(telemetry, "_options", dict(telemetry._options))
    monkeypatch.setattr(telemetry, "_datastore", None)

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
    def test_off_by_default(self):
        assert not telemetry.is_enabled()

    @pytest.mark.parametrize("value", ["1", "true", "YES", "on", "preview"])
    def test_env_opt_in(self, monkeypatch, value):
        monkeypatch.setenv("PCILEECH_TELEMETRY", value)
        assert telemetry.is_enabled()

    def test_cli_opt_in(self):
        telemetry.configure(opt_in=True)
        assert telemetry.is_enabled()

    def test_do_not_track_wins(self, monkeypatch):
        telemetry.configure(opt_in=True)
        monkeypatch.setenv("PCILEECH_TELEMETRY", "1")
        monkeypatch.setenv("DO_NOT_TRACK", "1")
        assert not telemetry.is_enabled()

    def test_disabled_sends_nothing(self, tmp_path):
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
        telemetry.configure(opt_in=True)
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
        telemetry.configure(opt_in=True)
        monkeypatch.setenv("PCILEECH_TELEMETRY_URL", "file:///etc/passwd")
        assert telemetry.report_exception(_raise_from_donor_path(tmp_path)) is None

    def test_network_failure_never_raises(self, monkeypatch, tmp_path):
        telemetry.configure(opt_in=True)

        def boom(*_a, **_k):
            raise OSError("no route to host")

        monkeypatch.setattr(telemetry.urllib.request, "urlopen", boom)
        assert telemetry.report_exception(_raise_from_donor_path(tmp_path)) is None

    def test_interrupt_is_not_reported(self):
        telemetry.configure(opt_in=True)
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
        assert leaked not in telemetry.scrub_message(raw)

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

        telemetry.configure(opt_in=True)
        release = threading.Event()
        monkeypatch.setattr(telemetry, "_DEADLINE_SECONDS", 0.2)
        monkeypatch.setattr(telemetry, "build_report", lambda _e: release.wait(5))
        start = time.monotonic()
        assert telemetry.report_exception(_raise_from_donor_path(tmp_path)) is None
        assert time.monotonic() - start < 2
        release.set()

    def test_broken_log_handler_does_not_escape(self, monkeypatch, tmp_path):
        telemetry.configure(opt_in=True)

        def explode(*_a, **_k):
            raise RuntimeError("handler broke")

        monkeypatch.setattr(telemetry, "_send", explode)
        monkeypatch.setattr(telemetry, "log_warning_safe", explode)
        monkeypatch.setattr(telemetry, "log_info_safe", explode)
        assert telemetry.report_exception(_raise_from_donor_path(tmp_path)) is None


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
