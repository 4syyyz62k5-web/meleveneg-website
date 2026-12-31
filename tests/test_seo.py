"""What each public page tells a search engine about itself.

Search Console showed 15 pages indexed and 337 "Discovered - currently not
indexed", with every compound page sending the same meta description. These
cases pin the fix: each page describes ITSELF, in the words people search.
"""

import html
import json
import os
import re

os.environ["FORM_MIN_SECONDS"] = "0"

import support
from support import application, check, finish, assert_foreign_keys_enforced

assert_foreign_keys_enforced()

from models import db, Compound, Unit   # noqa: E402

c = application.test_client()

with application.app_context():
    badya = Compound(name="Badya", slug="badya", developer="Palm Hills Developments",
                     location="West Cairo", area="October Gardens", min_price=6967000,
                     max_price=24031000, delivery_year=2028, cover_image_url="/uploads/b.jpg",
                     is_published=True)
    ogami = Compound(name="Ogami Ras El Hekma", slug="ogami-ras-el-hekma", developer="SODIC",
                     location="North Coast", area="Ras El Hekma", min_price=16999000,
                     cover_image_url="https://cdn.example/o.webp", is_published=True)
    launch = Compound(name="Yemm Links Villas", slug="yemm-links-villas", developer="Modon",
                      location="North Coast", area="Ras El Hekma", is_launch=True, is_published=True)
    long_name = Compound(name="Mountain View Executive Residence Katameya", slug="mv-exec",
                         developer="Mountain View", location="New Cairo", area="",
                         min_price=880000, is_published=True)
    hidden = Compound(name="Hidden", slug="hidden", developer="SODIC", is_published=False)
    db.session.add_all([badya, ogami, launch, long_name, hidden])
    db.session.commit()
    for t in ("Apartment", "Townhouse", "Villa"):
        db.session.add(Unit(compound_id=badya.id, unit_type=t, price=1))
    db.session.commit()


def head(path):
    page = c.get(path).get_data(as_text=True)
    title = html.unescape(re.search(r"<title>(.*?)</title>", page, re.S).group(1).strip())
    desc = html.unescape(re.search(r'<meta name="description" content="(.*?)">', page, re.S).group(1))
    canon = html.unescape(re.search(r'rel="canonical" href="(.*?)"', page).group(1))
    og_image = html.unescape(re.search(r'og:image" content="(.*?)"', page).group(1))
    blocks = [json.loads(b) for b in
              re.findall(r'<script type="application/ld\+json">(.*?)</script>', page, re.S)]
    return {"page": page, "title": title, "desc": desc, "canon": canon, "og": og_image, "ld": blocks}


b, o, l, m = head("/compound/badya"), head("/compound/ogami-ras-el-hekma"), \
             head("/compound/yemm-links-villas"), head("/compound/mv-exec")
everything = [b, o, l, m]

# ---- titles ----------------------------------------------------------------
check("title names the developer, the area and what the page offers",
      b["title"] == "Badya by Palm Hills, October Gardens — Prices & Payment Plans", b["title"])
check("no title is longer than a result can show", all(len(x["title"]) <= 65 for x in everything),
      str([len(x["title"]) for x in everything]))
check("a place already in the compound's name is not repeated in the title",
      o["title"].count("Ras El Hekma") == 1, o["title"])
check("a very long name still gets a title of its own",
      m["title"].startswith("Mountain View Executive Residence Katameya"), m["title"])
check("every compound has a different title", len({x["title"] for x in everything}) == 4)

# ---- descriptions ----------------------------------------------------------
check("every compound has a different description", len({x["desc"] for x in everything}) == 4)
check("no compound page sends the consultancy's own blurb",
      not any("boutique Egyptian real estate advisory" in x["desc"] for x in everything))
check("description carries developer, place and starting price",
      "Palm Hills Developments" in b["desc"] and "October Gardens" in b["desc"]
      and "from 6.97M EGP" in b["desc"], b["desc"])
check("no description is longer than a snippet", all(len(x["desc"]) <= 160 for x in everything),
      str([len(x["desc"]) for x in everything]))
check("descriptions end on a whole sentence", all(x["desc"].endswith(".") for x in everything),
      str([x["desc"][-20:] for x in everything]))
check("a launch with no price says so instead of inventing one",
      "New launch." in l["desc"] and "Prices from" not in l["desc"] and "Ask Meleven" in l["desc"], l["desc"])
check("a price under a million is shown in thousands", "from 880K EGP" in m["desc"], m["desc"])

# ---- canonical / social image ----------------------------------------------
check("canonical URL is built from the real domain, not the request host",
      b["canon"] == "https://meleveneg.com/compound/badya", b["canon"])
check("an uploaded cover becomes an absolute social image", b["og"] == "https://meleveneg.com/uploads/b.jpg", b["og"])
check("an external cover is used as it is", o["og"] == "https://cdn.example/o.webp")
check("a compound with no cover falls back to the site image", "/static/img/hero-cover.jpg" in l["og"], l["og"])

