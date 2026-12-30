"""Runs the Circles sync on a timer inside the web service.

WHY THIS EXISTS RATHER THAN A CRON SERVICE: the work is small and the
alternative was a second Render service. The cost of doing it in-process is
that there are several gunicorn workers, each with its own thread, and during
a redeploy old and new workers overlap -- so "only one run at a time" has to
be enforced across processes, not within one. JobLock is that enforcement.

THREE RULES THIS FILE IS BUILT AROUND:

  1. A VISITOR'S REQUEST IS NEVER INVOLVED. The work happens on a daemon
     thread that sleeps between ticks. Nothing is hooked onto a request, so
     no page can be made slower, and no page can fail because the sync did.

  2. NOTHING ESCAPES. run_due_job() catches everything, including the
     unexpected, records it, and returns. An exception reaching the thread's
     loop would kill the thread silently and the sync would simply stop
     happening, with the site up and nothing to show for it -- the worst
     possible failure because it looks like success.

  3. A FAILED RUN IS JUST A LATER RUN. next_run_at is advanced whether the
     job succeeded or failed, so a job that throws every time retries on the
     normal cycle instead of either stopping or spinning.

The lock and the thread are deliberately separable: every rule above is
tested by calling run_due_job() directly, with no thread and no sleeping.
"""

import os
import socket
import threading
import time
from datetime import datetime, timedelta

from models import db, JobLock

JOB_NAME = "circles_sync"
# How often the work actually runs, across the whole service.
INTERVAL_SECONDS = 300
# How long a worker may hold the lock before another may assume it died. Must
# comfortably exceed a real run: a lease that expires mid-run would let a
# second worker in, which is the thing the lock exists to prevent. A run is
# seconds; this is minutes.
LEASE_SECONDS = 600
# How often a thread wakes to ask "is it due yet?". Shorter than the interval
# so that a worker starting mid-cycle does not add most of an interval to the
# delay, and long enough that the question itself costs nothing.
TICK_SECONDS = 60

_started = False
_start_lock = threading.Lock()


def _owner():
    return f"{socket.gethostname()}:{os.getpid()}"


def _ensure_row(now):
    """Make sure the job's row exists. Races are expected -- several workers
    start at once on a deploy -- so a duplicate insert is caught and treated
    as success, which is what it is."""
    row = db.session.get(JobLock, JOB_NAME)
    if row is not None:
        return row
    try:
        # next_run_at in the past so the first tick after a deploy runs
        # rather than waiting out a full interval.
        db.session.add(JobLock(name=JOB_NAME, next_run_at=now - timedelta(seconds=1)))
        db.session.commit()
    except Exception:
        # Another worker inserted it between the read and the write.
        db.session.rollback()
    return db.session.get(JobLock, JOB_NAME)


def acquire(now=None, lease_seconds=None):
    """Take the lock if the job is due and nobody holds it.

    One conditional UPDATE decides it. Checking in Python and then writing
    would be a read-then-write race between workers -- exactly the case this
    is for -- so the condition lives in the WHERE clause and the database
    settles it. rowcount tells us who won.
    """
    now = now or datetime.utcnow()
    # Read the module constants at CALL time, not as default arguments. A
    # default is bound once at import, so tuning INTERVAL_SECONDS or
    # LEASE_SECONDS afterwards would appear to work and silently do nothing --
    # which is exactly what happened the first time this was run with a
    # shortened interval to watch it tick.
    lease_seconds = LEASE_SECONDS if lease_seconds is None else lease_seconds
    if _ensure_row(now) is None:
        return False
    updated = (db.session.query(JobLock)
               .filter(JobLock.name == JOB_NAME,
                       db.or_(JobLock.locked_until.is_(None), JobLock.locked_until <= now),
                       db.or_(JobLock.next_run_at.is_(None), JobLock.next_run_at <= now))
               .update({"locked_until": now + timedelta(seconds=lease_seconds),
                        "owner": _owner()},
                       synchronize_session=False))
    db.session.commit()
    return updated == 1


