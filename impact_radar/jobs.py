"""Persistent job runner.

A job is a list of (step, item) rows persisted in `job_step`. Each item is
executed at most until it reaches `done`; derived writes are idempotent
(deterministic IDs + delete/re-insert per scope), so re-running an item that
was interrupted after its data commit but before being marked done is safe.

- timeout: whole-job deadline, checked cooperatively between items and passed
  down to isolated parser subprocesses as their remaining time budget.
- cancel: `cancel_requested` flag, checked between items.
- retries: bounded (`max_retries`) for transient errors (OSError, sqlite busy).
- one failing item never aborts the remaining items; job ends `partial`.
- resume: failed / pending items are retried; done items are skipped, except that
  analysis and export run again when a file is (re)imported, because they depend on it.
"""
from __future__ import annotations

import logging
import sqlite3
import threading
import time
import uuid

from .app import App, InputError
from .db import dumps, loads, now_iso

log = logging.getLogger("impact_radar.jobs")

TERMINAL = {"succeeded", "partial", "failed", "cancelled", "timed_out"}


class JobCancelled(Exception):
    pass


class JobTimeout(Exception):
    pass


class SimulatedCrash(BaseException):
    """Test hook: emulate the process dying (job status is left 'running')."""


TRANSIENT = (OSError, sqlite3.OperationalError, TimeoutError)


class JobContext:
    def __init__(self, app: App, job_id: str, timeout_s: float):
        self.app, self.job_id = app, job_id
        self.deadline = time.monotonic() + timeout_s

    def remaining(self) -> float:
        return self.deadline - time.monotonic()

    def check(self) -> None:
        with self.app.db.connect() as c:
            c.execute("UPDATE job SET heartbeat_at=? WHERE id=?", (now_iso(), self.job_id))
            row = c.execute("SELECT cancel_requested FROM job WHERE id=?", (self.job_id,)).fetchone()
        if row["cancel_requested"]:
            raise JobCancelled()
        if self.remaining() <= 0:
            raise JobTimeout()


