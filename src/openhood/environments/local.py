"""Yerel ortam: komutu bu makinede, çalışma dizininde bash ile çalıştırır.

Windows'ta bash, Git for Windows'un getirdiği bash'tir; System32'deki bash.exe
WSL'e gider ve proje dosyalarını başka bir dosya sisteminden görür, kullanılmaz.
Zaman aşımında ya da görev iptal edildiğinde komut, başlattığı alt süreçlerle
birlikte öldürülür; arkada sahipsiz süreç kalmaz (environments/processes.py).

Komut bittiği hâlde `&` ile bıraktığı bir süreç çıktı borusunu tutuyorsa (ör.
`npm run dev &`) eskiden araç zaman aşımına kadar beklerdi. Artık kısa bir bekleyişten
sonra o süreç öldürülür ve sonuç bunu söyler; bitmeyen işler için arka plan işi vardır.

Komutun ortamından `*_API_KEY`, `*_TOKEN` ve `*_SECRET` değişkenleri çıkarılır (harness'ın
kendi sağlayıcı anahtarları ve oturum belirteçleri modelin yazdığı komuta sızmasın); `gh` ve
`git` çalışsın diye `KEPT_TOKENS` (GH_TOKEN, GITHUB_TOKEN ...) kalır.

Çıktı sınırsız birikmez: her akıştan baş ve son parça tutulur, ortası atılır
(environments/capture.py). `shutdown()` çalışan ön plan komutları ve arka plan işlerini öldürür;
SIGTERM/SIGHUP ve normal çıkışta kendiliğinden çağrılır (`shutdown_all`).
"""

import asyncio
import atexit
import contextlib
import os
import re
import signal
import sys
import threading
import uuid
import weakref
from pathlib import Path
from types import FrameType
from typing import Any

from openhood.environments.base import CommandResult
from openhood.environments.capture import HeadTail
from openhood.environments.jobs import BackgroundJob, JobTable
from openhood.environments.processes import (
    RUN_MARKER_ENV,
    ProcessTree,
    kill_marked,
    spawn_options,
)
from openhood.environments.programs import find_program
from openhood.environments.subagents import SubagentTable

ORPHAN_GRACE_SECONDS = 1.0  # komut bittikten sonra çıktı borularının kapanması için süre


def find_bash() -> Path | None:
    """Kullanılacak bash; bulunamazsa None."""
    if sys.platform != "win32":
        found = find_program("bash")
        return Path(found) if found else None
    git = find_program("git")
    candidates = [Path(git).resolve().parent.parent / "bin" / "bash.exe"] if git else []
    candidates.append(
        Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Git/bin/bash.exe"
    )
    return next((path for path in candidates if path.is_file()), None)


# Model commands must not read the harness's provider keys, session tokens or passwords.
_SECRET_NAME = re.compile(
    r"((^|_)(KEY|TOKEN|SECRET|PASSWORD|PASSWD|PASS|CREDENTIALS?)|^DATABASE_URL)$", re.IGNORECASE
)
# Forge tokens stay: `gh` and `git` need them to work (the only exceptions to the pattern).
KEPT_TOKENS = frozenset(
    {"GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN"}
)


def command_environment() -> dict[str, str]:
    kept = {k: v for k, v in os.environ.items() if k in KEPT_TOKENS or not _SECRET_NAME.search(k)}
    # Alt süreçteki Python da UTF-8 yazsın: Türkçe harfler çıktıda bozulmasın.
    return {**kept, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}