# ---- structured data -------------------------------------------------------
listing = next((x for x in b["ld"] if x.get("@type") == "RealEstateListing"), None)
crumbs = next((x for x in b["ld"] if x.get("@type") == "BreadcrumbList"), None)
check("compound page carries a listing and a breadcrumb trail, both valid JSON",
      listing is not None and crumbs is not None)
check("listing gives the price range and currency",
      listing and listing["offers"]["lowPrice"] == 6967000.0
      and listing["offers"]["highPrice"] == 24031000.0
      and listing["offers"]["priceCurrency"] == "EGP" and listing["offers"]["offerCount"] == 3)
check("listing gives the address in Egypt",
      listing and listing["mainEntity"]["address"]["addressLocality"] == "October Gardens"
      and listing["mainEntity"]["address"]["addressCountry"] == "EG")
no_price = next(x for x in l["ld"] if x.get("@type") == "RealEstateListing")
check("a compound with no price publishes no offer", "offers" not in no_price)
check("breadcrumb ends on the compound's own URL",
      crumbs and crumbs["itemListElement"][-1]["item"] == "https://meleveneg.com/compound/badya")
check("the site-wide agent block is still there",
      any(x.get("@type") == "RealEstateAgent" for x in b["ld"]))

# A name with characters that would break out of a <script> or an attribute.
with application.app_context():
    db.session.add(Compound(name='Evil </script><b>"x"', slug="evil", developer="A & B",
                            location="New Cairo", area="5th Settlement", is_published=True))
    db.session.commit()
e = head("/compound/evil")
check("a hostile compound name cannot break the page head",
      "</script><b>" not in e["page"].split("</head>")[0]
      and any(x.get("name") == 'Evil </script><b>"x"' for x in e["ld"]))

# ---- developer and listing pages -------------------------------------------
d = head("/developer/sodic")
check("developer page is titled for the developer",
      d["title"] == "SODIC Projects in Egypt — Prices & Payment Plans | Meleven", d["title"])
check("developer description counts only published projects and names them",
      d["desc"].startswith("1 SODIC project in Ras El Hekma: Ogami Ras El Hekma.") and "Hidden" not in d["desc"],
      d["desc"])

plain, by_area, by_dev, mixed = head("/compounds"), head("/compounds?area=Ras+El+Hekma"), \
                                head("/compounds?developer=SODIC"), head("/compounds?area=A&area=B")
check("the full listing has a general title", plain["title"].startswith("Properties for Sale in Egypt"))
check("one selected area titles the page for that area",
      by_area["title"] == "Properties in Ras El Hekma — Prices & Payment Plans | Meleven", by_area["title"])
check("one selected developer titles the page for that developer",
      by_dev["title"].startswith("SODIC Projects"), by_dev["title"])
check("several areas at once keep the general title", mixed["title"] == plain["title"])
check("a filtered listing is canonical to itself, on the real domain",
      by_area["canon"] == "https://meleveneg.com/compounds?area=Ras+El+Hekma", by_area["canon"])

# ---- tracking parameters are not part of the page --------------------------
# Every share from Facebook arrives as ?fbclid=..., every ad click as ?gclid=.
# Keeping those in the canonical means one more "canonical" copy of the same
# listing page per share, which is precisely the duplication a canonical is
# there to prevent. The filter is kept, because that one really is a different
# page with its own title and description.
AREA = "https://meleveneg.com/compounds?area=Ras+El+Hekma"

check("the requested case: ?area=X&utm_source=facebook is canonical to ?area=X",
      head("/compounds?area=Ras+El+Hekma&utm_source=facebook")["canon"] == AREA,
      head("/compounds?area=Ras+El+Hekma&utm_source=facebook")["canon"])

for junk in ("utm_source=fb", "utm_medium=cpc", "utm_campaign=launch",
             "utm_term=villa", "utm_content=ad1", "utm_id=99",
             "fbclid=IwAR123", "gclid=abc", "msclkid=xyz", "dclid=d1",
             "igshid=i1", "mc_cid=m1", "ttclid=t1", "_ga=GA1.2.3"):
    got = head("/compounds?area=Ras+El+Hekma&" + junk)["canon"]
    check("  %-22s is dropped" % junk.split("=")[0], got == AREA, got)

check("several tracking params at once are all dropped",
      head("/compounds?utm_source=fb&area=Ras+El+Hekma&fbclid=x&gclid=y")["canon"] == AREA,
      head("/compounds?utm_source=fb&area=Ras+El+Hekma&fbclid=x&gclid=y")["canon"])
check("tracking params alone leave a clean path, with no trailing '?'",
      head("/compounds?utm_source=fb&fbclid=x")["canon"]
      == "https://meleveneg.com/compounds",
      head("/compounds?utm_source=fb&fbclid=x")["canon"])
check("UTM_SOURCE in capitals is dropped too",
      head("/compounds?area=Ras+El+Hekma&UTM_SOURCE=fb")["canon"] == AREA,
      head("/compounds?area=Ras+El+Hekma&UTM_SOURCE=fb")["canon"])

