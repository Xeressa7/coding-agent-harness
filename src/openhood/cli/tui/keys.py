"""Key bindings, the personal keymap file and the shortcut texts."""

import json
from pathlib import Path
from typing import cast

from textual import events, on
from textual.binding import Binding

from openhood.cli import copy
from openhood.cli.compose import ComposeInput
from openhood.cli.tui.base import AppBase
from openhood.cli.tui.pickers import InfoScreen
from openhood.core.config import OPENHOOD_HOME

KEYMAP_FILE = OPENHOOD_HOME / "keybindings.json"


def load_keymap(path: Path = KEYMAP_FILE) -> dict[str, str]:
    """Personal shortcuts: {"panel": "f2", "quit": "ctrl+q,ctrl+d"}; a broken file is ignored.

    Keys are HarnessApp.BINDINGS ids; values are Textual key names (comma: several).
    """
    try:
        data: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    items = cast(dict[object, object], data).items()
    return {str(k): v for k, v in items if isinstance(v, str) and v.strip()}


class KeysMixin(AppBase):
    """Shortcut names and the `?` window."""

    BINDINGS = [
        Binding("ctrl+q", "quit", copy.BIND_QUIT, priority=True, id="quit"),
        Binding("escape", "stop", copy.BIND_STOP, priority=True, id="stop"),
        Binding("ctrl+c", "interrupt", copy.BIND_INTERRUPT, priority=True, id="interrupt"),
        Binding("ctrl+b", "cycle_panel", copy.BIND_PANEL, priority=True, id="panel"),
        Binding("ctrl+end", "latest", copy.BIND_LATEST, priority=True, id="latest"),
        Binding("pageup", "page_up", show=False, priority=True, id="page_up"),
        Binding("pagedown", "page_down", show=False, priority=True, id="page_down"),
        Binding("ctrl+t", "toggle_theme", copy.BIND_THEME, priority=True, id="theme"),
        Binding(
            "shift+tab",
            "cycle_permissions",
            copy.BIND_PERMISSIONS,
            priority=True,
            id="permissions",
        ),
        Binding("ctrl+o", "toggle_output", copy.BIND_OUTPUT, id="output"),
        Binding("ctrl+r", "history_search", copy.BIND_HISTORY, id="history"),
        Binding("ctrl+g", "external_edit", copy.BIND_EDITOR, id="editor"),
    ]

    def key_label(self, binding_id: str, default: str) -> str:
        """A shortcut's name as shown to the user; keybindings.json changes are reflected."""
        chosen = self._keymap.get(binding_id, default).split(",")[0].strip()
        names = {"escape": "Esc", "pageup": "PgUp", "pagedown": "PgDn", "ctrl+end": "Ctrl+End"}
        return names.get(chosen) or "+".join(p.capitalize() for p in chosen.split("+"))

    def keys_hint(self) -> str:
        """Short hint at the right of the footer; everything else is in the `?` window."""
        return copy.FOOTER_HINT

    def shortcuts_text(self) -> str:
        """The `?` window: every key, with the user's own bindings in place of the defaults."""
        k = self.key_label
        t = copy.SHORTCUT_TEXT
        rows = [
            (copy.SHORTCUTS_MESSAGE, ""),
            ("Enter", t["send"]),
            ("Ctrl+J · Shift+Enter", t["newline"]),
            ("↑ · ↓", t["recall"]),
            (k("history", "ctrl+r"), t["history"]),
            (k("editor", "ctrl+g"), t["editor"]),
            ("/", t["slash"]),
            ("@", t["mention"]),
            ("Ctrl+V", t["paste"]),
            ("Ctrl+Z", t["undo"]),
            (copy.SHORTCUTS_SCREEN, ""),
            (k("stop", "escape"), t["stop"]),
            (k("interrupt", "ctrl+c"), t["interrupt"]),
            (k("output", "ctrl+o"), t["output"]),
            (k("permissions", "shift+tab"), t["permissions"]),
            (k("panel", "ctrl+b"), t["panel"]),
            (k("theme", "ctrl+t"), t["theme"]),
            ("PgUp · PgDn", t["scroll"]),
            (k("latest", "ctrl+end"), t["latest"]),
            (k("quit", "ctrl+q"), t["quit"]),
            ("?", t["help"]),
            (copy.SHORTCUTS_COMMANDS, ""),
            ("/inspect", t["inspect"]),
            ("/help", t["commands"]),
        ]
        lines: list[str] = []
        for key, what in rows:
            if what:
                lines.append(f"- `{key}` — {what}")
            else:
                lines += ["", f"**{key}**", ""] if lines else [f"**{key}**", ""]
        return "\n".join(lines)

    @on(ComposeInput.ShowShortcuts)
    @on(events.Click, "#keys")
    async def action_shortcuts(self) -> None:
        if self.screen is self.screen_stack[0] and self.permission_block is None:
            await self.push_screen(InfoScreen(copy.SHORTCUTS_TITLE, self.shortcuts_text()))
