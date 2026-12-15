# pyright: basic
"""The settings page (Qt): model, thinking level, permissions, layers, connections.

It draws a `SettingsData` and reports what the user chose through callbacks; the window applies
the change to the session. Nothing here touches a session or a key."""

from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from openhood.cli import copy
from openhood.cli import glyphs as g
from openhood.cli.desktop.settings import Option, SettingsData
from openhood.cli.desktop.widgets import Card, ChipRow, make_button, make_label
from openhood.cli.layer_menu import GROUPS


class SettingsPage(QWidget):
    def __init__(
        self,
        on_model: Callable[[str], None],
        on_effort: Callable[[str], None],
        on_layers: Callable[[frozenset[str]], None],
        on_theme: Callable[[str], None],
    ) -> None:
        super().__init__()
        self._on_model, self._on_effort, self._on_layers = on_model, on_effort, on_layers
        self._on_theme = on_theme
        self._boxes: dict[str, QCheckBox] = {}
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 16, 20, 0)
        outer.addWidget(make_label(copy.DESKTOP_SETTINGS_TITLE, "hero", wrap=False))
        self.scope = make_label(copy.DESKTOP_SETTINGS_SCOPE, "muted")
        outer.addWidget(self.scope)
        self.message = make_label("", "muted")
        outer.addWidget(self.message)

        self.categories = ChipRow(self._show_category)
        outer.addWidget(self.categories)
        self._cards: dict[str, list[QWidget]] = {}
        self.area = QScrollArea()
        self.area.setWidgetResizable(True)
        self.area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.body = QWidget()
        self.column = QVBoxLayout(self.body)
        self.column.setContentsMargins(0, 8, 8, 16)
        self.column.setSpacing(12)
        self.area.setWidget(self.body)
        outer.addWidget(self.area, stretch=1)

        self._category = "model"
        self.model = self._picker(copy.DESKTOP_SETTINGS_MODEL, self._apply_model)
        self.effort = self._picker(copy.DESKTOP_SETTINGS_EFFORT, self._apply_effort)
        self.model_note, self.effort_note = self.model[3], self.effort[3]

        self._category = "look"
        self.theme = self._picker(copy.DESKTOP_SETTINGS_THEME, self._apply_theme)
        self.theme[3].setText(copy.DESKTOP_SETTINGS_THEME_NOTE)

        self._category = "permission"
        card = Card()
        self._cards["permission"] = [card]
        card.box.addWidget(make_label(copy.DESKTOP_SETTINGS_PERMISSION, "title", wrap=False))
        card.box.addWidget(make_label(copy.DESKTOP_SETTINGS_PERMISSION_TEXT, "muted"))
        self.column.addWidget(card)

        self._category = "layers"
        self.layers_card = Card()
        self._cards["layers"] = [self.layers_card]
        self.layers_card.box.addWidget(
            make_label(copy.DESKTOP_SETTINGS_LAYERS, "title", wrap=False)
        )
        self.layers_card.box.addWidget(
            make_label(f"{copy.DESKTOP_SETTINGS_LAYERS_NOTE}  {copy.LAYERS_LEGEND}", "muted")
        )
        self.layers_box = QVBoxLayout()
        self.layers_box.setSpacing(2)
        self.layers_card.box.addLayout(self.layers_box)
        self.layers_status = make_label("", "muted")
        self.layers_apply = make_button(copy.DESKTOP_SETTINGS_APPLY, "primary", self._apply_layers)
        row = QHBoxLayout()
        row.addWidget(self.layers_apply)
        row.addWidget(self.layers_status, stretch=1)
        self.layers_card.box.addLayout(row)
        self.column.addWidget(self.layers_card)

        self.connections_card = Card()
        self._cards["connections"] = [self.connections_card]
        self.connections_card.box.addWidget(
            make_label(copy.DESKTOP_SETTINGS_CONNECTIONS, "title", wrap=False)
        )
        self.connections_card.box.addWidget(
            make_label(copy.DESKTOP_SETTINGS_CONNECTIONS_NOTE, "muted")
        )
        self.connections_list = QVBoxLayout()
        self.connections_card.box.addLayout(self.connections_list)
        self.column.addWidget(self.connections_card)
        self.column.addStretch(1)
        self._enabled = True
        self.categories.set_options(list(copy.DESKTOP_SETTINGS_CATEGORIES.items()), "model")
        self._show_category("model")

    def _picker(self, title: str, apply: Callable[[], None]):
        card = Card()
        card.box.addWidget(make_label(title, "title", wrap=False))
        combo = QComboBox()
        combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        combo.setMinimumContentsLength(30)
        button = make_button(copy.DESKTOP_SETTINGS_APPLY, "primary", apply)
        row = QHBoxLayout()
        row.addWidget(combo, stretch=1)
        row.addWidget(button)
        card.box.addLayout(row)
        note = make_label("", "muted")
        card.box.addWidget(note)
        self.column.addWidget(card)
        self._cards.setdefault(self._category, []).append(card)
        return combo, button, card, note

    def _show_category(self, value: str) -> None:
        """One category at a time: the list of cards would otherwise be one long scroll."""
        for category, cards in self._cards.items():
            for card in cards:
                card.setVisible(category == value)

    # ------------------------------------------------------------------ drawing

    def show_data(self, data: SettingsData, *, busy: bool) -> None:
        """`busy`: a task is running in the session, so nothing can be changed now."""
        self._enabled = not busy
        self.message.setText(copy.DESKTOP_SETTINGS_BUSY if busy else "")
        self.message.setVisible(busy)
        self._fill(self.model, data.models, data.models_note, data.model)
        self._fill(self.effort, data.efforts, data.efforts_note, "")
        self._fill_layers(data)
        self._fill_connections(data)
        self.layers_apply.setEnabled(not busy)

    def show_themes(self, options: list[Option]) -> None:
        """The themes to pick from. Changing one applies at once, so the button is not locked
        while a task runs."""
        combo = self.theme[0]
        combo.clear()
        for option in options:
            combo.addItem(option.label, option.value)
        at = next((i for i, o in enumerate(options) if o.current), 0)
        if options:
            combo.setCurrentIndex(at)

    def show_loading(self) -> None:
        self.message.setText(copy.DESKTOP_SETTINGS_LOADING)
        self.message.setVisible(True)

    def _fill(self, picker, options: list[Option], note: str, current: str) -> None:
        combo, button, _card, label = picker
        combo.clear()
        for option in options:
            combo.addItem(option.label, option.value)
        at = next((i for i, o in enumerate(options) if o.current), 0)
        if options:
            combo.setCurrentIndex(at)
        combo.setEnabled(bool(options) and self._enabled)
        button.setEnabled(bool(options) and self._enabled)
        label.setText(note or current)
        label.setVisible(bool(label.text()))

    def _fill_layers(self, data: SettingsData) -> None:
        _clear(self.layers_box)
        self._boxes.clear()
        if data.layers is None:
            return
        rows = {row.name: row for row in data.layers.rows}
        for key, names in GROUPS:
            self.layers_box.addWidget(
                make_label(copy.label_of(copy.LAYER_GROUPS, key), "section", wrap=False)
            )
            for name in names:
                row = rows[name]
                mark = f"  {g.CHANGED}" if row.differs else ""
                box = QCheckBox(f"{row.title}{mark}")
                box.setChecked(row.on)
                box.setEnabled(self._enabled)
                box.setToolTip(row.long or row.detail)
                self._boxes[name] = box
                self.layers_box.addWidget(box)
                self.layers_box.addWidget(make_label(row.detail, "muted"))

    def _fill_connections(self, data: SettingsData) -> None:
        _clear(self.connections_list)
        for item in data.connections:
            state = copy.DESKTOP_CONNECTED if item.ready else copy.DESKTOP_NOT_CONNECTED
            mark = g.OK if item.ready else g.OFF
            self.connections_list.addWidget(
                make_label(f"{mark} {item.name} · {item.label} · {state}", "", wrap=False)
            )

    def set_layers_status(self, text: str) -> None:
        self.layers_status.setText(text)

    def set_model_status(self, text: str) -> None:
        self.model_note.setText(text)
        self.model_note.setVisible(bool(text))

    def set_effort_status(self, text: str) -> None:
        self.effort_note.setText(text)
        self.effort_note.setVisible(bool(text))

    # ------------------------------------------------------------------ buttons

    def chosen_layers(self) -> frozenset[str]:
        return frozenset(name for name, box in self._boxes.items() if box.isChecked())

    def _apply_model(self) -> None:
        if (value := self.model[0].currentData()) is not None:
            self._on_model(str(value))

    def _apply_effort(self) -> None:
        if (value := self.effort[0].currentData()) is not None:
            self._on_effort(str(value))

    def _apply_theme(self) -> None:
        if (value := self.theme[0].currentData()) is not None:
            self._on_theme(str(value))

    def _apply_layers(self) -> None:
        self._on_layers(self.chosen_layers())


def _clear(layout: QVBoxLayout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget() if item is not None else None
        if widget is not None:
            widget.setParent(None)  # gone now, not at the next event loop turn
            widget.deleteLater()
