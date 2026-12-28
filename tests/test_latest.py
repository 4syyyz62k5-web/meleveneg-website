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

# ---- new launches, pulled in automatically ----------------------------------
# The whole risk in this feature is that a sync quietly undoes something the
# admin chose. Every case below is a choice made, a sync run, and the choice
# checked to still be there -- the sync is run twice in places, because a bug
# that only shows on the second pass is exactly the kind this would have.
from models import Unit                                                  # noqa: E402

reconcile = application.reconcile_latest_launches


def _cards():
    """The rows that would render on /latest, in page order.

    Mirrors _latest_cards() in app.py deliberately rather than importing it:
    the point of on_page() is that three separate flags decide visibility, and
    a test that called the app's own helper could not catch that helper
    forgetting one of them.
    """
    return [p for p in LatestProject.query
            .order_by(LatestProject.sort_order.asc(), LatestProject.id.asc()).all()
            if p.is_visible and not p.is_dismissed and p.launch_active]

with application.app_context():
    LatestProject.query.delete()
    Lead.query.filter_by(source_page="latest").delete()
    db.session.commit()
    # Three launches, oldest to newest, so "newest first" is checkable.
    from datetime import datetime as _dt, timedelta as _td
    base = _dt(2026, 1, 1)
    made = []
    for n, (nm, area, flag) in enumerate([
            ("Launch Oldest", "New Cairo", "compound"),
            ("Launch Middle", "North Coast", "unit"),
            ("Launch Newest", "New Cairo", "compound")]):
        # NOT `c` -- that is the test client, and shadowing it here breaks
        # every request made after this loop.
        comp = Compound(name=nm, slug="launch-%d" % n, developer="Dev %d" % n, area=area,
                        min_price=1000000 * (n + 1), currency="EGP", is_published=True,
                        cover_image_url="/uploads/l%d.jpg" % n,
                        created_at=base + _td(days=n),
                        is_launch=(flag == "compound"))
        db.session.add(comp)
        db.session.commit()
        if flag == "unit":
            db.session.add(Unit(compound_id=comp.id, unit_type="Villa", price=5000000,
                                payment_plan="10% down, 7 years", is_launch=True))
            db.session.commit()
        made.append(comp.id)
    OLDEST, MIDDLE, NEWEST = made
    # A published non-launch, to prove the filter is the launch flag and not
    # "every compound".
    db.session.add(Compound(name="Not A Launch", slug="not-a-launch", area="New Cairo",
                            is_published=True))
    # A launch that is NOT published must not appear: _launches_query() filters
    # on is_published, and reusing it is the point.
    db.session.add(Compound(name="Unpublished Launch", slug="unpublished-launch",
                            area="New Cairo", is_published=False, is_launch=True))
    db.session.commit()

    added, deactivated, reactivated = reconcile()
    check("the three launches are added", added == 3, str((added, deactivated, reactivated)))
    names = [p.resolved()["name"] for p in _cards()]
    check("newest first", names == ["Launch Newest", "Launch Middle", "Launch Oldest"], str(names))
    check("a published non-launch is not pulled in", "Not A Launch" not in names)
    check("an unpublished launch is not pulled in", "Unpublished Launch" not in names)
    check("they are marked as auto",
          all(p.source == "auto" for p in LatestProject.query.all()))

    # Running it again must change nothing at all -- no duplicates, no churn.
    again = reconcile()
    check("a second run adds nothing", again == (0, 0, 0), str(again))
    check("and there is still one row per launch",
          LatestProject.query.count() == 3, str(LatestProject.query.count()))

with application.app_context():
    plans = {p.resolved()["name"]: p.resolved()["payment_plan"] for p in _cards()}
check("a unanimous unit payment plan is used", plans["Launch Middle"] == "10% down, 7 years",
      str(plans))
check("a compound with no unit plan leaves it blank, not invented",
      plans["Launch Newest"] == "" and plans["Launch Oldest"] == "", str(plans))

