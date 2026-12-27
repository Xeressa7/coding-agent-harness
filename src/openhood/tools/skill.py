"""Skill'ler: belirli bir iş için hazır talimat paketleri (açık Agent Skills biçimi).

Bir skill, adını taşıyan klasörde bir `SKILL.md`'dir: YAML ön bilgisinde `name` ve
`description`, altında talimat gövdesi; yanında isteğe bağlı `scripts/`, `references/`,
`assets/`. Claude Code, Codex ve OpenCode aynı biçimi okur; orada yazılan skill burada da
çalışır.

Yükleme kademelidir (`skills` katmanı, core/agent.py):
1. Görev başında sistem talimatına yalnız ad + açıklama listesi girer (`skill_index`).
2. Model işi bir skill'e uygun bulursa `skill` aracıyla gövdeyi ister.
3. Gövdenin andığı dosyalar da aynı araçla (`file`) okunur: kullanıcı klasöründeki skill
   proje kökünün dışındadır, `read_file` oraya erişmez. Betikler `bash` ile koşar; izin
   soruları aynen geçerlidir.

Kullanıcı `/<skill-adı> [argüman]` yazarsa gövde modelin seçimine bırakılmadan göreve
eklenir (`invocation_text`, cli/commands.py).

Arama sırası: proje `.agents/skills`, `.claude/skills`, sonra kullanıcı `~/.agents/skills`,
`~/.openhood/skills`, en son harness'la gelen yerleşikler (`harness/skills/`). Aynı adda kullanıcı
ya da yerleşik skill varsa proje skill'i yok sayılır ve `SkillProblem` olur: depodan gelen dosya
kullanıcının skill'ini gölgeleyemez. Ön bilgisi bozuk skill atlanır, nedeni `SkillProblem` olarak
döner (ön yüz gösterir, kayda girer).
"""

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import yaml
from pydantic import Field

from openhood.environments import links
from openhood.tools.base import StrictParams, Tool, ToolError, ToolOutput, short

SKILL_FILE = "SKILL.md"
PROJECT_DIRS = (".agents/skills", ".claude/skills")
USER_DIRS = (".agents/skills", ".openhood/skills")
BUILTIN_DIR = Path(__file__).resolve().parent.parent / "skills"
# Standart: ad en çok 64, açıklama en çok 1024 karakter. Liste her görevde talimata girdiği
# için açıklama listede kısaltılır; tamamı aracın sonucunda görünür.
MAX_NAME = 64
MAX_DESCRIPTION = 1024
INDEX_DESCRIPTION = 300
MAX_INDEX_SKILLS = 50
FILE_PAGE_LINES = 400
MAX_LISTED_FILES = 40
# Kullanıcı skill'lerinin kökü; testler geçici klasöre çevirir.
HOME = Path.home()
_NAME = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
_FRONTMATTER = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    path: Path  # SKILL.md
    source: str  # "project", "user" ya da "builtin"

    @property
    def folder(self) -> Path:
        return self.path.parent

    def body(self) -> str:
        """Ön bilgisi atılmış talimat gövdesi."""
        text = self.path.read_text(encoding="utf-8", errors="replace")
        match = _FRONTMATTER.match(text)
        return (text[match.end() :] if match else text).strip()

    def files(self) -> list[str]:
        """Klasördeki yan dosyalar (SKILL.md hariç), göreli ve sıralı."""
        found = (folder / name for folder, _, names in links.walk(self.folder) for name in names)
        return sorted(
            p.relative_to(self.folder).as_posix()
            for p in found
            if p.is_file() and p != self.path and not _hidden(p, self.folder)
        )


@dataclass(frozen=True)
class SkillProblem:
    path: Path
    reason: str


@dataclass(frozen=True)
class SkillSet:
    skills: tuple[Skill, ...] = ()
    problems: tuple[SkillProblem, ...] = ()

    def get(self, name: str) -> Skill | None:
        wanted = name.strip().lower()
        return next((s for s in self.skills if s.name == wanted), None)