class Runner:
    def __init__(self, app: App, step_impls: dict | None = None):
        from .pipeline import STEP_IMPLS
        self.app = app
        self.impls = step_impls or STEP_IMPLS
        self._lock = threading.Lock()

    # ---------------------------------------------------------- lifecycle
    def create(self, project_id: str, kind: str, params: dict, steps: list[tuple[str, str]],
               timeout_s: float = 1800.0, max_retries: int = 2) -> str:
        job_id = f"job_{uuid.uuid4().hex[:16]}"
        with self.app.db.connect() as c:
            c.execute("""INSERT INTO job(id, project_id, kind, params_json, status, created_at, timeout_s, max_retries)
                         VALUES (?,?,?,?,?,?,?,?)""",
                      (job_id, project_id, kind, dumps(params), "queued", now_iso(), timeout_s, max_retries))
            for n, (step, item) in enumerate(steps):
                c.execute("INSERT INTO job_step(job_id, ord, step, item, status) VALUES (?,?,?,?, 'pending')",
                          (job_id, n, step, item))
        return job_id

    def cancel(self, job_id: str) -> None:
        with self.app.db.connect() as c:
            c.execute("UPDATE job SET cancel_requested=1 WHERE id=?", (job_id,))
            c.execute("UPDATE job SET status='cancelled', finished_at=? WHERE id=? AND status IN ('queued','interrupted')",
                      (now_iso(), job_id))

    def recover_interrupted(self) -> list[str]:
        """Called at process start: jobs left 'running' by a dead process."""
        with self.app.db.connect() as c:
            ids = [r[0] for r in c.execute("SELECT id FROM job WHERE status='running'")]
            c.execute("UPDATE job SET status='interrupted', error='上次執行中斷（程式結束或當機），可續跑' "
                      "WHERE status='running'")
            c.execute("UPDATE job_step SET status='pending' WHERE status='running'")
        return ids

    def requeue(self, job_id: str) -> None:
        with self.app.db.connect() as c:
            job = c.execute("SELECT * FROM job WHERE id=?", (job_id,)).fetchone()
            if job is None:
                raise InputError("找不到工作")
            if job["status"] == "running":
                raise InputError("工作執行中")
            c.execute("UPDATE job_step SET status='pending', attempts=0, error=NULL WHERE job_id=? AND status IN ('failed','running')",
                      (job_id,))
            c.execute("""UPDATE job_step SET status='pending', attempts=0, error=NULL, outcome=NULL
                         WHERE job_id=? AND step IN ('analyze','export') AND EXISTS
                         (SELECT 1 FROM job_step s WHERE s.job_id=job_step.job_id AND s.step='ingest' AND s.status='pending')""",
                      (job_id,))
            c.execute("UPDATE job SET status='queued', cancel_requested=0, error=NULL, finished_at=NULL WHERE id=?",
                      (job_id,))

    def resume(self, job_id: str, crash_after: int | None = None) -> str:
        self.requeue(job_id)
        return self.run(job_id, crash_after=crash_after)

    # ---------------------------------------------------------- execution
    def run(self, job_id: str, crash_after: int | None = None) -> str:
        db = self.app.db
        with db.connect() as c:
            job = c.execute("SELECT * FROM job WHERE id=?", (job_id,)).fetchone()
            if job is None or job["status"] not in ("queued", "interrupted"):
                return job["status"] if job else "missing"
            c.execute("UPDATE job SET status='running', started_at=COALESCE(started_at, ?), heartbeat_at=? WHERE id=?",
                      (now_iso(), now_iso(), job_id))
        params = loads(job["params_json"], {})
        ctx = JobContext(self.app, job_id, job["timeout_s"])
        done_count = 0
        try:
            steps = db.query("SELECT * FROM job_step WHERE job_id=? AND status!='done' ORDER BY ord", (job_id,))
            for st in steps:
                ctx.check()
                self._run_item(ctx, job, params, st)
                done_count += 1
                if crash_after is not None and done_count >= crash_after:
                    raise SimulatedCrash()
        except JobCancelled:
            return self._finish(job_id, "cancelled", "使用者取消")
        except JobTimeout:
            return self._finish(job_id, "timed_out", f"超過工作時限 {job['timeout_s']:.0f} 秒")
        failed = db.query("SELECT step, item, error FROM job_step WHERE job_id=? AND status='failed'", (job_id,))
        if not failed:
            return self._finish(job_id, "succeeded", None)
        fatal = any(f["step"] == "analyze" for f in failed)
        msg = "；".join(f"{f['step']}[{f['item']}]：{f['error']}" for f in failed)[:2000]
        return self._finish(job_id, "failed" if fatal else "partial", msg)

    def _run_item(self, ctx: JobContext, job, params: dict, st) -> None:
        db = self.app.db
        impl = self.impls[st["step"]]
        attempts = st["attempts"]
        while True:
            attempts += 1
            with db.connect() as c:
                c.execute("UPDATE job_step SET status='running', attempts=?, started_at=? WHERE job_id=? AND step=? AND item=?",
                          (attempts, now_iso(), job["id"], st["step"], st["item"]))
            try:
                outcome = impl(self.app, ctx, job, params, st["item"])
            except (JobCancelled, JobTimeout):
                with db.connect() as c:
                    c.execute("UPDATE job_step SET status='pending' WHERE job_id=? AND step=? AND item=?",
                              (job["id"], st["step"], st["item"]))
                raise
            except InputError as exc:
                self._mark(job["id"], st, "failed", None, str(exc))
                return
            except TRANSIENT as exc:
                if attempts <= job["max_retries"]:
                    log.warning("job=%s step=%s item=%s transient error, retry %d", job["id"], st["step"], st["item"], attempts)
                    time.sleep(min(2.0, 0.2 * 2 ** (attempts - 1)))
                    continue
                self._mark(job["id"], st, "failed", None, f"{type(exc).__name__}（已重試 {attempts - 1} 次）")
                return
            except Exception as exc:  # unexpected bug: record, don't retry, continue with other items
                log.exception("job=%s step=%s item=%s failed", job["id"], st["step"], st["item"])
                self._mark(job["id"], st, "failed", None, f"{type(exc).__name__}: {str(exc)[:300]}")
                return
            status = "failed" if outcome and outcome.get("failed") else "done"
            self._mark(job["id"], st, status, outcome, outcome.get("error") if outcome else None)
            return

    def _mark(self, job_id, st, status, outcome, error) -> None:
        with self.app.db.connect() as c:
            c.execute("UPDATE job_step SET status=?, outcome=?, error=?, finished_at=? WHERE job_id=? AND step=? AND item=?",
                      (status, dumps(outcome) if outcome is not None else None, error, now_iso(), job_id,
                       st["step"], st["item"]))

    def _finish(self, job_id: str, status: str, error: str | None) -> str:
        with self.app.db.connect() as c:
            c.execute("UPDATE job SET status=?, error=?, finished_at=? WHERE id=?", (status, error, now_iso(), job_id))
        return status

    def run_in_background(self, job_id: str) -> threading.Thread:
        t = threading.Thread(target=self.run, args=(job_id,), name=f"job-{job_id}", daemon=True)
        t.start()
        return t
