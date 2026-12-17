import shutil
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


def test_run_local_templating_monkeypatched(tmp_path, monkeypatch):
    # Build a fake src.build module
    fake_build = types.ModuleType("pcileechfwgenerator.build")

    class FakeConfigurationManager:
        def create_from_args(self, cfg_args):
            # Ensure output is under datastore/output
            return SimpleNamespace(
                bdf=cfg_args.bdf,
                board=cfg_args.board,
                output_dir=cfg_args.output,  # already a path string
                enable_profiling=False,
                preload_msix=True,
                profile_duration=0,
                disable_vfio=True,
                parallel_writes=False,
                max_workers=1,
                output_template=None,
            )

    class FakeFirmwareBuilder:
        def __init__(self, cfg):
            self.cfg = cfg

        def build(self):
            return ["ok.sv"]

    fake_build.ConfigurationManager = FakeConfigurationManager
    fake_build.FirmwareBuilder = FakeFirmwareBuilder

    # Inject fake module so pcileech.run_local_templating imports it
    monkeypatch.setitem(sys.modules, "pcileechfwgenerator.build", fake_build)

    # Import function under test
    import pcileech

    args = SimpleNamespace(
        bdf="0000:03:00.0",
        board="pcileech_100t484_x1",
        datastore=str(tmp_path),
        generate_donor_template=None,
        donor_template=None,
        vivado_path=None,
        vivado_jobs=2,
        vivado_timeout=60,
        enable_error_injection=False,
    )

    rc = pcileech.run_local_templating(args)
    assert rc == 0

    # Env vars are set during the build but restored afterward to avoid pollution
    import os

    assert os.environ.get("DEVICE_CONTEXT_PATH") is None
    assert os.environ.get("MSIX_DATA_PATH") is None
    assert os.environ.get("PCILEECH_HOST_CONTEXT_ONLY") is None


@pytest.mark.parametrize(
    "fail_on, datastore_arg",
    [
        (None, None),
        # Interrupted before MSI-X: only register_learning.json is left.
        ("msix_data.json", None),
        # Interrupted before the commit point: learning + MSI-X are left.
        ("device_context.json", None),
        # A quoted "~/..." must name the same folder in every stage.
        (None, "~/captures"),
    ],
)
def test_local_build_capture_destination(tmp_path, monkeypatch, fail_on, datastore_arg):
    from pcileechfwgenerator import build
    from pcileechfwgenerator.host_collect import collector, snapshot

    import pcileech
    from tests.snapshot_helpers import make_config

    bdf = "0000:03:00.0"
    board = "pcileech_100t484_x1"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    argv = [
        "pcileech",
        "--skip-requirements-check",
        "build",
        "--bdf",
        bdf,
        "--board",
        board,
    ]
    if datastore_arg:
        argv += ["--datastore", datastore_arg]
        datastore = Path(datastore_arg).expanduser()
    else:
        datastore = tmp_path / "pcileech_datastore"
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setattr(pcileech, "unsupported_platform_message", lambda command: None)
    monkeypatch.setattr(pcileech, "check_sudo", lambda: True)
    monkeypatch.setattr(pcileech, "check_vfio_requirements", lambda: True)
    monkeypatch.setattr(pcileech, "get_available_boards", lambda: [board])
    monkeypatch.setattr(pcileech, "_detect_container_runtime", lambda: "podman")
    for name in ("CI", "NO_INTERACTIVE", "PCILEECH_AUTO_CONTAINER"):
        monkeypatch.delenv(name, raising=False)
    choose_local = Mock(return_value="L")
    monkeypatch.setattr("builtins.input", choose_local)

    device = tmp_path / "pci" / bdf
    device.mkdir(parents=True)
    (device / "config").write_bytes(make_config())
    resources = "0x80000000 0x80000fff 0x200\n" + "0x0 0x0 0x0\n" * 5
    original_read_text = Path.read_text

    def read_text(path, *args, **kwargs):
        if path == Path("/sys/bus/pci/devices") / bdf / "resource":
            return resources
        return original_read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)
    monkeypatch.setattr(collector, "CONFIG_PATH_TEMPLATE", str(device / "config"))
    monkeypatch.setattr(snapshot, "SYSFS_PCI_ROOT", device.parent)
    monkeypatch.setattr(
        build, "make_vfio_decision", Mock(return_value=SimpleNamespace(enabled=True))
    )
    monkeypatch.setattr(build.FirmwareBuilder, "_init_components", lambda self: None)

    def render(builder):
        assert builder.capture_mode == "local"
        assert builder.config.output_dir == datastore / "output"
        assert builder.offline_capture.identity.bdf == bdf
        return ["ok.sv"]

    monkeypatch.setattr(build.FirmwareBuilder, "build", render)
    vivado = Mock(return_value=0)
    monkeypatch.setattr(pcileech, "run_host_vivado", vivado)

    if fail_on is None:
        assert pcileech.main() == 0
        choose_local.assert_called_once()
        vivado.assert_called_once()
        assert (datastore / snapshot.CONTEXT_NAME).is_file()
        # Nothing was written under a literal "~" directory.
        assert not (tmp_path / "~").exists()
        return

    original_link = snapshot.os.link

    def fail_link(source, destination, *args, **kwargs):
        if destination == datastore / fail_on:
            raise OSError("simulated publication failure")
        return original_link(source, destination, *args, **kwargs)

    report = Mock()
    monkeypatch.setattr(collector, "log_error_safe", report)
    with monkeypatch.context() as fault:
        fault.setattr(snapshot.os, "link", fail_link)
        assert pcileech.main() == 1
    assert "capture publication failed" in report.call_args.args[1]
    assert (datastore / snapshot.LEARNING_NAME).is_file()
    assert not (datastore / snapshot.CONTEXT_NAME).exists()
    assert (datastore / snapshot.MSIX_NAME).exists() == (
        fail_on == snapshot.CONTEXT_NAME
    )

    # The retry names the interrupted capture and its absolute folder before
    # any VFIO work, instead of re-entering Stage 1.
    build_report = Mock()
    monkeypatch.setattr(pcileech, "log_error_safe", build_report)
    assert pcileech.main() == 1
    message = build_report.call_args.args[1]
    assert "interrupted" in message
    assert str(datastore.resolve()) in message
    choose_local.assert_not_called()
    vivado.assert_not_called()

    shutil.rmtree(datastore)
    assert pcileech.main() == 0
    choose_local.assert_called_once()
    vivado.assert_called_once()


def test_capture_destination_error_names_absolute_folder(tmp_path, monkeypatch):
    from pcileechfwgenerator.host_collect import snapshot

    monkeypatch.chdir(tmp_path)
    (tmp_path / "store").mkdir()
    (tmp_path / "store" / snapshot.LEARNING_NAME).write_text("{}")

    with pytest.raises(snapshot.SnapshotError) as error:
        snapshot.ensure_capture_destination(Path("store"))

    assert str((tmp_path / "store").resolve()) in str(error.value)
    assert snapshot.LEARNING_NAME in str(error.value)
