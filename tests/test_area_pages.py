"""English area pages, the fact-built overview and FAQ, leftover copies, and
the delivery-year backfill."""

import support
from support import application, check, finish, assert_foreign_keys_enforced

assert_foreign_keys_enforced()

import en_content                                  # noqa: E402
from models import db, Compound, Unit              # noqa: E402

LONG = "A hand-written description. " * 12

with application.app_context():
    def compound(name, slug, **kw):
        kw.setdefault("developer", "Sea Developments")
        kw.setdefault("area", "Ras El Hekma")
        kw.setdefault("location", "North Coast")
        c = Compound(name=name, slug=slug, is_published=True, **kw)
        db.session.add(c)
        db.session.commit()
        return c

    a = compound("Alpha Bay", "alpha-bay", min_price=12500000, max_price=40000000,
                 short_description="A resort in North Coast, North Coast.",
                 full_description="Alpha Bay is a resort in North Coast, North Coast.")
    written = compound("Delta", "delta", min_price=5000000, short_description="New launch by X.",
                       full_description="Payment plan from 5% over 8 years.")
    b = compound("Beta Shore", "beta-shore", min_price=9000000, full_description=LONG,
                 short_description="Hand-written lead.")
    c3 = compound("Gamma", "gamma", developer="Other Dev")
    lone = compound("Lone", "lone", area="Tiny Area", location="Red Sea")
    c3.cover_image_url = "/uploads/gamma.jpg"
    db.session.commit()
    copy = compound("alpha bay", "alpha-bay-2")
    other = compound("Phase Two", "phase-2")           # ends in a number, is not a copy
    db.session.add_all([
        Unit(compound_id=a.id, unit_type="Chalet", bedrooms=2, area_sqm=120, price=12500000,
             delivery_year=2029, payment_plan="5% down payment / 8 years"),
        Unit(compound_id=a.id, unit_type="Villa", bedrooms=4, area_sqm=300, price=40000000,
             delivery_year=2030, payment_plan="10% down payment / 10 Years"),
        Unit(compound_id=b.id, unit_type="Chalet", bedrooms=3, price=9000000, delivery_year=8),
    ])
    db.session.commit()

    a = Compound.query.filter_by(slug="alpha-bay").one()
    text = " ".join(en_content.overview(a))
    check("overview names developer and place once", "by Sea Developments in Ras El Hekma, North Coast." in text, text)
    check("overview lists unit types, beds and sizes",
          "chalets and villas" in text and "2 to 4 bedrooms" in text and "120 to 300 m²" in text, text)
    check("overview states the price range", "from 12.5M EGP and reach 40M EGP" in text, text)
    check("overview states the plan from the units",
          "down payment from 5%" in text and "up to 10 years" in text, text)
    check("overview states delivery from the units", "from 2029 to 2030" in text, text)
    check("a compound with nothing to say gets no overview",
          en_content.overview(Compound.query.filter_by(slug="gamma").one()) == [])
    check("an impossible delivery year is ignored",
          en_content.delivery_years(Compound.query.filter_by(slug="beta-shore").one()) == [])
    check("a repeated place is said once",
          en_content.tidy("A resort in North Coast, North Coast.") == "A resort in North Coast.")
    check("tidy leaves ordinary text alone",
          en_content.tidy("Villas, chalets, and Villas in Sahel.") == "Villas, chalets, and Villas in Sahel.")

client = application.test_client()

page = client.get("/compound/alpha-bay")
html = page.get_data(as_text=True)
check("a thin compound page shows the fact overview", "Alpha Bay offers chalets and villas" in html)
check("and not the stub sentence", "Alpha Bay is a resort in" not in html)
html = client.get("/compound/delta").get_data(as_text=True)
check("a short description a person wrote is never hidden",
      "Payment plan from 5% over 8 years." in html and "Prices start from 5M EGP" in html)
html = client.get("/compound/alpha-bay").get_data(as_text=True)
check("the lead is shown without the repeated place", "A resort in North Coast.</p>" in html)
check("the page has an FAQ", "Questions about Alpha Bay" in html and "What are the prices in Alpha Bay?" in html)
check("with FAQ markup", '"FAQPage"' in html)
check("and links to its area page", 'href="/area/ras-el-hekma"' in html)

