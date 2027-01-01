"""The Locations map: sub-area pins, and a project's own pin from a map link.

A pin is a claim about where something is, so the rules are narrow: a project
only ever gets one from a real Google Maps link pasted in the admin, a link
that gives no point inside Egypt is refused, and a short share link is asked
once where it points without the server ever going there.
"""

import os

os.environ["FORM_MIN_SECONDS"] = "0"

import support
from support import application, check, finish, fields, login, assert_foreign_keys_enforced

assert_foreign_keys_enforced()

import app as app_module                 # noqa: E402
from app import coords_from_maps_link    # noqa: E402
from models import db, Compound          # noqa: E402

check("a place link gives the place's own pin, not the map's centre",
      coords_from_maps_link("https://www.google.com/maps/place/X/@31.10,28.00,14z/data=!3m1!4b1!4m6!3m5!8m2!3d31.0846584!4d28.0284885")
      == (31.084658, 28.028489))
check("a link with only a map centre still gives a point",
      coords_from_maps_link("https://www.google.com/maps/@30.0038,31.4249,15z") == (30.0038, 31.4249))
check("a ?q= link gives a point",
      coords_from_maps_link("https://maps.google.com/?q=27.3989,33.6741") == (27.3989, 33.6741))
check("a typed pair gives a point", coords_from_maps_link("30.070253, 30.879921") == (30.070253, 30.879921))
check("a point outside Egypt is refused",
      coords_from_maps_link("https://www.google.com/maps/@48.8566,2.3522,12z") is None)
check("text with no point is refused", coords_from_maps_link("near the ring road") is None
      and coords_from_maps_link("") is None)

asked = []
def fake(url):
    asked.append(url)
    return "https://www.google.com/maps/place/Y/@30.1,31.6,15z/data=!3d30.1491507!4d31.6291954"
check("a short share link is asked once where it points",
      coords_from_maps_link("https://maps.app.goo.gl/AbCd123", resolve=fake) == (30.149151, 31.629195)
      and asked == ["https://maps.app.goo.gl/AbCd123"])
asked.clear()
check("no other host is ever asked",
      coords_from_maps_link("https://evil.example/r?x=1", resolve=fake) is None and asked == []
      and coords_from_maps_link("http://maps.app.goo.gl/AbCd123", resolve=fake) is None and asked == [])

c = application.test_client()
with application.app_context():
    rows = [Compound(name="Hekma One", slug="hekma-one", location="North Coast", area="Ras El Hekma", is_published=True),
            Compound(name="Hekma Two", slug="hekma-two", location="North Coast", area="Ras El Hekma", is_published=True),
            Compound(name="Sidi One", slug="sidi-one", location="North Coast", area="Sidi Abdel Rahman", is_published=True),
            Compound(name="Nowhere", slug="nowhere", location="North Coast", area="Some Project Name", is_published=True)]
    db.session.add_all(rows)
    db.session.commit()
    hekma_id = rows[0].id

page = c.get("/locations").get_data(as_text=True)
check("the map opens a region into its sub-areas, with their counts",
      '"name": "Ras El Hekma"' in page and '"name": "Sidi Abdel Rahman"' in page and 'id="loc-back"' in page)
check("a sub-area with no known point gets no pin", '"name": "Some Project Name"' not in page)
check("no project has a pin until it is given one", '"spots": []' in page and "Hekma One" not in page)

login(c)
token, _ = fields(c, f"/admin/compounds/{hekma_id}/edit")
form = {"csrf_token": token, "name": "Hekma One", "location": "North Coast", "area": "Ras El Hekma",
        "currency": "EGP", "is_published": "on"}
c.post(f"/admin/compounds/{hekma_id}/edit", data=dict(form, maps_link="https://www.google.com/maps/@48.8566,2.3522,12z"))
with application.app_context():
    check("a link outside Egypt saves no pin", db.session.get(Compound, hekma_id).latitude is None)
c.post(f"/admin/compounds/{hekma_id}/edit", data=dict(form, maps_link="https://www.google.com/maps/place/X/@31.1,28.0,14z/data=!3d31.0846584!4d28.0284885"))
with application.app_context():
    row = db.session.get(Compound, hekma_id)
    check("a real link saves the pin", (row.latitude, row.longitude) == (31.084658, 28.028489))
edit = c.get(f"/admin/compounds/{hekma_id}/edit").get_data(as_text=True)
check("the form shows the saved point", 'value="31.084658, 28.028489"' in edit)
c.post(f"/admin/compounds/{hekma_id}/edit", data=dict(form, maps_link="31.084658, 28.028489"))
with application.app_context():
    check("saving the form again keeps the pin", db.session.get(Compound, hekma_id).latitude == 31.084658)
page = c.get("/locations").get_data(as_text=True)
check("the project now has its dot on the map, linking to its page",
      '"name": "Hekma One"' in page and "/compound/hekma-one" in page)
detail = c.get("/compound/hekma-one").get_data(as_text=True)
check("its page links to the point in Google Maps", "https://www.google.com/maps?q=31.084658,28.028489" in detail)
check("a project without a pin has no such link",
      "google.com/maps?q=" not in c.get("/compound/hekma-two").get_data(as_text=True))
c.post(f"/admin/compounds/{hekma_id}/edit", data=dict(form, maps_link=""))
with application.app_context():
    check("emptying the field removes the pin", db.session.get(Compound, hekma_id).latitude is None)

# Points the owner approved (map_seed.json).
import json, tempfile                                # noqa: E402
seed_file = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
json.dump({"_about": "text, not an entry",
           "hekma-one": {"lat": 31.05, "lng": 28.01},
           "hekma-two": {"lat": 48.85, "lng": 2.35},
           "no-such-project": {"lat": 30.0, "lng": 31.0}}, seed_file)
seed_file.close()
application.config["MAP_SEED_PATH"] = seed_file.name
with application.app_context():
    check("an approved point is given to a project that has none", application.seed_compound_points() == 1)
    row = db.session.get(Compound, hekma_id)
    check("with the listed coordinates", (row.latitude, row.longitude) == (31.05, 28.01))
    two = Compound.query.filter_by(slug="hekma-two").first()
    check("a point outside Egypt is refused", two.latitude is None)
    row.latitude, row.longitude = 31.2, 28.2
    db.session.commit()
    check("a project that already has a point is left alone",
          application.seed_compound_points() == 0 and db.session.get(Compound, hekma_id).latitude == 31.2)
application.config["MAP_SEED_PATH"] = "/nonexistent/map_seed.json"
with application.app_context():
    check("a missing file changes nothing", application.seed_compound_points() == 0)
with application.app_context():
    real = json.load(open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "map_seed.json")))
    check("the real file parses and every point is inside Egypt",
          all(21.5 <= e["lat"] <= 32.0 and 24.5 <= e["lng"] <= 37.0 for k, e in real.items() if isinstance(e, dict)))

raise SystemExit(finish("map"))
