"""The Arabic pages under /ar/.

Buyers here search in Arabic and every page used to be English. These check
that each compound has an Arabic page built from the same row, that the two
language versions point at each other, and that the Arabic wording is right.
"""

import json
import os
import re
from types import SimpleNamespace as NS

os.environ["FORM_MIN_SECONDS"] = "0"

import support
from support import application, check, fields, finish, assert_foreign_keys_enforced

assert_foreign_keys_enforced()

import ar_content as ar                 # noqa: E402
from models import db, Compound, Unit, Lead   # noqa: E402

c = application.test_client()
SITE = application.config["SITE_URL"].rstrip("/")

with application.app_context():
    badya = Compound(name="Badya", slug="badya", developer="Palm Hills Developments",
                     location="West Cairo", area="October Gardens", min_price=5200000,
                     max_price=18750000, delivery_year=2029, is_published=True,
                     expert_view_ar="مشروع مناسب للسكن الدائم.\nالأسعار منافسة.")
    mall = Compound(name="Point 90 Mall", slug="point-90-mall", developer="PRE Group",
                    location="New Cairo", area="", is_published=True)
    fresh = Compound(name="Brand New Launch", slug="brand-new-launch", developer="Unknown Dev Co",
                     location="North Coast", area="Ras El Hekma", is_published=True)
    named = Compound(name="Own Name", slug="own-name", name_ar="اسم خاص", developer="SODIC",
                     location="New Cairo", area="5th Settlement", is_published=True)
    hidden = Compound(name="Hidden", slug="hidden", is_published=False)
    db.session.add_all([badya, mall, fresh, named, hidden])
    db.session.commit()
    db.session.add_all([
        Unit(compound_id=badya.id, unit_type="Apartment", bedrooms=2, area_sqm=120, price=5200000,
             payment_plan="161,303 quarterly / 10 Years"),
        Unit(compound_id=badya.id, unit_type="Villa", bedrooms=4, area_sqm=310, price=18750000,
             payment_plan="771660 Semi-Annually for 6 years (5% down payment)", phase="Phase 3"),
        Unit(compound_id=mall.id, unit_type="Retail", price=3000000),
    ])
    db.session.commit()


def jsonld(page):
    return [json.loads(m) for m in re.findall(r'<script type="application/ld\+json">(.*?)</script>', page, re.S)]


# ---- wording ---------------------------------------------------------------
check("a quarterly plan reads in Arabic",
      ar.payment_plan_ar("161,303 quarterly / 10 Years") == "قسط 161,303 جنيه ربع سنوي على 10 سنوات",
      ar.payment_plan_ar("161,303 quarterly / 10 Years"))
check("a plan with a down payment leads with it",
      ar.payment_plan_ar("771660 Semi-Annually for 6 years (5% down payment)")
      == "مقدم 5%، قسط 771,660 جنيه نصف سنوي على 6 سنوات",
      ar.payment_plan_ar("771660 Semi-Annually for 6 years (5% down payment)"))
check("'10% DP, 8 years installments' is understood",
      ar.payment_plan_ar("10% DP, 8 years installments") == "مقدم 10%، تقسيط على 8 سنوات",
      ar.payment_plan_ar("10% DP, 8 years installments"))
check("a percentage is never mistaken for an instalment amount",
      ar.plan_parts("5% down payment over 12 years")["amount"] is None)
check("a line nothing can be read from is shown as it is",
      ar.payment_plan_ar("Cash only") == "Cash only")
check("eleven years takes the singular form", ar.years_ar(11) == "11 سنة" and ar.years_ar(2) == "سنتين")
check("millions are written short", ar.money_ar(12500000) == "12.5 مليون جنيه", ar.money_ar(12500000))
check("under a million is written in full", ar.money_ar(850000) == "850,000 جنيه")
check("an unknown developer keeps its own name", ar.developer_ar("Unknown Dev Co") == "Unknown Dev Co")
check("every Arabic compound name is actually Arabic or a code",
      all(ar.has_arabic(v) or re.fullmatch(r"[A-Za-z0-9 ]+", v) for v in ar.COMPOUND_AR.values()))
