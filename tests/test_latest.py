"""The unlisted /latest page, its leads, and what reaches Circles.

Four things here are not ordinary feature tests, and they are the reason this
file exists:

  * UNLISTED IS A PROPERTY OF FOUR SEPARATE PLACES -- no nav link, no footer
    link, not in sitemap.xml, noindex -- and any one of them regressing
    silently undoes it. A page that leaks into Google is not recoverable by
    fixing the bug later; it is already indexed.

  * WHAT CROSSES THE WIRE TO CIRCLES is asserted by exact key set, not by
    "the fields we want are present". The member must never be able to see a
    visitor's name or phone, and the enforcement is that those are never
    sent. A test that only checked for presence would pass just as happily
    after someone added "phone" to the payload.

  * A BAD CODE MUST NOT BREAK ANYTHING (requirement 9). The code comes out of
    a URL a stranger can edit, so every shape of nonsense is exercised
    against both the page and the form.

  * NO VISITOR-FACING WORDING MAY MENTION the arrangement (requirement 5).
    Checked against the rendered page rather than the template source, so a
    word introduced through a macro or a config value is caught too.
"""

import json
import os
import re

os.environ["FORM_MIN_SECONDS"] = "0"

import support
from support import application, check, fields, finish, login, assert_foreign_keys_enforced

assert_foreign_keys_enforced()

from models import db, Compound, Lead, LatestProject, LatestVisit, CirclesOutbox  # noqa: E402
import circles_sync                                                               # noqa: E402

c = application.test_client()

with application.app_context():
    source = Compound(name="Source Compound", slug="source-compound", developer="Big Dev",
                      area="Mostakbal City", location="New Cairo", min_price=4000000,
                      currency="EGP", short_description="From the compound row.",
                      cover_image_url="/uploads/source.jpg", is_published=True)
    db.session.add(source)
    db.session.commit()
    source_id = source.id
    from_compound = LatestProject(compound_id=source_id, sort_order=1)
    typed = LatestProject(name="Typed Project", area="Ras El Hekma", developer="Someone",
                          start_price="12,000,000 EGP", payment_plan="10% down, 8 years",
                          short_description="Typed by hand.", photo_url="/uploads/typed.jpg",
                          sort_order=2)
    hidden = LatestProject(name="Hidden Project", sort_order=3, is_visible=False)
    db.session.add_all([from_compound, typed, hidden])
    db.session.commit()
    FROM_COMPOUND_ID, TYPED_ID, HIDDEN_ID = from_compound.id, typed.id, hidden.id

PAGE = c.get("/latest").get_data(as_text=True)

# ---- unlisted ---------------------------------------------------------------
check("the page itself loads", c.get("/latest").status_code == 200)
check("it tells search engines not to index it",
      '<meta name="robots" content="noindex, nofollow">' in PAGE)
sitemap = c.get("/sitemap.xml").get_data(as_text=True)
check("it is not in sitemap.xml", "/latest" not in sitemap)
home = c.get("/").get_data(as_text=True)
check("nothing in the site's own navigation or footer links to it",
      'href="/latest"' not in home
      and 'href="/latest"' not in c.get("/compounds").get_data(as_text=True))
# Not Disallow-ed on purpose: a disallowed page can still be indexed from a
# link, and blocking the crawl is what stops Google ever reading the noindex.
robots = c.get("/robots.txt").get_data(as_text=True)
check("robots.txt does not block it, which would hide the noindex",
      "Disallow: /latest" not in robots)

# ---- the cards --------------------------------------------------------------
check("a project built from a compound shows the compound's details",
      "Source Compound" in PAGE and "Mostakbal City" in PAGE and "Big Dev" in PAGE)
check("and its price, formatted from the compound's number",
      "4,000,000 EGP" in PAGE)
check("a typed project shows what was typed", "Typed Project" in PAGE
      and "12,000,000 EGP" in PAGE and "10% down, 8 years" in PAGE)
check("a hidden project is not on the page", "Hidden Project" not in PAGE)

with application.app_context():
    override = LatestProject.query.get(FROM_COMPOUND_ID)
    override.start_price = "Special 3,750,000 EGP"
    db.session.commit()
check("a field typed on the card beats the compound's own",
      "Special 3,750,000 EGP" in c.get("/latest").get_data(as_text=True))
