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
check("every card in the listing has one WhatsApp button and no call icon",
      listing.count('class="card-wa"') == 2 and "icon-btn-call" not in listing,
      f"{listing.count('card-wa')}")
check("the card button still stops the click reaching the card link",
      listing.count('class="card-wa" onclick="event.stopPropagation()"') == 2)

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
    check(f"{path} has the Call us half, dialling the site number",
          re.search(r'<a href="tel:\+201038899696" class="wa-call"', body) is not None)
    check(f"{path} carries both halves in one bar", body.count('class="wa-contact"') == 1)
home = c.get("/").get_data(as_text=True)
check("with no project in mind the message asks for a consultation",
      "wa.me/201038899696?text=Hello%20Meleven%2C%20I%27d%20like%20a%20property%20consultation." in home)
home_ar = c.get("/ar").get_data(as_text=True)
check("the Arabic home hero loads the light photos, not the 600 KB original",
      'class="hero hero--home"' in home_ar and "hero-home-mobile.jpg" in home_ar
      and "url('/static/img/hero-cover.jpg')" not in home_ar)
check("the phone-sized photo is preloaded for phones only",
      re.search(r'<link rel="preload" as="image" href="/static/img/hero-home-mobile\.jpg(\?v=\w+)?" media="\(max-width: 820px\)">', home_ar) is not None)
# The English home carries the brand video instead of the photo.
check("the English home hero holds the brand video, silent, looping, fetched late",
      'class="hero hero--home hero--motion"' in home
      and re.search(r'<video muted loop playsinline preload="none"', home) is not None
      and "video/meleven-brand.mp4" in home and "video/meleven-brand-mobile.mp4" in home)
check("it does not download the hero photo it no longer shows",
      "hero-home-mobile.jpg" not in home and "hero-home.jpg" not in home)
check("the video's still is preloaded, the phone one for phones only",
      re.search(r'<link rel="preload" as="image" href="/static/video/meleven-brand-poster-mobile\.jpg(\?v=\w+)?" media="\(max-width: 820px\)">', home) is not None)
check("the slogan stays in the page as its one heading, and both buttons stay",
      home.count("<h1") == 1 and '<h1 class="sr-only">Exclusive Opportunities, Trusted Advice.' in home
      and "Explore Projects" in home and "Book Consultation" in home)
check("the video is skipped for reduce-motion and data-saver visitors",
      "prefers-reduced-motion: reduce" in home and "saveData" in home)
check("the home page can be indexed", 'content="noindex"' not in home)
check("the calculator page has no hero video", "hero-brand" not in c.get("/calculator").get_data(as_text=True))
for f in ("meleven-brand.mp4", "meleven-brand-mobile.mp4", "meleven-brand-poster.jpg", "meleven-brand-poster-mobile.jpg"):
    r = c.get("/static/video/" + f)
    check(f"{f} is served and is small", r.status_code == 200 and len(r.data) < 700_000)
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
check("and so is the Call us half", ">اتصل بنا</span>" in arabic)
check("a broken photo falls back to the placeholder", "img.dataset.fallback" in home)

# ---- the contact bar's two shapes -------------------------------------------
# Which half shows, and where the bar sits, is decided entirely in CSS, so
# that is where it has to be pinned. The overlap guard is the one that matters:
# the bar and the chat bubble are both fixed to the bottom, and nothing in the
# markup stops the bubble landing on top of the bar.
css = c.get("/static/css/style.css").get_data(as_text=True)
phone_bar = css.partition("@media (max-width: 820px) {")[2].partition("\n}")[0]
check("the phone bar was found in the stylesheet", "wa-contact" in phone_bar, phone_bar[:120])
check("on a wide screen it is one small disc, no bigger than the chat bubble",
      re.search(r"\.wa-float \{[^}]*width: 46px; height: 46px", css) is not None)
check("and the call half is not offered there, where tapping a number does nothing",
      re.search(r"\.wa-call \{ display: none; \}", css) is not None)
check("on a phone the bar is pinned across the bottom",
      re.search(r"\.wa-contact \{\s*bottom: 0; left: 0; right: 0; display: flex;", phone_bar) is not None)
check("and splits into two equal halves",
      "flex: 1 1 50%" in phone_bar and ".wa-float, .wa-call {" in phone_bar)
check("the labels come back on the bar, hidden only on the disc",
      ".wa-float__label, .wa-call__label {" in phone_bar and "position: static" in phone_bar
      and re.search(r"\.wa-float__label \{ position: absolute", css) is not None)
check("the strip under the bar is navy, so iPhone Safari does not tint its toolbar green",
      re.search(r"\.wa-contact \{[^}]*background: var\(--color-navy-dark\);", phone_bar, re.S) is not None
      and re.search(r"\.wa-contact \{[^}]*background: #1fa855", phone_bar, re.S) is None)
check("the bar is slim but still a full-size tap target", "height: 44px" in phone_bar)
check("the page ends above the bar instead of behind it",
      re.search(r"body \{ padding-bottom: calc\(44px", phone_bar) is not None)
check("the chat bubble is lifted clear of the bar, not sitting on it",
      re.search(r"\.chat-widget-bubble \{ bottom: calc\(56px", phone_bar) is not None
      and re.search(r"\.chat-widget-panel \{ bottom: calc\(126px", phone_bar) is not None)
# A narrower query later in the file would otherwise put the bubble back down
# on top of the bar; the lift has to be the last word on it.
check("and nothing after it puts the bubble back over the bar",
      css.rindex(".chat-widget-bubble { bottom: calc(56px")
      > css.rindex("@media (max-width: 420px)"))

# The phone filter sheet on the projects page.
browse = c.get("/compounds?area=North+Coast&max_price=15000000").get_data(as_text=True)
check("the projects page carries the phone filter sheet and its button",
      'class="filter-drawer filter-drawer--sheet"' in browse and 'id="ffab"' in browse and 'id="fchips"' in browse)
check("the sheet drives the same form, with one-tap budgets",
      browse.count('<input type="number" name="max_price"') == 1 and 'data-max="15000000"' in browse and 'name="preview"' not in browse)
check("the desktop sidebar is opened and un-hidden", "::details-content" in browse and "d.open = true" in browse)

raise SystemExit(finish("contact_buttons"))