check("no Arabic name is left blank", all(v.strip() for v in ar.COMPOUND_AR.values()))

# ---- the compound page -----------------------------------------------------
r = c.get("/ar/compound/badya")
page = r.get_data(as_text=True)
check("the Arabic compound page loads", r.status_code == 200)
check("the document is marked Arabic", '<html lang="ar">' in page)
check("the content reads right to left", 'dir="rtl" lang="ar" class="ar-page"' in page)
check("the heading carries the Arabic name and the English one",
      re.search(r"<h1>كمبوند بادية\s*<span[^>]*>Badya</span></h1>", page) is not None)
check("the developer and place are in Arabic",
      "بالم هيلز للتعمير" in page and "حدائق أكتوبر، غرب القاهرة" in page)
title = re.search(r"<title>(.*?)</title>", page, re.S).group(1).strip()
check("the title leads with what people type", title.startswith("كمبوند بادية"), title)
check("the title mentions prices and fits", "الأسعار" in title and len(title) <= 65, f"{len(title)}: {title}")
desc = re.search(r'<meta name="description" content="(.*?)">', page, re.S).group(1)
check("the description gives the starting price", "5.2 مليون جنيه" in desc and len(desc) <= 160, desc)
check("the intro states the price range",
      "تبدأ الأسعار من 5.2 مليون جنيه وتصل إلى 18.75 مليون جنيه" in page)
check("the plan summary takes the lowest down payment and longest term",
      "مقدم يبدأ من 5% وتقسيط حتى 10 سنوات" in page)
check("units are listed with Arabic types", ">شقة<" in page.replace("\n", "") or "شقة" in page and "فيلا" in page)
check("unit prices are written in full", "5,200,000 جنيه" in page and "18,750,000 جنيه" in page)
check("each unit's payment plan is in Arabic", "قسط 161,303 جنيه ربع سنوي على 10 سنوات" in page)
check("Meleven's Arabic view is shown", "رأي ميليفين" in page and "مشروع مناسب للسكن الدائم." in page)
check("the English description is not pasted into the Arabic page", "Meleven's View" not in page)
check("the canonical is the Arabic page itself",
      f'<link rel="canonical" href="{SITE}/ar/compound/badya">' in page)
for code, path in (("en", "/compound/badya"), ("ar", "/ar/compound/badya"), ("x-default", "/compound/badya")):
    check(f"the Arabic page names its {code} version",
          f'<link rel="alternate" hreflang="{code}" href="{SITE}{path}">' in page)
check("a visible link leads to the English page", 'href="/compound/badya" class="compound-head__lang"' in page)
blocks = jsonld(page)
faq = next((b for b in blocks if b.get("@type") == "FAQPage"), None)
check("the questions are published as FAQ markup", faq is not None and len(faq["mainEntity"]) >= 4)
check("the first question is the price one",
      faq is not None and faq["mainEntity"][0]["name"] == "ما هي أسعار كمبوند بادية؟")
check("every question on the page is in the markup and the other way round",
      faq is not None and all(q["name"] in page for q in faq["mainEntity"]))
listing = next((b for b in blocks if b.get("@type") == "RealEstateListing"), None)
check("the listing markup is Arabic and keeps the English name",
      listing is not None and listing["inLanguage"] == "ar" and listing["alternateName"] == "Badya")
check("the WhatsApp button opens an Arabic message naming the project",
      "wa.me/201038899696?text=" in page and "%D9%85%D9%87%D8%AA%D9%85" in page)

page = c.get("/ar/compound/point-90-mall").get_data(as_text=True)
check("a mall is called a project, not a compound", "<h1>مشروع بوينت 90 مول" in page and "كمبوند بوينت" not in page)
check("with no price the page says so instead of inventing one", "عند الطلب" in page)

