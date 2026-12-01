"""The bulk CSV import, and in particular its two refresh switches.

`update_existing` (compounds) and `replace_existing` (units) exist so a
re-scrape of nawy.com can be loaded over the live data. The failure they
replace was quiet: re-importing a compound made a second copy at `<slug>-2`
and re-importing its units stacked them on top of the old ones. So the cases
here are mostly about what must NOT change -- hand-written descriptions, an
uploaded cover, the units of a compound the file never mentions.
"""

import io
import os

os.environ["FORM_MIN_SECONDS"] = "0"

import support
from support import (application, check, fields, finish, login,
                     assert_foreign_keys_enforced)

assert_foreign_keys_enforced()

from models import db, Compound, Unit   # noqa: E402

COMPOUND_HEADER = ("name,slug,developer,location,area,location_detail,short_description,"
                   "full_description,min_price,max_price,currency,land_area_acres,delivery_year,"
                   "cover_image_url,contact_phone,contact_whatsapp,is_featured,is_launch,is_published")
UNIT_HEADER = ("compound_slug,unit_type,phase,delivery_year,bedrooms,bathrooms,area_sqm,price,"
               "currency,payment_plan,image_url,is_available,is_launch")


def post_csv(client, path, text, **extra):
    token, _ = fields(client, "/admin/import")
    data = {"csrf_token": token, "csv_file": (io.BytesIO(text.encode("utf-8")), "f.csv")}
    data.update(extra)
    return client.post(path, data=data, content_type="multipart/form-data",
                       follow_redirects=True)


c = application.test_client()
login(c)

with application.app_context():
    db.session.add(Compound(
        name="Alpha Bay", slug="alpha-bay", developer="Alpha Dev", location="North Coast",
        area="Ras El Hekma", short_description="Written by hand.", full_description="Long, by hand.",
        min_price=5000000, max_price=9000000, currency="EGP", delivery_year=2027,
        cover_image_url="/uploads/mine.jpg", contact_phone="0100", is_featured=True,
        is_launch=True, is_published=True))
    db.session.add(Compound(
        name="Beta Hills", slug="beta-hills", developer="", location="", area="",
        short_description="", full_description="", min_price=1000000, max_price=2000000,
        currency="EGP", cover_image_url="https://old.example/b.jpg", is_published=False))
    db.session.add(Compound(name="Gamma", slug="gamma", is_published=True))
    db.session.commit()
    ids = {x.slug: x.id for x in Compound.query.all()}
    for slug, n in (("alpha-bay", 3), ("beta-hills", 2), ("gamma", 2)):
        for i in range(n):
            db.session.add(Unit(compound_id=ids[slug], unit_type="Old", price=1000 + i))
    db.session.commit()

# ---- compounds: update_existing ------------------------------------------
rows = "\n".join([
    COMPOUND_HEADER,
    # existing, fully filled in by hand
    "Alpha Bay RENAMED,alpha-bay,Other Dev,New Cairo,Elsewhere,,[REWRITE NEEDED],[REWRITE NEEDED],"
    "6500000.0,12000000.0,usd,300,2029,https://nawy.example/a.jpg,0999,0999,false,false,false",
    # existing, mostly empty
    "Beta Hills,beta-hills,Beta Dev,New Cairo,5th Settlement,Ring Rd,Short new,Full new,"
    ",,EGP,120,,https://nawy.example/b.jpg,,,true,true,true",
    # brand new, slug left blank
    "Delta Park,,Delta Dev,6th of October,Sheikh Zayed,,[REWRITE NEEDED],[REWRITE NEEDED],"
    "3000000,4000000,EGP,,2030,https://nawy.example/d.jpg,,,false,true,true",
])
r = post_csv(c, "/admin/compounds/import", rows, update_existing="1")
html = r.get_data(as_text=True)
check("update import reports its counts", "Updated 2 existing compound(s)" in html and "created 1 new" in html, html[:300])

