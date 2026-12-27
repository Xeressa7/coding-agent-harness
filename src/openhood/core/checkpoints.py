"""Kontrol noktası: her turdan önce çalışma dizininin anlık görüntüsü; `/undo` son turu geri alır.

Görüntü projenin kendi git deposuna yazılmaz; `~/.openhood/checkpoints` altında ayrı
(gölge) bir depoya yazılır. Kullanıcının dalı, indeksi ve geçmişi değişmez, proje git deposu
olmasa da çalışır. Projenin `.gitignore` kuralları geçerlidir: yok sayılan dosyalar
(node_modules, derleme çıktısı) görüntüye girmez, geri de alınmaz. Görüntü araçtan değil
diskten alındığı için bash ile yapılan değişiklikler de yakalanır.

Sınır: geri alma, turun başından bu yana diskteki bütün değişiklikleri geri alır; tur
bittikten sonra kullanıcının elle yaptığı değişiklikler de buna dahildir.

Folder links: Git for Windows walks into junctions, so they are kept out of the shadow repo and
each point lists them with their targets. Undo removes and recreates the links themselves; the
files behind a link that leads out of the project are never read, written or deleted.
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Iterable, Iterator, Mapping
from contextlib import suppress
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import cast

from openhood.core.private_files import open_private, private_dir
from openhood.environments import links
from openhood.environments.git import GIT_SAFE_ARGS, git_environment, git_program

CHECKPOINTS_HOME = Path.home() / ".openhood" / "checkpoints"
GIT_TIMEOUT_SECONDS = 60  # büyük ve .gitignore'suz klasörde ilk görüntü uzun sürebilir
SCAN_SECONDS = 20  # the search for junctions, on top of git's own time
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
)
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # no console flash from a windowed app
_GITLINK_MODE = "160000"  # a nested git repository: no file content to show or revert
_ABSENT_MODE = "000000"
_SYMLINK_MODE = "120000"
# Commands that hold `index.lock`; after any other one the lock belongs to another process.
_LOCKING = frozenset({"add", "checkout", "update-index", "write-tree"})
_LONE_SURROGATE = re.compile("[\ud800-\udfff]")
_TREE_ID = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")  # sha-1 or sha-256 object id
POINTS_VERSION = 1
MAX_STORED_POINTS = 500  # only the newest points are written and read back


# Chats of one process that work in the same folder share one shadow repo (one index file): a
# snapshot is `add` then `write-tree`, and two of them at once would fight over the index lock.
_SHADOW_LOCK = threading.RLock()


class CheckpointUnavailable(Exception):
    """git yok, zaman aşımı ya da git hatası: kontrol noktası bu oturumda kullanılamaz."""


class ExistedBefore(CheckpointUnavailable):
    """The file only became visible: it was ignored before the task, so it is not deleted."""


@dataclass(frozen=True)
class Skipped:
    """A path that was left as it is, because putting it back was not possible or not safe."""

    path: str
    # "occupied": other content stands there now; "target_missing": the folder the link pointed to
    # is gone; "blocked": it cannot be read or is behind a link; "in_use": the system refused to
    # replace or delete it, usually because a program has it open: worth trying again;
    # new files that may be somebody's only copy: "link_lost" while a linked folder is missing,
    # "rules_lost" while an ignore file could not be put back
    reason: str


@dataclass(frozen=True)
class Restored:
    label: str  # geri alınan turun isteği (kısaltılmış)
    rewritten: tuple[str, ...]  # tur öncesi içeriği geri yazılan dosyalar
    removed: tuple[str, ...]  # turda yaratılıp silinen dosyalar
    skipped: tuple[Skipped, ...] = ()  # not put back; the next undo tries only these again
    dropped: bool = False  # that second try changed nothing: the point is given up
    uncovered: tuple[str, ...] = ()  # linked or unreadable folders whose files undo cannot see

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
    # (junction, target) pairs; "" is a folder that could not be read. None: not recorded.
    links: tuple[tuple[str, str], ...] | None = None
    targets: tuple[str, ...] = ()  # real folders that linked folders led to at that time
    pending: tuple[str, ...] = ()  # partly restored: only these paths are still to be put back
    # Files (or folders of files) an undo of a later task left in place: never deleted when this
    # point or an earlier one is restored.
    kept: tuple[str, ...] = ()


@dataclass(frozen=True)
class _State:
    """The folder as one snapshot saw it."""

    tree: str
    links: dict[str, str]  # as in `_Point.links`


@dataclass
class _Outcome:
    """What one restore did, collected while it runs."""

    rewritten: list[str] = field(default_factory=list[str])
    removed: list[str] = field(default_factory=list[str])
    skipped: dict[str, str] = field(default_factory=dict[str, str])  # path -> reason

    def skip(self, path: str, reason: str) -> None:
        self.skipped.setdefault(path, reason)


class Checkpoints:
    """Tur öncesi görüntülerin yığını: `save` turdan önce, `undo` son değişen turu geri alır."""

    def __init__(self, root: Path, home: Path | None = None, session: str | None = None) -> None:
        self.root = root.resolve()
        self._session = session  # names this chat's points file; None: points stay in memory only
        # normcase: Windows'ta harf duyarsız, POSIX'te birebir. `.lower()` POSIX'te
        # yalnız harf farkıyla ayrılan iki projeyi aynı gölge depoya düşürüyordu.
        name = os.path.normcase(str(self.root)).encode("utf-8", "surrogatepass")
        key = hashlib.sha256(name).hexdigest()[:16]
        self._git_dir = (home or CHECKPOINTS_HOME) / key
        self._points: list[_Point] = []
        self.broken: str | None = None  # ilk hatadan sonra bu oturumda bir daha denenmez
        # Why the timeline of a resumed chat is not whole: "", "missing", "corrupt" or "partial".
        self.restore_problem = ""
        # Folders whose files undo cannot see, as of the last undo or restore.
        self.uncovered: tuple[str, ...] = ()

    def __len__(self) -> int:
        return len(self._points)

    def save(self, label: str, cancelled: threading.Event | None = None) -> str:
        """Şu anki hâli yığına koyar; görüntünün ağaç kimliğini döner.

        `cancelled` set edilmişse (tur iptal edildi) görüntü alınsa da nokta yığına eklenmez:
        geç kalan bir kayıt iptal dönüşünden sonra geç ekleme yapmaz."""
        try:
            state = self._snapshot()
            targets = self._link_targets(state)
        except CheckpointUnavailable as exc:
            self.broken = str(exc)
            raise
        with _SHADOW_LOCK:
            if cancelled is not None and cancelled.is_set():
                return state.tree
            found = tuple(sorted(state.links.items()))
            self._points.append(_Point(state.tree, _short(label), time.time(), found, targets))
            self._store()
        return state.tree

    def undo(self) -> Restored | None:
        """Dosya değiştiren son turu geri alır; değişiklik yapan tur yoksa None.

        Dosyaya dokunmayan turlar atlanır: `/undo` her zaman bir değişikliği geri alır.
        """
        with _SHADOW_LOCK:  # snapshot, checkout and snapshot again are one operation
            return self._undo_locked()

    def _undo_locked(self) -> Restored | None:
        now = self._snapshot()
        self.uncovered = self._uncovered(now)
        try:
            while self._points:
                restored = self._restore(len(self._points) - 1, now)
                if restored is not None:
                    return restored
            return None
        finally:
            self._store()

    def _restore(self, index: int, now: _State) -> Restored | None:
        """Goes back to point `index` and forgets it with the later ones; None when nothing
        differs. While some paths are missing the point stays, but only for those paths: edits
        made in the meantime are not touched. A second try that changes nothing gives it up."""
        ended = self._points[index:]
        point = replace(
            ended[0],
            targets=_union(p.targets for p in ended),
            kept=_union(p.kept for p in ended),
            pending=ended[0].pending if len(ended) == 1 else (),
        )
        done = self._go_back(point, ended, now)
        if done is None and not point.pending:
            self._forget_from(index, ())
            return None
        done = done or _Outcome()
        after = self._snapshot()  # gölge indeks geri alınmış hâli bilsin
        self.uncovered = self._uncovered(after)
        skipped = tuple(Skipped(_git_name(p), why) for p, why in done.skipped.items())
        waiting = any(s.reason == "in_use" for s in skipped)  # it can still come back
        changed = bool(done.rewritten or done.removed)
        dropped = bool(point.pending) and not changed and not waiting
        # New files that are still here were left on purpose; an earlier point must not see them
        # as made by its task.
        left = [path for status, path in self._diff(point.tree, after.tree) if status == "A"]
        if skipped and not dropped:
            # The later points go, but not the knowledge of where their links were.
            were_links = [p for later in ended[1:] for p, t in later.links or () if t]
            pending = tuple(s.path for s in skipped)
            again = {_key(p) for p in pending}
            shown = [p for p in left if not any(k in again for k in _keys_up(p))]
            kept = _union([point.kept, were_links, shown])
            self._points[index:] = [replace(point, pending=pending, kept=kept)]
        else:
            if point.links is None:  # junctions already reported for an old point
                left += [s.path for s in skipped if s.path in map(_git_name, after.links)]
            self._forget_from(index, left)
            if not dropped and not changed:
                return None  # only files that were ignored all along
        # A link that gave way to restored files is part of their return, not a change of its own.
        removed = [r for r in done.removed if not any(_covers(r, w) for w in done.rewritten)]
        return Restored(
            point.label,
            tuple(_git_name(p) for p in done.rewritten),
            tuple(_git_name(p) for p in removed),
            skipped,
            dropped,
            self.uncovered,
        )

    def _forget_from(self, index: int, left: Iterable[str]) -> None:
        """Drops the points from `index` on; what they keep, and `left`, goes to the one before."""
        kept = [p.kept for p in self._points[index:]]
        del self._points[index:]
        if self._points:
            last = self._points[-1]
            self._points[-1] = replace(last, kept=_union([last.kept, *kept, left]))

    def _go_back(self, point: _Point, ended: list[_Point], now: _State) -> _Outcome | None:
        """Puts the folder back to `point`; None when nothing differs. `ended`: that point and
        the later ones."""
        changes = self._diff(point.tree, now.tree)
        fresh, gone = self._link_changes(point, now)
        if point.pending:
            wanted = {_key(p) for p in point.pending}
            changes = [c for c in changes if any(k in wanted for k in _keys_up(c[1]))]
            fresh = {p: t for p, t in fresh.items() if _key(p) in wanted}
            gone = {p: t for p, t in gone.items() if _key(p) in wanted}
        else:
            kept = {_key(p) for p in point.kept}
            behind = {_key(p) for p in now.links} if point.links is None else set[str]()
            changes = [
                (status, path)
                for status, path in changes
                if not any(k in kept and (status == "A" or k in behind) for k in _keys_up(path))
            ]
        if not changes and not fresh and not gone:
            return None
        try:
            return self._put_back(point, ended, now, changes, fresh, gone)
        except OSError as e:
            raise CheckpointUnavailable(str(e)) from e

    def _link_changes(self, point: _Point, now: _State) -> tuple[dict[str, str], dict[str, str]]:
        """(junctions made since `point`, junctions of `point` that are gone or point elsewhere)."""
        if point.links is None:  # nothing recorded: which junctions are new is not known
            return {}, {}
        then = {_key(path) for path, _ in point.links}
        fresh = {p: t for p, t in now.links.items() if t and _key(p) not in then}
        gone = {p: t for p, t in point.links if t and not self._points_to(p, t)}
        return fresh, gone

    def _points_to(self, path: str, target: str) -> bool:
        place = self.root / path
        return links.kind(place) == "junction" and _key(links.junction_target(place)) == _key(
            target
        )

    def _put_back(
        self,
        point: _Point,
        ended: list[_Point],
        now: _State,
        changes: list[tuple[str, str]],
        fresh: Mapping[str, str],
        gone: Mapping[str, str],
    ) -> _Outcome:
        """Writes the folder back to `point`: created files go, changed and deleted ones return.

        Every path is checked right before it is touched; one that is not safe is skipped."""
        done = _Outcome()
        repositories = self._linked_repositories(point, now, fresh)
        for path in repositories:
            done.skip(path, "occupied")
        rules: list[tuple[str, str]] = []
        rest: list[tuple[str, str]] = []
        for change in self._without_occupied(ended, now, changes, repositories, done):
            is_rule = change[1].rpartition("/")[2] == ".gitignore"
            (rules if is_rule else rest).append(change)
        # The old ignore rules come first, outer folders before inner ones: they tell which of the
        # "new" files the task did not create but only stopped ignoring.
        lost = "link_lost" if self._missing_targets(point, changes) else ""
        if len(rules) < sum(path.rpartition("/")[2] == ".gitignore" for _, path in changes):
            lost = "rules_lost"  # an ignore file was left out above, so it does not come back
        for depth in sorted({path.count("/") for _, path in rules}):
            self._apply(point, [c for c in rules if c[1].count("/") == depth], done, lost)
            if any(done.skipped.get(path, "link_lost") != "link_lost" for _, path in rules):
                lost = "rules_lost"
        kept = self._ignored(fresh)
        for path, target in fresh.items():
            if path not in kept and path not in repositories:
                self._remove_junction(path, target, done)
        self._apply(point, rest, done, lost)
        for path, target in gone.items():
            self._recreate_junction(path, target, done)
        return done

    def _missing_targets(self, point: _Point, changes: list[tuple[str, str]]) -> bool:
        """True when a folder that was linked is gone: a new file may be the only copy of what
        was in it. One inside the project that this restore brings back does not count."""
        back = [str(self.root / path) for status, path in changes if status != "A"]
        return any(
            not os.path.isdir(links.long_path(target))
            and not any(links.within(path, target) for path in back)
            for target in point.targets
        )

    def _linked_repositories(
        self, point: _Point, now: _State, fresh: Mapping[str, str]
    ) -> set[str]:
        """New links that replaced a nested repository: its content is not in the snapshot, so
        without the link nothing would be left of it."""
        if not fresh:
            return set()
        nested = [
            set(_keys_up(path))
            for old_mode, new_mode, _, _, _, path in self._raw(point.tree, now.tree)
            if old_mode == _GITLINK_MODE and new_mode != _GITLINK_MODE
        ]
        return {link for link in fresh if any(_key(link) in above for above in nested)}

    def _without_occupied(
        self,
        ended: list[_Point],
        now: _State,
        changes: list[tuple[str, str]],
        repositories: set[str],
        done: _Outcome,
    ) -> list[tuple[str, str]]:
        """Leaves out what stands where a link was (it may be the only copy of the linked files)
        and what lies in a folder that could not be read then or cannot be read now."""
        was_link = {_key(p): p for point in ended for p, t in point.links or () if t}
        kept_files = {_key(p): p for point in ended for p in point.kept}
        held = {_key(p): (p, "blocked") for p, t in ended[0].links or () if not t}
        held |= {_key(p): (p, "blocked") for p, t in now.links.items() if not t}
        held |= {_key(p): (p, "occupied") for p in repositories}
        if ended[0].links is None:  # the old version stored files behind a junction
            held |= {_key(p): (p, "blocked") for p in now.links}
        kept: list[tuple[str, str]] = []
        for status, path in changes:
            keys = list(_keys_up(path))
            found = next((held[k] for k in keys if k in held), None)
            if found is None and status != "D":  # something real is there now
                over = next((was_link[k] for k in keys if k in was_link), None)
                over = over or next((kept_files[k] for k in keys if k in kept_files), None)
                found = (over, "occupied") if over else None
            if found is None:
                kept.append((status, path))
            else:
                done.skip(*found)
        return kept

    def _apply(
        self, point: _Point, changes: list[tuple[str, str]], done: _Outcome, lost: str
    ) -> None:
        """Deletes the created files of `changes`, then writes the others back. `lost`: the
        reason why no file may be deleted, if any."""
        created = [path for status, path in changes if status == "A"]
        ignored = self._ignored(created)
        if ignored:  # not created by the task, only visible because it changed the ignore rules
            self._forget(ignored)
        for path in created:
            if path not in ignored:
                # a symlink has no content that could be lost with the linked folder
                link = lost == "link_lost" and links.kind(self.root / path) == "symlink"
                if lost and not link:
                    done.skip(path, lost)
                else:
                    self._delete_file(path, done)
        known: dict[str, links.Kind] = {}
        writable = [
            path
            for status, path in changes
            if status != "A" and self._can_write(point, status, path, known, done)
        ]
        if not writable:
            return
        try:
            self._git(
                "checkout",
                point.tree,
                "--pathspec-from-file=-",
                "--pathspec-file-nul",
                stdin="\0".join(writable).encode(),
            )
        except CheckpointUnavailable:  # a file in use, for example: git still writes the others
            differs = {path for _, path in self._diff(point.tree, self._snapshot().tree)}
            for path in (p for p in writable if p in differs):
                done.skip(path, "in_use")
        done.rewritten += [path for path in writable if path not in done.skipped]

    def _delete_file(self, path: str, done: _Outcome) -> None:
        place = self.root / path
        above = links.obstacle(self.root, path.rpartition("/")[0], {})
        found = links.kind(place) if above is None else above[1]
        if found == "missing":
            return
        if above is not None or found not in ("file", "symlink"):
            done.skip(path, "blocked")
            return
        try:
            os.unlink(links.long_path(place))
        except OSError:
            done.skip(path, "in_use")
            return
        done.removed.append(path)
        _prune_empty_dirs(self.root, place.parent)

    def _can_write(
        self,
        point: _Point,
        status: str,
        path: str,
        known: dict[str, links.Kind],
        done: _Outcome,
    ) -> bool:
        """True when git can write `path` inside the project without destroying anything there.

        A link above it was made after the snapshot (a snapshot never holds files behind a link),
        so it is removed; without a recorded link list a junction is left alone."""
        while above := links.obstacle(self.root, path.rpartition("/")[0], known):
            blocker, found = above
            if found == "missing":
                return True
            unsure = found == "junction" and point.links is None
            if found not in ("junction", "symlink") or unsure:
                done.skip(path, "blocked" if found != "file" else "occupied")
                return False
            try:
                links.remove_link(self.root / blocker)
            except OSError:
                done.skip(path, "in_use")
                return False
            known.clear()
        found = links.kind(self.root / path)
        if found == "folder":
            try:
                os.rmdir(links.long_path(self.root / path))  # only when empty
            except OSError:
                done.skip(path, "occupied")
                return False
        elif found in ("junction", "unknown"):
            done.skip(path, "blocked")
            return False
        elif status == "D" and found != "missing":  # an ignored file written after the deletion
            done.skip(path, "occupied")
            return False
        return True

    def _remove_junction(self, path: str, target: str, done: _Outcome) -> None:
        place = self.root / path
        above = links.obstacle(self.root, path.rpartition("/")[0], {})
        if above is not None or not self._points_to(path, target):  # changed since the snapshot
            done.skip(path, "blocked")
            return
        try:
            links.remove_link(place)
        except OSError:
            done.skip(path, "in_use")
            return
        done.removed.append(path)

    def _recreate_junction(self, path: str, target: str, done: _Outcome) -> None:
        """Makes a junction of the snapshot again; whatever stands there now is not deleted."""
        if path in done.skipped:
            return
        place = self.root / path
        parent = path.rpartition("/")[0]
        above = links.obstacle(self.root, parent, {})
        found = links.kind(place) if above is None else "missing"
        if above is not None and above[1] != "missing":
            done.skip(path, "occupied" if above[1] == "file" else "blocked")
        elif found in ("file", "symlink"):
            done.skip(path, "occupied")
        elif found == "unknown":
            done.skip(path, "blocked")
        elif not links.can_make_junction(target):
            done.skip(path, "target_missing")
        else:
            try:
                if found == "folder":
                    os.rmdir(links.long_path(place))  # only when empty
                elif found == "junction":
                    links.remove_link(place)
            except OSError:
                done.skip(path, "in_use" if found == "junction" else "occupied")
                return
            try:
                os.makedirs(links.long_path(place.parent), exist_ok=True)
                links.make_junction(target, place)
            except OSError:
                done.skip(path, "blocked")
                return
            done.rewritten.append(path)

    def _symlinked_folders(self, state: _State) -> list[str]:
        """Symlinks of the snapshot that lead to a folder; git stores them as links itself."""
        rows = (r.partition("\t") for r in self._git("ls-tree", "-r", "-z", state.tree).split("\0"))
        return [
            path
            for meta, _, path in rows
            if meta.startswith(_SYMLINK_MODE) and os.path.isdir(links.long_path(self.root / path))
        ]

    def _link_targets(self, state: _State) -> tuple[str, ...]:
        """The existing folders that the links of the snapshot lead to."""
        found = [t for t in state.links.values() if t and os.path.isdir(links.long_path(t))]
        for path in self._symlinked_folders(state):
            found.append(links.plain_path(os.path.realpath(links.long_path(self.root / path))))
        return _union([found])

    def _uncovered(self, state: _State) -> tuple[str, ...]:
        """Folders undo cannot look into: links that lead out of the project, unreadable ones."""
        found = [p for p, t in state.links.items() if not t]
        linked = [*(p for p, t in state.links.items() if t), *self._symlinked_folders(state)]
        found += [p for p in linked if links.outside(self.root / p, self.root)]
        return tuple(sorted(_git_name(p) for p in found))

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
        kept = self._points[-MAX_STORED_POINTS:]
        # Each different list is written once.
        lists: dict[tuple[tuple[str, str], ...], int] = {}
        paths: dict[tuple[str, ...], int] = {}
        for point in kept:
            if point.links is not None:
                lists.setdefault(point.links, len(lists))
            for names in (point.targets, point.pending, point.kept):
                paths.setdefault(names, len(paths))
        data = {
            "version": POINTS_VERSION,
            "links": list(lists),
            "paths": list(paths),
            "points": [
                {
                    "tree": p.tree,
                    "label": p.label,
                    "at": p.at,
                    "links": None if p.links is None else lists[p.links],
                    "targets": paths[p.targets],
                    "pending": paths[p.pending],
                    "kept": paths[p.kept],
                }
                for p in kept
            ],
        }
        try:
            temp = path.with_suffix(".tmp")
            with open_private(temp) as stream:
                stream.write(json.dumps(data))  # ASCII: a broken character in a name is kept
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
        whole = cast("dict[str, object]", data) if isinstance(data, dict) else {}
        found: object = whole.get("points")
        if not isinstance(found, list):
            return None
        lists = _stored_links(whole.get("links"))
        paths = _stored_paths(whole.get("paths"))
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
                points.append(
                    _Point(
                        tree,
                        _short(label),
                        float(at),
                        _pick(lists, record.get("links")),
                        *(
                            _pick(paths, record.get(n)) or ()
                            for n in ("targets", "pending", "kept")
                        ),
                    )
                )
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
            trees = [point.tree for point in self._points] + [self._snapshot_locked().tree]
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
                else self._snapshot_locked().tree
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
            self.uncovered = self._uncovered(now)
            restored = self._restore(index, now)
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
            above = links.obstacle(self.root, path.rpartition("/")[0], {})
            if above is not None and above[1] != "missing":
                raise ValueError(path)
            # content that took the place of a link may be the only copy of the linked files
            was_link = {_key(p) for first in self._points[:1] for p, _ in first.links or ()}
            if (
                links.kind(target) in ("folder", "junction", "unknown")
                or (target / ".git").exists()
                or any(k in was_link for k in _keys_up(path))
            ):
                raise CheckpointUnavailable(f"{path}: klasör ya da iç depo, geri alınamaz.")
            wanted = next((c for c in self._raw_changes() if c[1] == path), None)
            if wanted is None:
                raise ValueError(path)
            if not wanted[4]:
                raise CheckpointUnavailable(f"{path}: iç depoya dönüşmüş, geri alınamaz.")
            if wanted[0] == "A":
                kept = {_key(k) for point in self._points for k in point.kept}
                if any(k in kept for k in _keys_up(path)) or self._was_ignored(path):
                    raise ExistedBefore(path)
                if above is None and links.kind(target) != "missing":
                    os.unlink(links.long_path(target))
                _prune_empty_dirs(self.root, target.parent)
            else:
                self._git("checkout", self._points[0].tree, "--", path)
            self._snapshot_locked()  # the shadow index learns the reverted state

    def _was_ignored(self, path: str) -> bool:
        """True when the ignore files of the first snapshot leave `path` out."""
        with tempfile.TemporaryDirectory(prefix="openhood-rules-") as raw:
            for folder in ["", *_parents(path)]:
                name = f"{folder}/.gitignore" if folder else ".gitignore"
                row = self._git("ls-tree", "-z", self._points[0].tree, "--", name).split()
                os.makedirs(links.long_path(Path(raw, folder)), exist_ok=True)
                if row and row[0].startswith("100"):
                    text = self._git("cat-file", "blob", row[2])
                    with open(links.long_path(Path(raw, name)), "wb") as stream:
                        stream.write(text.encode())
            return bool(self._ignored([path], Path(raw)))

    def _raw_changes(self) -> list[tuple[str, str, str, str, bool]]:
        """(status, path, old id, new id, revertable) against the first snapshot."""
        if not self._points:
            return []
        now = self._snapshot_locked().tree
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
            if len(meta) == 5:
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

    def _snapshot(self) -> _State:
        with _SHADOW_LOCK:
            return self._snapshot_locked()

    def _snapshot_locked(self) -> _State:
        if not (self._git_dir / "HEAD").is_file():
            try:
                private_dir(self._git_dir)
            except OSError as e:
                raise CheckpointUnavailable(f"görüntü klasörü yazılamadı: {e}") from e
            self._git("init", "--quiet")
        found: dict[str, str] = {}
        if os.name == "nt":
            found = self._add_without_junctions()
        else:
            self._git("add", "--all", "--", ".")
        return _State(self._git("write-tree").strip(), found)

    def _add_without_junctions(self) -> dict[str, str]:
        """`git add --all` that never looks behind a junction; returns the junctions as in
        `_State.links`. Exclude pathspecs, because a `.gitignore` can override an exclude file."""
        found, walked = self._scan()
        specs = [".", *(f":(exclude,literal){_git_name(p)}" for p in found)]
        self._git(
            "add",
            "--all",
            "--pathspec-from-file=-",
            "--pathspec-file-nul",
            stdin="\0".join(specs).encode(),
            literal=False,
        )
        # The check that counts: no file in the index may lie behind a junction. It also finds an
        # ignored folder with tracked files that became one, which the walk does not enter.
        listed = self._git("ls-files", "-z").split("\0")[:-1]
        known: dict[str, links.Kind] = {}
        for folder in {path.rpartition("/")[0] for path in listed} - walked:
            above = links.obstacle(self.root, folder, known)
            if above is not None and above[1] in ("junction", "unknown"):
                path = above[0]
                if _key(path) not in {_key(p) for p in found}:
                    found[path] = self._target(path) if above[1] == "junction" else ""
        behind = {_key(p) for p in found}
        if behind:
            self._forget(p for p in listed if any(k in behind for k in _keys_up(p)))
        return found

    def _scan(self) -> tuple[dict[str, str], set[str]]:
        """(junctions as in `_State.links`, folders walked), without entering a link, an ignored
        folder or a nested repository: git does not look into those either."""
        deadline = time.monotonic() + SCAN_SECONDS
        found: dict[str, str] = {}
        walked: set[str] = set()
        level = [""]
        while level:
            below: dict[str, links.Kind] = {}
            for folder in level:
                if time.monotonic() > deadline:
                    raise _too_slow(SCAN_SECONDS)
                try:
                    with os.scandir(links.long_path(self.root / folder)) as entries:
                        kinds = {entry.name: links.entry_kind(entry) for entry in entries}
                except (FileNotFoundError, NotADirectoryError):
                    continue  # it went away
                except OSError as e:
                    if not folder:
                        raise CheckpointUnavailable(str(e)) from e
                    found[folder] = ""
                    continue
                if folder and ".git" in kinds:
                    continue
                walked.add(folder)
                for name, entry in kinds.items():
                    if entry in ("folder", "junction", "unknown") and name != ".git":
                        below[f"{folder}/{name}" if folder else name] = entry
            ignored = self._ignored(below)
            level = []
            for path, entry in below.items():
                if path in ignored:
                    continue
                if entry == "folder":
                    level.append(path)
                else:
                    found[path] = self._target(path) if entry == "junction" else ""
        return found, walked

    def _target(self, path: str) -> str:
        return links.junction_target(self.root / path)

    def _ignored(self, paths: Iterable[str], folder: Path | None = None) -> set[str]:
        """Which of `paths` the ignore rules of the project (or `folder`) leave out, tracked or
        not."""
        names: dict[str, list[str]] = {}
        for path in paths:
            names.setdefault(f"./{_git_name(path)}", []).append(path)  # `./`: never magic
        if not names:
            return set()
        out = self._git(
            "check-ignore",
            "--no-index",
            "--stdin",
            "-z",
            stdin="\0".join(names).encode(),
            literal=False,  # not supported here; the names are taken literally anyway
            index="none",  # a folder that was a nested repository in the index is an error here
            accept=(0, 1),
            work_tree=folder,
        )
        return {path for name in out.split("\0") for path in names.get(name, ())}

    def _forget(self, paths: Iterable[str]) -> None:
        """Takes files out of the shadow index; the files themselves are not touched."""
        names = "\0".join(_git_name(p) for p in paths)
        if names:
            self._git("update-index", "--force-remove", "-z", "--stdin", stdin=names.encode())

    def _diff(self, before: str, after: str) -> list[tuple[str, str]]:
        return [
            (status, path)
            for old_mode, new_mode, _, _, status, path in self._raw(before, after)
            if _GITLINK_MODE not in (old_mode, new_mode)  # a nested repository is left alone
        ]

    def _git(
        self,
        *args: str,
        stdin: bytes | None = None,
        literal: bool = True,
        index: str | None = None,
        accept: tuple[int, ...] = (0,),
        work_tree: Path | None = None,
    ) -> str:
        folder = work_tree or self.root
        env = {**git_environment(), "GIT_DIR": str(self._git_dir), "GIT_WORK_TREE": str(folder)}
        if index is not None:
            env["GIT_INDEX_FILE"] = str(self._git_dir / index)
        # a file name like `a[1].txt` is a name, never a glob
        pathspecs = ("--literal-pathspecs",) if literal else ()
        try:
            done = subprocess.run(
                [git_program(), *GIT_SAFE_ARGS, *_GIT_CONFIG, *pathspecs, *args],
                cwd=folder,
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
            if args[0] in _LOCKING:  # the stopped git leaves its lock, later calls would fail
                with suppress(OSError):
                    (self._git_dir / "index.lock").unlink(missing_ok=True)
            raise _too_slow(GIT_TIMEOUT_SECONDS) from e
        except (OSError, subprocess.SubprocessError) as e:
            raise CheckpointUnavailable(f"git çalıştırılamadı: {e}") from e
        if done.returncode not in accept:
            error = done.stderr.decode("utf-8", "replace").strip().splitlines()
            raise CheckpointUnavailable(f"git {args[0]}: {error[-1] if error else 'hata'}")
        return done.stdout.decode("utf-8", "replace")


def _too_slow(seconds: int) -> CheckpointUnavailable:
    return CheckpointUnavailable(
        f"görüntü {seconds} sn'de alınamadı (klasör çok büyük olabilir; "
        ".gitignore ile büyük klasörleri dışarıda bırak)."
    )


def _git_name(path: str) -> str:
    """The path as Git for Windows spells it: a broken UTF-16 character becomes U+FFFD."""
    return _LONE_SURROGATE.sub("\ufffd", path)


def _key(path: str) -> str:
    """For comparing paths: git's spelling, without letter case where the system ignores it."""
    return os.path.normcase(_git_name(path))