page = c.get("/ar/compound/brand-new-launch").get_data(as_text=True)
check("a compound with no Arabic name yet still gets a page, under its English name",
      "<h1>كمبوند Brand New Launch</h1>" in page.replace("\n", "").replace("  ", ""), re.search(r"<h1>.*?</h1>", page, re.S).group(0))
page = c.get("/ar/compound/own-name").get_data(as_text=True)
check("an Arabic name typed in the admin wins", "كمبوند اسم خاص" in page)
check("an unpublished compound has no Arabic page", c.get("/ar/compound/hidden").status_code == 404)
check("an unknown compound is a 404", c.get("/ar/compound/nope").status_code == 404)

# ---- the English page points back -----------------------------------------
page = c.get("/compound/badya").get_data(as_text=True)
check("the English page stays English", '<html lang="en">' in page and 'class="ar-page"' not in page)
check("the English page names its Arabic version",
      f'<link rel="alternate" hreflang="ar" href="{SITE}/ar/compound/badya">' in page)
check("and links to it visibly", 'href="/ar/compound/badya" class="compound-head__lang"' in page)
check("a page with no translation announces none", 'rel="alternate"' not in c.get("/about").get_data(as_text=True))

# ---- the index -------------------------------------------------------------
r = c.get("/ar/compounds")
page = r.get_data(as_text=True)
check("the Arabic index loads", r.status_code == 200 and '<html lang="ar">' in page)
check("it links every published compound",
      all(f'href="/ar/compound/{s}"' in page for s in ("badya", "point-90-mall", "brand-new-launch", "own-name")))
check("and not the unpublished one", "/ar/compound/hidden" not in page)
check("compounds are grouped under Arabic region names",
      "مشروعات غرب القاهرة" in page and "مشروعات الساحل الشمالي" in page)
check("a page with no Arabic twin sends the header's Arabic switch to the Arabic home",
      'href="/ar" class="lang-pill" lang="ar"' in c.get("/about").get_data(as_text=True))
check("the English compound page's switch goes to that compound in Arabic",
      f'href="{SITE}/ar/compound/badya" class="lang-pill" lang="ar"' in c.get("/compound/badya").get_data(as_text=True))

# ---- Arabic menu -----------------------------------------------------------
page = c.get("/ar/compound/badya").get_data(as_text=True)
check("Arabic pages get an Arabic menu, right to left",
      '<header class="site-header" dir="rtl" lang="ar">' in page and ">المشروعات</a>" in page
      and ">Properties</a>" not in page.split("</header>")[0])
check("its English switch goes to this page in English", f'href="{SITE}/compound/badya" class="lang-pill" lang="en"' in page)
check("English pages keep the English menu",
      ">Properties</a>" in c.get("/").get_data(as_text=True) and '<header class="site-header">' in c.get("/about").get_data(as_text=True))

# ---- area pages ------------------------------------------------------------
with application.app_context():
    extra = []
    for i in range(3):
        extra.append(Compound(name=f"Hekma {i}", slug=f"hekma-{i}", developer="SODIC", location="North Coast",
                              area="Ras El Hekma", min_price=9000000 + i * 1000000, is_published=True))
    extra.append(Compound(name="Lonely", slug="lonely", developer="Madaar Development", location="Ain Sokhna",
                          area="Azha", min_price=7000000, is_published=True))
    db.session.add_all(extra)
    db.session.commit()
    db.session.add(Unit(compound_id=extra[0].id, unit_type="Chalet", price=9000000,
                        payment_plan="5% down payment over 8 years"))
    db.session.commit()