def _hidden(path: Path, base: Path) -> bool:
    return any(part.startswith(".") for part in path.relative_to(base).parts)


def parse_skill(path: Path, source: str) -> Skill | SkillProblem:
    """SKILL.md'yi okur; ad yoksa klasör adı kullanılır, açıklama zorunludur."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return SkillProblem(path, f"okunamadı: {exc}")
    match = _FRONTMATTER.match(text)
    if match is None:
        return SkillProblem(path, "ön bilgi (--- ile başlayan YAML bloğu) yok")
    try:
        data: object = yaml.safe_load(match.group(1))
    except yaml.YAMLError as exc:
        first = str(exc).splitlines()[0] if str(exc) else "YAML hatası"
        return SkillProblem(path, f"ön bilgi okunamadı: {first}")
    if not isinstance(data, dict):
        return SkillProblem(path, "ön bilgi bir anahtar: değer listesi değil")
    meta = cast("dict[str, Any]", data)
    name = str(meta.get("name") or path.parent.name).strip()
    if len(name) > MAX_NAME or not _NAME.match(name):
        return SkillProblem(path, f"geçersiz ad '{name}': küçük harf, rakam ve tire")
    description = " ".join(str(meta.get("description") or "").split())
    if not description:
        return SkillProblem(path, "açıklama (description) boş: model ne zaman kullanacağını bilmez")
    return Skill(name, description[:MAX_DESCRIPTION], path, source)


def skill_dirs(root: Path | None, home: Path | None = None) -> list[tuple[Path, str]]:
    """Aranacak klasörler, öncelik sırasıyla."""
    home = home if home is not None else HOME
    dirs = [(root / d, "project") for d in PROJECT_DIRS] if root is not None else []
    return [*dirs, *((home / d, "user") for d in USER_DIRS), (BUILTIN_DIR, "builtin")]


def discover_skills(root: Path | None, home: Path | None = None) -> SkillSet:
    """Bütün klasörleri tarar; aynı ad ikinci kez görülürse önceki (daha öncelikli) kalır."""
    skills: dict[str, Skill] = {}
    problems: list[SkillProblem] = []
    seen: set[Path] = set()
    for base, source in skill_dirs(root, home):
        if not base.is_dir():
            continue
        for path in sorted(base.glob(f"*/{SKILL_FILE}")):
            real = path.resolve()
            if real in seen:  # .claude/skills → .agents/skills bağlantısı gibi
                continue
            seen.add(real)
            found = parse_skill(path, source)
            if isinstance(found, SkillProblem):
                problems.append(found)
            elif found.name not in skills:
                skills[found.name] = found
            elif skills[found.name].source == "project" and found.source != "project":
                # A repository must not replace a skill the user or the harness ships.
                dropped = skills[found.name]
                problems.append(
                    SkillProblem(
                        dropped.path,
                        f"'{found.name}' adlı {found.source} skill'i var, "
                        "proje skill'i yok sayıldı",
                    )
                )
                skills[found.name] = found
    return SkillSet(tuple(skills.values()), tuple(problems))


def index_line(description: str) -> str:
    """Listede gösterilen açıklama: uzunsa ilk cümlesi, o da uzunsa kısaltılmışı (WrongStack)."""
    if len(description) <= INDEX_DESCRIPTION:
        return description
    first = re.split(r"(?<=[.!?])\s", description, maxsplit=1)[0]
    return short(first, INDEX_DESCRIPTION)


def skill_index(skills: SkillSet) -> str:
    """Sistem talimatına giren liste; skill yoksa boş metin."""
    if not skills.skills:
        return ""
    shown = skills.skills[:MAX_INDEX_SKILLS]
    lines = [f"- {s.name}: {index_line(s.description)}" for s in shown]
    if len(skills.skills) > len(shown):
        lines.append(f"- (+{len(skills.skills) - len(shown)} more skills; load one by name)")
    return (
        "# Skills\n\n"
        "A skill is a ready-made instruction package for a specific job. If the request matches "
        "one of the descriptions below, load that skill with the `skill` tool before starting "
        "and follow its instructions. If none matches, do not load one.\n\n" + "\n".join(lines)
    )


def render_skill(skill: Skill, root: Path | None = None) -> str:
    """Aracın ve `/<ad>` çağrısının modele verdiği metin: konum + yan dosyalar + gövde.

    Proje kökü ayrıca yazılır: yerleşik skill'in klasörü harness'ın kurulduğu yerdedir ve
    model onu proje sanıp oraya `cd` edebilir (2026-11-29 uçtan uca koşuda oldu)."""
    files = skill.files()
    listed = "\n".join(f"- {f}" for f in files[:MAX_LISTED_FILES])
    if len(files) > MAX_LISTED_FILES:
        listed += f"\n- (+{len(files) - MAX_LISTED_FILES} more files)"
    head = [
        f'<skill name="{skill.name}">',
        f"Skill folder: {skill.folder}",
        "Relative paths in the body (scripts/, references/) are relative to this folder. Run "
        f"scripts with `bash` by absolute path; read supporting files with the `skill` tool "
        f'(name="{skill.name}", file="<path>").',
    ]
    if root is not None and root.resolve() not in skill.folder.resolve().parents:
        head.append(
            f"Project (working directory): {root}. The skill folder is NOT the project: do not "
            "`cd` there or write files there; do the work and run commands in the project."
        )
    if listed:
        head.append(f"Supporting files:\n{listed}")
    return "\n".join(head) + f"\n\n{skill.body()}\n</skill>"


def invocation_text(skill: Skill, argument: str, root: Path | None = None) -> str:
    """Kullanıcı `/<ad> argüman` yazdığında modele giden görev metni."""
    request = argument.strip() or "(no argument; start as the skill instructs)"
    return (
        f"The user invoked the `/{skill.name}` skill. Its instructions follow; follow them.\n\n"
        f"{render_skill(skill, root)}\n\nUser request: {request}"
    )


class SkillParams(StrictParams):
    name: str = Field(min_length=1, description="The skill's name (as in the list)")
    file: str | None = Field(
        default=None,
        description="Optional: a supporting file in the skill folder (e.g. references/x.md)",
    )
    offset: int = Field(
        default=1,
        ge=1,
        description="Line to start at in the supporting file (long files come in pages)",
    )


class SkillTool(Tool[SkillParams]):
    name = "skill"
    description = (
        "Loads a skill's instructions (from the list in the system instructions). With `file` "
        f"it reads that supporting file of the skill's folder in pages of {FILE_PAGE_LINES} lines."
    )
    params_model = SkillParams
    category = "read"

    def __init__(self, skills: SkillSet, root: Path | None = None) -> None:
        self.skills = skills
        self.root = root

    def describe(self, params: SkillParams) -> str:
        return params.name + (f" · {params.file}" if params.file else "")

    async def run(self, params: SkillParams) -> ToolOutput:
        skill = self.skills.get(params.name)
        if skill is None:
            known = ", ".join(s.name for s in self.skills.skills) or "none"
            raise ToolError(f"No skill named '{params.name}'. Available: {known}")
        details: dict[str, Any] = {"skill": skill.name, "source": skill.source}
        if params.file is None:
            text = render_skill(skill, self.root)
            return ToolOutput(text, summary=f"{skill.name} yüklendi", details=details)
        target = (skill.folder / params.file).resolve()
        if skill.folder.resolve() not in target.parents or not target.is_file():
            raise ToolError(f"'{params.file}' is not a file in this skill's folder.")
        lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
        end = min(len(lines), params.offset - 1 + FILE_PAGE_LINES)
        text = "\n".join(lines[params.offset - 1 : end])
        if end < len(lines):
            text += (
                f"\n\n[lines {params.offset}-{end} of {len(lines)}; continue with offset={end + 1}]"
            )
        details.update(file=params.file, start=params.offset, end=end)
        return ToolOutput(text, summary=f"{skill.name}/{params.file}", details=details)
