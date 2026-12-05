"""/admin/cleanup: the preview-then-apply fixes for scraped data, and the
compound page no longer printing its description twice.

The page changes live data, so most cases here are about restraint: nothing
changes on GET, nothing changes for a fix that was not ticked, and names that
only LOOK alike (Modon / Modon Egypt) are never merged.
"""

import os

os.environ["FORM_MIN_SECONDS"] = "0"

import support
from support import (application, check, fields, finish, login,
                     assert_foreign_keys_enforced)

assert_foreign_keys_enforced()

from models import db, Compound, Unit, Developer   # noqa: E402

c = application.test_client()
login(c)

with application.app_context():
    def add(name, slug, developer="", location="", area="x", min_price=1000000, **kw):
        row = Compound(name=name, slug=slug, developer=developer, location=location, area=area,
                       min_price=min_price, is_published=True, **kw)
        db.session.add(row)
        return row

    add("A1", "a1", "Madaar Developments")
    add("A2", "a2", "Madaar Developments")
    add("A3", "a3", "Madaar Development")
    add("B1", "b1", "Rock developments")
    add("B2", "b2", "Rock Developments")
    add("B3", "b3", "Rock Developments")
    add("C1", "c1", "People & Places")
    add("C2", "c2", "People and Places")
    add("M1", "m1", "Modon")
    add("M2", "m2", "Modon Egypt")
    add("M3", "m3", "Modon Properties")
    add("H1", "h1", "Hyde Park")
    add("H2", "h2", "Hyde Park Developments")
    add("H3", "h3", "Hyde Park Developments")
    zed = add("ZED East", "zed-east", "Ora Developers", location="West Cairo", area="6th Settlement")
    add("Zayed One", "zayed-one", "Ora Developers", location="West Cairo", area="El Sheikh Zayed")
    office = add("Nine08", "nine08", "Somebody", area="5th Settlement")
    add("Creekview", "creekview", "IL Cazar")
    add("Creekview", "creekview-2", "IL Cazar")
    add("District 5", "district-5", "Marakez")
    add("No Area", "no-area", "Somebody", area="")
    add("No Price", "no-price", "Somebody", min_price=None)
    add("Twice", "twice", "Somebody", short_description="New launch by X in Y.",
        full_description="New launch by X in Y. Payment plan from 5% over 8 years.")
    add("Once", "once", "Somebody", short_description="A short line.",
        full_description="A different long text entirely.")
    # The logo sits on the LESS common spelling: that spelling must win.
    db.session.add(Developer(name="Hyde Park", logo_url="/uploads/hp.png"))
    db.session.add(Developer(name="Rock developments", logo_url=""))
    db.session.commit()
    for beds in (47, 10, 3, None):
        db.session.add(Unit(compound_id=office.id, unit_type="Office", bedrooms=beds, price=1))
    db.session.add(Unit(compound_id=zed.id, unit_type="Villa", bedrooms=7, price=1))
    db.session.commit()


def devs():
    with application.app_context():
        return {x.slug: x.developer for x in Compound.query.all()}


# ---- GET is a preview and nothing more ------------------------------------
before = devs()
page = c.get("/admin/cleanup").get_data(as_text=True)
check("cleanup page renders", "Data Cleanup" in page)
check("spelling variants are grouped",
      "Madaar Development (1)" in page and "Rock developments (1)" in page and "People" in page)
check("the more common spelling is the one kept", "<strong>Madaar Developments</strong> (2)" in page)
check("the spelling that has a logo is kept even when less common", "<strong>Hyde Park</strong> (1)" in page)
check("Modon / Modon Egypt / Modon Properties are not offered as one company",
      'value="modon"' not in page and "Modon Egypt (1)" not in page)
check("6th Settlement compound is listed for the move", "ZED East (now West Cairo)" in page)
check("a Sheikh Zayed compound is not listed for the move", "Zayed One (now" not in page)
check("bedroom fix counts only the absurd units", "Clear the bedroom count on 2 unit(s)" in page, page[:200])
check("look-alike compounds are listed", "creekview-2" in page)
check("a name that merely ends in a number is not called a duplicate", "district-5" not in page)
check("no-area and no-price compounds are listed", "No Area" in page and "No Price" in page)
check("viewing the page changed nothing", devs() == before)


