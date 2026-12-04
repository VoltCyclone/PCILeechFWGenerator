"""The configuration dialog must keep every setting reachable.

User report: on a normal-sized terminal the Configuration dialog clipped the
lower settings, and neither scrolling nor Tab brought them into view. The
settings lived in an auto-height container with no overflow, so anything
past the dialog's 80% height was unreachable.
"""

from pathlib import Path

import pcileechfwgenerator.tui as tui_pkg
import pytest
from pcileechfwgenerator.tui.dialogs.configuration import ConfigurationDialog
from pcileechfwgenerator.tui.models.configuration import BuildConfiguration
from textual.app import App, ComposeResult
from textual.widgets import Button

CSS = Path(str(tui_pkg.__file__)).parent / "styles" / "main.tcss"


def _harness(dialog):
    class _Harness(App):
        CSS_PATH = str(CSS)

        def compose(self) -> ComposeResult:  # pragma: no cover - trivial
            yield Button("noop")

        async def on_mount(self) -> None:
            await self.push_screen(dialog)

    return _Harness()


@pytest.mark.asyncio
async def test_every_setting_is_reachable_by_tab_in_a_short_terminal():
    config = BuildConfiguration().to_dict()
    dialog = ConfigurationDialog("Build Configuration", config)
    app = _harness(dialog)

    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        items = dialog.query_one("#config-items")
        # The real setting list is taller than the dialog in this terminal.
        assert items.max_scroll_y > 0

        last_key = list(config)[-1]
        last = dialog.query_one(f"#config-{last_key}")
        for _ in range(len(config) + 2):
            if dialog.focused is last:
                break
            await pilot.press("tab")
            await pilot.pause()
        assert dialog.focused is last

        # Focusing the last field scrolled it into the visible region.
        assert items.scroll_y > 0
        assert items.content_region.contains_region(last.region)

        # Save stays on screen (docked), so the dialog can still be confirmed.
        save = dialog.query_one("#save-config")
        assert app.screen.region.contains_region(save.region)


@pytest.mark.asyncio
async def test_main_configuration_panel_scrolls_to_profile_controls() -> None:
    """Reach the profile controls by scrolling and tabbing in the main panel."""
    from pcileechfwgenerator.tui.main import PCILeechTUI

    class PanelHarness(App):
        CSS_PATH = str(CSS)
        compose = PCILeechTUI.compose

    app = PanelHarness()
    async with app.run_test(size=(90, 30)) as pilot:
        panel = app.query_one("#config-panel")
        configure = panel.query_one("#configure")
        save = panel.query_one("#save-profile")
        assert panel.max_scroll_y > 0

        panel.focus()
        await pilot.press("down")
        await pilot.pause()
        assert panel.scroll_y > 0

        configure.focus()
        await pilot.press("tab", "tab", "tab")
        await pilot.pause()
        assert app.focused is save
        assert panel.content_region.contains_region(save.region)