# A real parameter must survive, or this has broken the thing it was keeping.
check("a real filter is NOT dropped",
      "area=Ras+El+Hekma" in head("/compounds?area=Ras+El+Hekma&fbclid=x")["canon"])
check("a parameter whose name merely contains 'ref' is kept",
      "preference=x" in head("/compounds?preference=x")["canon"],
      head("/compounds?preference=x")["canon"])
check("argument order does not change the canonical -- it is sorted",
      head("/compounds?area=Cairo&type=Villa")["canon"]
      == head("/compounds?type=Villa&area=Cairo")["canon"],
      head("/compounds?type=Villa&area=Cairo")["canon"])
check("a repeated parameter keeps both values",
      head("/compounds?type=Villa&type=Chalet")["canon"].count("type=") == 2,
      head("/compounds?type=Villa&type=Chalet")["canon"])
check("a compound page with tracking params is canonical to the bare page",
      head("/compound/badya?utm_source=fb&fbclid=z")["canon"]
      == "https://meleveneg.com/compound/badya",
      head("/compound/badya?utm_source=fb&fbclid=z")["canon"])

# ---- robots.txt ------------------------------------------------------------
r = c.get("/robots.txt")
body = r.get_data(as_text=True)
check("robots.txt is served as plain text", r.status_code == 200 and r.mimetype == "text/plain")
check("robots.txt allows the site and points at the sitemap",
      "User-agent: *" in body and "Allow: /" in body
      and "Sitemap: https://meleveneg.com/sitemap.xml" in body)
check("robots.txt keeps crawlers out of the admin and the API",
      "Disallow: /admin" in body and "Disallow: /api/" in body)
check("robots.txt does not block compound pages or uploaded images",
      "Disallow: /compound" not in body and "Disallow: /uploads" not in body and "Disallow: /\n" not in body)

# ---- the years of experience ----------------------------------------------
home = c.get("/").get_data(as_text=True)
about = c.get("/about").get_data(as_text=True)
sell = c.get("/sell").get_data(as_text=True)
# "12 Years" on its own is a legitimate option in the instalment-years
# dropdown; the claim being corrected is "12 years of ...".
check("no live page still claims 12 years of experience",
      not re.search(r"\b12\s+years\s+of\b", home + about + sell, re.I))
check("the about page says 11",
      "11 years of experience" in about)
# The sell page's hero dropped the "11 Years of Trusted..." badge on request
# (it was seen as cluttering a hero meant to get straight to the form), so
# this page no longer carries the years claim -- deliberately, not a miss.
check("the site description says 11 years", "11 years of experience" in home)

# ---- who the business is, in structured data -------------------------------
h = head("/")
site = next((x for x in h["ld"] if x.get("@type") == "WebSite"), None)
agent = next((x for x in h["ld"] if x.get("@type") == "RealEstateAgent"), None)

check("the home page publishes a WebSite block next to the agent one",
      site is not None and agent is not None, str([x.get("@type") for x in h["ld"]]))
check("the WebSite block names the business", site and site["name"] == "Meleven Consultancy")
check("and the names people actually search for",
      site and site["alternateName"] == ["Meleven", "meleveneg.com"], str(site and site.get("alternateName")))
check("the WebSite url is the home page, with its trailing slash",
      site and site["url"] == "https://meleveneg.com/", str(site and site.get("url")))
check("the agent url is the home page too, not the request's hostname",
      agent and agent["url"] == "https://meleveneg.com/", str(agent and agent.get("url")))

# sameAs is what ties these accounts to this site, so it has to be the same
# list the footer actually links -- if a profile is added to one and not the
# other, this fails rather than going unnoticed.
footer_socials = re.findall(
    r'href="(https://www\.(?:facebook|instagram|linkedin|twitter|tiktok|youtube)\.com[^"]*)"',
    h["page"])
check("the footer does link social profiles at all", len(footer_socials) >= 2, str(footer_socials))
check("sameAs lists exactly the profiles the footer links",
      agent and sorted(agent.get("sameAs", [])) == sorted(html.unescape(u) for u in footer_socials),
      str(agent and agent.get("sameAs")))

# An inner page is not the website; it keeps the agent block and nothing else.
inner = head("/compounds")
check("an inner page publishes no WebSite block",
      not any(x.get("@type") == "WebSite" for x in inner["ld"]),
      str([x.get("@type") for x in inner["ld"]]))
check("but still carries the agent block, with url and sameAs",
      any(x.get("@type") == "RealEstateAgent" and x.get("url") == "https://meleveneg.com/"
          and x.get("sameAs") for x in inner["ld"]))

# With no profiles configured the key is left out rather than published empty.
saved = application.config["SITE_SOCIAL_PROFILES"]
application.config["SITE_SOCIAL_PROFILES"] = []
bare = next(x for x in head("/")["ld"] if x.get("@type") == "RealEstateAgent")
check("no social profiles means no sameAs key at all, and still valid JSON",
      "sameAs" not in bare and bare["url"] == "https://meleveneg.com/")
application.config["SITE_SOCIAL_PROFILES"] = saved

raise SystemExit(finish("seo"))