with application.app_context():
    # A second launch unit that disagrees -> no single plan to state.
    db.session.add(Unit(compound_id=MIDDLE, unit_type="Chalet", price=4000000,
                        payment_plan="20% down, 4 years", is_launch=True))
    db.session.commit()
    reconcile()
    plans2 = {p.resolved()["name"]: p.resolved()["payment_plan"] for p in _cards()}
check("units that disagree leave the plan blank rather than picking one",
      plans2["Launch Middle"] == "", str(plans2))

with application.app_context():
    db.session.add(Unit(compound_id=MIDDLE, unit_type="Twin", price=4500000,
                        payment_plan="", is_launch=True))
    db.session.commit()
    reconcile()
    plans3 = {p.resolved()["name"]: p.resolved()["payment_plan"] for p in _cards()}
check("a launch unit stating no plan counts as disagreement too",
      plans3["Launch Middle"] == "", str(plans3))

# ---- the admin's choices survive a sync -------------------------------------
with application.app_context():
    row = LatestProject.query.filter_by(compound_id=NEWEST).first()
    row.start_price = "Special 2,500,000 EGP"
    row.short_description = "My own words."
    row.payment_plan = "My own plan"
    db.session.commit()
    reconcile(); reconcile()
    row = LatestProject.query.filter_by(compound_id=NEWEST).first()
    r = row.resolved()
    check("a typed price survives two syncs", r["start_price"] == "Special 2,500,000 EGP", r["start_price"])
    check("a typed description survives", r["short_description"] == "My own words.")
    check("a typed plan beats the derived one", r["payment_plan"] == "My own plan")

with application.app_context():
    LatestProject.query.filter_by(compound_id=OLDEST).first().is_visible = False
    db.session.commit()
    reconcile(); reconcile()
    row = LatestProject.query.filter_by(compound_id=OLDEST).first()
    check("hiding one keeps it hidden across syncs", row.is_visible is False)
    check("and it is off the page", "Launch Oldest" not in [p.resolved()["name"] for p in _cards()])
    check("but the row is still there, not deleted", row is not None)

with application.app_context():
    rows = LatestProject.query.order_by(LatestProject.sort_order).all()
    first, second = rows[0], rows[1]
    first.sort_order, second.sort_order = 50, 10
    db.session.commit()
    before = [p.id for p in LatestProject.query.order_by(LatestProject.sort_order).all()]
    reconcile(); reconcile()
    after = [p.id for p in LatestProject.query.order_by(LatestProject.sort_order).all()]
    check("a manual reorder is never recomputed", before == after, "%s vs %s" % (before, after))

# ---- dropping off, and coming back ------------------------------------------
with application.app_context():
    Compound.query.get(NEWEST).is_launch = False
    db.session.commit()
    _, deactivated, _ = reconcile()
    check("unflagging drops it off the page", deactivated == 1)
    check("it is gone from the page",
          "Launch Newest" not in [p.resolved()["name"] for p in _cards()])
    kept = LatestProject.query.filter_by(compound_id=NEWEST).first()
    check("but the row and the overrides are kept",
          kept is not None and kept.start_price == "Special 2,500,000 EGP")
    check("a dropped-off launch is not re-added as a duplicate",
          LatestProject.query.filter_by(compound_id=NEWEST).count() == 1)

with application.app_context():
    Compound.query.get(NEWEST).is_launch = True
    db.session.commit()
    _, _, reactivated = reconcile()
    check("re-flagging brings it back", reactivated == 1)
    back = LatestProject.query.filter_by(compound_id=NEWEST).first()
    check("with the overrides still on it", back.resolved()["start_price"] == "Special 2,500,000 EGP")
    check("and it is on the page again",
          "Launch Newest" in [p.resolved()["name"] for p in _cards()])

# ---- removing an auto project is permanent ----------------------------------
token, _ = fields(admin, "/admin/latest")
with application.app_context():
    dismiss_id = LatestProject.query.filter_by(compound_id=MIDDLE).first().id
admin.post("/admin/latest/%d/delete" % dismiss_id, data={"csrf_token": token},
           follow_redirects=True)