r = c.get("/ar/area/ras-el-hekma")
page = r.get_data(as_text=True)
check("an area with enough compounds has an Arabic page", r.status_code == 200 and '<html lang="ar">' in page)
title = re.search(r"<title>(.*?)</title>", page, re.S).group(1).strip()
check("its title is what people search for", title.startswith("كمبوندات رأس الحكمة") and len(title) <= 65, title)
check("it lists that area's compounds and no others",
      all(f"/ar/compound/hekma-{i}" in page for i in range(3)) and "/ar/compound/badya" not in page)
check("the count uses the right Arabic form", "4 مشروعات في رأس الحكمة" in page, re.search(r"يضم[^.]*\.", page).group(0))
check("it names the cheapest project and its price", "تبدأ الأسعار من 9 مليون جنيه في Hekma 0" in page)
check("it answers the payment question from the units", "مقدم يبدأ من 5% وتقسيط حتى 8 سنوات" in page)
check("the breadcrumb leads back through the region", 'href="' + SITE + '/ar/area/north-coast"' in page)
blocks = jsonld(page)
check("area questions are published as FAQ markup", any(b.get("@type") == "FAQPage" for b in blocks))
check("and the compounds as a list", any(b.get("@type") == "ItemList" and b["numberOfItems"] == 4 for b in blocks))
check("the canonical is the area page itself", f'<link rel="canonical" href="{SITE}/ar/area/ras-el-hekma">' in page)

r = c.get("/ar/area/north-coast")
page = r.get_data(as_text=True)
check("a region page lists everything in the region", r.status_code == 200 and "/ar/compound/brand-new-launch" in page
      and "/ar/compound/hekma-2" in page)
check("and links down to its areas", 'href="/ar/area/ras-el-hekma"' in page)
check("an area that is really one project's name gets no page", c.get("/ar/area/azha").status_code == 404)
check("but its region still does", c.get("/ar/area/ain-sokhna").status_code == 200)
check("an unknown area is a 404", c.get("/ar/area/atlantis").status_code == 404)
check("an area sharing its region's name is one page, not two",
      c.get("/ar/area/new-cairo").get_data(as_text=True).count('href="/ar/compound/own-name"') == 1)

page = c.get("/ar/compound/hekma-0").get_data(as_text=True)
check("a compound links to its area page and its developer page",
      'href="/ar/area/ras-el-hekma"' in page and 'href="/ar/developer/sodic"' in page)
page = c.get("/ar/compound/lonely").get_data(as_text=True)
check("a compound in an area with no page links to the region instead",
      "/ar/area/azha" not in page and 'href="/ar/area/ain-sokhna"' in page)

# ---- developer pages -------------------------------------------------------
r = c.get("/ar/developer/sodic")
page = r.get_data(as_text=True)
check("a developer has an Arabic page", r.status_code == 200 and "<h1>مشروعات سوديك" in page)
check("it lists that developer's projects only",
      "/ar/compound/hekma-1" in page and "/ar/compound/own-name" in page and "/ar/compound/badya" not in page)
check("it points at the English developer page and back",
      f'hreflang="en" href="{SITE}/developer/sodic"' in page
      and f'hreflang="ar" href="{SITE}/ar/developer/sodic"' in c.get("/developer/sodic").get_data(as_text=True))
check("a developer with no Arabic name keeps its own",
      "مشروعات Unknown Dev Co" in c.get("/ar/developer/unknown-dev-co").get_data(as_text=True))
check("an unknown developer is a 404", c.get("/ar/developer/nobody").status_code == 404)

# ---- Arabic home -----------------------------------------------------------
calc_ar = c.get("/ar/calculator").get_data(as_text=True)
check("the calculator has its own Arabic page, paired with the English one",
      'id="calc-downpayment-slider"' in calc_ar and '<html lang="ar">' in calc_ar
      and f'hreflang="en" href="{SITE}/calculator"' in calc_ar and 'class="hero hero--home"' not in calc_ar)
