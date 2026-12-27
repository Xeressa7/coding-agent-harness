"""The project's canonical memory (`.memory`: Markdown notes in a Git repo), read-only.

The notes are plain files, so they are read directly: this works without the `ctx` tool and shows
what is on disk, which is what `git log` / `git diff` also see. Nothing is written from here. How
notes are added or closed is `ctx`'s business (its write policy); the page only reads.

The folder comes from `context.yaml` (`memory_path`, default `.memory`) and has to be inside the
project folder: a path that leaves it is ignored.
"""

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from openhood.core import secure_fs
from openhood.core.project_context import ctx_command
from openhood.environments import links

DEFAULT_DIR = ".memory"
MAX_NOTES = 1000
MAX_BYTES = 200_000  # a larger note is cut when read
SKIP_DIRS = frozenset({".git", "node_modules", "__pycache__"})
_FRONT = re.compile(r"\A---\s*\n(.*?)\n---\s*\n?", re.DOTALL)
_HEADING = re.compile(r"^#\s+(.+?)\s*$", re.MULTILINE)


@dataclass(frozen=True)
class Note:
    path: Path
    rel: str  # relative to the memory folder, "/" separated
    folder: str  # first folder of `rel` ("" for a file at the top)
    title: str
    summary: str


@dataclass
class MemoryState:
    memory_dir: Path | None = None  # None: no memory folder
    configured: bool = False  # `context.yaml` exists
    ctx_found: bool = False
    layer_on: bool = False  # the memory layer is open in the session
    notes: list[Note] = field(default_factory=lambda: [])
    truncated: bool = False  # there were more notes than MAX_NOTES


def memory_dir(root: Path) -> Path | None:
    """The memory folder of the project, or None when it does not exist or leaves the project."""
    name = DEFAULT_DIR
    config = root / "context.yaml"
    if config.is_file():
        try:
            data: object = yaml.safe_load(config.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError):
            data = None
        if isinstance(data, dict):
            value = data.get("memory_path")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
            name = value if isinstance(value, str) and value.strip() else DEFAULT_DIR
    folder = (root / name).resolve()
    inside = root.resolve() in folder.parents
    return folder if inside and folder.is_dir() else None


def load_memory(root: Path, *, layer_on: bool) -> MemoryState:
    state = MemoryState(
        configured=(root / "context.yaml").is_file(),
        ctx_found=ctx_command() is not None,
        layer_on=layer_on,
        memory_dir=memory_dir(root),
    )
    if state.memory_dir is None:
        return state
    paths: list[Path] = []
    for folder, dirs, files in links.walk(state.memory_dir):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        paths += [folder / name for name in files if name.endswith(".md")]
    paths.sort()
    state.truncated = len(paths) > MAX_NOTES
    for path in paths[:MAX_NOTES]:
        note = _note(state.memory_dir, path)
        if note is not None:
            state.notes.append(note)
    return state


def _split(text: str) -> tuple[dict[str, object], str]:
    """(front matter, body). A broken front matter is not an error: the note is just plain."""
    found = _FRONT.match(text)
    if found is None:
        return {}, text
    try:
        meta: object = yaml.safe_load(found.group(1))
    except yaml.YAMLError:
        return {}, text[found.end() :]
    return (meta if isinstance(meta, dict) else {}), text[found.end() :]  # pyright: ignore[reportUnknownVariableType]


def _note(folder: Path, path: Path) -> Note | None:
    try:
        rel = path.relative_to(folder).as_posix()
    except ValueError:
        return None
    text = secure_fs.read_text(folder, rel)
    if text is None:
        return None
    meta, body = _split(text[:8_000])
    heading = _HEADING.search(body)
    title = _text(meta.get("title") or meta.get("name")) or (
        heading.group(1) if heading else path.stem
    )
    summary = _text(meta.get("description") or meta.get("summary") or meta.get("ozet"))
    if not summary:
        paragraph = next((p.strip() for p in body.split("\n\n") if _prose(p)), "")
        summary = " ".join(paragraph.split())[:160]
    top = rel.split("/")[0] if "/" in rel else ""
    return Note(folder / rel, rel, top, title.strip(), summary)


def _text(value: object) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""


def _prose(block: str) -> bool:
    first = block.strip()[:1]
    return bool(first) and first not in "#>|-*`<"


def read_note(note: Note) -> str:
    """The note without its front matter, cut when very large."""
    parts = Path(note.rel).parts
    folder = note.path.parents[len(parts) - 1] if parts else note.path.parent
    text = secure_fs.read_text(folder, note.rel)
    if text is None:
        return ""
    return _split(text[:MAX_BYTES])[1].strip()


def search(notes: list[Note], query: str) -> list[Note]:
    """Notes whose title, path, summary or text contain every word of the query."""
    words = query.casefold().split()
    if not words:
        return notes
    found: list[Note] = []
    for note in notes:
        haystack = f"{note.title} {note.rel} {note.summary}".casefold()
        body = None
        for word in words:
            if word in haystack:
                continue
            if body is None:
                body = read_note(note).casefold()
            if word not in body:
                break
        else:
            found.append(note)
    return found