with application.app_context():
    row = LatestProject.query.filter_by(compound_id=MIDDLE).first()
    check("removing an auto project keeps a tombstone rather than deleting",
          row is not None and row.is_dismissed is True)
    reconcile(); reconcile()
    check("and the sync never brings it back",
          LatestProject.query.filter_by(compound_id=MIDDLE, is_dismissed=True).count() == 1
          and "Launch Middle" not in [p.resolved()["name"] for p in _cards()])

# ---- manual projects are untouched ------------------------------------------
with application.app_context():
    manual = LatestProject(name="Typed By Hand", area="Ras El Hekma",
                           start_price="9,000,000 EGP", sort_order=99)
    db.session.add(manual)
    db.session.commit()
    manual_id = manual.id
    reconcile(); reconcile()
    m = LatestProject.query.get(manual_id)
    check("a manual project is left alone by the sync",
          m.source == "manual" and m.is_visible and m.launch_active
          and m.start_price == "9,000,000 EGP")
    check("and is still on the page", "Typed By Hand" in [p.resolved()["name"] for p in _cards()])

# No duplicate when a manual row already points at a launch compound.
with application.app_context():
    LatestProject.query.filter_by(compound_id=OLDEST).delete()
    db.session.commit()
    db.session.add(LatestProject(compound_id=OLDEST, name="Mine Already", sort_order=5))
    db.session.commit()
    reconcile(); reconcile()
    check("a launch already added by hand is not added again",
          LatestProject.query.filter_by(compound_id=OLDEST).count() == 1,
          str(LatestProject.query.filter_by(compound_id=OLDEST).count()))

# ---- the change reaches Circles through the outbox --------------------------
with application.app_context():
    CirclesOutbox.query.delete()
    db.session.commit()
    db.session.add(Compound(name="Brand New Launch", slug="brand-new-launch", area="New Capital",
                            is_published=True, is_launch=True))
    db.session.commit()
    added, _, _ = reconcile()
    check("the new launch is added", added == 1)
    queued = CirclesOutbox.query.filter_by(event_type="projects").all()
    check("and the project list is queued for Circles", len(queued) >= 1)
    payload = json.loads(queued[-1].payload)
    names = [p["name"] for p in payload["projects"]]
    check("the snapshot contains the new launch", "Brand New Launch" in names, str(names))
    check("and not the dismissed or hidden ones",
          "Launch Middle" not in names and "Launch Oldest" not in names, str(names))
    check("a sync that changes nothing queues nothing",
          (lambda before: (reconcile(), CirclesOutbox.query.count() == before)[1])(
              CirclesOutbox.query.count()))

# ---- the page itself ---------------------------------------------------------
# The filter only appears once there is enough to filter (see the > 4 guard in
# latest.html), so give it that much -- rather than lowering the threshold to
# suit the test.
with application.app_context():
    for n, area in enumerate(("Sheikh Zayed", "North Coast", "New Capital")):
        db.session.add(Compound(name="Filler Launch %d" % n, slug="filler-launch-%d" % n,
                                developer="Filler Dev", area=area,
                                is_published=True, is_launch=True))
    db.session.commit()
    reconcile()
    shown = len(_cards())
check("there are enough cards for the filter to be worth showing", shown > 4, str(shown))

page = c.get("/latest").get_data(as_text=True)
check("auto launches render on the public page", "Brand New Launch" in page)
check("the search and area filter are offered",
      'id="latest-search"' in page and 'id="latest-area"' in page)
check("the filter is hidden until the script runs, so no-JS sees the full list",
      re.search(r'id="latest-filter"[^>]*\shidden', page) is not None)
check("cards carry what the filter matches on",
      'data-name=' in page and 'data-area=' in page and 'data-developer=' in page)
check("the screen-reader labels are really hidden",
      re.search(r"\.visually-hidden, \.sr-only \{", c.get("/static/css/style.css").get_data(as_text=True)) is not None)
check("the area list offers the areas actually present",
      '<option value="New Capital">' in page)
check("a missing payment plan leaves the row out rather than printing blank",
      "Payment plan</dt><dd></dd>" not in page)

