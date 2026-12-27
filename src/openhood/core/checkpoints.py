"""Kontrol noktası: her turdan önce çalışma dizininin anlık görüntüsü; `/undo` son turu geri alır.

Görüntü projenin kendi git deposuna yazılmaz; `~/.openhood/checkpoints` altında ayrı
(gölge) bir depoya yazılır. Kullanıcının dalı, indeksi ve geçmişi değişmez, proje git deposu
olmasa da çalışır. Projenin `.gitignore` kuralları geçerlidir: yok sayılan dosyalar
(node_modules, derleme çıktısı) görüntüye girmez, geri de alınmaz. Görüntü araçtan değil
diskten alındığı için bash ile yapılan değişiklikler de yakalanır.

Sınır: geri alma, turun başından bu yana diskteki bütün değişiklikleri geri alır; tur
bittikten sonra kullanıcının elle yaptığı değişiklikler de buna dahildir.
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from openhood.core.private_files import open_private, private_dir
from openhood.environments.git import GIT_SAFE_ARGS, git_environment

CHECKPOINTS_HOME = Path.home() / ".openhood" / "checkpoints"
GIT_TIMEOUT_SECONDS = 60  # büyük ve .gitignore'suz klasörde ilk görüntü uzun sürebilir
# Görüntü baytı baytına aynı kalsın; Türkçe dosya adları kaçışsız gelsin; bakım çalışmasın.
_GIT_CONFIG = (
    "-c",
    "core.autocrlf=false",
    "-c",
    "core.safecrlf=false",
    "-c",
    "gc.auto=0",
    "-c",
    "core.quotepath=false",
    "-c",
    "core.longpaths=true",
    "--literal-pathspecs",  # a file name like `a[1].txt` is a name, never a glob
)
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # no console flash from a windowed app
_GITLINK_MODE = "160000"  # a nested git repository: no file content to show or revert
_ABSENT_MODE = "000000"
_GLOB = re.compile(r"[*?\[\]\\]|^[#!]| $")  # escaped in an exclude pattern
_TREE_ID = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")  # sha-1 or sha-256 object id
POINTS_VERSION = 1
MAX_STORED_POINTS = 500  # only the newest points are written and read back


# Chats of one process that work in the same folder share one shadow repo (one index file): a
# snapshot is `add` then `write-tree`, and two of them at once would fight over the index lock.
_SHADOW_LOCK = threading.RLock()


class CheckpointUnavailable(Exception):
    """git yok, zaman aşımı ya da git hatası: kontrol noktası bu oturumda kullanılamaz."""


@dataclass(frozen=True)
class Restored:
    label: str  # geri alınan turun isteği (kısaltılmış)
    rewritten: tuple[str, ...]  # tur öncesi içeriği geri yazılan dosyalar
    removed: tuple[str, ...]  # turda yaratılıp silinen dosyalar

    def summary(self) -> str:
        parts: list[str] = []
        if self.rewritten:
            parts.append(f"{len(self.rewritten)} dosya eski hâline döndü")
        if self.removed:
            parts.append(f"{len(self.removed)} yeni dosya silindi")
        return ", ".join(parts)


MAX_REVIEW_BYTES = 1_000_000  # a larger file is listed as changed, but its text is not read


@dataclass(frozen=True)
class FileChange:
    """One file the chat's tasks changed, against the folder as it was before the first task."""

    path: str  # relative to the project folder, "/" separated
    status: str  # "A" added, "M" modified, "D" deleted
    old: str | None  # text before; None when there was none or it is not shown (see `note`)
    new: str | None  # text now; None when deleted or not shown
    new_id: str = ""  # content id of the new version: the same id means the same content
    note: str = ""  # "binary" or "large": the text is not shown
    revertable: bool = True  # False: a file that turned into a nested repository


@dataclass(frozen=True)
class Step:
    """One task on the timeline: what was asked, when, and which files that task changed."""

    index: int  # position in the stack: `restore_to(index)` puts the folder back as it was before
    label: str
    at: float  # when the task started (epoch seconds)
    files: tuple[tuple[str, str], ...]  # (status, path) changed during this task


@dataclass(frozen=True)
class _Point:
    tree: str
    label: str
    at: float = 0.0