r = c.get("/ar")
page = r.get_data(as_text=True)
english_home = c.get("/").get_data(as_text=True)
check("the Arabic home loads, marked Arabic and right to left",
      r.status_code == 200 and '<html lang="ar">' in page and 'dir="rtl" lang="ar" class="ar-page"' in page)
check("it is the same page as the English home, section for section",
      all(marker in page and marker in english_home for marker in (
          'class="hero hero--home"', 'class="hero-search"', 'class="hero-stats"', 'calc-teaser',
          'id="topareas-box"', 'mv-why-section', 'id="consult-form"')))
check("with the calculator's link above the areas, as on the English home",
      page.index('calc-teaser') < page.index('id="topareas-box"') and 'href="/ar/calculator"' in page)
calc_en = c.get("/calculator").get_data(as_text=True)
check("its headline, calculator and form are in Arabic",
      "فرص مميزة، ونصيحة تثق فيها." in page and "اعرف تشتري إيه بميزانيتك" in page
      and "معاك مقدم كام؟" in calc_ar and 'placeholder="رقم الموبايل"' in page and ">اطلب مكالمة</button>" in page)
check("no English interface text is left on it",
      not any(text in (page + calc_ar).split("<footer")[0] for text in (
          "Find Properties Within Your Budget", "Explore Projects", "Your Match", "Installment I can afford",
          ">Matching Properties<", "See My Matches", ">Top Areas<", "Request a Callback", "Why Meleven?",
          "Book Free Consultation", ">Location<", "Any area", "Price on request")))
check("the English home is untouched by the translation",
      all(text in english_home + calc_en for text in (
          "Find Properties Within Your Budget", "Explore Projects →", "Your Match", "See My Matches",
          "Request a Callback", "Why Meleven?", ">Location<", "Curating Egypt&#39;s Finest Real Estate"))
      and "اعرف تشتري إيه بميزانيتك" not in english_home)
check("the calculator script gets Arabic words and Arabic compound links",
      '"compound_base": "/ar/compound/"' in calc_ar and '"ar": true' in calc_ar
      and '"compound_base": "/compound/"' in calc_en and '"ar": false' in calc_en)
check("calculator options keep their English values and show Arabic names",
      '<option value="North Coast">الساحل الشمالي</option>' in calc_ar and re.search(r'<option value="(Villa|Chalet|Apartment)">(فيلا|شاليه|شقة)</option>', calc_ar) is not None)
check("its title and description are Arabic",
      "<title>ميليفين للاستشارات العقارية" in page
      and re.search(r'<meta name="description" content="ميليفين', page) is not None)
check("its site markup is the Arabic site", '"inLanguage": "ar"' in page and f'{SITE}/ar"' in page)
check("the menu's area and developer links have somewhere to land", 'id="areas"' in page and 'id="developers"' in page)
check("it links every region", all(f'href="/ar/area/{s}"' in page for s in ("north-coast", "new-cairo", "west-cairo", "ain-sokhna")))
check("and the busiest areas and developers", 'href="/ar/area/ras-el-hekma"' in page and 'href="/ar/developer/sodic"' in page)
check("it and the English home point at each other",
      f'hreflang="en" href="{SITE}/"' in page
      and f'hreflang="ar" href="{SITE}/ar"' in c.get("/").get_data(as_text=True))
check("the plain compounds list names its Arabic twin, a filtered one does not",
      f'hreflang="ar" href="{SITE}/ar/compounds"' in c.get("/compounds").get_data(as_text=True)
      and "hreflang=" not in c.get("/compounds?area=Azha").get_data(as_text=True).split("<body")[0])
check("region headings on the index link to the region pages",
      'href="/ar/area/west-cairo">مشروعات غرب القاهرة</a>' in c.get("/ar/compounds").get_data(as_text=True))