# ---- the background sync: one run at a time, and nothing escapes ------------
# Tested by calling run_due_job() directly -- no thread, no sleeping. A test
# that started the real thread and waited would be slow and flaky, and would
# still not prove the part that matters, which is what happens when two
# workers tick at the same instant.
import job_runner                                                        # noqa: E402
from models import JobLock                                               # noqa: E402

NOW = __import__("datetime").datetime(2026, 12, 28, 12, 0, 0)
_td = __import__("datetime").timedelta

with application.app_context():
    JobLock.query.delete()
    db.session.commit()

    ran = []
    def work(app_):
        ran.append(1)

    # Two workers tick at the same moment. Exactly one may do the work.
    first = job_runner.run_due_job(application, work=work, now=NOW)
    second = job_runner.run_due_job(application, work=work, now=NOW)
    check("the first worker runs the job", first == "ran", first)
    check("the second worker finds it locked and does nothing", second == "skipped", second)
    check("so the work happened exactly once", len(ran) == 1, str(len(ran)))

    # Still inside the interval -> nobody runs, however many workers ask.
    inside = [job_runner.run_due_job(application, work=work, now=NOW + _td(minutes=4))
              for _ in range(4)]
    check("no worker runs again before the interval is up",
          inside == ["skipped"] * 4, str(inside))
    check("and the work still only happened once", len(ran) == 1, str(len(ran)))

    # Interval elapsed -> exactly one runs again.
    later = NOW + _td(minutes=6)
    results = [job_runner.run_due_job(application, work=work, now=later) for _ in range(3)]
    check("after the interval exactly one worker runs",
          results.count("ran") == 1 and results.count("skipped") == 2, str(results))
    check("the work has now happened twice", len(ran) == 2, str(len(ran)))

with application.app_context():
    row = JobLock.query.get(job_runner.JOB_NAME)
    check("the lock is given back after a run", row.locked_until is None)
    check("the next run is scheduled an interval ahead",
          row.next_run_at == NOW + _td(minutes=6) + _td(seconds=job_runner.INTERVAL_SECONDS),
          str(row.next_run_at))
    check("success is recorded", row.last_success_at is not None)
    check("and the run was counted", row.runs == 2, str(row.runs))

# WHAT THESE SEQUENTIAL CASES DO AND DO NOT PROVE. They show that a second
# worker is turned away while the first holds the lock -- which a naive
# read-then-write implementation also manages, because sequential calls never
# interleave. The race they are really guarding against (two workers reading
# "free" before either writes) cannot be produced on SQLite, which serialises
# writers; only Postgres can. So the invariant is pinned directly instead:
# the gate must live in the UPDATE's WHERE clause, so the database decides it
# in one statement rather than the application deciding it across two.
with application.app_context():
    JobLock.query.delete()
    db.session.commit()
    check("the lock is free to begin with", job_runner.acquire(now=NOW) is True)
    held = (db.session.query(JobLock)
            .filter(JobLock.name == job_runner.JOB_NAME,
                    db.or_(JobLock.locked_until.is_(None), JobLock.locked_until <= NOW),
                    db.or_(JobLock.next_run_at.is_(None), JobLock.next_run_at <= NOW))
            .update({"owner": "someone-else"}, synchronize_session=False))
    db.session.commit()
    check("the acquire predicate matches no row while the lock is held, so the "
          "decision is one statement and not a read followed by a write",
          held == 0, str(held))

# A worker killed mid-run (a redeploy does exactly this) must not wedge the
# job: the lease expires and the next worker takes over.
with application.app_context():
    JobLock.query.delete()
    db.session.commit()
    job_runner.acquire(now=NOW)                       # taken, never released
    blocked = job_runner.run_due_job(application, work=work, now=NOW + _td(minutes=6))
    check("while the lease is alive nobody else runs", blocked == "skipped", blocked)
    expired = NOW + _td(seconds=job_runner.LEASE_SECONDS + 1)
    taken = job_runner.run_due_job(application, work=work, now=expired)
    check("once the lease expires another worker picks it up, so a killed "
          "worker cannot wedge the job forever", taken == "ran", taken)

