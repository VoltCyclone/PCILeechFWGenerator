"""A listed but unsuitable donor must say why Start Build stays disabled.

User report: after rebinding an Ethernet donor it showed in the device list,
but no action was possible and nothing explained why. Start Build is gated on
``PCIDevice.is_suitable``; the reasons (``compatibility_issues``) were computed
but never shown, and only Enter or a click selected a row.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from pcileechfwgenerator.tui.core import ui_coordinator as uc


def _device(suitable, issues=(), bdf="0000:03:00.0"):
    return SimpleNamespace(
        bdf=bdf, is_suitable=suitable, compatibility_issues=list(issues)
    )


def test_suitable_device_has_no_reason():
    assert uc.unsuitable_reason(_device(True)) is None


def test_reason_lists_issues_and_root_hint_when_not_root(monkeypatch):
    monkeypatch.setattr(uc.os, "geteuid", lambda: 1000)
    reason = uc.unsuitable_reason(_device(False, ["IOMMU is not properly configured"]))
    assert "0000:03:00.0" in reason
    assert "IOMMU is not properly configured" in reason
    assert uc.NOT_ROOT_HINT in reason


def test_reason_omits_root_hint_as_root_and_has_fallback(monkeypatch):
    monkeypatch.setattr(uc.os, "geteuid", lambda: 0)
    reason = uc.unsuitable_reason(_device(False))
    assert "failed the suitability checks" in reason
    assert uc.NOT_ROOT_HINT not in reason


class _Buttons:
    def __init__(self):
        self.widgets = {
            "#device-details": SimpleNamespace(disabled=True, tooltip=None),
            "#start-build": SimpleNamespace(disabled=True, tooltip=None),
        }

    def __call__(self, selector):
        return self.widgets[selector]


def _coordinator():
    coord = uc.UICoordinator.__new__(uc.UICoordinator)
    coord.app = MagicMock()
    from pcileechfwgenerator.tui.models.configuration import BuildConfiguration

    coord.app.query_one = _Buttons()
    coord.app.app_state.set_selected_device.side_effect = (
        lambda device: setattr(coord.app, "selected_device", device)
    )
    coord.app.current_config = BuildConfiguration(board_type="pcileech_75t484_x1")
    coord.build_orchestrator = MagicMock()
    coord.build_orchestrator.is_building.return_value = False
    coord._update_compatibility_display = MagicMock()
    return coord


@pytest.mark.asyncio
async def test_unsuitable_selection_explains_disabled_start(monkeypatch):
    monkeypatch.setattr(uc.os, "geteuid", lambda: 0)
    warn = MagicMock()
    monkeypatch.setattr(uc, "log_warning_safe", warn)
    coord = _coordinator()
    device = _device(False, ["Device lacks VFIO passthrough support"])

    await coord.handle_device_selection(device)

    start = coord.app.query_one("#start-build")
    assert start.disabled is True
    assert "Device lacks VFIO passthrough support" in start.tooltip
    assert coord.app.query_one("#device-details").disabled is False
    # Donor identity reaches logs only as a safe-helper template argument.
    warn.assert_called_once()
    assert warn.call_args.args[1] == uc.UNSUITABLE_TEMPLATE
    assert warn.call_args.kwargs["bdf"] == device.bdf
    for call in coord.app.log_notification.call_args_list:
        assert device.bdf not in str(call)
    coord.app.notify.assert_called_once()


@pytest.mark.asyncio
async def test_suitable_selection_enables_start_without_warning():
    coord = _coordinator()

    await coord.handle_device_selection(_device(True))

    start = coord.app.query_one("#start-build")
    assert start.disabled is False
    assert start.tooltip is None
    coord.app.notify.assert_not_called()


def _app(devices, current=None):
    from pcileechfwgenerator.tui.main import PCILeechTUI

    app = SimpleNamespace(
        filtered_devices=devices,
        selected_device=current,
        app_state=MagicMock(),
        ui_coordinator=MagicMock(handle_device_selection=AsyncMock()),
    )
    app._select_device_row = lambda key, skip_if_current=False, announce=True: (
        PCILeechTUI._select_device_row(app, key, skip_if_current, announce)
    )
    return app


def _highlight(bdf):
    return SimpleNamespace(bdf=bdf)


@pytest.mark.asyncio
async def test_cursor_onto_a_device_selects_it_quietly():
    from pcileechfwgenerator.tui.main import PCILeechTUI

    dev = _device(True)
    app = _app([dev])

    await PCILeechTUI.on_virtual_device_table_device_highlighted(
        app, _highlight(dev.bdf)
    )

    app.app_state.set_selected_device.assert_called_once_with(dev)
    app.ui_coordinator.handle_device_selection.assert_awaited_once_with(
        dev, announce=False
    )


@pytest.mark.asyncio
async def test_cursor_on_the_current_device_is_ignored():
    from pcileechfwgenerator.tui.main import PCILeechTUI

    dev = _device(True)
    app = _app([dev], current=dev)

    await PCILeechTUI.on_virtual_device_table_device_highlighted(
        app, _highlight(dev.bdf)
    )

    app.ui_coordinator.handle_device_selection.assert_not_awaited()


@pytest.mark.asyncio
async def test_quiet_selection_sets_tooltip_without_toast(monkeypatch):
    monkeypatch.setattr(uc.os, "geteuid", lambda: 0)
    coord = _coordinator()

    await coord.handle_device_selection(
        _device(False, ["Device lacks VFIO passthrough support"]), announce=False
    )

    assert "VFIO" in coord.app.query_one("#start-build").tooltip
    coord.app.notify.assert_not_called()
    coord.app.log_notification.assert_not_called()


def test_root_hint_only_for_privilege_sensitive_issues(monkeypatch):
    monkeypatch.setattr(uc.os, "geteuid", lambda: 1000)
    bridge = uc.unsuitable_reason(
        _device(False, ["Device is bound to pcieport driver"])
    )
    assert uc.NOT_ROOT_HINT not in bridge


@pytest.mark.asyncio
async def test_ctrl_s_cannot_start_a_build_for_an_unsuitable_device(monkeypatch):
    monkeypatch.setattr(uc.os, "geteuid", lambda: 0)
    coord = _coordinator()
    coord.app.selected_device = _device(False, ["IOMMU is not properly configured"])
    coord.build_orchestrator = MagicMock(start_build=AsyncMock())
    error = MagicMock()
    monkeypatch.setattr(uc, "log_error_safe", error)

    await coord.handle_build_start()

    coord.build_orchestrator.start_build.assert_not_awaited()
    assert error.call_args.kwargs["bdf"] == coord.app.selected_device.bdf
    assert "IOMMU is not properly configured" in error.call_args.kwargs["issues"]
    assert "IOMMU is not properly configured" in coord.app.notify.call_args.args[0]
