"""Lead tracking for Google Analytics and the Meta Pixel.

The number that matters is enquiries, and it was reading zero. These cases pin
that a saved lead produces exactly one generate_lead event on the visitor's
next page -- and that nothing else does: not a reload, not a bot caught by the
spam traps (which sees the same thank-you message), not a lead held for review.

The Meta Pixel hangs off the same one-shot session flag, so every case below
is asserted twice, once per tag. The pairing is the point: a future edit that
drops the Pixel, or wires its Lead event to something other than a committed
Lead row, fails here rather than quietly costing an ad budget its signal.
"""

import os
import re
import time

os.environ["FORM_MIN_SECONDS"] = "0"

import support
from support import application, check, fields, finish, login, assert_foreign_keys_enforced

assert_foreign_keys_enforced()

from models import db, Compound, Lead   # noqa: E402

with application.app_context():
    db.session.add(Compound(name="Tracked", slug="tracked", developer="Dev", area="5th Settlement",
                            contact_phone="+201000000000", contact_whatsapp="201000000000",
                            is_published=True))
    db.session.commit()

EVENT = re.compile(r"gtag\('event', 'generate_lead', (\{.*?\})\);")
PIXEL = re.compile(r"fbq\('track', 'Lead', (\{.*?\})\);")
PIXEL_ID = "1546243441907512"


def submit(client, path, form_page, **data):
    token, stamp = fields(client, form_page)
    data.update({"csrf_token": token, "form_ts": stamp})
    time.sleep(application.config["FORM_MIN_SECONDS"] + 0.05)
    return client.post(path, data=data, follow_redirects=True).get_data(as_text=True)


def before(haystack, first, second):
    """Does `first` appear before `second`? False if either is missing --
    str.index would otherwise raise and abort the rest of the suite, so a
    deleted pixel would report a crash instead of a failed check."""
    a, b = haystack.find(first), haystack.find(second)
    return a != -1 and b != -1 and a < b


def leads(name):
    with application.app_context():
        return Lead.query.filter_by(name=name).count()


# ---- a normal page ----------------------------------------------------------
v = application.test_client()
home = v.get("/").get_data(as_text=True)
check("analytics still loads for an ordinary visitor",
      "googletagmanager.com/gtag/js?id=G-3B7R3N1YXH" in home and "gtag('config', 'G-3B7R3N1YXH')" in home)
check("no lead event on a page nobody submitted from", not EVENT.search(home))
check("WhatsApp and phone taps are tracked, in the capture phase",
      "'whatsapp_click'" in home and "'phone_click'" in home and "}, true);" in home)
check("the Meta Pixel loads for an ordinary visitor too",
      "connect.facebook.net/en_US/fbevents.js" in home
      and "fbq('init', '%s')" % PIXEL_ID in home
      and "fbq('track', 'PageView')" in home)
check("the pixel has a noscript fallback on the same id",
      "facebook.com/tr?id=%s&ev=PageView&noscript=1" % PIXEL_ID in home)
check("no pixel lead event on a page nobody submitted from", not PIXEL.search(home))

# ---- compound enquiry -------------------------------------------------------
page = submit(v, "/compound/tracked/interested", "/compound/tracked",
              name="Real Buyer", phone="01001234567", message="Is the 2 bed available?")
m = EVENT.search(page)
check("the enquiry was saved", leads("Real Buyer") == 1)
check("a saved compound enquiry fires generate_lead on the next page", m is not None)
check("the event says where the lead came from",
      m is not None and '"lead_source": "compound"' in m.group(1) and '"lead_item": "tracked"' in m.group(1),
      m.group(1) if m else "")
check("the event is sent once only", len(EVENT.findall(page)) == 1)
p = PIXEL.search(page)
check("the same enquiry fires the pixel Lead event", p is not None)
check("the pixel event carries the same source",
      p is not None and '"lead_source": "compound"' in p.group(1) and '"lead_item": "tracked"' in p.group(1),
      p.group(1) if p else "")
check("the pixel event is sent once only", len(PIXEL.findall(page)) == 1)
again = v.get("/compound/tracked").get_data(as_text=True)
check("reloading the page does not send it again", not EVENT.search(again))
check("reloading does not repeat the pixel event either", not PIXEL.search(again))
onwards = v.get("/").get_data(as_text=True)
check("nor does any other page afterwards", not EVENT.search(onwards))
check("nor any other page for the pixel", not PIXEL.search(onwards))

# ---- contact page -----------------------------------------------------------
page = submit(v, "/contact", "/contact", name="Contact Person", phone="01001234567", message="Call me")
m = EVENT.search(page)
check("a contact-page enquiry fires the event with its own source",
      leads("Contact Person") == 1 and m is not None and '"lead_source": "contact_page"' in m.group(1),
      m.group(1) if m else "")
p = PIXEL.search(page)
check("and fires the pixel Lead event with that source as well",
      p is not None and '"lead_source": "contact_page"' in p.group(1),
      p.group(1) if p else "")

# ---- things that must NOT count --------------------------------------------
bot = application.test_client()
token, stamp = fields(bot, "/contact")
page = bot.post("/contact", data={"csrf_token": token, "form_ts": stamp, "name": "Honeypot Bot",
                                  "phone": "0100", "message": "hi", "company_website": "http://spam.example"},
                follow_redirects=True).get_data(as_text=True)