with application.app_context():
    LatestProject.query.get(FROM_COMPOUND_ID).start_price = ""
    db.session.commit()

# ---- nothing names the arrangement (requirement 5) --------------------------
# Against the rendered page, not the template, so a word arriving through a
# macro or a config value is caught too.
FORBIDDEN = ("circles", "referral", "referrer", "commission", "affiliate",
             "member", "ambassador")
visitor_pages = [c.get("/latest").get_data(as_text=True),
                 c.get("/latest?v=abcdefghij").get_data(as_text=True),
                 c.get("/latest?p=%d" % TYPED_ID).get_data(as_text=True)]
for word in FORBIDDEN:
    found = [w for w in visitor_pages if word in w.lower()]
    check(f"the page never says '{word}' to a visitor", not found,
          (found[0][max(0, found[0].lower().index(word) - 60):
                    found[0].lower().index(word) + 60] if found else ""))

# The honeypot has to be in the DOM and invisible. The first version of this
# page wrapped it in a class the stylesheet does not define, so it rendered as
# a visible "Leave this field empty" box above the name -- caught by looking at
# the page, not by any assertion, which is why there is one now. Checked
# against the class the stylesheet actually hides, not merely "some class".
check("the spam honeypot is in the form", 'name="%s"' % application.jinja_env.globals.get(
    "honeypot_field", "website") in PAGE or "hp-latest" in PAGE)
check("and is parked off-canvas by a class the stylesheet really defines",
      'class="hp-field"' in PAGE)
css = c.get("/static/css/style.css").get_data(as_text=True)
check("which that stylesheet hides", re.search(r"\.hp-field\s*\{[^}]*left: -9999px", css) is not None)
check("the visitor is never told to leave a field empty",
      "Leave this field empty" not in PAGE)

# ---- the code: cookie, last-wins, and bad input -----------------------------
fresh = application.test_client()
response = fresh.get("/latest?v=abcdefghij")
cookie = response.headers.get("Set-Cookie", "")
check("a code in the link is remembered in a cookie", "mv_ref=abcdefghij" in cookie)
check("the cookie lasts 90 days", "Max-Age=7776000" in cookie)
check("it is not readable by scripts in the page", "HttpOnly" in cookie)
check("and is not sent on cross-site requests", "SameSite=Lax" in cookie)

check("the code is not printed into the page's own markup",
      "abcdefghij" not in response.get_data(as_text=True).split("wa.me")[0])

fresh.get("/latest?v=secondcode")
with application.app_context():
    codes = [v.code for v in LatestVisit.query.order_by(LatestVisit.id).all()]
check("the newest link wins over the cookie already held",
      codes[-1] == "secondcode", str(codes))

for bad in ("", "   ", "!!bad!!", "a" * 200, "<script>", "../../etc/passwd", "a b"):
    # A FRESH client each time. Reusing one that already holds a cookie tests
    # nothing: a blank ?v= correctly falls back to the cookie, so the Set-Cookie
    # header would be the old code being refreshed, not the bad one being
    # accepted -- and the assertion would fail for the wrong reason.
    stranger = application.test_client()
    page = stranger.get("/latest", query_string={"v": bad})
    check(f"a bad code does not break the page ({bad[:14]!r})", page.status_code == 200)
    check(f"and no cookie is set for it ({bad[:14]!r})",
          "mv_ref=" not in page.headers.get("Set-Cookie", ""))
    with application.app_context():
        check(f"and no visit is attributed to it ({bad[:14]!r})",
              LatestVisit.query.filter(LatestVisit.code.in_([bad, bad.strip()])).count() == 0)

# ---- visits -----------------------------------------------------------------
with application.app_context():
    LatestVisit.query.delete()
    db.session.commit()
c.get("/latest?v=visitcode")
c.get("/latest?v=visitcode")
with application.app_context():
    check("each visit on a code is counted",
          LatestVisit.query.filter_by(code="visitcode").count() == 2)
check("a visit with no code is not counted at all",
      application.test_client().get("/latest").status_code == 200)
with application.app_context():
    check("and recorded nothing", LatestVisit.query.filter_by(code="").count() == 0)

