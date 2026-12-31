"""/new-launches, and the homepage row that leads to it.

Before this page existed a desktop visitor could see three launches, full
stop: the homepage row hid every card after the third and its "view all" link
went to the general listing. These cases pin that every flagged launch is
reachable, and that the page only ever shows launches.
"""

import os
import re

os.environ["FORM_MIN_SECONDS"] = "0"

import support
from support import application, check, finish, assert_foreign_keys_enforced

assert_foreign_keys_enforced()

from datetime import datetime, timedelta   # noqa: E402
from models import db, Compound, Unit       # noqa: E402

c = application.test_client()

with application.app_context():
    now = datetime.utcnow()
    for i in range(15):
        db.session.add(Compound(
            name=f"Launch {i:02d}", slug=f"launch-{i:02d}", developer="Dev A" if i % 2 else "Dev B",
            location="New Cairo", area="5th Settlement" if i < 9 else "New Zayed",
            min_price=None if i == 3 else 1000000 + i, cover_image_url="" if i == 4 else f"https://img.example/{i}.jpg",
            is_launch=True, is_published=True, created_at=now - timedelta(minutes=i)))
    db.session.add(Compound(name="Ordinary", slug="ordinary", area="5th Settlement", is_launch=False, is_published=True))
    db.session.add(Compound(name="Unpublished Launch", slug="unpublished-launch", area="5th Settlement",
                            is_launch=True, is_published=False))
    by_unit = Compound(name="Launch By Unit", slug="launch-by-unit", area="Ras El Hekma", location="North Coast",
                       is_launch=False, is_published=True, created_at=now - timedelta(days=2))
    db.session.add(by_unit)
    db.session.commit()
    db.session.add(Unit(compound_id=by_unit.id, unit_type="Villa", price=1, is_launch=True))
    db.session.add(Unit(compound_id=by_unit.id, unit_type="Chalet", price=1, is_launch=True))
    db.session.commit()

r = c.get("/new-launches")
page = r.get_data(as_text=True)
tiles = re.findall(r'<a class="launch-tile" href="/compound/([^"]+)"', page)

check("launches page loads", r.status_code == 200)
check("every flagged launch is on the page, not a capped few", len(tiles) == 16, str(len(tiles)))
check("newest launch comes first", tiles[:3] == ["launch-00", "launch-01", "launch-02"], str(tiles[:3]))
check("a compound flagged only through its units counts, and appears once",
      tiles.count("launch-by-unit") == 1)
check("an ordinary compound is not on the launches page", "ordinary" not in tiles)
check("an unpublished launch is not shown", "unpublished-launch" not in tiles)
check("a launch with a price shows it as a start price", "1,000,000 EGP" in page and "Start price" in page)
check("a launch with no price says so", page.count("Price on request") == 2, str(page.count("Price on request")))
check("a launch with no cover uses the placeholder, never an empty image",
      'src=""' not in page and "img/placeholder.jpg" in page)
check("area chips are listed with their counts, busiest first",
      page.index(">5th Settlement <span>9<") < page.index(">New Zayed <span>6<") < page.index(">Ras El Hekma <span>1<"))
check("the page has its own title and description",
      "<title>New Launches in Egypt" in page and "16 new real estate launches" in page)

zayed = c.get("/new-launches?area=New+Zayed").get_data(as_text=True)
z_tiles = re.findall(r'<a class="launch-tile" href="/compound/([^"]+)"', zayed)
check("an area chip narrows the grid to that area", len(z_tiles) == 6 and all(t >= "launch-09" for t in z_tiles), str(z_tiles))
check("the filtered page is titled for the area", "<title>New Launches in New Zayed" in zayed)
check("the chips still show every area's full count while filtered", "All <span>16<" in zayed)

odd = c.get("/new-launches?area=Nowhere").get_data(as_text=True)
check("an unknown area shows everything rather than an empty page",
      len(re.findall(r'class="launch-tile"', odd)) == 16)

hostile = c.get("/new-launches?area=%3Cscript%3Ealert(1)%3C/script%3E").get_data(as_text=True)
check("a hostile area value is not echoed into the page", "<script>alert(1)" not in hostile)

# ---- homepage row -----------------------------------------------------------
home = c.get("/").get_data(as_text=True)
check("homepage row links to the launches page", 'href="/new-launches">View all launches' in home)
check("homepage row hides no launch card on desktop: it scrolls sideways instead",
      ".mv-launch-card:nth-child(n+" not in home)
check("desktop row is sized to three cards per view",
      "width: calc((100% - 48px) / 3)" in home)
check("homepage row has previous / next controls",
      'id="launches-prev"' in home and 'id="launches-next"' in home
      and 'aria-label="Next launches"' in home)
home_cards = re.findall(r'<a class="mv-launch-card" href="/compound/([^"]+)"', home)
check("homepage row carries the newest launches", home_cards[:6] == tiles[:6], str(home_cards[:6]))
check("the site navigation links to the launches page", 'href="/new-launches"' in home and ">New Launches</a>" in home)

# The launches row is the first thing under the hero and its search, ahead of
# the stats strip; the budget calculator is a page of its own, linked from the
# home page. Compared against the row's own <h2>, not the nav link.
launches_h2 = home.find('<h2 class="mv-title">New Launches</h2>')
stats_at = home.find('<section class="hero-stats">')
check("the New Launches row comes straight after the hero, before the stats",
      -1 < launches_h2 < stats_at, f"launches at {launches_h2}, stats at {stats_at}")
check("the calculator is linked from the home page, not built into it",
      'href="/calculator"' in home and 'id="calc-downpayment-slider"' not in home)
calc_page = c.get("/calculator")
calc_html = calc_page.get_data(as_text=True)
check("the calculator page holds the panel and nothing of the home page",
      calc_page.status_code == 200 and 'id="calc-downpayment-slider"' in calc_html
      and "Find Properties Within Your Budget</h2>" in calc_html and 'class="hero hero--home"' not in calc_html)
check("it is its own address for Google", '<link rel="canonical" href="' in calc_html and '/calculator">' in calc_html)

sitemap = c.get("/sitemap.xml").get_data(as_text=True)
check("the launches page is in the sitemap", "<loc>https://meleveneg.com/new-launches</loc>" in sitemap)

# ---- no launches at all -----------------------------------------------------
with application.app_context():
    Unit.query.update({"is_launch": False})
    Compound.query.update({"is_launch": False})
    db.session.commit()
empty = c.get("/new-launches")
check("with nothing flagged the page still loads and says so",
      empty.status_code == 200 and "No launches are listed right now" in empty.get_data(as_text=True))

raise SystemExit(finish("launches"))