html = client.get("/compound/beta-shore").get_data(as_text=True)
check("a compound with a real description keeps it", "A hand-written description." in html)
check("and gets no generated overview", "Beta Shore is a project by" not in html)

page = client.get("/area/ras-el-hekma")
html = page.get_data(as_text=True)
check("an area with three compounds has an English page", page.status_code == 200, str(page.status_code))
check("it is titled for the search", "<title>Compounds in Ras El Hekma" in html)
check("it lists its compounds", "Alpha Bay" in html and "Beta Shore" in html and "Gamma" in html)
check("its intro is built from the rows",
      "Prices start from 5M EGP in Delta." in html and "Other Dev and Sea Developments" in html, "")
check("it pairs with the Arabic page", 'hreflang="ar" href="http' in html and "/ar/area/ras-el-hekma" in html)
check("it has FAQ markup", '"FAQPage"' in html)
check("its heading sits on a photo from the area", "url('/uploads/gamma.jpg')" in html)
check("a region has a page too", client.get("/area/north-coast").status_code == 200)
check("the region links to its areas", 'href="/area/ras-el-hekma"' in client.get("/area/north-coast").get_data(as_text=True))
check("an area with one compound has none", client.get("/area/tiny-area").status_code == 404)
check("the Arabic page pairs back", "/area/ras-el-hekma" in client.get("/ar/area/ras-el-hekma").get_data(as_text=True))

html = client.get("/developer/sea-developments").get_data(as_text=True)
check("a developer page has an intro", "by Sea Developments." in html and "Prices start from 5M EGP" in html)

page = client.get("/compound/alpha-bay-2")
check("a leftover copy redirects to the real page",
      page.status_code == 301 and page.headers["Location"].endswith("/compound/alpha-bay"),
      f"{page.status_code} {page.headers.get('Location')}")
page = client.get("/ar/compound/alpha-bay-2")
check("in Arabic too", page.status_code == 301 and page.headers["Location"].endswith("/ar/compound/alpha-bay"))
check("a slug that merely ends in a number is not a copy", client.get("/compound/phase-2").status_code == 200)

# A launch page the owner confirmed is an older project under another name.
with application.app_context():
    db.session.add(Compound(name="Nurai", slug="nurai", area="x", is_published=True))
    db.session.add(Compound(name="U Nurai", slug="u-nurai", area="x", is_published=True, is_launch=True))
    db.session.commit()
page = client.get("/compound/u-nurai")
check("a launch name for an existing project redirects to it",
      page.status_code == 301 and page.headers["Location"].endswith("/compound/nurai"),
      f"{page.status_code} {page.headers.get('Location')}")
check("the project's own page still opens", client.get("/compound/nurai").status_code == 200)

xml = client.get("/sitemap.xml").get_data(as_text=True)
check("the sitemap lists English area pages", "/area/ras-el-hekma</loc>" in xml and "/area/north-coast</loc>" in xml)
check("and English developer pages", "/developer/sea-developments</loc>" in xml)
check("and leaves the copy out", "/compound/alpha-bay-2</loc>" not in xml and "/compound/alpha-bay</loc>" in xml)

html = client.get("/").get_data(as_text=True)
check("the footer links an area to its page", 'href="/area/ras-el-hekma"' in html)
check("and a small area to the filtered list", "/compounds?area=Tiny+Area" in html)

html = client.get("/locations").get_data(as_text=True)
check("the Locations page has the area map, with a marker for a known region",
      'id="loc-map"' in html and '"name": "North Coast"' in html and '"lat": 31.03' in html)
check("a region with no known point gets no marker but keeps its card",
      '"name": "Red Sea"' in html and "Tiny Area" not in html.split('id="loc-map"')[1].split("</script>")[1].split("</script>")[0])
check("the page can be indexed and its heading is readable",
      'content="noindex"' not in html and "color: var(--color-white);" in html)

finish("area pages")
