"""The compound page on a phone: units grouped by type, and the callback form."""

import os

os.environ["FORM_MIN_SECONDS"] = "0"

import support
from support import application, check, fields, finish, assert_foreign_keys_enforced

assert_foreign_keys_enforced()

import app as appmod                              # noqa: E402
from models import db, Compound, Unit, Lead       # noqa: E402

with application.app_context():
    c = Compound(name="Grouped", slug="grouped", developer="Dev", area="Ras El Hekma",
                 is_published=True, contact_whatsapp="201000000001")
    empty = Compound(name="No Units", slug="no-units", is_published=True)
    db.session.add_all([c, empty])
    db.session.commit()
    db.session.add_all([
        Unit(compound_id=c.id, unit_type="Villa", bedrooms=4, area_sqm=300, price=45000000, currency="EGP"),
        Unit(compound_id=c.id, unit_type="Chalet", bedrooms=2, area_sqm=123, price=16999000, currency="EGP"),
        Unit(compound_id=c.id, unit_type="Chalet", bedrooms=3, area_sqm=182, price=31000000, currency="EGP"),
        Unit(compound_id=c.id, unit_type="Chalet", bedrooms=3, area_sqm=160, price=None, currency="EGP"),
        Unit(compound_id=c.id, unit_type=None, price=880000, currency="EGP"),
    ])
    db.session.commit()

    groups = appmod.unit_groups(Compound.query.filter_by(slug="grouped").one())
    check("units are grouped by type, cheapest type first",
          [g["type"] for g in groups] == ["Unit", "Chalet", "Villa"], str([g["type"] for g in groups]))
    chalet = groups[1]
    check("a group shows its price range in short form", chalet["prices"] == "17.0M – 31.0M", chalet["prices"])
    check("and its bedroom and area ranges", chalet["beds"] == "2 – 3" and chalet["areas"] == "123 – 182",
          f"{chalet['beds']} / {chalet['areas']}")
    check("a unit without a price sorts last inside its group", chalet["units"][-1].price is None)
    check("a single value is not written as a range", groups[2]["prices"] == "45.0M")
    check("prices under a million are shown in thousands", groups[0]["prices"] == "880K")

client = application.test_client()
page = client.get("/compound/grouped").get_data(as_text=True)
check("the page lists one row per unit type", page.count('class="unit-group"') == 3)
check("the old one-card-per-unit grid is gone", "unit-card-grid" not in page)
check("each unit keeps a WhatsApp link that names the unit type", "Grouped%20%28Villa%29" in page)
check("the bar's WhatsApp button names the project", "interested%20in%20Grouped." in page)
check("and uses the compound's own number", "wa.me/201000000001" in page)
check("the bar has a Call me button with its form", 'id="wa-callback-open"' in page and 'id="wa-callback-sheet"' in page)
check("a compound with no units has no table", "unit-groups" not in client.get("/compound/no-units").get_data(as_text=True))
home = client.get("/").get_data(as_text=True)
check("other pages keep the two-button bar", 'id="wa-callback-open"' not in home and "wa-float" in home)
arabic = client.get("/ar/compound/grouped").get_data(as_text=True)
check("the Arabic page has the callback form, in Arabic",
      'id="wa-callback-sheet"' in arabic and 'name="lang" value="ar"' in arabic)

token, ts = fields(client, "/compound/grouped")
response = client.post("/compound/grouped/interested", data={
    "csrf_token": token, "form_ts": ts, "name": "Callback Tester", "phone": "01012345678",
    "message": "Callback requested from the bottom bar"})
with application.app_context():
    lead = Lead.query.filter_by(name="Callback Tester").first()
    check("the callback form saves an enquiry against the compound",
          lead is not None and lead.compound_id is not None, str(response.status_code))

raise SystemExit(finish("compound_page"))
