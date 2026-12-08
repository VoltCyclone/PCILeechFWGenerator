"""Vivado license discovery when the tool runs as root under sudo."""

import pwd
from pathlib import Path
from types import SimpleNamespace

import pytest

from pcileechfwgenerator import telemetry
from pcileechfwgenerator.vivado_handling import vivado_utils
from pcileechfwgenerator.vivado_handling.vivado_error_reporter import (
    VIVADO_LAUNCH_LICENSE_FIX,
    VivadoErrorParser,
    VivadoErrorType,
)

LAUNCH_LINE = (
    "ERROR: [Common 17-3969] Vivado Design Suite cannot be launched because a "
    "valid license was not found. Visit the Vivado Licensing page( "
    "https://www.amd.com/vivado-licensing ) to choose and generate the right "
    "license."
)


@pytest.fixture
def homes(tmp_path, monkeypatch):
    """Root's and the sudo user's homes, with this process running as root."""
    root_home = tmp_path / "root"
    user_home = tmp_path / "home" / "alice"
    root_home.mkdir()
    user_home.mkdir(parents=True)
    monkeypatch.setattr(vivado_utils.os, "geteuid", lambda: 0, raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: root_home))
    monkeypatch.setattr(
        pwd,
        "getpwnam",
        lambda name: (
            SimpleNamespace(pw_dir=str(user_home))
            if name == "alice"
            else (_ for _ in ()).throw(KeyError(name))
        ),
    )
    for name in (*vivado_utils.LICENSE_ENV_VARS, "SUDO_USER"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SUDO_USER", "alice")
    return SimpleNamespace(root=root_home, user=user_home)


def _license(home: Path) -> Path:
    folder = home / ".Xilinx"
    folder.mkdir(exist_ok=True)
    (folder / "Xilinx.lic").write_text("INCREMENT ...\n")
    return folder


class TestVivadoEnvironment:
    def test_uses_sudo_users_license_folder(self, homes):
        folder = _license(homes.user)
        env = vivado_utils.vivado_environment()
        assert env["XILINXD_LICENSE_FILE"] == str(folder)

    def test_keeps_roots_own_licenses_searchable(self, homes):
        user_folder = _license(homes.user)
        root_folder = _license(homes.root)
        env = vivado_utils.vivado_environment()
        assert env["XILINXD_LICENSE_FILE"] == f"{user_folder}:{root_folder}"

    @pytest.mark.parametrize("name", vivado_utils.LICENSE_ENV_VARS)
    def test_explicit_license_variable_wins(self, homes, monkeypatch, name):
        _license(homes.user)
        monkeypatch.setenv(name, "2100@licserver")
        env = vivado_utils.vivado_environment()
        assert env[name] == "2100@licserver"
        if name != "XILINXD_LICENSE_FILE":
            assert "XILINXD_LICENSE_FILE" not in env

    def test_folder_without_license_files_is_ignored(self, homes):
        (homes.user / ".Xilinx").mkdir()
        (homes.user / ".Xilinx" / "notes.txt").write_text("")
        assert "XILINXD_LICENSE_FILE" not in vivado_utils.vivado_environment()

    def test_symlinked_license_is_ignored(self, homes, tmp_path):
        target = tmp_path / "elsewhere.lic"
        target.write_text("")
        (homes.user / ".Xilinx").mkdir()
        (homes.user / ".Xilinx" / "Xilinx.lic").symlink_to(target)
        assert "XILINXD_LICENSE_FILE" not in vivado_utils.vivado_environment()

    def test_not_root(self, homes, monkeypatch):
        _license(homes.user)
        monkeypatch.setattr(vivado_utils.os, "geteuid", lambda: 1000, raising=False)
        assert "XILINXD_LICENSE_FILE" not in vivado_utils.vivado_environment()

    @pytest.mark.parametrize("user", ["", "root", "nobody-such-user"])
    def test_no_usable_sudo_user(self, homes, monkeypatch, user):
        _license(homes.user)
        monkeypatch.setenv("SUDO_USER", user)
        assert "XILINXD_LICENSE_FILE" not in vivado_utils.vivado_environment()

    def test_rest_of_environment_is_passed_through(self, homes, monkeypatch):
        _license(homes.user)
        monkeypatch.setenv("XILINX_VIVADO", "/tools/Xilinx/2026.2/Vivado")
        env = vivado_utils.vivado_environment()
        assert env["XILINX_VIVADO"] == "/tools/Xilinx/2026.2/Vivado"

    def test_build_run_uses_it(self, homes, monkeypatch, tmp_path):
        from pcileechfwgenerator.vivado_handling import vivado_error_reporter

        folder = _license(homes.user)
        seen = {}

        class Stop(Exception):
            pass

        def fake_popen(cmd, **kwargs):
            seen.update(kwargs)
            raise Stop

        monkeypatch.setattr(vivado_error_reporter.subprocess, "Popen", fake_popen)
        out = tmp_path / "out"
        out.mkdir()
        with pytest.raises(Stop):
            vivado_error_reporter.run_vivado_with_error_reporting(
                tmp_path / "build_all.tcl", out, "/opt/vivado"
            )
        assert seen["env"]["XILINXD_LICENSE_FILE"] == str(folder)


class TestLicenseErrorParsing:
    def test_launch_refusal_is_a_licensing_error(self):
        errors, _ = VivadoErrorParser().parse_output(LAUNCH_LINE)
        assert len(errors) == 1
        error = errors[0]
        assert error.error_type == VivadoErrorType.LICENSING_ERROR
        assert error.message_id == "Common 17-3969"
        assert error.suggested_fix == VIVADO_LAUNCH_LICENSE_FIX

    def test_unlicensed_part_is_still_a_licensing_error(self):
        line = "ERROR: [Common 17-349] Got license for feature 'Implementation' failed"
        errors, _ = VivadoErrorParser().parse_output(line)
        assert errors[0].error_type == VivadoErrorType.LICENSING_ERROR
        assert errors[0].suggested_fix != VIVADO_LAUNCH_LICENSE_FIX

    def test_other_common_17_errors_keep_their_category(self):
        line = "ERROR: [Common 17-55] 'get_property' expects at least one object."
        errors, _ = VivadoErrorParser().parse_output(line)
        assert errors[0].error_type != VivadoErrorType.LICENSING_ERROR


class TestLicenseTelemetry:
    def test_reports_where_licenses_are(self, homes):
        _license(homes.user)
        assert telemetry._vivado_license() == {
            "env_set": False,
            "process_home": False,
            "sudo_user_home": True,
        }

    def test_without_sudo(self, homes, monkeypatch):
        monkeypatch.delenv("SUDO_USER")
        _license(homes.root)
        monkeypatch.setenv("XILINXD_LICENSE_FILE", "/opt/lic")
        assert telemetry._vivado_license() == {
            "env_set": True,
            "process_home": True,
            "sudo_user_home": None,
        }

    def test_report_holds_no_paths(self, homes):
        _license(homes.user)
        blob = str(telemetry._environment()["vivado_license"])
        assert "alice" not in blob and str(homes.root) not in blob