check("a bot caught by the honeypot is not saved", leads("Honeypot Bot") == 0)
check("and produces no lead event, whatever message it is shown", not EVENT.search(page))
check("and no pixel lead event either", not PIXEL.search(page))

held = application.test_client()
page = submit(held, "/contact", "/contact", name="Link Leaver", phone="0100",
              message="see http://example.com/x")
with application.app_context():
    row = Lead.query.filter_by(name="Link Leaver").first()
check("a message with a link is refused, so nothing is saved", row is None)
check("and it is not counted as a lead in analytics", not EVENT.search(page))
check("nor reported to the pixel", not PIXEL.search(page))

bad = application.test_client()
token, stamp = fields(bad, "/contact")
page = bad.post("/contact", data={"csrf_token": token, "form_ts": stamp,
                                  "name": "Visit http://spam.example", "phone": "0100"},
                follow_redirects=True).get_data(as_text=True)
check("a rejected form saves nothing and produces no lead event",
      leads("Visit http://spam.example") == 0 and not EVENT.search(page))
check("a rejected form produces no pixel lead event", not PIXEL.search(page))

# ---- a hostile value cannot break out of the script -------------------------
with application.app_context():
    db.session.add(Compound(name="Odd", slug="odd", is_published=True))
    db.session.commit()
with v.session_transaction() as sess:
    sess["ga_lead"] = {"lead_source": "compound", "lead_item": "</script><script>alert(1)</script>"}
page = v.get("/compound/odd").get_data(as_text=True)
check("event values are JSON-escaped inside the script",
      "</script><script>alert(1)" not in page and EVENT.search(page) is not None)
check("the pixel event escapes the same value, and still fires",
      "</script><script>alert(1)" not in page and PIXEL.search(page) is not None)

# ---- the site owner is not a visitor ---------------------------------------
admin = application.test_client()
login(admin)
page = admin.get("/").get_data(as_text=True)
check("a logged-in admin loads no analytics on public pages",
      "googletagmanager.com" not in page and "gtag(" not in page)
check("and no pixel on public pages", "connect.facebook.net" not in page and "fbq(" not in page)
check("not even the pixel's noscript beacon", "facebook.com/tr?id=" not in page)
dash = admin.get("/admin").get_data(as_text=True)
check("admin pages mark the browser as not-a-visitor", "localStorage.setItem('mv_no_analytics', '1')" in dash)
check("public pages honour that mark before loading the tag",
      home.index("mv_no_analytics") < home.index("googletagmanager.com"))
# Scoped to the pixel's own block: mv_no_analytics appears in the Google tag
# too, so a document-wide search would still pass with the pixel's guard gone.
pixel_block = home.partition("<!-- Meta Pixel Code -->")[2].partition("<!-- End Meta Pixel Code -->")[0]
check("the pixel carries its own copy of the opt-out guard",
      "localStorage.getItem('mv_no_analytics')" in pixel_block)
check("and is initialised only after that mark is checked",
      before(pixel_block, "localStorage.getItem('mv_no_analytics')", "fbq('init'"))
login_page = application.test_client().get("/admin/login").get_data(as_text=True)
check("merely opening the admin login page does not opt a visitor out",
      "mv_no_analytics" not in login_page)

# An admin submitting a test enquiry must not lose a real visitor's event, and
# the pending event must survive an admin page being rendered in between.
with admin.session_transaction() as sess:
    sess["ga_lead"] = {"lead_source": "contact_page", "lead_item": ""}
admin.get("/admin")
with admin.session_transaction() as sess:
    check("an admin page does not consume a pending lead event", "ga_lead" in sess)

# ---- the budget calculator -------------------------------------------------
#
# The panel never posts and saves no Lead, so its event is a custom one and
# must stay that way: counting a slider drag as a Lead would hand Meta a
# conversion number the business cannot act on. The event is asserted in the
# markup rather than by running the script -- there is no JS engine here -- so
# what these pin is that the call exists, sits in the results handler, and is
# guarded. The guards are the fragile part: drop either and a single visitor
# dragging the slider sends an event per step.
calc = application.test_client().get("/calculator").get_data(as_text=True)   # its own page now
check("the calculator sends a custom event, not a Lead",
      "fbq('trackCustom', 'BudgetCalculatorUsed')" in calc)
handler = calc.partition("function fetchLiveResults(")[2].partition(".catch(function()")[0]
check("it fires where the results render, not on the slider",
      before(handler, "renderSampleUnits(data.sample_units);", "notePixelCalculatorUse();"))
recalc = calc.partition("function recalculate(){")[2].partition("\n    }")[0]
check("the slider itself is still wired straight to recalculate",
      "downpaymentSlider.addEventListener('input', recalculate);" in calc
      and recalc != "" and "notePixelCalculatorUse" not in recalc)
check("it is capped at one event per page view", "if (pixelUseSent || !window.mvPixelReady) return;" in calc)
check("the cap is checked against a pixel that really initialised",
      before(pixel_block, "fbq('init'", "window.mvPixelReady = true;"))
check("the calculator event reaches no admin browser",
      "BudgetCalculatorUsed" not in admin.get("/").get_data(as_text=True))

raise SystemExit(finish("analytics"))