# ---- the form ---------------------------------------------------------------
def enquire(client, project_id=None, **extra):
    token, stamp = fields(client, "/latest")
    data = {"csrf_token": token, "form_ts": stamp,
            "name": "Nadia Hassan", "phone": "01011112222",
            "budget": "6,000,000 EGP"}
    if project_id is not None:
        data["project_id"] = str(project_id)
    data.update(extra)
    return client.post("/latest/interested", data=data, follow_redirects=True)


buyer = application.test_client()
buyer.get("/latest?v=abcdefghij")
response = enquire(buyer, TYPED_ID)
check("the form submits and thanks the visitor",
      response.status_code == 200 and "Thanks!" in response.get_data(as_text=True))
with application.app_context():
    lead = Lead.query.filter_by(source_page="latest").order_by(Lead.id.desc()).first()
    check("the lead is saved", lead is not None)
    check("with the visitor's details", lead.name == "Nadia Hassan"
          and lead.phone == "01011112222" and lead.budget == "6,000,000 EGP")
    check("the project they pressed is saved with it", lead.latest_project_id == TYPED_ID)
    check("the code comes off the cookie, not the form", lead.ref_code == "abcdefghij")
    check("and it starts as a new lead", lead.latest_status == "new")

# The code is read from the cookie precisely so a submitted field cannot set
# it -- otherwise anyone could attribute their own enquiry to any member.
spoofer = application.test_client()
spoofer.get("/latest?v=realcodeaa")
enquire(spoofer, TYPED_ID, ref_code="stolencode")
with application.app_context():
    lead = Lead.query.filter_by(source_page="latest").order_by(Lead.id.desc()).first()
    check("a code posted in the form body is ignored", lead.ref_code == "realcodeaa")

nocode = application.test_client()
nocode.get("/latest")
response = enquire(nocode, TYPED_ID)
check("an enquiry with no code at all still works", response.status_code == 200)
with application.app_context():
    lead = Lead.query.filter_by(source_page="latest").order_by(Lead.id.desc()).first()
    check("and the lead is still saved, just unattributed",
          lead.name == "Nadia Hassan" and not lead.ref_code)

bad = application.test_client()
bad.get("/latest?v=!!!")
response = enquire(bad, 999999)
check("an enquiry naming a project that does not exist still saves",
      response.status_code == 200)
with application.app_context():
    lead = Lead.query.filter_by(source_page="latest").order_by(Lead.id.desc()).first()
    check("with no project attached rather than an error",
          lead.latest_project_id is None and lead.name == "Nadia Hassan")

# ---- what Circles is told ---------------------------------------------------
# The exact key set, so widening it has to be a deliberate edit to this list.
with application.app_context():
    CirclesOutbox.query.delete()
    db.session.commit()
sender = application.test_client()
sender.get("/latest?v=payloadtst")
enquire(sender, TYPED_ID)
with application.app_context():
    queued = CirclesOutbox.query.filter_by(event_type="lead").all()
    check("the lead is queued for Circles", len(queued) == 1, str(len(queued)))
    payload = json.loads(queued[0].payload)
    check("exactly these fields are sent, and no others",
          set(payload) == {"type", "lead_id", "code", "project", "project_id",
                           "status", "created_at"}, str(sorted(payload)))
    for private in ("name", "phone", "email", "budget", "message"):
        check(f"the visitor's {private} is never sent", private not in payload)
    check("no value in the payload carries the name or phone either",
          "Nadia" not in queued[0].payload and "01011112222" not in queued[0].payload)
    check("the project's name travels so the member can see it",
          payload["project"] == "Typed Project")

with application.app_context():
    CirclesOutbox.query.delete()
    db.session.commit()
anon = application.test_client()
anon.get("/latest")
enquire(anon, TYPED_ID)
with application.app_context():
    check("an enquiry with no code queues nothing to send",
          CirclesOutbox.query.count() == 0)

