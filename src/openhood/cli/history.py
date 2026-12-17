"""Prompt history of the editor: per project, persisted under ~/.openhood/history, newest last."""

import hashlib
import json
import os
from pathlib import Path

from openhood.core.config import OPENHOOD_HOME
from openhood.core.private_files import open_private

HISTORY_HOME = OPENHOOD_HOME / "history"
HISTORY_CAP = 500
MAX_ENTRY_CHARS = 4096  # a longer paste stays in memory but is not written to disk


def history_file(root: Path, home: Path | None = None) -> Path:
    digest = hashlib.sha1(str(root.resolve()).encode("utf-8")).hexdigest()[:10]
    return (home or HISTORY_HOME) / f"{root.name or 'root'}-{digest}.jsonl"


class PromptHistory:
    """Oldest-first list of sent prompts, one JSON string per line on disk."""

    def __init__(self, path: Path | None = None, cap: int = HISTORY_CAP) -> None:
        self.path = path
        self.cap = cap
        self.entries: list[str] = self._load()

    def _load(self) -> list[str]:
        return self._read_disk()[-self.cap :]

    def _read_disk(self) -> list[str]:
        if self.path is None:
            return []
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        found: list[str] = []
        for line in lines:
            try:
                value: object = json.loads(line)
            except ValueError:
                continue
            if isinstance(value, str) and value.strip():
                found.append(value)
        return found

    def add(self, text: str) -> None:
        text = text.strip()
        if not text or (self.entries and self.entries[-1] == text):
            return
        self.entries.append(text)
        overflow = len(self.entries) > self.cap
        if overflow:
            del self.entries[: len(self.entries) - self.cap]
        self._save(rewrite=overflow, last=text)

    def _save(self, *, rewrite: bool, last: str) -> None:
        if self.path is None or len(last) > MAX_ENTRY_CHARS:
            return
        try:
            if rewrite:
                # merge with what other windows wrote, then swap the file in one step
                merged = [*self._read_disk(), last][-self.cap :]
                body = "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in merged)
                temp = self.path.with_name(f"{self.path.name}.{os.getpid()}.tmp")
                with open_private(temp) as handle:
                    handle.write(body)
                os.replace(temp, self.path)
                # long pastes live only in memory: keep them for the up-arrow
                unsaved = [e for e in self.entries if len(e) > MAX_ENTRY_CHARS and e not in merged]
                self.entries = [*merged, *unsaved][-self.cap :]
            else:
                with open_private(self.path, append=True) as handle:
                    handle.write(json.dumps(last, ensure_ascii=False) + "\n")
        except OSError:
            return  # history is a convenience; never break typing

    def search(self, query: str) -> list[str]:
        """Entries containing every word of the query, newest first."""
        words = query.casefold().split()
        found = [e for e in reversed(self.entries) if all(w in e.casefold() for w in words)]
        return list(dict.fromkeys(found))
