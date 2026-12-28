"""The jobs that move or delete a title's files (owner 2026-12-28; `move_to.py` and `delete_files.py`): one at a time, kept
in memory and in a small ledger file (`<data>/…json`: this PC's, never in a backup, states and counts and a sentence only,
no name, path or id), read by `GET …/{id}`, stopped by `cancel`, asked to stop when AirGrabber closes. A job the ledger
finds still waiting / moving was cut short by a restart: it turns `failed` with the sentence the service gives.

Moved out of `MoveToService` so Delete uses the same book (Move to's tests are the guard for it). Logs: counts only.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

log = logging.getLogger(__name__)

KEEP_JOBS = 5


@dataclass(slots=True)
class Job:
    id: str
    state: Literal["waiting", "moving", "done", "failed"] = "waiting"
    done: int = 0
    total: int = 0
    percent: int = 0
    problem: str | None = None
    history_id: int | None = None
    moved: int = 0
    title: str = ""  # never stored
    place: str = ""  # never stored
    deleted_id: str | None = None  # Delete's: the group in Deleted files (an id, a number)
    bytes: int = 0  # Delete's: what went aside
    cancel: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task[None] | None = None

    def view(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "done": self.done,
            "total": self.total,
            "percent": self.percent,
            "problem": self.problem,
            "history_id": self.history_id,
        }


class JobBook:
    def __init__(self, ledger: Path | None, *, name: str, closed_text: Callable[[], str]) -> None:
        """`ledger`: the file (None: in memory only). `name`: what logs call these jobs. `closed_text`: the sentence of
        a job cut short by a restart (translated when it is needed)."""
        self._ledger = ledger
        self._name = name
        self._closed_text = closed_text
        self.jobs: dict[str, Job] = {}
        self.cut_short = 0  # jobs the ledger found cut short, at the start
        self._load()

    def add(self, job: Job) -> None:
        self.jobs[job.id] = job
        self._trim()
        self.save()

    def running(self) -> Job | None:
        return next((job for job in self.jobs.values() if job.state in ("waiting", "moving")), None)

    def status(self, job_id: str) -> dict[str, Any] | None:
        job = self.jobs.get(job_id)
        return None if job is None else job.view()

    def get(self, job_id: str) -> Job | None:
        return self.jobs.get(job_id)

    def cancel(self, job_id: str) -> bool:
        """Ask a running job to stop (read between files); False when there is no such running job."""
        job = self.jobs.get(job_id)
        if job is None or job.state not in ("waiting", "moving"):
            return False
        job.cancel.set()
        return True

    async def aclose(self) -> None:
        """Closing: a running job is asked to stop and given a moment (each file stays whole either way)."""
        tasks = [job.task for job in self.jobs.values() if job.task is not None and not job.task.done()]
        for job in self.jobs.values():
            job.cancel.set()
        if tasks:
            _done, pending = await asyncio.wait(tasks, timeout=10)
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.wait(pending, timeout=5)

    # -- the ledger --------------------------------------------------------------------------------------------

    def _trim(self) -> None:
        while len(self.jobs) > KEEP_JOBS:
            gone = next((key for key, job in self.jobs.items() if job.state not in ("waiting", "moving")), None)
            if gone is None:
                break
            del self.jobs[gone]

    def save(self) -> None:
        if self._ledger is None:
            return
        rows = []
        for job in self.jobs.values():
            row: dict[str, Any] = {
                "id": job.id, "state": job.state, "done": job.done, "total": job.total,
                "percent": job.percent, "problem": job.problem, "history_id": job.history_id,
                "moved": job.moved,
            }
            if job.deleted_id is not None:
                row["deleted_id"] = job.deleted_id
            if job.bytes:
                row["bytes"] = job.bytes
            rows.append(row)
        temporary = self._ledger.with_name(self._ledger.name + ".part")
        try:
            temporary.write_text(json.dumps({"jobs": rows}), encoding="utf-8")
            os.replace(temporary, self._ledger)
        except OSError as exc:
            log.warning("%s: the ledger wasn't written (%s)", self._name, type(exc).__name__)

    def _load(self) -> None:
        if self._ledger is None or not self._ledger.is_file():
            return
        try:
            rows = json.loads(self._ledger.read_text(encoding="utf-8"))["jobs"]
            assert isinstance(rows, list)
        except (OSError, ValueError, KeyError, TypeError, AssertionError):
            log.warning("%s: the ledger couldn't be read", self._name)
            return
        for row in rows[-KEEP_JOBS:]:
            try:
                deleted_id = row.get("deleted_id")
                job = Job(
                    str(row["id"]), row["state"], int(row["done"]), int(row["total"]), int(row["percent"]),
                    row["problem"], row["history_id"], int(row["moved"]),
                    deleted_id=None if deleted_id is None else str(deleted_id), bytes=int(row.get("bytes", 0)),
                )
            except (KeyError, TypeError, ValueError, AttributeError):
                continue
            if job.state in ("waiting", "moving"):
                job.state, job.problem = "failed", self._closed_text()
                self.cut_short += 1
            elif job.state not in ("done", "failed"):
                continue
            self.jobs[job.id] = job
        if self.cut_short:
            log.info("%s: %d job(s) were cut short by a restart", self._name, self.cut_short)
            self.save()