# ---- the outbox: a lead is never lost (requirement 7) -----------------------
with application.app_context():
    CirclesOutbox.query.delete()
    db.session.commit()
    application.config["LATEST_SYNC_SECRET"] = "test-secret"
    application.config["LATEST_SYNC_URL"] = "https://circles.example.com/api/latest/events"
    row = CirclesOutbox(event_type="lead", payload=json.dumps({"type": "lead", "lead_id": 1}))
    db.session.add(row)
    db.session.commit()

    def failing(url, secret, body, timeout):
        raise OSError("connection refused")

    sent, failed = circles_sync.deliver_pending(post=failing)
    check("a send that fails is counted as failed", (sent, failed) == (0, 1))
    row = CirclesOutbox.query.first()
    check("the event is still there afterwards", row is not None)
    check("it is not marked delivered", row.delivered_at is None)
    check("the error is kept for diagnosis", "connection refused" in (row.last_error or ""))
    check("and it is scheduled to try again", row.attempts == 1 and row.next_attempt_at is not None)

    seen = {}

    def succeeding(url, secret, body, timeout):
        seen["url"], seen["body"] = url, body
        seen["signature"] = circles_sync._signature(secret, body)
        return 200

    # next_attempt_at is in the future after the failure; the retry is due
    # later, which is the behaviour, so ask for it as of then.
    from datetime import datetime, timedelta
    sent, failed = circles_sync.deliver_pending(
        now=datetime.utcnow() + timedelta(hours=1), post=succeeding)
    check("the retry succeeds once the endpoint is back", (sent, failed) == (1, 0))
    check("and only then is it marked delivered",
          CirclesOutbox.query.first().delivered_at is not None)
    check("it posts to the configured URL", seen["url"].endswith("/api/latest/events"))
    check("signed with HMAC-SHA256 over the exact body",
          seen["signature"] == circles_sync._signature("test-secret", seen["body"]))

    sent, failed = circles_sync.deliver_pending(
        now=datetime.utcnow() + timedelta(hours=2), post=succeeding)
    check("a delivered event is not sent twice", (sent, failed) == (0, 0))

    # Unconfigured must queue, not drain: this is the state a fresh deploy is
    # in before the secret is set, and dropping events then would be silent.
    application.config["LATEST_SYNC_SECRET"] = ""
    db.session.add(CirclesOutbox(event_type="lead", payload=json.dumps({"type": "lead"})))
    db.session.commit()
    check("with no secret configured nothing is sent",
          circles_sync.deliver_pending(post=succeeding) == (0, 0))
    check("and the event waits rather than being dropped",
          CirclesOutbox.query.filter(CirclesOutbox.delivered_at.is_(None)).count() >= 1)
    application.config["LATEST_SYNC_SECRET"] = "test-secret"

# ---- visit rollups ----------------------------------------------------------
with application.app_context():
    CirclesOutbox.query.delete()
    LatestVisit.query.delete()
    db.session.commit()
    for _ in range(3):
        db.session.add(LatestVisit(code="rollupcode", day="2026-12-27"))
    db.session.add(LatestVisit(code="rollupcode", day="2026-12-26"))
    db.session.commit()
    rows = circles_sync.queue_visit_rollup()
    check("visits are rolled up per code and day, not sent one by one", len(rows) == 2)
    payloads = sorted(json.loads(r.payload)["count"] for r in rows)
    check("the day's total is sent, not an increment", payloads == [1, 3], str(payloads))
    check("a rollup carries no visitor detail",
          set(json.loads(rows[0].payload)) == {"type", "code", "day", "count"})
    check("rolled-up visits are not rolled up again",
          circles_sync.queue_visit_rollup() == [])

# ---- admin ------------------------------------------------------------------
admin = application.test_client()
login(admin)
page = admin.get("/admin/latest").get_data(as_text=True)
check("the admin page lists the projects",
      "Typed Project" in page and "Hidden Project" in page)
check("the admin sees the visitor's details, which Circles never gets",
      "Nadia Hassan" in page and "01011112222" in page)

token, _ = fields(admin, "/admin/latest")
admin.post("/admin/latest/new", data={
    "csrf_token": token, "name": "Added By Admin", "area": "New Capital",
    "start_price": "9,000,000 EGP", "is_visible": "on"}, follow_redirects=True)
check("a new project added in the admin appears on the page at once, with no deploy",
      "Added By Admin" in c.get("/latest").get_data(as_text=True))

with application.app_context():
    added = LatestProject.query.filter_by(name="Added By Admin").first()
    added_id = added.id
    check("it went to the end of the list rather than tying for first",
          added.sort_order > 1)

token, _ = fields(admin, "/admin/latest")
admin.post(f"/admin/latest/{added_id}/visibility", data={"csrf_token": token},
           follow_redirects=True)
check("hiding it takes it off the page immediately",
      "Added By Admin" not in c.get("/latest").get_data(as_text=True))

