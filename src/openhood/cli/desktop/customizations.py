"""What shapes the agent in this project, read from the real configuration (pure; no Qt).

Skills, the instruction files and the hooks are read with the same loaders the agent uses, so the
page shows what the agent gets and not a copy of it. It is read-only: they are plain files, and
editing them is done in an editor. (There is no MCP support in this project, so there is no MCP
row: a list that is always empty would be a fake one.)
"""

from dataclasses import dataclass, field
from pathlib import Path

from openhood.core.config import OPENHOOD_HOME
from openhood.core.hooks import load_hooks
from openhood.core.project_context import INSTRUCTION_FILES
from openhood.tools.skill import discover_skills

MAX_READ = 200_000  # an instruction file longer than this is only counted up to here


@dataclass(frozen=True)
class SkillRow:
    name: str
    description: str
    source: str  # project | user | builtin


@dataclass(frozen=True)
class InstructionRow:
    kind: str  # user | project
    path: Path
    chars: int


@dataclass(frozen=True)
class HookRow:
    event: str  # pre | post
    matcher: str  # "" means every tool
    command: str


@dataclass
class Customizations:
    skills: list[SkillRow] = field(default_factory=lambda: [])
    skill_problems: int = 0
    instructions: list[InstructionRow] = field(default_factory=lambda: [])
    hooks: list[HookRow] = field(default_factory=lambda: [])
    hook_problems: int = 0


def _chars(path: Path) -> int:
    try:
        with path.open(encoding="utf-8", errors="replace") as stream:
            return len(stream.read(MAX_READ))
    except OSError:
        return 0


def load_customizations(root: Path, home: Path | None = None) -> Customizations:
    """`home`: the folder that holds the user's files (default: the user's own)."""
    base = home if home is not None else OPENHOOD_HOME
    found = Customizations()
    skills = discover_skills(root, home.parent if home is not None else None)
    found.skills = [SkillRow(s.name, s.description, s.source) for s in skills.skills]
    found.skill_problems = len(skills.problems)
    user = base / "AGENTS.md"
    if user.is_file():
        found.instructions.append(InstructionRow("user", user, _chars(user)))
    for name in INSTRUCTION_FILES:  # AGENTS.md first, else CLAUDE.md: the agent reads one
        path = root / name
        if path.is_file():
            found.instructions.append(InstructionRow("project", path, _chars(path)))
            break
    hooks = load_hooks(root, base)
    for event, rules in (("pre", hooks.pre), ("post", hooks.post)):
        for rule in rules:
            found.hooks += [HookRow(event, rule.matcher, c.command) for c in rule.commands]
    found.hook_problems = len(hooks.problems)
    return found
