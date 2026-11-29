"""Only the user's cursor moves may change the selected device.

A re-render (rescan, filter, scroll) clears the table and puts the cursor on
row 0. If that selected a device, Start Build could target the wrong BDF.
"""

import pytest
from pcileechfwgenerator.tui.models.device import PCIDevice
from pcileechfwgenerator.tui.widgets.virtual_device_table import VirtualDeviceTable
from textual.app import App, ComposeResult


def _devices():
    return [
        PCIDevice(
            bdf=f"0000:0{i}:00.0",
            vendor_id="8086",
            device_id="1533",
            vendor_name="Intel",
            device_name=f"NIC {i}",
            device_class="0200",
            subsystem_vendor="",
            subsystem_device="",
            driver=None,
            iommu_group=str(i),
            power_state="D0",
            link_speed="2.5 GT/s",
            bars=[],
            suitability_score=1.0,
            compatibility_issues=[],
        )
        for i in range(3)
    ]


class _Harness(App):
    def __init__(self):
        super().__init__()
        self.seen = []

    def compose(self) -> ComposeResult:
        yield VirtualDeviceTable(id="device-table")

    def on_virtual_device_table_device_highlighted(self, event):
        self.seen.append(event.bdf)


@pytest.mark.asyncio
async def test_rerender_sends_nothing_and_cursor_moves_announce_the_row():
    app = _Harness()
    async with app.run_test() as pilot:
        table = app.query_one(VirtualDeviceTable)
        table.focus()
        table.set_data(_devices())
        await pilot.pause()
        table.set_data(_devices())  # re-render: cursor back on row 0
        await pilot.pause()
        assert app.seen == []

        await pilot.press("down")
        await pilot.pause()
        assert app.seen == ["0000:01:00.0"]


class _SelectHarness(_Harness):
    def __init__(self):
        super().__init__()
        self.selected = []

    def on_data_table_row_selected(self, event):
        self.selected.append(str(event.row_key.value))


@pytest.mark.asyncio
async def test_enter_posts_row_selected_and_one_click_picks_the_row():
    # The default "cell" cursor posted CellSelected, so the app's RowSelected
    # handler never ran and Enter never armed a donor.
    app = _SelectHarness()
    async with app.run_test() as pilot:
        table = app.query_one(VirtualDeviceTable)
        table.focus()
        table.set_data(_devices())
        await pilot.pause()

        await pilot.press("enter")
        await pilot.pause()
        assert app.selected == ["0000:00:00.0"]

        # Header is line 0, so line 3 is the third device row.
        await pilot.click(VirtualDeviceTable, offset=(4, 3))
        await pilot.pause()
        assert app.seen[-1] == "0000:02:00.0"