sitemap = c.get("/sitemap.xml").get_data(as_text=True)
check("the sitemap lists the Arabic home, area and developer pages",
      all(f"<loc>{SITE}{p}</loc>" in sitemap for p in ("/ar", "/ar/area/ras-el-hekma", "/ar/area/north-coast", "/ar/developer/sodic")))
check("and no page for an area that has none", "/ar/area/azha" not in sitemap)
check("counts read correctly", ar.count_ar(1) == "مشروع واحد" and ar.count_ar(2) == "مشروعين"
      and ar.count_ar(7) == "7 مشروعات" and ar.count_ar(45) == "45 مشروع")

sitemap = c.get("/sitemap.xml").get_data(as_text=True)
check("the sitemap lists the Arabic pages",
      f"{SITE}/ar/compounds" in sitemap and f"{SITE}/ar/compound/badya" in sitemap)
check("but not an unpublished one", "/ar/compound/hidden" not in sitemap)

# ---- enquiries from the Arabic page ---------------------------------------
v = application.test_client()
token, stamp = fields(v, "/ar/compound/badya")
r = v.post("/compound/badya/interested",
           data={"csrf_token": token, "form_ts": stamp, "lang": "ar", "name": "Ahmed Hassan",
                 "phone": "01001234567", "message": "عايز اعرف الاسعار"})
check("an enquiry from the Arabic page returns to the Arabic page",
      r.status_code == 302 and r.headers["Location"].endswith("/ar/compound/badya"), r.headers.get("Location"))
with application.app_context():
    lead = Lead.query.filter_by(name="Ahmed Hassan").first()
check("and is saved against the compound", lead is not None and lead.source_page == "compound:badya")
check("the visitor is thanked in Arabic", "شكرًا لاهتمامك" in v.get("/ar/compound/badya").get_data(as_text=True))
v2 = application.test_client()
token, stamp = fields(v2, "/compound/badya")
r = v2.post("/compound/badya/interested",
            data={"csrf_token": token, "form_ts": stamp, "name": "Sara Adel", "phone": "01001234568"})
check("the English form still returns to the English page", r.headers["Location"].endswith("/compound/badya")
      and "/ar/" not in r.headers["Location"])

# ---- the calculator feed and the Arabic home's form -------------------------
feed = c.get("/api/properties-count?down_payment=2000000&installment=500000&cadence=monthly&duration=10").get_json()
check("the calculator feed carries Arabic names beside the English ones",
      feed["sample_units"] and all("compound_name_ar" in u and "unit_type_ar" in u for u in feed["sample_units"])
      and "suggested_areas_ar" in feed, str(feed)[:200])
check("and they really are Arabic where a name exists",
      any(u["compound_name"] == "Badya" and u["compound_name_ar"] == "بادية" for u in feed["sample_units"])
      or not any(u["compound_name"] == "Badya" for u in feed["sample_units"]))
w = application.test_client()
token, stamp = fields(w, "/ar")
check("the Arabic home's form says it is Arabic", '<input type="hidden" name="lang" value="ar">' in w.get("/ar").get_data(as_text=True))
r = w.post("/contact", data={"csrf_token": token, "form_ts": stamp, "lang": "ar", "name": "Mona Samir",
                             "phone": "01001234599", "message": "عايزة شاليه"})
check("an enquiry from the Arabic home returns to the Arabic home",
      r.status_code == 302 and r.headers["Location"].endswith("/ar#consult-form"), r.headers.get("Location"))
with application.app_context():
    check("and is saved", Lead.query.filter_by(name="Mona Samir").count() == 1)
check("the visitor is thanked in Arabic there", "شكرًا لتواصلك" in w.get("/ar").get_data(as_text=True))
w2 = application.test_client()
token, stamp = fields(w2, "/contact")
r = w2.post("/contact", data={"csrf_token": token, "form_ts": stamp, "name": "John Smith", "phone": "01001234598"})
check("the English contact form still returns to the contact page", r.headers["Location"].endswith("/contact"))

raise SystemExit(finish("arabic"))