class LocalEnvironment:
    def __init__(self, root: Path, bash: Path | None = None) -> None:
        self._root = root.resolve()
        self._bash = bash or find_bash()
        self.jobs = JobTable()
        self.subagents = SubagentTable()
        parent_marker = os.environ.get(RUN_MARKER_ENV)
        new_id = uuid.uuid4().hex[:12]
        # A nested run keeps its parent's marker as a prefix (`<parent>.<new>`), so the
        # parent's sweep still finds this environment's commands and their detached children.
        self._run_id = f"{parent_marker}.{new_id}" if parent_marker else new_id
        self._commands = 0
        # `&` ile çıktısı yönlendirilmiş, boruyu bırakmış süreçler harness yaşadıkça yaşar.
        self._kept: list[ProcessTree] = []
        self._active: set[ProcessTree] = set()  # running foreground commands
        _LIVE.add(self)
        _install_exit_hooks()

    def shutdown(self) -> None:
        """Kills running foreground commands, kept `&` trees and background jobs, then sweeps
        anything of this environment that escaped its process group; safe to call twice."""
        for tree in [*self._active, *self._kept]:
            tree.kill()
        self.jobs.stop_all()
        self.subagents.stop_all()
        kill_marked(self._run_id)

    def _marked_environment(self) -> tuple[dict[str, str], str]:
        self._commands += 1
        marker = f"{self._run_id}.{self._commands}"
        return {**command_environment(), RUN_MARKER_ENV: marker}, marker

    async def run(self, command: str, timeout_seconds: float) -> CommandResult:
        if self._bash is None:
            raise FileNotFoundError(
                "bash not found; on Windows, Git for Windows must be installed."
            )
        env, marker = self._marked_environment()
        process = await asyncio.create_subprocess_exec(
            str(self._bash),
            "-c",
            command,
            cwd=self._root,
            env=env,
            stdin=asyncio.subprocess.DEVNULL,  # etkileşimli komut girdi bekleyip asılı kalmasın
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            **spawn_options(),  # süreç ağacı birlikte izlenir ve öldürülür
        )
        try:
            tree = ProcessTree(process.pid, marker)
        except BaseException:
            # Setup failed (Windows job object): the child is still suspended; only our
            # own subprocess handle can terminate and reap it.
            with contextlib.suppress(OSError):
                process.kill()
            with contextlib.suppress(OSError, TimeoutError):
                await asyncio.wait_for(process.wait(), 5)
            raise
        self._active.add(tree)
        assert process.stdout is not None and process.stderr is not None
        # Çıktı tampona biz okuruz: zaman aşımında o ana kadar basılan kısım kaybolmasın.
        out, err = HeadTail(), HeadTail()
        pumps = asyncio.ensure_future(
            asyncio.gather(_pump(process.stdout, out), _pump(process.stderr, err))
        )
        timed_out = left_behind = survivors = False
        try:
            try:
                await asyncio.wait_for(_exited(process), timeout_seconds)
            except TimeoutError:
                timed_out = True
                survivors = not await asyncio.to_thread(tree.stop)
                await _exited(process)
            else:
                try:
                    await asyncio.wait_for(asyncio.shield(pumps), ORPHAN_GRACE_SECONDS)
                except TimeoutError:  # bash bitti, bıraktığı süreç boruyu tutuyor
                    left_behind = True
                    survivors = not await asyncio.to_thread(tree.stop)
            await _drain(pumps)
        except asyncio.CancelledError:
            tree.kill()
            await _drain(pumps)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(process.wait(), 5)
            raise
        finally:
            self._active.discard(tree)
            self._keep_or_close(tree)
        return CommandResult(
            stdout=out.text(),
            stderr=err.text(),
            exit_code=None if timed_out else process.returncode,
            timed_out=timed_out,
            left_behind=left_behind,
            survivors=survivors,
            dropped_bytes=out.parts()[2] + err.parts()[2],
        )

    def start(self, command: str) -> BackgroundJob:
        """Komutu arka plan işi olarak başlatır; bitmesi beklenmez."""
        if self._bash is None:
            raise FileNotFoundError(
                "bash not found; on Windows, Git for Windows must be installed."
            )
        argv = [str(self._bash), "-c", command]
        env, _ = self._marked_environment()
        return self.jobs.start(command, argv, self._root, env)

    def _keep_or_close(self, tree: ProcessTree) -> None:
        """Ağaçta hâlâ süreç varsa (çıktısı dosyaya yönlendirilmiş `&` işi) tutamaç saklanır;
        Windows'ta tutamacı kapatmak onları da öldürürdü."""
        still: list[ProcessTree] = []
        for kept in self._kept:
            if kept.alive():
                still.append(kept)
            else:
                kept.close()
        self._kept = still
        if tree.alive():
            self._kept.append(tree)
        else:
            tree.close()


async def _exited(process: asyncio.subprocess.Process) -> None:
    """Sürecin kendisi bitince döner. `process.wait()` borular kapanana kadar da bekler;
    `&` ile bırakılan torun boruyu tutarsa bash'in bittiği görülemezdi."""
    while process.returncode is None:
        await asyncio.sleep(0.05)


async def _pump(stream: asyncio.StreamReader, buffer: HeadTail) -> None:
    while chunk := await stream.read(65536):
        buffer.write(chunk)


async def _drain(reader: "asyncio.Future[Any]") -> None:
    """Öldürülen sürecin borusu kapanınca okuma biter; kopuk bir torun boruyu tutarsa bırakılır."""
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(reader, 5)


# --------------------------------------------------------------------------- exit cleanup

_LIVE: "weakref.WeakSet[LocalEnvironment]" = weakref.WeakSet()
_hooks = {"atexit": False, "signals": False}


def shutdown_all() -> None:
    """Stops the commands and jobs of every live environment (atexit, SIGTERM, SIGHUP)."""
    for environment in list(_LIVE):
        environment.shutdown()


def _on_signal(signum: int, frame: FrameType | None) -> None:
    del frame
    shutdown_all()
    signal.signal(signum, signal.SIG_DFL)  # then die of the signal as the caller expects
    os.kill(os.getpid(), signum)


def _install_exit_hooks() -> None:
    """atexit plus SIGTERM/SIGHUP handlers; a handler someone else installed is left alone
    (that owner should call `shutdown_all()` itself)."""
    if not _hooks["atexit"]:
        _hooks["atexit"] = True
        atexit.register(shutdown_all)
    if _hooks["signals"] or threading.current_thread() is not threading.main_thread():
        return
    _hooks["signals"] = True
    for name in ("SIGTERM", "SIGHUP"):
        signum = getattr(signal, name, None)
        if signum is not None and signal.getsignal(signum) == signal.SIG_DFL:
            signal.signal(signum, _on_signal)