with application.app_context():
    check("no duplicate was created for an existing slug",
          Compound.query.filter(Compound.slug.like("alpha-bay%")).count() == 1
          and Compound.query.filter(Compound.slug.like("beta-hills%")).count() == 1)
    a = Compound.query.filter_by(slug="alpha-bay").one()
    check("prices are refreshed", int(a.min_price) == 6500000 and int(a.max_price) == 12000000)
    check("currency follows the new prices", a.currency == "USD")
    check("delivery year is refreshed", a.delivery_year == 2029)
    check("name is kept", a.name == "Alpha Bay")
    check("hand-written descriptions are kept",
          a.short_description == "Written by hand." and a.full_description == "Long, by hand.")
    check("developer/location/area already set are kept",
          (a.developer, a.location, a.area) == ("Alpha Dev", "North Coast", "Ras El Hekma"))
    check("an uploaded cover image is kept", a.cover_image_url == "/uploads/mine.jpg")
    check("contact number already set is kept", a.contact_phone == "0100")
    check("empty contact field is filled", a.contact_whatsapp == "0999")
    check("is_featured is not cleared", a.is_featured is True)
    check("is_launch set by hand is not cleared", a.is_launch is True)
    check("is_published is not changed", a.is_published is True)
    check("empty land area is filled", a.land_area_acres is not None and int(a.land_area_acres) == 300)

    b = Compound.query.filter_by(slug="beta-hills").one()
    check("blank price cells do not erase prices", int(b.min_price) == 1000000 and int(b.max_price) == 2000000)
    check("empty text fields are filled",
          (b.developer, b.location, b.area, b.location_detail) == ("Beta Dev", "New Cairo", "5th Settlement", "Ring Rd")
          and b.short_description == "Short new" and b.full_description == "Full new")
    check("an external cover image is replaced", b.cover_image_url == "https://nawy.example/b.jpg")
    check("is_launch is switched on", b.is_launch is True)
    check("an unpublished compound stays unpublished", b.is_published is False)
    check("is_featured is not switched on by the file", not b.is_featured)

    d = Compound.query.filter_by(slug="delta-park").first()
    check("a new compound is created", d is not None and d.is_launch is True)
    check("the rewrite placeholder is never stored",
          d is not None and d.short_description == "" and d.full_description == ""
          and Compound.query.filter(Compound.short_description.like("%REWRITE%")).count() == 0)
    check("units are untouched by a compound import", Unit.query.count() == 7)

r = post_csv(c, "/admin/compounds/import", rows, update_existing="1")
check("a second identical update changes nothing",
      "Updated 0 existing compound(s), 3 already up to date, created 0 new" in r.get_data(as_text=True),
      r.get_data(as_text=True)[:300])

# ---- compounds: default mode is unchanged --------------------------------
r = post_csv(c, "/admin/compounds/import",
             COMPOUND_HEADER + "\nGamma,gamma,,,,,,,1,2,EGP,,,,,,false,false,true")
with application.app_context():
    check("without the switch a taken slug still gets a suffix",
          Compound.query.filter_by(slug="gamma-2").first() is not None)
    g = Compound.query.filter_by(slug="gamma").one()
    check("without the switch the original is not modified", g.min_price is None)

# ---- units: replace_existing ---------------------------------------------
unit_rows = "\n".join([
    UNIT_HEADER,
    "alpha-bay,Chalet,Phase 1,2029,2,2,110,6500000,EGP,5% DP 8 years,,true,false",
    "alpha-bay,Villa,Phase 1,2029,4,4,300,12000000,EGP,5% DP 8 years,,true,true",
    "no-such-compound,Villa,,,,,,1,EGP,,,true,false",
    "delta-park,Apartment,,2030,3,2,160,3000000,EGP,10% DP 7 years,,true,true",
])
r = post_csv(c, "/admin/units/import", unit_rows, replace_existing="1")
html = r.get_data(as_text=True)
check("replace import reports its counts",
      "Replaced the units of 2 compound(s): removed 3 old unit(s), imported 3 new" in html, html[:300])
check("unknown slugs are still reported", "no-such-compound" in html)
with application.app_context():
    a_units = Unit.query.filter_by(compound_id=ids["alpha-bay"]).all()
    check("a compound in the file has exactly the file's units",
          sorted(u.unit_type for u in a_units) == ["Chalet", "Villa"])
    check("payment plan and launch flag are stored",
          any(u.payment_plan == "5% DP 8 years" and u.is_launch for u in a_units))
    check("a compound NOT in the file keeps its units",
          Unit.query.filter_by(compound_id=ids["beta-hills"]).count() == 2
          and Unit.query.filter_by(compound_id=ids["gamma"]).count() == 2)
    check("a compound with no units before gets its rows",
          Unit.query.join(Compound).filter(Compound.slug == "delta-park").count() == 1)

# ---- units: default mode is unchanged ------------------------------------
r = post_csv(c, "/admin/units/import", UNIT_HEADER + "\nalpha-bay,Studio,,,1,1,50,900000,EGP,,,true,false")
with application.app_context():
    check("without the switch units are appended",
          Unit.query.filter_by(compound_id=ids["alpha-bay"]).count() == 3)

# ---- the page itself ------------------------------------------------------
page = c.get("/admin/import").get_data(as_text=True)
check("import page offers both switches",
      'name="update_existing"' in page and 'name="replace_existing"' in page)
check("import page lists the columns the code reads",
      "location, area" in page and "is_launch, is_published" in page and "currency, payment_plan" in page)

raise SystemExit(finish("import"))
