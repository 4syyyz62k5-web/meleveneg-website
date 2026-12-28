"""Everything the website tells Circles about the unlisted /latest page.

THE ONE RULE HERE IS THAT A LEAD IS NEVER LOST. A visitor's form must not
fail, hang, or roll back because circles.meleveneg.com is slow or down -- and
that site has been visibly unreliable. So nothing is sent inline with the
visitor's request: queue_* writes a row to circles_outbox in the same
transaction as the lead itself, and delivery happens afterwards, retrying with
backoff. Worst case the backlog grows; nothing disappears.

WHAT LEAVES THIS SERVER IS DELIBERATELY NARROW. Circles is sent the referral
code, the project, a status and a timestamp. It is NOT sent the visitor's
name, phone, email or budget -- not because the member's page hides them, but
because they were never transmitted. That makes requirement 8 a property of
the system rather than a property of one Jinja template in another repo: a bug
over there cannot leak a phone number this side never sent. _lead_payload() is
the single place that decides this, and the test suite asserts the payload
keys exactly so that widening it has to be deliberate.

The signature is HMAC-SHA256 over the exact bytes posted, which is the scheme
Circles already uses for its WhatsApp webhook (api/webhooks.py there), so
there is one verification pattern in that codebase rather than two.
"""

import hashlib
import hmac
import json
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta

from flask import current_app

from models import db, CirclesOutbox, LatestVisit

# Retry schedule in minutes, indexed by attempt number. Front-loaded -- a
# deploy or a restart on the Circles side is over in a minute or two, and that
# is the common case -- then spreading out so a longer outage does not mean
# thousands of pointless requests. Past the end of the list, the last value
# repeats until LATEST_SYNC_MAX_ATTEMPTS.
BACKOFF_MINUTES = [1, 2, 5, 15, 30, 60, 120, 240]


def _signature(secret, body):
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def _lead_payload(lead, project):
    """The whole of what Circles learns about one enquiry.

    Note what is absent: name, phone, email, budget, message. Adding any of
    them here is the only way they could ever reach the member's screen, which
    is exactly why this function is small and tested by key.
    """
    return {
        "type": "lead",
        "lead_id": lead.id,
        "code": lead.ref_code or "",
        "project": (project or {}).get("name", ""),
        "project_id": lead.latest_project_id,
        "status": lead.latest_status or "new",
        "created_at": (lead.created_at or datetime.utcnow()).strftime("%Y-%m-%d %H:%M:%S"),
    }


def queue_lead(lead, project):
    """Queue a new lead. Caller commits -- so the outbox row and the lead row
    land together or not at all, and a crash between them is impossible."""
    if not (lead.ref_code or "").strip():
        # No code means no member to attribute it to. The lead is still saved
        # on this side; there is simply nothing for Circles to be told.
        return None
    row = CirclesOutbox(event_type="lead",
                        payload=json.dumps(_lead_payload(lead, project)))
    db.session.add(row)
    return row


def queue_status(lead):
    """Queue a status change so the member sees the stage move."""
    if not (lead.ref_code or "").strip():
        return None
    row = CirclesOutbox(event_type="lead_status", payload=json.dumps({
        "type": "lead_status",
        "lead_id": lead.id,
        "code": lead.ref_code,
        "status": lead.latest_status or "new",
    }))
    db.session.add(row)
    return row


def queue_projects(projects):
    """Tell Circles which projects are on the page, so a member can share one
    of them individually.

    A SNAPSHOT of the whole visible list, not a change to one row. That makes
    it idempotent -- a redelivery writes the same list again -- and it means a
    delete cannot be missed: whatever is absent from the newest snapshot is
    gone. Only id, name and area travel; this is a public page's contents, and
    nothing here is about a visitor.
    """
    row = CirclesOutbox(event_type="projects", payload=json.dumps({
        "type": "projects",
        "projects": [{"id": p["id"], "name": p["name"], "area": p["area"]}
                     for p in projects],
    }))
    db.session.add(row)
    return row


def queue_visit_rollup(now=None):
    """Roll unreported visits up per code and day, and queue one event each.

    Per day rather than per visit on purpose: the member is shown a count, and
    a row per visitor would hand Circles a browsing log it has no use for.
    Rows are marked reported in the same transaction as the outbox row, so a
    crash mid-way re-rolls the same day rather than dropping or double-counting
    it -- the event carries the day's absolute total, not an increment, so a
    redelivery is harmless.
    """
    now = now or datetime.utcnow()
    pending = LatestVisit.query.filter(LatestVisit.reported_at.is_(None)).all()
    if not pending:
        return []
    totals = {}
    for visit in pending:
        totals.setdefault((visit.code, visit.day), 0)
        totals[(visit.code, visit.day)] += 1
    rows = []
    for (code, day), count in sorted(totals.items()):
        rows.append(CirclesOutbox(event_type="visits", payload=json.dumps({
            "type": "visits", "code": code, "day": day, "count": count,
        })))
    for row in rows:
        db.session.add(row)
    for visit in pending:
        visit.reported_at = now
    db.session.commit()
    return rows


def _post(url, secret, body, timeout):
    request = urllib.request.Request(
        url, data=body,
        headers={"Content-Type": "application/json",
                 "X-Latest-Signature": "sha256=" + _signature(secret, body)})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.status


def deliver_pending(limit=25, now=None, post=None):
    """Send what is queued. Returns (sent, failed).

    Safe to call from anywhere -- a request hook, a cron, a script. Never
    raises: a transport error is a recorded failure and a later retry, not an
    exception climbing into whatever called it.
    """
    now = now or datetime.utcnow()
    secret = current_app.config.get("LATEST_SYNC_SECRET") or ""
    url = current_app.config.get("LATEST_SYNC_URL") or ""
    if not secret or not url:
        # Unconfigured: leave everything queued. This is the state a fresh
        # deploy is in before the variable is set, and it must not drain the
        # queue into the void.
        return (0, 0)
    post = post or _post
    due = (CirclesOutbox.query
           .filter(CirclesOutbox.delivered_at.is_(None),
                   CirclesOutbox.attempts < current_app.config["LATEST_SYNC_MAX_ATTEMPTS"],
                   CirclesOutbox.next_attempt_at <= now)
           .order_by(CirclesOutbox.id.asc())
           .limit(limit).all())
    sent = failed = 0
    for row in due:
        row.attempts += 1
        try:
            status = post(url, secret, row.payload.encode("utf-8"), 10)
            if 200 <= int(status) < 300:
                row.delivered_at = now
                row.last_error = None
                sent += 1
            else:
                raise RuntimeError(f"HTTP {status}")
        except Exception as exc:                      # noqa: BLE001 - see docstring
            row.last_error = str(exc)[:500]
            wait = BACKOFF_MINUTES[min(row.attempts - 1, len(BACKOFF_MINUTES) - 1)]
            row.next_attempt_at = now + timedelta(minutes=wait)
            failed += 1
    db.session.commit()
    return (sent, failed)
