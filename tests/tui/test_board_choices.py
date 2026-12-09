"""RAM-65: the TUI board list comes from board discovery, like the CLI."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from pcileechfwgenerator.file_management import board_discovery
from pcileechfwgenerator.file_management.board_discovery import BoardDiscovery
from pcileechfwgenerator.tui.dialogs import configuration as dialog_mod
from pcileechfwgenerator.tui.dialogs.configuration import (
    ConfigurationDialog,
    board_select_options,
)
from pcileechfwgenerator.tui.models import configuration as cfg_mod
from pcileechfwgenerator.tui.models.configuration import (
    BuildConfiguration,
    get_board_choices,
    get_valid_board_types,
)

PREVIOUSLY_MISSING = (
    "pcileech_enigma_x1",
    "pcileech_squirrel",
    "pcileech_pciescreamer_xc7a35",
)


@pytest.fixture(autouse=True)
def _reset_board_cache():
    cfg_mod._board_choices_cache = None
    yield
    cfg_mod._board_choices_cache = None


def _fake_discovery(monkeypatch, names):
    boards = {n: dict(BoardDiscovery.BOARD_CONFIGS[n]) for n in names}
    monkeypatch.setattr(board_discovery, "discover_all_boards", lambda *a: boards)


def test_tui_offers_every_discovered_board(monkeypatch):
    names = list(BoardDiscovery.BOARD_CONFIGS)
    _fake_discovery(monkeypatch, names)
    valid = get_valid_board_types()
    assert set(valid) == set(names) | {"default"}
    for board in PREVIOUSLY_MISSING:
        BuildConfiguration(board_type=board)  # must not raise


def test_tui_list_follows_discovery_not_a_static_table(monkeypatch):
    _fake_discovery(monkeypatch, ["pcileech_squirrel"])
    assert get_valid_board_types() == ["pcileech_squirrel", "default"]
    with pytest.raises(ValueError, match="Invalid board type"):
        BuildConfiguration(board_type="pcileech_gbox")


def test_discovery_failure_falls_back_to_builtin_table(monkeypatch):
    def boom(*_a):
        raise RuntimeError("Missing voltcyclone-fpga submodule")

    monkeypatch.setattr(board_discovery, "discover_all_boards", boom)
    valid = get_valid_board_types()
    assert set(valid) == set(BoardDiscovery.BOARD_CONFIGS) | {"default"}
    BuildConfiguration(board_type="pcileech_enigma_x1")


def test_picker_shows_product_names(monkeypatch):
    _fake_discovery(monkeypatch, ["pcileech_squirrel", "pcileech_75t484_x1"])
    choices = dict(get_board_choices())
    assert choices["pcileech_squirrel"] == "CaptainDMA Squirrel"
    labels = {board: label for label, board in board_select_options("default")}
    assert labels["pcileech_squirrel"].startswith("CaptainDMA Squirrel")
    assert "default" not in labels


def test_picker_keeps_unknown_saved_board_selectable(monkeypatch):
    _fake_discovery(monkeypatch, ["pcileech_squirrel"])
    boards = [b for _, b in board_select_options("pcileech_gbox")]
    assert boards == ["pcileech_squirrel", "pcileech_gbox"]


def test_tui_and_cli_offer_the_same_boards(monkeypatch):
    from pcileechfwgenerator.device_clone import board_config

    names = list(BoardDiscovery.BOARD_CONFIGS)
    _fake_discovery(monkeypatch, names)
    monkeypatch.setattr(
        board_config,
        "discover_all_boards",
        lambda *a: {n: {} for n in names},
    )
    monkeypatch.setattr(board_config, "_board_cache", None)
    monkeypatch.setattr(board_config, "_cache_repo_root", None)
    cli = set(board_config.list_supported_boards())
    tui = {b for b, _ in get_board_choices()}
    assert cli == tui


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw, expected",
    [("pcileech_squirrel", "pcileech_squirrel"), (object(), "default")],
)
async def test_board_select_saves_value_or_default(monkeypatch, raw, expected):
    holder = {"app": MagicMock()}
    monkeypatch.setattr(
        ConfigurationDialog, "app", property(lambda self: holder["app"])
    )
    d = ConfigurationDialog.__new__(ConfigurationDialog)
    object.__setattr__(d, "config", {dialog_mod.BOARD_FIELD: "default"})
    d.dismiss = MagicMock()
    d.query_one = MagicMock(return_value=SimpleNamespace(value=raw))
    await d.on_button_pressed(SimpleNamespace(button=SimpleNamespace(id="save-config")))
    assert d.dismiss.call_args[0][0][dialog_mod.BOARD_FIELD] == expected
