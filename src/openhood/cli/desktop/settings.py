"""What the settings page shows and changes for one session (pure; no Qt).

Every change goes through the same `ChatSession` commands the terminal chat uses (`/model`,
`/effort`, `/anatomy`), so the rules, the saved settings and the texts are the same in both.
Nothing here reads or shows a key: a provider is only "connected" or not.
"""

from dataclasses import dataclass, field
from pathlib import Path

from openhood.cli import copy
from openhood.cli.commands import ChatSession, Choice
from openhood.cli.layer_menu import LayerMenu, build_menu
from openhood.cli.themes import available
from openhood.core.config import DEFAULT_SETTINGS_PATH, load_settings, save_settings
from openhood.llm.providers import PROVIDERS, readiness

DEFAULT_THEME = "violet"  # the desktop's own look until the user picks another
MAX_MODELS = 400  # a provider can list hundreds; the list stays usable


@dataclass(frozen=True)
class Option:
    value: str
    label: str
    current: bool = False


@dataclass(frozen=True)
class Connection:
    name: str
    label: str
    ready: bool


@dataclass
class SettingsData:
    model: str = ""  # the current `provider · model · effort` label
    models: list[Option] = field(default_factory=lambda: [])
    models_note: str = ""  # why there is no list
    efforts: list[Option] = field(default_factory=lambda: [])
    efforts_note: str = ""  # why there is no list (the model has no levels)
    layers: LayerMenu | None = None
    connections: list[Connection] = field(default_factory=lambda: [])


def _options(choices: tuple[Choice, ...]) -> list[Option]:
    return [
        Option(c.value, f"{c.group} · {c.label}" if c.group else c.label, c.current)
        for c in choices
        if c.enabled and c.kind is None
    ][:MAX_MODELS]


def plain(text: str) -> str:
    """A command's answer as one plain line (the chat shows it with markdown)."""
    return text.replace("`", "").strip()


async def load(session: ChatSession) -> SettingsData:
    """Reads the current choices. Listing models can reach the network; a failure becomes a note."""
    data = SettingsData(model=plain(session.label), layers=build_menu(session.anatomy))
    data.connections = [Connection(p.name, p.label, readiness(p)[0]) for p in PROVIDERS.values()]
    try:
        reply = await session.run("/model")
    except Exception as exc:  # a settings page must open even when a list does not load
        data.models_note = copy.error_text(exc)
    else:
        if reply.picker is not None:
            data.models = _options(reply.picker.choices)
        data.models_note = "" if data.models else plain(reply.text)
    try:
        reply = await session.run("/effort")
    except Exception as exc:
        data.efforts_note = copy.error_text(exc)
    else:
        if reply.picker is not None:
            data.efforts = _options(reply.picker.choices)
        data.efforts_note = "" if data.efforts else plain(reply.text)
    return data


async def set_model(session: ChatSession, value: str) -> str:
    return plain((await session.run(f"/model {value}")).text)


async def set_effort(session: ChatSession, value: str) -> str:
    return plain((await session.run(f"/effort {value}")).text)


def set_layers(session: ChatSession, on: frozenset[str]) -> str:
    return plain(session.apply_layers(on).text) or copy.DESKTOP_SETTINGS_NO_CHANGE


def theme_options(current: str) -> list[Option]:
    """Every theme the desktop can wear (the built-in ones and the user's `theme.toml`)."""
    return [
        Option(name, copy.label_of(copy.THEME_LABELS, name), name == current)
        for name in available()
    ]


def saved_theme(path: Path | None = None) -> str:
    """The desktop's saved theme; the default when none is saved or it no longer exists."""
    name = load_settings(path or DEFAULT_SETTINGS_PATH).desktop_theme
    return name if name in available() else DEFAULT_THEME


def save_theme(name: str, path: Path | None = None) -> bool:
    """Remembers the desktop's theme (the terminal chat's own theme is left alone)."""
    if name not in available():
        return False
    target = path or DEFAULT_SETTINGS_PATH
    save_settings(load_settings(target).model_copy(update={"desktop_theme": name}), target)
    return True