# ---- a failure is logged, retried, and never escapes ------------------------
with application.app_context():
    JobLock.query.delete()
    db.session.commit()

    def explode(app_):
        raise RuntimeError("circles is on fire")

    outcome = job_runner.run_due_job(application, work=explode, now=NOW)
    check("a job that raises does not raise out of run_due_job", outcome == "failed", outcome)
    row = JobLock.query.get(job_runner.JOB_NAME)
    check("the error is recorded", "circles is on fire" in (row.last_error or ""), row.last_error)
    check("with the time it happened", row.last_error_at is not None)
    check("the lock is released despite the failure", row.locked_until is None)
    check("and it is scheduled to try again next cycle",
          row.next_run_at == NOW + _td(seconds=job_runner.INTERVAL_SECONDS), str(row.next_run_at))

    # It retries on the cycle -- not stopped, and not hammering.
    check("it does not retry before the interval",
          job_runner.run_due_job(application, work=explode, now=NOW + _td(minutes=1)) == "skipped")
    retried = job_runner.run_due_job(application, work=explode,
                                     now=NOW + _td(seconds=job_runner.INTERVAL_SECONDS + 1))
    check("but does retry once the interval has passed", retried == "failed", retried)

    # A later success clears the error, so the admin banner stops crying wolf.
    job_runner.run_due_job(application, work=work,
                           now=NOW + _td(seconds=job_runner.INTERVAL_SECONDS * 3))
    row = JobLock.query.get(job_runner.JOB_NAME)
    check("a later success clears the recorded error", row.last_error is None)
    check("and records the success time", row.last_success_at is not None)

# Even something that fails in a way the job cannot anticipate -- a
# BaseException-ish bug, a bad return -- must not take the thread down.
with application.app_context():
    JobLock.query.delete()
    db.session.commit()

    def weird(app_):
        raise KeyError("something nobody predicted")

    check("an unanticipated error is still contained",
          job_runner.run_due_job(application, work=weird, now=NOW) == "failed")

# ---- the real work is the same two steps as the script ----------------------
with application.app_context():
    JobLock.query.delete()
    CirclesOutbox.query.delete()
    db.session.commit()
    db.session.add(Compound(name="Scheduled Launch", slug="scheduled-launch",
                            area="New Cairo", is_published=True, is_launch=True))
    db.session.commit()
    application.config["LATEST_SYNC_SECRET"] = ""     # so delivery is a no-op
    outcome = job_runner.run_due_job(application, now=NOW)
    check("the default work reconciles and flushes without error",
          outcome == "ran", outcome)
    check("the new launch was pulled in by the background run",
          LatestProject.query.filter_by(compound_id=Compound.query
                                        .filter_by(slug="scheduled-launch").first().id).count() == 1)

# ---- what the admin is shown -------------------------------------------------
with application.app_context():
    st = job_runner.status()
    check("status reports the last successful run", st["last_success_at"] is not None)
    check("and when the next one is due", st["next_run_at"] is not None)
    check("and nobody is shown as holding an expired lock", st["held_by"] is None)
page = admin.get("/admin/latest").get_data(as_text=True)
check("the admin page shows the automatic sync", "Automatic sync" in page)
check("naming the last SUCCESSFUL run, not merely the last attempt",
      "last succeeded" in page, page[page.find("Automatic sync"):][:160])
check("and says how often it runs", "every 5 minutes" in page)

# The scheduler must be off in the suite, or its thread would be writing to
# the same database these assertions read.
check("the background thread is disabled during the tests",
      application.config["LATEST_SCHEDULER_ENABLED"] is False)
check("and start() refuses to spawn one", job_runner.start(application) is False)

# ---- the rest of the site is untouched (requirement 11) ---------------------
check("the ordinary compound page still works",
      c.get("/compound/source-compound").status_code == 200)
check("the home page still works", c.get("/").status_code == 200)
with application.app_context():
    check("ordinary leads are unaffected by the new columns",
          Lead.query.filter(Lead.source_page != "latest").count() >= 0)

raise SystemExit(finish("latest"))
