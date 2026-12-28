"""Layer menu data: groups, effect of a change, state against the product default.

Pure logic (no widgets) shared by the `/anatomy` menu and the `/status` layer row. Texts come from
cli/copy.py; a layer that is not in a group fails tests/test_layer_menu.py, so a new layer cannot
reach the menu unexplained.
"""

from dataclasses import dataclass

from openhood.cli import copy
from openhood.core.anatomy import DEFAULT_PRESET, LAYERS, Anatomy, get_preset

# Group key -> its layers, in menu order: the way a request takes, from the instructions to the
# safety nets. `timeout_hint` is an old name kept for saved settings.
GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("instructions", ("agents_md", "environment", "narrow_scope", "scope_focus", "prompt_refine")),
    (
        "context",
        ("context_prune", "compaction", "output_limit", "output_spill", "memory", "model_roles"),
    ),
    (
        "tools",
        (
            "tool_guidance",
            "persistent_cwd",
            "ask_user",
            "skills",
            "subagents",
            "subagent_worktrees",
            "hooks",
            "tool_call_fallback",
            "design_guide",
        ),
    ),
    ("safety", ("loop_guard", "test_guard", "finish_check")),
    ("experiment", ("minimal_prompt",)),
)
HIDDEN = frozenset({"timeout_hint"})
# Layers that change the instruction text or a tool description: the provider's prompt cache is
# rebuilt after a switch. The rest only change how the harness behaves around the model.
PROMPT_LAYERS = frozenset(
    {
        "agents_md",
        "memory",
        "narrow_scope",
        "scope_focus",
        "minimal_prompt",
        "environment",
        "skills",
        "ask_user",
        "subagents",
        "persistent_cwd",
        "tool_guidance",
    }
)


@dataclass(frozen=True)
class LayerRow:
    name: str
    group: str
    on: bool
    default_on: bool

    @property
    def title(self) -> str:
        return copy.label_of(copy.LAYER_TITLES, self.name)

    @property
    def detail(self) -> str:
        return copy.label_of(copy.LAYER_DETAILS, self.name)

    @property
    def long(self) -> str:
        return copy.label_of(copy.LAYER_LONG, self.name)

    @property
    def effect(self) -> str:
        return "prompt" if self.name in PROMPT_LAYERS else "runtime"

    @property
    def differs(self) -> bool:
        return self.on != self.default_on


@dataclass(frozen=True)
class LayerMenu:
    base: str  # tool pack the layers sit on (`bash`)
    rows: tuple[LayerRow, ...]
    is_default: bool

    @property
    def on(self) -> frozenset[str]:
        return frozenset(row.name for row in self.rows if row.on)


def base_of(anatomy: Anatomy) -> str:
    return anatomy.name.split("+")[0].split("-")[0]


def build_menu(anatomy: Anatomy) -> LayerMenu:
    default = get_preset(DEFAULT_PRESET)
    rows = tuple(
        LayerRow(name, group, bool(getattr(anatomy, name)), bool(getattr(default, name)))
        for group, names in GROUPS
        for name in names
    )
    same = anatomy.model_dump(exclude={"name"}) == default.model_dump(exclude={"name"})
    return LayerMenu(base_of(anatomy), rows, same)


def layer_names() -> frozenset[str]:
    return frozenset(name for name in LAYERS if name not in HIDDEN)


def layer_changes(
    before: frozenset[str], after: frozenset[str]
) -> tuple[list[str], list[str], bool]:
    """(added titles, removed titles, does the prompt cache reset) between two layer sets."""
    ordered = [name for _, names in GROUPS for name in names]
    added = [n for n in ordered if n in after and n not in before]
    removed = [n for n in ordered if n in before and n not in after]
    resets = any(n in PROMPT_LAYERS for n in (*added, *removed))
    titles = copy.LAYER_TITLES
    return (
        [copy.label_of(titles, n) for n in added],
        [copy.label_of(titles, n) for n in removed],
        resets,
    )


def status_text(anatomy: Anatomy) -> str:
    """The /status layer row: the product default, or what differs from it."""
    menu = build_menu(anatomy)
    if menu.is_default:
        return copy.STATUS_LAYERS_DEFAULT
    title = copy.LAYER_TITLES
    added = [copy.label_of(title, r.name) for r in menu.rows if r.on and not r.default_on]
    removed = [copy.label_of(title, r.name) for r in menu.rows if r.default_on and not r.on]
    pack = menu.base if menu.base != base_of(get_preset(DEFAULT_PRESET)) else ""
    return copy.layers_differ(added, removed, pack)
