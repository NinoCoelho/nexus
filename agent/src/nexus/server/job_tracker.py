"""In-memory registry of running background jobs (chat turns, subagents,
terminals, dreams, heartbeats) for the global running-tasks indicator.

Each job has a type, label, originating session, optional kill callback,
and a started-at timestamp. The tracker publishes ``job_started`` /
``job_done`` events to the global SSE notification channel so the UI's
spinner stays live without polling.
"""

from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Awaitable

log = logging.getLogger(__name__)


@dataclass
class Job:
    id: str
    type: str
    label: str
    session_id: str | None
    started_at: float = field(default_factory=time.time)
    kill_fn: Callable[[], Awaitable[None]] | None = None
    extra: dict[str, Any] = field(default_factory=dict)


class JobTracker:
    def __init__(self) -> None:
        self._jobs: dict[str, Job] = {}

    def start(
        self,
        *,
        type: str,
        label: str,
        session_id: str | None = None,
        kill_fn: Callable[[], Awaitable[None]] | None = None,
        extra: dict[str, Any] | None = None,
        publish_fn: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> str:
        job_id = uuid.uuid4().hex[:12]
        job = Job(
            id=job_id,
            type=type,
            label=label,
            session_id=session_id,
            kill_fn=kill_fn,
            extra=extra or {},
        )
        self._jobs[job_id] = job
        if publish_fn is not None:
            publish_fn("job_started", self._job_to_dict(job))
        return job_id

    def done(
        self,
        job_id: str,
        *,
        publish_fn: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> None:
        job = self._jobs.pop(job_id, None)
        if job is None:
            return
        if publish_fn is not None:
            publish_fn("job_done", {"job_id": job_id, "type": job.type})

    def list_jobs(self) -> list[dict[str, Any]]:
        now = time.time()
        return [
            {**self._job_to_dict(j), "elapsed_seconds": round(now - j.started_at, 1)}
            for j in self._jobs.values()
        ]

    async def kill(self, job_id: str) -> bool:
        job = self._jobs.get(job_id)
        if job is None:
            return False
        if job.kill_fn is not None:
            try:
                await job.kill_fn()
            except Exception:
                log.exception("kill_fn failed for job %s", job_id)
        self._jobs.pop(job_id, None)
        return True

    def get(self, job_id: str) -> Job | None:
        return self._jobs.get(job_id)

    @staticmethod
    def _job_to_dict(job: Job) -> dict[str, Any]:
        return {
            "id": job.id,
            "type": job.type,
            "label": job.label,
            "session_id": job.session_id,
            "extra": job.extra,
            "started_at": job.started_at,
        }


# ── Process-global handle ────────────────────────────────────────────────
#
# The tracker normally travels by dependency injection
# (``deps.get_job_tracker`` reads ``request.app.state``), which works for
# anything serving a request. Background work has no request: a coordinator
# sweep, a calendar fire, a kanban lane auto-run and a dashboard operation all
# reach ``run_background_turn`` from a heartbeat driver or a detached task. They
# were therefore invisible in the running-tasks indicator — the one place a
# user looks to find out what the machine is doing unasked.
#
# Same shape as ``coordinator.get_service()`` / ``context_tool`` use: set once
# at app construction, read through an accessor that tolerates being unset so
# tests and CLI paths keep working untracked.

_TRACKER: JobTracker | None = None
_PUBLISH: Callable[[str, dict[str, Any]], None] | None = None


def set_global_tracker(
    tracker: JobTracker | None,
    publish_fn: Callable[[str, dict[str, Any]], None] | None = None,
) -> None:
    """Install the process-wide tracker used by request-less background work."""
    global _TRACKER, _PUBLISH
    _TRACKER = tracker
    _PUBLISH = publish_fn


def get_global_tracker() -> tuple[JobTracker | None, Callable[[str, dict[str, Any]], None] | None]:
    """The installed tracker and its publisher, either possibly ``None``."""
    return _TRACKER, _PUBLISH


class track_job:
    """Context manager registering a job for the duration of a block.

    Inert when no global tracker is installed, so callers need no branching.
    Failures are swallowed: a bookkeeping problem must never take down the
    work being tracked.
    """

    def __init__(self, *, type: str, label: str, session_id: str | None = None) -> None:
        self._type = type
        self._label = label
        self._session_id = session_id
        self._job_id: str | None = None

    def __enter__(self) -> str | None:
        tracker, publish = get_global_tracker()
        if tracker is None:
            return None
        try:
            self._job_id = tracker.start(
                type=self._type,
                label=self._label,
                session_id=self._session_id,
                publish_fn=publish,
            )
        except Exception:
            log.debug("job tracking start failed", exc_info=True)
        return self._job_id

    def __exit__(self, *exc: Any) -> None:
        if self._job_id is None:
            return
        tracker, publish = get_global_tracker()
        if tracker is None:
            return
        try:
            tracker.done(self._job_id, publish_fn=publish)
        except Exception:
            log.debug("job tracking finish failed", exc_info=True)
