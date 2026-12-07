"""job_output ve job_stop: bash'in `background: true` ile başlattığı işleri izler ve durdurur.

Okuma yalnız son okumadan bu yana gelen çıktıyı verir; model aynı log'u tekrar tekrar
bağlama taşımaz. `wait_seconds` yeni çıktı ya da iş bitişi gelene kadar bekler: "sunucu
hazır mı?" için döngüde art arda çağırmak yerine tek çağrı yeter.
"""

import asyncio
import threading

from pydantic import Field

from openhood.environments.jobs import JobTable
from openhood.tools.base import StrictParams, Tool, ToolError, ToolOutput, short
from openhood.tools.bash import job_text


class JobOutputParams(StrictParams):
    job_id: str = Field(default="", description="Job id (e.g. j1); empty: list all jobs")
    wait_seconds: int = Field(
        default=0, ge=0, le=60, description="Maximum wait for new output or exit (seconds)"
    )


class JobOutput(Tool[JobOutputParams]):
    name = "job_output"
    description = (
        "Returns a background job's output since the last read and its status; "
        "lists the jobs when job_id is empty."
    )
    params_model = JobOutputParams
    category = "read"
    parallel_safe = False  # reading advances the job's output cursor

    def __init__(self, jobs: JobTable) -> None:
        self._jobs = jobs

    def describe(self, params: JobOutputParams) -> str:
        return params.job_id or "işler"

    async def run(self, params: JobOutputParams) -> ToolOutput:
        if not params.job_id:
            jobs = self._jobs.all()
            if not jobs:
                return ToolOutput("No background jobs.", summary="iş yok", details={"jobs": 0})
            lines = [
                f"{job.job_id} · "
                + ("running" if job.exit_code is None else f"finished ({job.exit_code})")
                + f" · {short(job.command, 80)}"
                for job in jobs
            ]
            return ToolOutput(
                "\n".join(lines), summary=f"{len(jobs)} iş", details={"jobs": len(jobs)}
            )
        job = self._jobs.get(params.job_id)
        if job is None:
            raise ToolError(f"{params.job_id}: no such job; leave job_id empty to list jobs.")
        if params.wait_seconds:
            # Waiting never moves the read position; a cancelled wait leaves the output unread.
            stop = threading.Event()
            try:
                await asyncio.to_thread(job.wait, params.wait_seconds, stop)
            except BaseException:
                stop.set()
                raise
        output = job.take()
        state = "running" if output.running else f"finished, exit code {output.exit_code}"
        return ToolOutput(
            f"{job.job_id} · {state}\n{job_text(output)}",
            summary=f"{job.job_id} · {state} · {len(output.text):,} karakter".replace(",", "."),
            details={"job_id": job.job_id, "running": output.running, "chars": len(output.text)},
        )


class JobStopParams(StrictParams):
    job_id: str = Field(description="Id of the job to stop (e.g. j1)")


class JobStop(Tool[JobStopParams]):
    name = "job_stop"
    description = (
        "Stops a background job together with every process it started; returns its last output."
    )
    params_model = JobStopParams
    category = "exec"

    def __init__(self, jobs: JobTable) -> None:
        self._jobs = jobs

    def describe(self, params: JobStopParams) -> str:
        return params.job_id

    async def run(self, params: JobStopParams) -> ToolOutput:
        job = self._jobs.get(params.job_id)
        if job is None:
            raise ToolError(f"{params.job_id}: no such job.")
        if job.exit_code is not None:
            output = await asyncio.to_thread(job.read)
            head = f"{job.job_id} had already finished (exit code {output.exit_code})."
        else:
            output = await asyncio.to_thread(job.stop)
            head = f"{job.job_id} stopped."
        return ToolOutput(
            f"{head}\n{job_text(output, label='last output')}",
            summary=f"{job.job_id} · durdu",
            details={"job_id": job.job_id, "exit_code": output.exit_code},
        )
