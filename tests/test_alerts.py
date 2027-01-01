"""'Notify me': a visitor leaves a WhatsApp number and is told, by a person,
when a project's starting price changes or a new launch is added."""

import os

os.environ["FORM_MIN_SECONDS"] = "0"

import support
from support import application, check, finish, fields, login, assert_foreign_keys_enforced

assert_foreign_keys_enforced()

from models import db, Compound, PriceAlert   # noqa: E402

c = application.test_client()
with application.app_context():
    db.session.add(Compound(name="Ogami", slug="ogami", developer="SODIC", location="North Coast",
                            area="Ras El Hekma", min_price=16999000, currency="EGP", is_published=True))
    db.session.commit()

page = c.get("/compound/ogami").get_data(as_text=True)
check("visitors do not see the box before it is approved", "alert-box" not in page)
page = c.get("/compound/ogami?preview=alert").get_data(as_text=True)
check("the preview shows the box with its form", 'class="alert-box"' in page and 'name="phone"' in page)

token, ts = fields(c, "/compound/ogami?preview=alert")
form = {"csrf_token": token, "form_ts": ts, "compound": "ogami", "name": "Ahmed Hassan", "phone": "010 1234 5678"}
c.post("/alerts", data=form)
with application.app_context():
    rows = PriceAlert.query.all()
    check("asking saves the number the way WhatsApp reads it",
          len(rows) == 1 and rows[0].phone == "201012345678" and float(rows[0].last_price) == 16999000)
c.post("/alerts", data=form)
with application.app_context():
    check("asking twice is kept once", PriceAlert.query.count() == 1)
c.post("/alerts", data=dict(form, phone="12"))
with application.app_context():
    check("a number that cannot be a phone is refused", PriceAlert.query.count() == 1)

check("the list is not public", c.get("/admin/alerts").status_code in (301, 302))
login(c)
page = c.get("/admin/alerts").get_data(as_text=True)
check("nobody is due while the price is the same", "Nobody is waiting" in page and "Ahmed Hassan" in page)

with application.app_context():
    Compound.query.filter_by(slug="ogami").one().min_price = 17500000
    db.session.commit()
page = c.get("/admin/alerts").get_data(as_text=True)
check("a price change puts them under Due, with the message written",
      "16,999,000 to 17,500,000 EGP" in page and "https://wa.me/201012345678?text=" in page)

token, _ = fields(c, "/admin/alerts")
with application.app_context():
    alert_id = PriceAlert.query.one().id
c.post("/admin/alerts", data={"csrf_token": token, "alert_id": alert_id, "action": "sent"})
page = c.get("/admin/alerts").get_data(as_text=True)
with application.app_context():
    check("pressing Sent clears them until the next change",
          "Nobody is waiting" in page and float(PriceAlert.query.one().last_price) == 17500000)

token, ts = fields(c, "/compound/ogami?preview=alert")
c.post("/alerts", data={"csrf_token": token, "form_ts": ts, "name": "Mona Adel", "phone": "+20 111 222 3334"})
with application.app_context():
    db.session.add(Compound(name="New Tower", slug="new-tower", developer="Ora", location="New Cairo",
                            is_launch=True, is_published=True))
    db.session.commit()
page = c.get("/admin/alerts").get_data(as_text=True)
check("a new launch puts launch subscribers under Due", "New launch: New Tower" in page and "wa.me/201112223334" in page)

c.post("/admin/alerts", data={"csrf_token": token, "alert_id": alert_id, "action": "delete"})
with application.app_context():
    check("a person can be removed from the list", PriceAlert.query.filter_by(id=alert_id).count() == 0)
    ogami = Compound.query.filter_by(slug="ogami").one()
    db.session.add(PriceAlert(name="X Y", phone="201000000000", compound_id=ogami.id, last_price=1))
    db.session.commit()
    db.session.delete(ogami)
    db.session.commit()
    check("deleting a compound does not fail on its alerts", Compound.query.filter_by(slug="ogami").count() == 0)

raise SystemExit(finish("alerts"))
