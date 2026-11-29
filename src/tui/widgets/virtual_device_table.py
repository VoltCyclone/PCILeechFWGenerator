"""
Virtual Device Table Widget

This module provides a virtualized data table implementation for handling large device lists
with optimal performance by only rendering visible rows.
"""

from typing import List

from textual.binding import Binding
from textual.message import Message
from textual.widgets import DataTable

from ..models.device import PCIDevice


class VirtualDeviceTable(DataTable):
    """
    A virtualized data table that efficiently handles large device lists
    by only rendering the visible portion of the table.

    This implementation significantly improves performance when dealing with
    hundreds or thousands of devices by limiting the number of rendered rows
    to only those that are currently visible in the viewport.
    """

    BINDINGS = [
        Binding("up", "cursor_up", "Up", show=False),
        Binding("down", "cursor_down", "Down", show=False),
        Binding("home", "cursor_home", "Home", show=False),
        Binding("end", "cursor_end", "End", show=False),
        Binding("pageup", "cursor_page_up", "Page Up", show=False),
        Binding("pagedown", "cursor_page_down", "Page Down", show=False),
    ]

    class DeviceHighlighted(Message):
        """The user moved the cursor onto a device row.

        Unlike DataTable.RowHighlighted this is never sent by a re-render,
        which clears the table and puts the cursor back on row 0.
        """

        def __init__(self, table: "VirtualDeviceTable", bdf: str) -> None:
            super().__init__()
            self.table = table
            self.bdf = bdf

    def __init__(self, *args, **kwargs):
        """Initialize the virtual device table."""
        super().__init__(*args, **kwargs)
        # Rows are devices. The default "cell" cursor makes Enter post
        # CellSelected, which the app never handled, so Enter did nothing.
        self.cursor_type = "row"
        self.virtual_rows = []  # All device rows
        self.visible_start = 0  # Start index of visible rows
        self.visible_count = 50  # Only render 50 rows at a time

        # Add DataTable columns if needed
        if not self.columns:
            self.add_columns("Status", "BDF", "Device", "Indicators", "Driver", "IOMMU")

    def set_data(self, devices: List[PCIDevice]) -> None:
        """
        Set the device data and render only the visible rows.

        Args:
            devices: List of PCIDevice objects to display
        """
        self.virtual_rows = devices
        self._render_visible_rows()

    def _render_visible_rows(self) -> None:
        """
        Render only the rows that are currently visible in the viewport.
        This is the key optimization for handling large device lists.
        """
        self.clear()

        if not self.virtual_rows:
            try:
                self.add_row(
                    "ℹ️",
                    "—",
                    "No PCIe devices found — verify Linux + lspci access",
                    "—",
                    "—",
                    "—",
                    key="__empty_state__",
                )
            except Exception:
                # Empty-state row is decorative; a missing widget should
                # not break the rest of the redraw.
                pass
            return

        end = min(self.visible_start + self.visible_count, len(self.virtual_rows))

        for i in range(self.visible_start, end):
            device = self.virtual_rows[i]
            self._add_device_row(device)

    def _add_device_row(self, device: PCIDevice) -> None:
        """
        Add a single device row to the table.

        Args:
            device: PCIDevice object to add as a row
        """
        try:
            # Extract device information for the row with safe fallbacks
            status_indicator = getattr(device, "status_indicator", "❓")
            if not status_indicator:
                status_indicator = (
                    "✅" if getattr(device, "is_suitable", False) else "❌"
                )

            # Format score with two decimal places safely
            try:
                score = float(getattr(device, "suitability_score", 0.0))
                score_text = f"Score: {score:.2f}"
            except (TypeError, ValueError):
                score_text = "Score: 0.00"

            # Get other attributes with fallbacks
            vendor_name = getattr(device, "vendor_name", "Unknown")
            device_name = getattr(device, "device_name", "Unknown")
            driver = getattr(device, "driver", None) or "None"
            iommu_group = getattr(device, "iommu_group", None) or "N/A"
            bdf = getattr(device, "bdf", "0000:00:00.0")

            # Add row with device information
            self.add_row(
                status_indicator,
                bdf,
                f"{vendor_name} {device_name}",
                score_text,
                driver,
                str(iommu_group),  # Ensure string conversion
                key=bdf,
            )
        except Exception as e:
            # Fallback for any unexpected errors
            print(f"Error adding device row: {e}")
            self.add_row(
                "❌",
                getattr(device, "bdf", "Unknown"),
                "Error displaying device",
                "N/A",
                "N/A",
                "N/A",
                key=getattr(device, "bdf", f"error_{id(device)}"),
            )

    def _announce_cursor(self) -> None:
        """Tell the app which device the user's cursor is on."""
        try:
            row_key = self.coordinate_to_cell_key(self.cursor_coordinate).row_key
        except Exception:
            # Empty table or cursor outside the rows: nothing to announce.
            return
        bdf = str(getattr(row_key, "value", row_key))
        if bdf and bdf != "__empty_state__":
            self.post_message(self.DeviceHighlighted(self, bdf))

    async def _on_click(self, event) -> None:
        """A click moves the cursor without selecting unless the row was
        already highlighted; follow it like a cursor key so one click on a
        donor is enough (a second click still posts RowSelected)."""
        before = self.cursor_coordinate
        await super()._on_click(event)
        if self.cursor_coordinate != before:
            self._announce_cursor()

    def action_cursor_down(self) -> None:
        """Handle down arrow key to navigate down and load more rows if needed."""
        super().action_cursor_down()
        self._check_viewport_change()
        self._announce_cursor()

    def action_cursor_up(self) -> None:
        """Handle up arrow key to navigate up and load previous rows if needed."""
        super().action_cursor_up()
        self._check_viewport_change()
        self._announce_cursor()

    def action_cursor_page_down(self) -> None:
        """Handle page down key to navigate down a page and load more rows if needed."""
        super().action_cursor_page_down()
        # After paging down, we definitely need to update the viewport
        self._update_viewport(self.cursor_row - self.visible_count // 4)
        self._announce_cursor()

    def action_cursor_page_up(self) -> None:
        """Handle page up key to navigate up a page and load previous rows if needed."""
        super().action_cursor_page_up()
        # After paging up, we definitely need to update the viewport
        self._update_viewport(self.cursor_row - self.visible_count // 4)
        self._announce_cursor()

    def action_cursor_home(self) -> None:
        """Handle home key to navigate to the first row."""
        super().action_cursor_home()
        self._update_viewport(0)
        self._announce_cursor()

    def action_cursor_end(self) -> None:
        """Handle end key to navigate to the last row."""
        super().action_cursor_end()
        self._update_viewport(len(self.virtual_rows) - self.visible_count)
        self._announce_cursor()

    def _check_viewport_change(self) -> None:
        """Check if cursor is close to viewport edge and update if necessary."""
        # Safely access cursor_row, which might not exist in some versions of Textual
        cursor_row = getattr(self, "cursor_row", None)
        if cursor_row is None:
            return

        # If cursor is close to the top or bottom edge of the visible rows,
        # update the viewport to show more rows in that direction
        buffer_zone = self.visible_count // 4

        if cursor_row < self.visible_start + buffer_zone:
            # Cursor is close to top edge, move viewport up
            new_start = max(0, cursor_row - buffer_zone)
            self._update_viewport(new_start)
        elif cursor_row >= self.visible_start + self.visible_count - buffer_zone:
            # Cursor is close to bottom edge, move viewport down
            new_start = min(
                len(self.virtual_rows) - self.visible_count,
                cursor_row - self.visible_count + buffer_zone,
            )
            self._update_viewport(new_start)

    def _update_viewport(self, new_start: int) -> None:
        """
        Update the viewport to show rows starting from new_start.

        Cursor restoration is keyed on the *absolute index* of the selected
        device into ``virtual_rows`` (not the on-screen row index, which
        becomes stale after the shift). DataTable.rows is an OrderedDict
        keyed by RowKey, so iterating it like a sequence and subscripting
        row[0] is the bug we replaced.

        Args:
            new_start: New starting index for visible rows
        """
        max_start = max(0, len(self.virtual_rows) - self.visible_count)
        new_start = max(0, min(max_start, new_start))

        if new_start == self.visible_start:
            return

        cursor_row = getattr(self, "cursor_row", None)
        absolute_index: int | None = None
        if cursor_row is not None and 0 <= cursor_row < self.visible_count:
            candidate = self.visible_start + cursor_row
            if 0 <= candidate < len(self.virtual_rows):
                absolute_index = candidate

        self.visible_start = new_start
        self._render_visible_rows()

        if absolute_index is None:
            return

        on_screen = absolute_index - self.visible_start
        if (
            0
            <= on_screen
            < min(self.visible_count, len(self.virtual_rows) - self.visible_start)
        ):
            target = on_screen
        else:
            # Selected device scrolled out of the new viewport.
            target = 0

        try:
            self.move_cursor(row=target)
        except Exception:
            # Older Textual versions may not expose move_cursor — fall back
            # to direct assignment, which is allowed at the Reactive level.
            try:
                self.cursor_row = target
            except Exception:
                # Cursor restoration is best-effort; if the Textual version
                # rejects both APIs, the redraw still completes correctly.
                pass
