"""The queue between Wally and the helper that runs the user's own Claude Code (tools/claude-helper).

The helper asks Wally for work, so nothing on the server has to accept connections. Jobs live in memory only: a prompt
(masked text) is never written to the database, a backup or a log. A restart of Wally loses the jobs, which the helper reports
as a failure and Wally as "try again". Safe to repeat: the same result delivered twice is accepted once."""
import threading
import time
import uuid

from .errors import AIError

POLL_WAIT = 25          # how long GET /ai/helper/next waits for a job
ALIVE_FOR = 90          # the helper counts as running when it asked for work this recently
PICKUP_WITHIN = 60      # a job nobody took in this time means the helper is not running
KEEP_DONE = 300         # a finished job is remembered this long, so a repeated delivery is still answered
HELPER_ERRORS = {"signed_out": ("auth", "Claude Code on the server is signed out. Sign in again as the helper's own user."),
                 "limit": ("rate_limit", "The limit of your Claude plan was reached. Try again later."),
                 "timeout": ("timeout", "Claude Code did not answer in time."),
                 "failed": ("failed", "Claude Code could not do this job.")}


class HelperJob:
    def __init__(self, prompt: str, schema: dict, timeout: int):
        self.id = uuid.uuid4().hex
        self.prompt, self.schema, self.timeout = prompt, schema, timeout
        self.taken_at = None
        self.cancelled = False
        self.result = None          # {"ok": bool, "output": dict | None, "error": str | None}
        self.finished_at = None
        self.created = time.monotonic()


class Queue:
    def __init__(self):
        self.cv = threading.Condition()
        self.jobs: dict[str, HelperJob] = {}
        self.last_poll = 0.0

    # ---- Wally's side ----
    def running(self) -> bool:
        return time.monotonic() - self.last_poll < ALIVE_FOR

    def submit(self, prompt: str, schema: dict, timeout: int) -> HelperJob:
        job = HelperJob(prompt, schema, timeout)
        with self.cv:
            self._purge()
            self.jobs[job.id] = job
            self.cv.notify_all()
        return job

    def wait(self, job: HelperJob, should_stop=lambda: False) -> dict:
        """The helper's result for `job`. Raises AIError when nobody takes it, it takes too long, or the job is cancelled."""
        try:
            while True:
                with self.cv:
                    if job.result is not None: return job.result
                    now = time.monotonic()
                    if job.taken_at is None and now - job.created > PICKUP_WITHIN:
                        raise AIError("unavailable", "The Claude helper is not running on the server. Start it, then try again.")
                    if job.taken_at is not None and now - job.taken_at > job.timeout + 30:
                        raise AIError("timeout", "Claude Code did not answer in time.")
                    if should_stop():
                        job.cancelled = True
                        raise AIError("failed", "cancelled")
                    self.cv.wait(0.5)
        finally:
            with self.cv:
                if job.result is None: job.cancelled = True   # the helper stops a run nobody waits for
                job.finished_at = job.finished_at or time.monotonic()

    # ---- the helper's side ----
    def take(self) -> HelperJob | None:
        """The oldest job nobody took, or None."""
        with self.cv:
            self.last_poll = time.monotonic()
            for job in sorted(self.jobs.values(), key=lambda j: j.created):
                if job.taken_at is None and job.result is None and not job.cancelled:
                    job.taken_at = time.monotonic()
                    return job
        return None

    def get(self, job_id: str) -> HelperJob | None:
        with self.cv:
            self._purge()
            return self.jobs.get(job_id)

    def finish(self, job_id: str, ok: bool, output, error: str | None) -> bool | None:
        """True when stored, False for a repeat of a result already stored, None for a job that is not known."""
        with self.cv:
            job = self.jobs.get(job_id)
            if job is None: return None
            if job.result is not None: return False
            job.result = {"ok": bool(ok), "output": output if ok else None, "error": None if ok else (error if error in HELPER_ERRORS else "failed")}
            job.finished_at = time.monotonic()
            self.cv.notify_all()
            return True

    def _purge(self):
        now = time.monotonic()
        for k in [k for k, j in self.jobs.items() if j.finished_at is not None and now - j.finished_at > KEEP_DONE]:
            del self.jobs[k]


QUEUE = Queue()
