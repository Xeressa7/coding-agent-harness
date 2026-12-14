"""Bir SWE-bench instance'ını openhood'a çözdürür, git diff'i patch olarak çıkarır.

Repoyu bare clone eder (`repos/<repo>.git`), base_commit'te bir git worktree açar
(bugünkü worktree izolasyonu özelliğiyle aynı fikir — burada elle), openhood'u o
worktree'de -p ile çalıştırır, sonra `git diff`'i patch dosyasına yazar.

Kullanım:
    uv run python research_notes/swebench_spike/run_instance.py <instance_id>
    uv run python research_notes/swebench_spike/run_instance.py <instance_id> \
        --model opencode/claude-sonnet-5-5
"""

import argparse
import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).parent
REPOS = HERE / "repos"
PROJECT_ROOT = Path(__file__).resolve().parents[2]
OPENHOOD = PROJECT_ROOT / ".venv" / "Scripts" / "openhood.exe"


def load_instance(instance_id: str) -> dict:
    for line in (HERE / "instances.jsonl").read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        if row["instance_id"] == instance_id:
            return row
    raise SystemExit(f"bulunamadı: {instance_id}")


def ensure_bare_clone(repo: str) -> Path:
    bare = REPOS / (repo.replace("/", "__") + ".git")
    if not bare.exists():
        bare.parent.mkdir(parents=True, exist_ok=True)
        print(f"klonlanıyor: {repo} ...")
        subprocess.run(
            ["git", "clone", "--bare", f"https://github.com/{repo}.git", str(bare)],
            check=True,
        )
    return bare


def ensure_worktree(bare: Path, base_commit: str, instance_id: str) -> Path:
    work = REPOS / "work" / instance_id
    if work.exists():
        return work
    work.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "worktree", "add", "--detach", str(work), base_commit],
        cwd=bare,
        check=True,
    )
    return work


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("instance_id")
    ap.add_argument("--model", default="opencode/claude-sonnet-5-5")
    ap.add_argument("--effort", default="high")
    ap.add_argument("--max-steps", type=int, default=60)
    args = ap.parse_args()

    row = load_instance(args.instance_id)
    bare = ensure_bare_clone(row["repo"])
    work = ensure_worktree(bare, row["base_commit"], args.instance_id)

    prompt = row["problem_statement"]
    print(f"openhood çalışıyor: {args.instance_id} ({args.model}, effort={args.effort}) ...")
    result = subprocess.run(
        [
            str(OPENHOOD),
            "-p",
            prompt,
            "--model",
            args.model,
            "--effort",
            args.effort,
            "--anatomy",
            "bash",
            "--permission-mode",
            "bypassPermissions",
            "--max-steps",
            str(args.max_steps),
        ],
        cwd=work,
        capture_output=True,
        text=True,
        timeout=1800,
    )
    (HERE / f"{args.instance_id}.answer.txt").write_text(result.stdout, encoding="utf-8")
    if result.returncode != 0:
        print(f"UYARI: openhood çıkış kodu {result.returncode}", file=sys.stderr)
        print(result.stderr[-4000:], file=sys.stderr)

    diff = subprocess.run(
        ["git", "diff"], cwd=work, capture_output=True, text=True, encoding="utf-8"
    ).stdout
    out = HERE / f"{args.instance_id}.patch"
    out.write_text(diff, encoding="utf-8")
    print(f"patch -> {out} ({len(diff)} karakter)")


if __name__ == "__main__":
    main()
