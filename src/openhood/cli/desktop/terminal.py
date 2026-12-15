"""The agent's background jobs, for the terminal page (pure; no Qt).

Reading is non-consuming: the model reads a job's output piece by piece (`job_output`), and a page
that only shows it must not take pieces away from the model. Stopping from here leaves the output
the model has not read yet as it was.
"""

import asyncio
from dataclasses import dataclass

from openhood.cli.commands import ChatSession

MAX_SHOWN = 20_000  # the last characters of a job's output that the page shows


@dataclass(frozen=True)
class JobRow:
    job_id: str
    command: str
    running: bool
    exit_code: int | None
    output: str


def job_rows(session: ChatSession) -> list[JobRow]:
    table = session.tools.jobs
    if table is None:
        return []
    rows: list[JobRow] = []
    for job in table.all():
        seen = job.peek()
        rows.append(
            JobRow(job.job_id, job.command, seen.running, seen.exit_code, seen.text[-MAX_SHOWN:])
        )
    return rows


async def stop_job(session: ChatSession, job_id: str) -> bool:
    """Stops one job of this session; False when there is no such job or it already ended."""
    table = session.tools.jobs
    job = table.get(job_id) if table is not None else None
    if job is None or job.exit_code is not None:
        return False
    await asyncio.to_thread(job.stop, keep_unread=True)
    return True
