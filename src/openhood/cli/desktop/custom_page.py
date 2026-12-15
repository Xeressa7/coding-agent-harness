# pyright: basic
"""The customization page (Qt): skills, instruction files and hooks of the project, read-only."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QScrollArea, QVBoxLayout, QWidget

from openhood.cli import copy
from openhood.cli.desktop.customizations import Customizations
from openhood.cli.desktop.widgets import Card, make_badge, make_label
from openhood.tools.base import short


class CustomPage(QWidget):
    def __init__(self) -> None:
        super().__init__()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 16, 20, 0)
        outer.addWidget(make_label(copy.DESKTOP_CUSTOM_TITLE, "hero", wrap=False))
        outer.addWidget(make_label(copy.DESKTOP_CUSTOM_NOTE, "muted"))
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QScrollArea.Shape.NoFrame)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QWidget()
        self.column = QVBoxLayout(body)
        self.column.setContentsMargins(0, 8, 8, 16)
        self.column.setSpacing(12)
        area.setWidget(body)
        outer.addWidget(area, stretch=1)
        self.skills_card, self.instructions_card, self.hooks_card = Card(), Card(), Card()
        for card in (self.skills_card, self.instructions_card, self.hooks_card):
            self.column.addWidget(card)
        self.column.addStretch(1)

    def show_customizations(self, data: Customizations) -> None:
        self._skills(data)
        self._instructions(data)
        self._hooks(data)

    @staticmethod
    def _reset(card: Card, title: str) -> None:
        while card.box.count():
            entry = card.box.takeAt(0)
            widget = entry.widget() if entry is not None else None
            if widget is not None:
                widget.setParent(None)  # gone now, not at the next event loop turn
                widget.deleteLater()
        card.box.addWidget(make_label(title, "title", wrap=False))

    def _skills(self, data: Customizations) -> None:
        card = self.skills_card
        self._reset(card, copy.desktop_custom_count(copy.DESKTOP_CUSTOM_SKILLS, len(data.skills)))
        for skill in data.skills:
            source = copy.label_of(copy.DESKTOP_CUSTOM_SKILL_SOURCES, skill.source)
            card.box.addWidget(make_label(f"{skill.name} · {source}", ""))
            card.box.addWidget(make_label(short(skill.description, 160), "muted"))
        if not data.skills:
            card.box.addWidget(make_label(copy.DESKTOP_CUSTOM_SKILLS_NONE, "muted"))
        if data.skill_problems:
            card.box.addWidget(
                make_badge(copy.desktop_custom_problems(data.skill_problems), "warn")
            )

    def _instructions(self, data: Customizations) -> None:
        card = self.instructions_card
        self._reset(
            card,
            copy.desktop_custom_count(copy.DESKTOP_CUSTOM_INSTRUCTIONS, len(data.instructions)),
        )
        for item in data.instructions:
            kind = copy.label_of(copy.DESKTOP_CUSTOM_INSTRUCTION_KINDS, item.kind)
            card.box.addWidget(make_label(kind, ""))
            card.box.addWidget(
                make_label(copy.desktop_instruction_size(str(item.path), item.chars), "muted")
            )
        if not data.instructions:
            card.box.addWidget(make_label(copy.DESKTOP_CUSTOM_INSTRUCTIONS_NONE, "muted"))

    def _hooks(self, data: Customizations) -> None:
        card = self.hooks_card
        self._reset(card, copy.desktop_custom_count(copy.DESKTOP_CUSTOM_HOOKS, len(data.hooks)))
        for hook in data.hooks:
            event = copy.label_of(copy.DESKTOP_CUSTOM_HOOK_EVENTS, hook.event)
            card.box.addWidget(
                make_label(f"{event} · {copy.desktop_hook_matcher(hook.matcher)}", "")
            )
            card.box.addWidget(make_label(short(hook.command, 160), "muted"))
        if not data.hooks:
            card.box.addWidget(make_label(copy.DESKTOP_CUSTOM_HOOKS_NONE, "muted"))
        if data.hook_problems:
            card.box.addWidget(make_badge(copy.desktop_custom_problems(data.hook_problems), "warn"))