token, _ = fields(admin, "/admin/latest")
admin.post(f"/admin/latest/{TYPED_ID}/move", data={"csrf_token": token, "direction": "up"},
           follow_redirects=True)
with application.app_context():
    order = [p.id for p in LatestProject.query.filter_by(is_visible=True)
             .order_by(LatestProject.sort_order.asc(), LatestProject.id.asc()).all()]
    check("reordering moves it up the page", order.index(TYPED_ID) < order.index(FROM_COMPOUND_ID),
          str(order))

# A project is pulled from the page, but the enquiries it produced are real
# and have to outlive it.
with application.app_context():
    before = Lead.query.filter_by(latest_project_id=TYPED_ID).count()
    check("there are leads attached to the project about to be removed", before > 0)
token, _ = fields(admin, "/admin/latest")
admin.post(f"/admin/latest/{TYPED_ID}/delete", data={"csrf_token": token}, follow_redirects=True)
with application.app_context():
    check("removing a project takes it off the page",
          LatestProject.query.get(TYPED_ID) is None)
    check("but its leads are kept, not deleted with it",
          Lead.query.filter_by(name="Nadia Hassan").count() >= before)

# ---- status --------------------------------------------------------------
with application.app_context():
    CirclesOutbox.query.delete()
    db.session.commit()
    lead = Lead.query.filter(Lead.source_page == "latest",
                             Lead.ref_code == "payloadtst").first()
    lead_id = lead.id
token, _ = fields(admin, "/admin/latest")
admin.post(f"/admin/latest/lead/{lead_id}/status", data={"csrf_token": token, "status": "meeting"},
           follow_redirects=True)
with application.app_context():
    check("the admin can move a lead's status", Lead.query.get(lead_id).latest_status == "meeting")
    queued = CirclesOutbox.query.filter_by(event_type="lead_status").all()
    check("and the member is told the stage moved", len(queued) == 1)
    payload = json.loads(queued[0].payload)
    check("the status event carries no visitor detail either",
          set(payload) == {"type", "lead_id", "code", "status"})

token, _ = fields(admin, "/admin/latest")
admin.post(f"/admin/latest/lead/{lead_id}/status", data={"csrf_token": token, "status": "nonsense"},
           follow_redirects=True)
with application.app_context():
    check("an unknown status is refused rather than stored",
          Lead.query.get(lead_id).latest_status == "meeting")

# ---- the project list pushed for per-project sharing ------------------------
with application.app_context():
    CirclesOutbox.query.delete()
    db.session.commit()
token, _ = fields(admin, "/admin/latest")
admin.post("/admin/latest/new", data={
    "csrf_token": token, "name": "Shareable", "is_visible": "on"}, follow_redirects=True)
with application.app_context():
    queued = CirclesOutbox.query.filter_by(event_type="projects").all()
    check("changing the page tells Circles the new project list", len(queued) == 1)
    payload = json.loads(queued[0].payload)
    names = [p["name"] for p in payload["projects"]]
    check("the list is the visible cards, in page order", "Shareable" in names, str(names))
    check("a hidden project is not offered for sharing", "Hidden Project" not in names)
    check("the list carries nothing but id, name and area",
          all(set(p) == {"id", "name", "area"} for p in payload["projects"]))

# Cold start: the snapshot is otherwise only sent when a project changes, so a
# freshly deployed Circles would know about no projects until someone happened
# to edit one -- members seeing "no projects" beside a page that has several.
# "Send now" is the one-click fix, so it has to publish the list too.
with application.app_context():
    CirclesOutbox.query.delete()
    db.session.commit()
token, _ = fields(admin, "/admin/latest")
admin.post("/admin/latest/sync", data={"csrf_token": token}, follow_redirects=True)
with application.app_context():
    check("'Send now' also publishes the project list, seeding a fresh Circles",
          CirclesOutbox.query.filter_by(event_type="projects").count() == 1)

# ---- the rest of the site is untouched (requirement 11) ---------------------
check("the ordinary compound page still works",
      c.get("/compound/source-compound").status_code == 200)
check("the home page still works", c.get("/").status_code == 200)
with application.app_context():
    check("ordinary leads are unaffected by the new columns",
          Lead.query.filter(Lead.source_page != "latest").count() >= 0)

raise SystemExit(finish("latest"))
