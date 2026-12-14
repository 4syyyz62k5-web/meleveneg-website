"""WhatsApp and call on every compound.

The buttons used to appear only for a compound with its own number saved, and
almost none have one, so a compound page offered a form and nothing else.
"""

import os
import re
from urllib.parse import unquote

os.environ["FORM_MIN_SECONDS"] = "0"

import support
from support import application, check, finish, assert_foreign_keys_enforced

assert_foreign_keys_enforced()

from models import db, Compound, Unit   # noqa: E402

c = application.test_client()

with application.app_context():
    plain = Compound(name="No Numbers", slug="no-numbers", developer="Dev", area="5th Settlement",
                     min_price=1000000, is_published=True)
    own = Compound(name="Own & Numbers", slug="own-numbers", developer="Dev", area="5th Settlement",
                   contact_phone="+20 111 222 3333", contact_whatsapp="+20 (111) 222-3333",
                   min_price=1000000, is_published=True)
    db.session.add_all([plain, own])
    db.session.commit()
    db.session.add(Unit(compound_id=plain.id, unit_type="Chalet", price=1))
    db.session.commit()


def links(page, prefix):
    return [unquote(h).replace("&amp;", "&") for h in re.findall(r'href="(%s[^"]*)"' % re.escape(prefix), page)]


page = c.get("/compound/no-numbers").get_data(as_text=True)
wa, tel = links(page, "https://wa.me/"), links(page, "tel:")
check("a compound with no number of its own still has a WhatsApp button", len(wa) >= 1, str(wa))
check("it goes to the consultancy's number", all(w.startswith("https://wa.me/201038899696") for w in wa), str(wa))
check("the chat opens already saying which project",
      any("I'm interested in No Numbers." in w for w in wa), str(wa))
check("a unit's button names the unit type too",
      any("No Numbers (Chalet)" in w for w in wa), str(wa))
check("and there is a call button to the consultancy's phone", "tel:+201038899696" in tel, str(tel))
check("the sidebar offers both under the form",
      "Chat on WhatsApp" in page and "Call us" in page and page.index("Request a Callback") < page.index("Chat on WhatsApp"))

page = c.get("/compound/own-numbers").get_data(as_text=True)
wa, tel = links(page, "https://wa.me/"), links(page, "tel:")
own_wa = [w for w in wa if "consultation" not in w]   # the floating button is the site's, always
check("a compound's own WhatsApp number wins, reduced to digits",
      own_wa and all(w.startswith("https://wa.me/201112223333") for w in own_wa), str(wa))
check("its own phone number wins, cleaned for dialling", "tel:+201112223333" in tel, str(tel))
check("a name with '&' is carried safely in the message",
      any("I'm interested in Own & Numbers." in w for w in wa) and "Own & Numbers.\"" not in page, str(wa))

listing = c.get("/compounds").get_data(as_text=True)
check("every card in the listing has WhatsApp and call",
      listing.count('class="icon-btn icon-btn-whatsapp"') == 2 and listing.count('class="icon-btn icon-btn-call"') == 2,
      f"{listing.count('icon-btn-whatsapp')} / {listing.count('icon-btn-call')}")
check("card buttons still stop the click reaching the card link",
      listing.count('title="WhatsApp" onclick="event.stopPropagation()"') == 2)

for path in ("/", "/sell"):
    body = c.get(path).get_data(as_text=True)
    check(f"{path} uses the one site number, not an old hardcoded one",
          "wa.me/201038899696" in body and "1009898795" not in body)

with application.app_context():
    for i, (ph, wa_) in enumerate([("+20 100 989 8795", "201009898795"), ("01009898795", "01009898795")]):
        db.session.add(Compound(name=f"Old Line {i}", slug=f"old-line-{i}", developer="Dev", area="5th Settlement",
                                contact_phone=ph, contact_whatsapp=wa_, min_price=1, is_published=True))
    db.session.commit()

for i in (0, 1):
    body = c.get(f"/compound/old-line-{i}").get_data(as_text=True)
    check(f"a compound still saved with the retired number shows the site number instead ({i})",
          "1009898795" not in body and "wa.me/201038899696" in body and "tel:+201038899696" in body)
check("and so do the listing cards", "1009898795" not in c.get("/compounds").get_data(as_text=True))
check("a compound's genuinely own number is still respected",
      "wa.me/201112223333" in c.get("/compound/own-numbers").get_data(as_text=True))

# ---- the floating WhatsApp button, the Arabic offer, the lighter hero --------
for path in ("/", "/about", "/compounds", "/compound/no-numbers"):
    body = c.get(path).get_data(as_text=True)
    check(f"{path} has the floating WhatsApp button on the site number",
          re.search(r'<a href="https://wa\.me/201038899696\?text=[^"]+"[^>]*\n?\s*class="wa-float"', body) is not None)
home = c.get("/").get_data(as_text=True)
check("with no project in mind the message asks for a consultation",
      "wa.me/201038899696?text=Hello%20Meleven%2C%20I%27d%20like%20a%20property%20consultation." in home)
check("the home hero loads the light photos, not the 600 KB original",
      'class="hero hero--home"' in home and "hero-home-mobile.jpg" in home
      and "url('/static/img/hero-cover.jpg')" not in home)
check("the phone-sized photo is preloaded for phones only",
      re.search(r'<link rel="preload" as="image" href="/static/img/hero-home-mobile\.jpg" media="\(max-width: 820px\)">', home) is not None)
import os as _os
_img = _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "static", "img")
check("the phone photo really is small", _os.path.getsize(_os.path.join(_img, "hero-home-mobile.jpg")) < 110 * 1024)
check("the bottom 'available in Arabic' bar is gone",
      "ar-offer" not in home and "ar-offer" not in c.get("/compound/no-numbers").get_data(as_text=True))
check("the header carries one Arabic switch, outside the menu so phones show it",
      home.count('class="lang-pill"') == 1
      and home.index('class="lang-pill"') < home.index('id="nav-toggle"') < home.index('id="main-nav"'))
arabic = c.get("/ar").get_data(as_text=True)
check("on an Arabic page the switch says English", '>English</a>' in arabic and '>عربي</a>' not in arabic)
check("their floating button is Arabic", ">واتساب</span>" in arabic and "%D8%A7%D8%B3%D8%AA%D8%B4%D8%A7%D8%B1%D8%A9" in arabic)
check("a broken photo falls back to the placeholder", "img.dataset.fallback" in home)

raise SystemExit(finish("contact_buttons"))