def post(**data):
    token, _ = fields(c, "/admin/cleanup")
    data["csrf_token"] = token
    return c.post("/admin/cleanup", data=data, follow_redirects=True)


# ---- nothing ticked -> nothing changed -------------------------------------
r = post()
check("submitting with nothing ticked changes nothing",
      "Nothing was ticked" in r.get_data(as_text=True) and devs() == before)

# ---- one developer group only ---------------------------------------------
r = post(developer_group=["madaar"])
after = devs()
check("a ticked developer group is merged", after["a3"] == "Madaar Developments")
check("an unticked developer group is left alone",
      after["b1"] == "Rock developments" and after["c1"] == "People & Places")
with application.app_context():
    check("location fix did not run when not ticked",
          Compound.query.filter_by(slug="zed-east").one().location == "West Cairo")
    check("bedroom fix did not run when not ticked",
          Unit.query.filter(Unit.bedrooms >= 10).count() == 2)

# ---- everything ------------------------------------------------------------
r = post(developer_group=["rock", "people and places", "hyde park", "modon"],
         fix_location="1", fix_bedrooms="1")
html = r.get_data(as_text=True)
after = devs()
check("cleanup reports what it did", "Cleanup applied" in html, html[:300])
check("case-only variants are merged", after["b1"] == after["b2"] == "Rock Developments")
check("'&' and 'and' variants are merged", after["c1"] == after["c2"])
check("merge goes to the spelling that has the logo",
      after["h1"] == after["h2"] == after["h3"] == "Hyde Park")
check("posting a key that is not a real group changes nothing",
      (after["m1"], after["m2"], after["m3"]) == ("Modon", "Modon Egypt", "Modon Properties"))
with application.app_context():
    check("6th Settlement compound moved to New Cairo",
          Compound.query.filter_by(slug="zed-east").one().location == "New Cairo")
    check("other West Cairo compounds stay put",
          Compound.query.filter_by(slug="zayed-one").one().location == "West Cairo")
    beds = sorted((u.bedrooms is None, u.bedrooms or 0) for u in Unit.query.all())
    check("absurd bedroom counts are cleared, real ones kept",
          Unit.query.filter(Unit.bedrooms >= 10).count() == 0
          and Unit.query.filter(Unit.bedrooms == 3).count() == 1
          and Unit.query.filter(Unit.bedrooms == 7).count() == 1)
    check("no unit was deleted by the bedroom fix", Unit.query.count() == 5)
    check("the logo row survives under the kept name, with one row per company",
          Developer.query.filter_by(name="Hyde Park").one().logo_url == "/uploads/hp.png"
          and Developer.query.filter_by(name="Rock developments").first() is None
          and Developer.query.filter_by(name="Rock Developments").count() == 1)
    check("no compound was created or deleted", Compound.query.count() == len(before))

page = c.get("/admin/cleanup").get_data(as_text=True)
check("after applying, nothing is left to fix automatically", "Nothing to fix automatically" in page)

# ---- access ----------------------------------------------------------------
anon = application.test_client()
r = anon.get("/admin/cleanup")
check("cleanup page needs an admin session", r.status_code in (302, 303))
r = c.post("/admin/cleanup", data={"fix_bedrooms": "1"})
check("cleanup POST without a csrf token is refused", r.status_code != 200)

# ---- compound page: description not printed twice --------------------------
page = c.get("/compound/twice").get_data(as_text=True)
check("a long description that repeats the short one shows it once",
      page.count("New launch by X in Y.") == 1 and "Payment plan from 5% over 8 years." in page,
      str(page.count("New launch by X in Y.")))
page = c.get("/compound/once").get_data(as_text=True)
check("unrelated short and long descriptions both still show",
      "A short line." in page and "A different long text entirely." in page)

# ---- the startup mapping ---------------------------------------------------
import inspect, app as appmod2   # noqa: E402
src = inspect.getsource(appmod2)
check("6th Settlement maps to New Cairo for new rows",
      '"6th Settlement": "New Cairo"' in src and '"6th Settlement": "West Cairo"' not in src)

raise SystemExit(finish("cleanup"))