def release(success, error=None, now=None, interval_seconds=None):
    """Give the lock back and schedule the next run.

    next_run_at moves on either way. A job that fails every cycle must keep
    retrying on the cycle, not stop and not hammer.
    """
    now = now or datetime.utcnow()
    interval_seconds = INTERVAL_SECONDS if interval_seconds is None else interval_seconds
    row = db.session.get(JobLock, JOB_NAME)
    if row is None:
        return
    row.locked_until = None
    row.next_run_at = now + timedelta(seconds=interval_seconds)
    row.runs = (row.runs or 0) + 1
    if success:
        row.last_success_at = now
        row.last_error = None
    else:
        row.last_error = (str(error) or "unknown")[:500]
        row.last_error_at = now
    db.session.commit()


def status():
    row = db.session.get(JobLock, JOB_NAME)
    if row is None:
        return {"last_success_at": None, "last_error": None, "last_error_at": None,
                "next_run_at": None, "runs": 0, "held_by": None}
    return {"last_success_at": row.last_success_at, "last_error": row.last_error,
            "last_error_at": row.last_error_at, "next_run_at": row.next_run_at,
            "runs": row.runs or 0,
            "held_by": row.owner if (row.locked_until and row.locked_until > datetime.utcnow())
            else None}


def run_due_job(app, work=None, now=None):
    """One tick. Returns 'ran', 'skipped' or 'failed'.

    NOTHING RAISES OUT OF HERE. The caller is a bare loop on a daemon thread;
    an exception climbing out of it kills that thread and the sync quietly
    stops for the life of the process.
    """
    now = now or datetime.utcnow()
    try:
        if not acquire(now=now):
            return "skipped"
    except Exception as exc:                        # noqa: BLE001
        # Could not even reach the lock -- database asleep, connection reset.
        # Nothing was taken, so nothing needs releasing; the next tick retries.
        app.logger.warning("circles sync: could not take the lock: %s", exc)
        try:
            db.session.rollback()
        except Exception:
            pass
        return "failed"

    try:
        work = work or _default_work
        work(app)
    except Exception as exc:                        # noqa: BLE001
        app.logger.exception("circles sync: run failed")
        try:
            db.session.rollback()
            release(False, error=exc, now=now)
        except Exception:
            app.logger.exception("circles sync: could not record the failure")
        return "failed"

    try:
        release(True, now=now)
    except Exception:
        app.logger.exception("circles sync: ran but could not record success")
        return "failed"
    return "ran"


def _default_work(app):
    """The same two steps scripts/flush_circles_outbox.py performs, in the
    same order: bring the launches up to date, then send what is queued."""
    import circles_sync

    added, deactivated, reactivated = app.reconcile_latest_launches()
    if added or deactivated or reactivated:
        app.logger.info("circles sync: launches +%d added, %d hidden, %d back",
                        added, deactivated, reactivated)
    circles_sync.queue_visit_rollup()
    sent, failed = circles_sync.deliver_pending(limit=200)
    if sent or failed:
        app.logger.info("circles sync: %d sent, %d waiting", sent, failed)
    _copy_photos(app)


PHOTO_JOB_NAME = "photo_copy_2"   # _2: the first row is paused by the old all-hosts round
# After a round in which the source refused everything, wait this long before
# trying again. The refusal is the other server's decision; repeating the
# request every five minutes would not change it.
PHOTO_REFUSED_PAUSE_SECONDS = 24 * 3600