def _parents(path: str) -> Iterator[str]:
    while path := path.rpartition("/")[0]:
        yield path


def _keys_up(path: str) -> Iterator[str]:
    """`_key` of the path and of every folder above it."""
    yield _key(path)
    yield from map(_key, _parents(path))


def _union(lists: Iterable[Iterable[str]]) -> tuple[str, ...]:
    return tuple(sorted({item for items in lists for item in items}))


def _pick[T](lists: list[T], index: object) -> T | None:
    """One of the stored lists; None for an index the file does not have."""
    return lists[index] if isinstance(index, int) and 0 <= index < len(lists) else None


def _stored_paths(raw: object) -> list[tuple[str, ...]]:
    """The path lists of a points file; they are only compared with, never opened."""
    lists = cast("list[object]", raw) if isinstance(raw, list) else []
    return [
        tuple(p for p in cast("list[object]", item) if isinstance(p, str))
        if isinstance(item, list)
        else ()
        for item in lists
    ]


def _covers(folder: str, path: str) -> bool:
    return path == folder or path.startswith(f"{folder}/")


def _stored_links(raw: object) -> list[tuple[tuple[str, str], ...] | None]:
    """The link lists of a points file; None for a list that is not usable as a whole."""
    lists: list[tuple[tuple[str, str], ...] | None] = []
    for item in cast("list[object]", raw) if isinstance(raw, list) else []:
        pairs: list[tuple[str, str]] = []
        rows = cast("list[object]", item) if isinstance(item, list) else [None]
        for row in rows:
            pair = cast("list[object]", row) if isinstance(row, list) else []
            path, target = pair if len(pair) == 2 else (None, None)
            if (
                not isinstance(path, str)
                or not isinstance(target, str)
                or any(part in ("", ".", "..") for part in path.split("/"))
                or re.search(r"[\\:]", path)
            ):
                break
            pairs.append((path, target))
        lists.append(tuple(pairs) if len(pairs) == len(rows) else None)
    return lists


def _short(text: str, limit: int = 60) -> str:
    line = " ".join(text.split())
    return line if len(line) <= limit else line[: limit - 1] + "…"


def _prune_empty_dirs(root: Path, folder: Path) -> None:
    """Turda yaratılan dosya silinince geride boş kalan klasörler de gider (kök hariç)."""
    while folder != root and root in folder.parents:
        try:
            if links.kind(folder) != "folder":  # rmdir would remove a junction
                return
            os.rmdir(links.long_path(folder))  # yalnız boşsa siler
        except OSError:
            return
        folder = folder.parent