class Checkpoints:
    """Tur öncesi görüntülerin yığını: `save` turdan önce, `undo` son değişen turu geri alır."""

    def __init__(self, root: Path, home: Path | None = None, session: str | None = None) -> None:
        self.root = root.resolve()
        self._session = session  # names this chat's points file; None: points stay in memory only
        # normcase: Windows'ta harf duyarsız, POSIX'te birebir. `.lower()` POSIX'te
        # yalnız harf farkıyla ayrılan iki projeyi aynı gölge depoya düşürüyordu.
        key = hashlib.sha256(os.path.normcase(str(self.root)).encode()).hexdigest()[:16]
        self._git_dir = (home or CHECKPOINTS_HOME) / key
        self._points: list[_Point] = []
        self.broken: str | None = None  # ilk hatadan sonra bu oturumda bir daha denenmez
        # Why the timeline of a resumed chat is not whole: "", "missing", "corrupt" or "partial".
        self.restore_problem = ""

    def __len__(self) -> int:
        return len(self._points)

    def save(self, label: str, cancelled: threading.Event | None = None) -> str:
        """Şu anki hâli yığına koyar; görüntünün ağaç kimliğini döner.

        `cancelled` set edilmişse (tur iptal edildi) görüntü alınsa da nokta yığına eklenmez:
        geç kalan bir kayıt iptal dönüşünden sonra geç ekleme yapmaz."""
        try:
            tree = self._snapshot()
        except CheckpointUnavailable as exc:
            self.broken = str(exc)
            raise
        with _SHADOW_LOCK:
            if cancelled is not None and cancelled.is_set():
                return tree
            self._points.append(_Point(tree, _short(label), time.time()))
            self._store()
        return tree

    def undo(self) -> Restored | None:
        """Dosya değiştiren son turu geri alır; değişiklik yapan tur yoksa None.

        Dosyaya dokunmayan turlar atlanır: `/undo` her zaman bir değişikliği geri alır.
        """
        with _SHADOW_LOCK:  # snapshot, checkout and snapshot again are one operation
            return self._undo_locked()

    def _undo_locked(self) -> Restored | None:
        now = self._snapshot()
        try:
            while self._points:
                point = self._points[-1]
                changes = self._diff(point.tree, now)
                if not changes:
                    self._points.pop()
                    continue
                restored = self._put_back(point, changes)
                self._points.pop()  # forgotten only once the folder is really back
                return restored
            return None
        finally:
            self._store()

    def _put_back(self, point: _Point, changes: list[tuple[str, str]]) -> Restored:
        """Writes the folder back to `point`: created files go, changed and deleted ones return."""
        removed = [path for status, path in changes if status == "A"]
        rewritten = [path for status, path in changes if status != "A"]
        for path in removed:
            (self.root / path).unlink(missing_ok=True)
            _prune_empty_dirs(self.root, (self.root / path).parent)
        if rewritten:
            self._git(
                "checkout",
                point.tree,
                "--pathspec-from-file=-",
                "--pathspec-file-nul",
                stdin="\0".join(rewritten).encode(),
            )
        self._snapshot()  # gölge indeks geri alınmış hâli bilsin
        return Restored(point.label, tuple(rewritten), tuple(removed))

    def discard(self) -> None:
        """Deletes this folder's shadow repository (a throw-away copy no longer needs it)."""
        with _SHADOW_LOCK:
            shutil.rmtree(self._git_dir, ignore_errors=True)
            self._points.clear()

    # ---------------------------------------------------------------- persistence

    def points_file(self) -> Path | None:
        if not self._session or Path(self._session).name != self._session:
            return None
        return self._git_dir / "points" / f"{self._session}.json"

    def _store(self) -> None:
        """Writes this chat's points (task text, snapshot id, time) so a resumed chat has its
        timeline back. A failed write only costs the restore: the chat itself goes on."""
        path = self.points_file()
        if path is None:
            return
        data = {
            "version": POINTS_VERSION,
            "points": [
                {"tree": p.tree, "label": p.label, "at": p.at}
                for p in self._points[-MAX_STORED_POINTS:]
            ],
        }
        try:
            temp = path.with_suffix(".tmp")
            with open_private(temp) as stream:
                stream.write(json.dumps(data, ensure_ascii=False))
            temp.replace(path)
        except OSError:
            pass

    def load(self, expected: bool) -> None:
        """Brings back the points of a resumed chat; `expected`: the chat ran tasks before.

        A missing or unreadable file, or a record the shadow repo does not know any more, never
        raises: that record is skipped and `restore_problem` says why the timeline is short."""
        self._points.clear()
        self.restore_problem = ""
        path = self.points_file()
        if path is None:
            return
        try:
            raw = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            self.restore_problem = "missing" if expected else ""
            return
        except (OSError, ValueError):
            self.restore_problem = "corrupt"
            return
        parsed = self._parse(raw)
        if parsed is None:
            self.restore_problem = "corrupt"
            return
        records, written = parsed
        known = self._known_trees([p.tree for p in records])
        kept = [p for p in records if p.tree in known]
        self._points.extend(kept)
        if len(kept) < written:
            self.restore_problem = "partial"
        elif expected and not kept:
            self.restore_problem = "missing"

    @staticmethod
    def _parse(raw: str) -> tuple[list[_Point], int] | None:
        """The usable points and how many records the file holds; None when the file is not one
        this module wrote."""
        try:
            data: object = json.loads(raw)
        except ValueError:
            return None
        found: object = (
            cast("dict[str, object]", data).get("points") if isinstance(data, dict) else None
        )
        if not isinstance(found, list):
            return None
        items = cast("list[object]", found)
        written = len(items)
        items = items[-MAX_STORED_POINTS:]  # the newest ones: the oldest are the least useful
        points: list[_Point] = []
        for item in items:  # a bad record is skipped, the good ones stay
            if not isinstance(item, dict):
                continue
            record = cast("dict[str, object]", item)
            tree, label, at = record.get("tree"), record.get("label"), record.get("at")
            if (
                isinstance(tree, str)
                and _TREE_ID.fullmatch(tree)
                and isinstance(label, str)
                and isinstance(at, int | float)
                and not isinstance(at, bool)
            ):
                points.append(_Point(tree, _short(label), float(at)))
        return points, written

    def _known_trees(self, trees: list[str]) -> set[str]:
        """Which of these snapshot ids the shadow repo still has."""
        if not trees or not (self._git_dir / "HEAD").is_file():
            return set()
        try:
            out = self._git("cat-file", "--batch-check", stdin="\n".join(trees).encode() + b"\n")
        except CheckpointUnavailable:
            return set()
        rows = [line.split() for line in out.splitlines()]
        return {row[0] for row in rows if len(row) >= 2 and row[1] == "tree"}

    # ---------------------------------------------------------------- timeline

    def timeline(self) -> list[Step]:
        """The tasks of this chat in order, each with the files it changed (task by task: a
        snapshot is taken before every task, not after every step)."""
        with _SHADOW_LOCK:
            if not self._points:
                return []
            trees = [point.tree for point in self._points] + [self._snapshot_locked()]
            return [
                Step(
                    index,
                    point.label,
                    point.at,
                    tuple(self._diff(trees[index], trees[index + 1])),
                )
                for index, point in enumerate(self._points)
            ]

    def step_change(self, index: int, path: str) -> FileChange | None:
        """One file as that task changed it (before and after), for the diff on the timeline."""
        with _SHADOW_LOCK:
            if not 0 <= index < len(self._points):
                return None
            after = (
                self._points[index + 1].tree
                if index + 1 < len(self._points)
                else self._snapshot_locked()
            )
            for old_mode, new_mode, old_id, new_id, status, found in self._raw(
                self._points[index].tree, after
            ):
                if found != path or _GITLINK_MODE in (old_mode, new_mode):
                    continue
                old, old_note = self._text(old_id) if status != "A" else (None, "")
                new, new_note = self._text(new_id) if status != "D" else (None, "")
                return FileChange(
                    path, status, old, new, "" if status == "D" else new_id, old_note or new_note
                )
            return None

    def restore_to(self, index: int) -> Restored | None:
        """Puts the folder back as it was before task `index` started and forgets that task and
        every later one. None when nothing differs (the later tasks are still forgotten)."""
        with _SHADOW_LOCK:
            if not 0 <= index < len(self._points):
                raise ValueError(index)
            now = self._snapshot_locked()
            point = self._points[index]
            changes = self._diff(point.tree, now)
            restored = self._put_back(point, changes) if changes else None
            del self._points[index:]  # forgotten only once the folder is really back
            self._store()
            return restored

    # ---------------------------------------------------------------- review

    def changes(self) -> list[FileChange]:
        """Every file changed since this chat's first task started (none before a task ran).

        The comparison is between two snapshots, so changes made by bash count too, and so do
        edits the user made by hand in between (the same limit as `undo`)."""
        with _SHADOW_LOCK:
            raw = self._raw_changes()
            found: list[FileChange] = []
            for status, path, old_id, new_id, revertable in raw:
                old, old_note = self._text(old_id) if status != "A" else (None, "")
                new, new_note = self._text(new_id) if status != "D" else (None, "")
                found.append(
                    FileChange(
                        path,
                        status,
                        old,
                        new,
                        "" if status == "D" else new_id,
                        old_note or new_note,
                        revertable,
                    )
                )
            return sorted(found, key=lambda c: c.path)

    def revert(self, path: str) -> None:
        """Puts one file back as it was before the first task (a created file is deleted).

        Only a path that `changes()` lists, and only inside the project folder; every other file
        stays as it is. Raises ValueError for any other path, CheckpointUnavailable for a folder
        or a nested repository (git would replace it wholesale)."""
        with _SHADOW_LOCK:
            target = self.root / path
            # the folder is resolved for containment; the entry itself is not (a symlink is removed,
            # never its target)
            folder = target.parent.resolve()
            if not path or (folder != self.root and self.root not in folder.parents):
                raise ValueError(path)
            if (not target.is_symlink() and target.is_dir()) or (target / ".git").exists():
                raise CheckpointUnavailable(f"{path}: klasör ya da iç depo, geri alınamaz.")
            wanted = next((c for c in self._raw_changes() if c[1] == path), None)
            if wanted is None:
                raise ValueError(path)
            if not wanted[4]:
                raise CheckpointUnavailable(f"{path}: iç depoya dönüşmüş, geri alınamaz.")
            if wanted[0] == "A":
                target.unlink(missing_ok=True)
                _prune_empty_dirs(self.root, target.parent)
            else:
                self._git("checkout", self._points[0].tree, "--", path)
            self._snapshot_locked()  # the shadow index learns the reverted state

    def _raw_changes(self) -> list[tuple[str, str, str, str, bool]]:
        """(status, path, old id, new id, revertable) against the first snapshot."""
        if not self._points:
            return []
        now = self._snapshot_locked()
        changes: list[tuple[str, str, str, str, bool]] = []
        for old_mode, new_mode, old_id, new_id, status, path in self._raw(
            self._points[0].tree, now
        ):
            empty = {_GITLINK_MODE, _ABSENT_MODE}  # no file content on that side
            if old_mode in empty and new_mode in empty:
                continue  # a nested repository appeared, vanished or changed: not tracked
            revertable = True
            if new_mode == _GITLINK_MODE:  # a file became a nested repository: the file is gone
                status, new_id, revertable = "D", "", False
            elif old_mode == _GITLINK_MODE:  # a nested repository became a file
                status, old_id = "A", ""
            changes.append((status, path, old_id, new_id, revertable))
        return changes

    def _raw(self, before: str, after: str) -> list[tuple[str, str, str, str, str, str]]:
        """(old mode, new mode, old id, new id, status letter, path) between two trees."""
        out = self._git(
            "diff-tree", "-r", "--raw", "--no-abbrev", "--no-renames", "-z", before, after
        )
        fields = out.split("\0")
        entries: list[tuple[str, str, str, str, str, str]] = []
        for index in range(0, len(fields) - 1, 2):
            meta = fields[index].split()  # ":100644 100644 <old> <new> <status>"
            if len(meta) == 5 and not self._through_junction(fields[index + 1]):
                entries.append(
                    (meta[0][1:], meta[1], meta[2], meta[3], meta[4][0], fields[index + 1])
                )
        return entries

    def _text(self, blob: str) -> tuple[str | None, str]:
        """The text of a stored file, or (None, why it is not shown)."""
        if int(self._git("cat-file", "-s", blob)) > MAX_REVIEW_BYTES:
            return None, "large"
        text = self._git("cat-file", "blob", blob)
        return (None, "binary") if "\0" in text else (text, "")

    def _snapshot(self) -> str:
        with _SHADOW_LOCK:
            return self._snapshot_locked()

    def _snapshot_locked(self) -> str:
        if not (self._git_dir / "HEAD").is_file():
            try:
                private_dir(self._git_dir)
            except OSError as e:
                raise CheckpointUnavailable(f"görüntü klasörü yazılamadı: {e}") from e
            self._git("init", "--quiet")
        if os.name == "nt":
            self._exclude_junctions()
        self._git("add", "--all", "--", ".")
        return self._git("write-tree").strip()

    def _exclude_junctions(self) -> None:
        """Git for Windows walks into junctions, so undo would rewrite and delete files outside
        the folder (and a junction loop never ends): keep them out of the shadow repo."""
        found = _junctions(self.root)
        exclude = self._git_dir / "info" / "exclude"
        try:
            exclude.parent.mkdir(exist_ok=True)
            lines = "".join(f"/{_GLOB.sub(r'\\\g<0>', path)}\n" for path in found)
            exclude.write_text(lines, encoding="utf-8", newline="\n")
        except OSError as e:
            raise CheckpointUnavailable(f"görüntü klasörü yazılamadı: {e}") from e
        if found:  # tracked before the junction appeared, or by an earlier version
            self._git(
                "rm",
                "-r",
                "-f",
                "--cached",
                "--quiet",
                "--ignore-unmatch",
                "--pathspec-from-file=-",
                "--pathspec-file-nul",
                stdin="\0".join(found).encode(),
            )

    def _through_junction(self, path: str) -> bool:
        """True when `path` or a folder above it (inside the root) is a junction now."""
        current = self.root
        for part in path.split("/"):
            current = current / part
            if current.is_junction():
                return True
        return False

    def _diff(self, before: str, after: str) -> list[tuple[str, str]]:
        return [
            (status, path)
            for old_mode, new_mode, _, _, status, path in self._raw(before, after)
            if _GITLINK_MODE not in (old_mode, new_mode)  # a nested repository is left alone
        ]

    def _git(self, *args: str, stdin: bytes | None = None) -> str:
        env = {**git_environment(), "GIT_DIR": str(self._git_dir), "GIT_WORK_TREE": str(self.root)}
        try:
            done = subprocess.run(
                ["git", *GIT_SAFE_ARGS, *_GIT_CONFIG, *args],
                cwd=self.root,
                env=env,
                input=stdin,
                capture_output=True,
                timeout=GIT_TIMEOUT_SECONDS,
                check=False,
                creationflags=_NO_WINDOW,
            )
        except FileNotFoundError as e:
            raise CheckpointUnavailable("git bulunamadı; geri alma için git kurulu olmalı.") from e
        except subprocess.TimeoutExpired as e:
            raise CheckpointUnavailable(
                f"görüntü {GIT_TIMEOUT_SECONDS} sn'de alınamadı (klasör çok büyük olabilir; "
                ".gitignore ile büyük klasörleri dışarıda bırak)."
            ) from e
        except (OSError, subprocess.SubprocessError) as e:
            raise CheckpointUnavailable(f"git çalıştırılamadı: {e}") from e
        if done.returncode != 0:
            error = done.stderr.decode("utf-8", "replace").strip().splitlines()
            raise CheckpointUnavailable(f"git {args[0]}: {error[-1] if error else 'hata'}")
        return done.stdout.decode("utf-8", "replace")


def _junctions(root: Path) -> list[str]:
    """Every junction under `root`, relative with "/", without walking into any of them."""
    found: list[str] = []
    pending = [""]
    while pending:
        folder = pending.pop()
        try:
            with os.scandir(root / folder) as entries:
                for entry in entries:
                    if entry.name != ".git" and entry.is_dir(follow_symlinks=False):
                        rel = f"{folder}{entry.name}"
                        if entry.is_junction():
                            found.append(rel)
                        else:
                            pending.append(f"{rel}/")
        except OSError:
            continue
    return found


def _short(text: str, limit: int = 60) -> str:
    line = " ".join(text.split())
    return line if len(line) <= limit else line[: limit - 1] + "…"


def _prune_empty_dirs(root: Path, folder: Path) -> None:
    """Turda yaratılan dosya silinince geride boş kalan klasörler de gider (kök hariç)."""
    while folder != root and root in folder.parents:
        try:
            folder.rmdir()  # yalnız boşsa siler
        except OSError:
            return
        folder = folder.parent