def _record_photo_round(summary, now=None):
    """Keeps the outcome of the latest photo round in the job_locks table.

    The log line below is INFO, and production logs start at WARNING, so the
    first time this ran there was no way to tell from outside whether it had
    copied nothing or had not run at all. A row is something both the admin
    page and a database query can read. It is a status note, not a lock:
    nothing ever takes it.
    """
    now = now or datetime.utcnow()
    row = db.session.get(JobLock, PHOTO_JOB_NAME)
    if row is None:
        row = JobLock(name=PHOTO_JOB_NAME)
        db.session.add(row)
    row.runs = (row.runs or 0) + 1
    row.last_success_at = now
    note = (f"copied {summary['copied']}, failed {summary['failed']}, "
            f"left {summary['remaining']}")
    if summary["stopped"]:
        note += f"; stopped: {summary['stopped']}"
    if summary["covers_set"]:
        note += "; cover set: " + ", ".join(summary["covers_set"])
    for failure in summary["failures"][:3]:
        note += f"; {failure['reason']}: {failure['url'][-60:]}"
    row.last_error = note[:500]
    row.last_error_at = now if (summary["failed"] or summary["stopped"]) else row.last_error_at
    if summary.get("refused"):
        row.next_run_at = now + timedelta(seconds=PHOTO_REFUSED_PAUSE_SECONDS)
        row.last_error = ("PAUSED for a day: the source refused every request. "
                          + row.last_error)[:500]
    else:
        row.next_run_at = None
    db.session.commit()


def release_photo_pause():
    row = db.session.get(JobLock, PHOTO_JOB_NAME)
    if row is not None:
        row.next_run_at = None
        db.session.commit()


def _photo_paused(now=None):
    row = db.session.get(JobLock, PHOTO_JOB_NAME)
    return bool(row and row.next_run_at and row.next_run_at > (now or datetime.utcnow()))


def photo_status():
    row = db.session.get(JobLock, PHOTO_JOB_NAME)
    if row is None:
        return None
    return {"at": row.last_success_at, "note": row.last_error, "runs": row.runs or 0}


def _copy_photos(app):
    """Third step, and the only one unrelated to Circles: bring a few outside
    photos onto our own disk (see _copy_outside_photos in app.py). It rides on
    this job because it needs exactly what the job already has -- one run at a
    time across every worker, off the request path -- and a second scheduler
    would be a second thing to keep alive.

    It runs LAST and swallows its own failure, so a photo that cannot be
    copied can never mark the Circles sync as failed or hold it up.
    """
    try:
        if app.config.get("IMAGE_AUTO_COPY_BATCH", 0) <= 0 or _photo_paused():
            return
        summary = app.copy_outside_photos()
        _record_photo_round(summary)
        if summary["failed"] or summary["stopped"]:
            app.logger.warning("photo copy: %d copied, %d failed, %d left%s", summary["copied"],
                               summary["failed"], summary["remaining"],
                               f", stopped: {summary['stopped']}" if summary["stopped"] else "")
    except Exception:                               # noqa: BLE001
        app.logger.exception("photo copy: round failed")
        try:
            db.session.rollback()
        except Exception:
            pass


def _loop(app):
    while True:
        time.sleep(TICK_SECONDS)
        try:
            with app.app_context():
                run_due_job(app)
        except Exception:                           # noqa: BLE001
            # run_due_job already swallows its own errors; this is the last
            # resort for anything outside it (app context, logging itself).
            # The loop must outlive every failure or the sync stops silently.
            try:
                app.logger.exception("circles sync: tick failed")
            except Exception:
                pass


def start(app):
    """Start the background thread once per process.

    Called both at the end of create_app() and from the first request. Under
    gunicorn --preload the app is built in the master and forked, and threads
    do not survive fork -- so the create_app() call starts a thread in a
    process that serves nothing, and the first-request call is what starts it
    in each worker. Without preload the first call is the one that works.
    Both are guarded, so whichever happens first wins and the other is a
    no-op.
    """
    global _started
    if not app.config.get("LATEST_SCHEDULER_ENABLED", True):
        return False
    with _start_lock:
        if _started:
            return False
        _started = True
    thread = threading.Thread(target=_loop, args=(app,), name="circles-sync",
                              daemon=True)   # daemon: never holds up a shutdown
    thread.start()
    app.logger.info("circles sync: scheduler started (every %ds)", INTERVAL_SECONDS)
    return True
