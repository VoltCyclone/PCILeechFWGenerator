import json
from typing import Any, Dict

from textual.app import ComposeResult
from textual.containers import Container, Horizontal, VerticalScroll
from textual.widgets import Button, Checkbox, Input, Select, Static

from ..core.build_contract import UNSUPPORTED_SETTINGS
from ..models.configuration import DEFAULT_BOARD_TYPE, get_board_choices
from .base import BaseDialog

# Field names whose values are dict/list (rendered as JSON in an Input).
# Kept as a constant so a regression in BuildConfiguration's schema is loud.
JSON_FIELDS = ("custom_parameters", "feature_flags", "compatibility_overrides")


# Field rendered as a board picker (product names) instead of free text.
BOARD_FIELD = "board_type"


def _widget_id(key: str) -> str:
    return f"config-{key}"


def board_select_options(current: Any) -> list[tuple[str, str]]:
    """Picker options as ``(label, board_name)``, labelled by product name.

    A saved board that discovery no longer offers stays selectable so opening
    the dialog never silently changes it.
    """
    options = [(f"{display} ({name})", name) for name, display in get_board_choices()]
    known = {name for _, name in options}
    if (
        isinstance(current, str)
        and current
        and current != DEFAULT_BOARD_TYPE
        and current not in known
    ):
        options.append((current, current))
    return options


class ConfigurationDialog(BaseDialog[dict | None]):
    """Modal dialog to edit a BuildConfiguration dict.

    Bool fields render as a Checkbox; dict/list fields render as JSON in an
    Input and parse with json.loads on save; int/float fields parse with
    their constructor and surface errors via ``app.log_notification`` (T7
    rename) instead of silently corrupting the value.
    """

    def __init__(self, title: str, config: Dict[str, Any]):
        super().__init__()
        self.title = title
        self.config = dict(config)

    def compose(self) -> ComposeResult:
        with Container(id="config-dialog"):
            yield Static(self.title, classes="dialog-title")

            # Scrolls so every setting stays reachable (mouse wheel, and Tab
            # scrolls the focused field into view) when the list is taller
            # than the dialog.
            with VerticalScroll(id="config-items"):
                for key, value in self.config.items():
                    label = key
                    if key in UNSUPPORTED_SETTINGS:
                        label += (
                            " (override unavailable; "
                            f"keep {UNSUPPORTED_SETTINGS[key]!r})"
                        )
                    yield Static(label)
                    if key == BOARD_FIELD:
                        options = board_select_options(value)
                        selectable = {board for _, board in options}
                        kwargs: Dict[str, Any] = {}
                        if value in selectable:
                            kwargs["value"] = value
                        yield Select(
                            options,
                            prompt="Select a board",
                            id=_widget_id(key),
                            **kwargs,
                        )
                    elif isinstance(value, bool):
                        yield Checkbox(value=value, id=_widget_id(key))
                    elif key in JSON_FIELDS or isinstance(value, (dict, list)):
                        yield Input(
                            value=json.dumps(value),
                            id=_widget_id(key),
                        )
                    else:
                        yield Input(
                            value="" if value is None else str(value),
                            id=_widget_id(key),
                        )

            with Horizontal(classes="dialog-buttons"):
                yield Button("Cancel", id="cancel-config", variant="default")
                yield Button("Save", id="save-config", variant="primary")

    def _notify_error(self, message: str) -> None:
        try:
            self.app.log_notification(message, severity="error")
        except Exception:
            # Best-effort UI notification — never raise from this path.
            pass

    def _coerce(self, key: str, original: Any, raw: Any) -> Any:
        """Coerce a raw widget value back to the original field type.

        Raises ValueError on parse failure; the caller surfaces it.
        """
        if key == BOARD_FIELD:
            # A blank Select yields a non-string sentinel: keep "no board".
            return raw if isinstance(raw, str) and raw else DEFAULT_BOARD_TYPE
        if isinstance(original, bool):
            return bool(raw)
        if key in JSON_FIELDS or isinstance(original, (dict, list)):
            try:
                return json.loads(raw) if isinstance(raw, str) else raw
            except json.JSONDecodeError as exc:
                raise ValueError(f"{key}: invalid JSON ({exc.msg})") from exc
        if isinstance(original, int) and not isinstance(original, bool):
            try:
                return int(raw)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{key}: expected an integer") from exc
        if isinstance(original, float):
            try:
                return float(raw)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{key}: expected a number") from exc
        if original is None and raw == "":
            return None
        return raw

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        button_id = event.button.id
        if button_id == "cancel-config":
            self.dismiss(None)
            return
        if button_id != "save-config":
            return

        new_conf: Dict[str, Any] = {}
        for key, original in self.config.items():
            try:
                widget = self.query_one(f"#{_widget_id(key)}")
            except Exception:
                # Widget missing (shouldn't happen) — keep original value
                new_conf[key] = original
                continue
            raw = widget.value
            try:
                new_conf[key] = self._coerce(key, original, raw)
            except ValueError as exc:
                self._notify_error(str(exc))
                return  # leave dialog open so user can fix it

        self.dismiss(new_conf)
