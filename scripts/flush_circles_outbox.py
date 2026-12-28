"""Deliver whatever is queued for Circles. Run this on a schedule.

    python3 scripts/flush_circles_outbox.py            # send what is due
    python3 scripts/flush_circles_outbox.py --status   # look, send nothing

THIS IS THE THING THAT MAKES "A LEAD IS NEVER LOST" TRUE IN PRACTICE. The
website queues every event and deliberately does not send it inline with the
visitor's request -- so if nothing ever runs this, the queue grows forever and
the member's page stays empty while the leads themselves sit safely in the
database. Set it up as a Render cron job (every 5 minutes is plenty) or run it
from any scheduler that can reach this environment.

Safe to run concurrently with itself in the sense that matters: a duplicate
delivery is harmless, because every event Circles accepts is idempotent (leads
key on website_lead_id, visit rollups carry the day's absolute total, the
project list is a full snapshot). Two overlapping runs can send the same event
twice; neither double-counts anything.

It never raises on a delivery failure -- a failure is a recorded retry, which
is the whole design. A non-zero exit means something is wrong with the
configuration or the database, not that Circles was down.
"""

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv            # noqa: E402

load_dotenv()

from app import app                        # noqa: E402
from models import CirclesOutbox           # noqa: E402
import circles_sync                        # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--status", action="store_true",
                        help="report the queue and exit without sending")
    parser.add_argument("--limit", type=int, default=200,
                        help="most events to send in one run (default 200)")
    args = parser.parse_args()

    with app.app_context():
        waiting = CirclesOutbox.query.filter(CirclesOutbox.delivered_at.is_(None)).count()
        exhausted = CirclesOutbox.query.filter(
            CirclesOutbox.delivered_at.is_(None),
            CirclesOutbox.attempts >= app.config["LATEST_SYNC_MAX_ATTEMPTS"]).count()
        print(f"queued: {waiting}   out of retries: {exhausted}")

        if not app.config.get("LATEST_SYNC_SECRET"):
            # Not an error. Events keep queueing and go out once the variable
            # is set; saying so plainly is better than a stack trace.
            print("LATEST_SYNC_SECRET is not set -- nothing is being sent. "
                  "Events are queued and will go out once it is configured.")
            return 0

        if args.status:
            if exhausted:
                print("Some events have run out of retries. They are still stored; "
                      "fix the cause, then clear their attempts to try again.")
            return 0

        # Bring the auto-added launches up to date first. This and the admin
        # page are the only two places it runs, so without this the list only
        # refreshes when someone opens the admin.
        added, deactivated, reactivated = app.reconcile_latest_launches()
        if added or deactivated or reactivated:
            print(f"launches: +{added} added, {deactivated} hidden, {reactivated} back")

        # Roll yesterday's and today's visits up before sending, so the
        # member's visit count moves on the same schedule as their leads.
        circles_sync.queue_visit_rollup()
        sent, failed = circles_sync.deliver_pending(limit=args.limit)
        print(f"sent: {sent}   failed (will retry): {failed}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
