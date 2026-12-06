"""Lead tracking for Google Analytics.

The number that matters is enquiries, and it was reading zero. These cases pin
that a saved lead produces exactly one generate_lead event on the visitor's
next page -- and that nothing else does: not a reload, not a bot caught by the
spam traps (which sees the same thank-you message), not a lead held for review.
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


def submit(client, path, form_page, **data):
    token, stamp = fields(client, form_page)
    data.update({"csrf_token": token, "form_ts": stamp})
    time.sleep(application.config["FORM_MIN_SECONDS"] + 0.05)
    return client.post(path, data=data, follow_redirects=True).get_data(as_text=True)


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
again = v.get("/compound/tracked").get_data(as_text=True)
check("reloading the page does not send it again", not EVENT.search(again))
check("nor does any other page afterwards", not EVENT.search(v.get("/").get_data(as_text=True)))

# ---- contact page -----------------------------------------------------------
page = submit(v, "/contact", "/contact", name="Contact Person", phone="01001234567", message="Call me")
m = EVENT.search(page)
check("a contact-page enquiry fires the event with its own source",
      leads("Contact Person") == 1 and m is not None and '"lead_source": "contact_page"' in m.group(1),
      m.group(1) if m else "")

# ---- things that must NOT count --------------------------------------------
bot = application.test_client()
token, stamp = fields(bot, "/contact")
page = bot.post("/contact", data={"csrf_token": token, "form_ts": stamp, "name": "Honeypot Bot",
                                  "phone": "0100", "message": "hi", "company_website": "http://spam.example"},
                follow_redirects=True).get_data(as_text=True)
check("a bot caught by the honeypot is not saved", leads("Honeypot Bot") == 0)
check("and produces no lead event, whatever message it is shown", not EVENT.search(page))

held = application.test_client()
page = submit(held, "/contact", "/contact", name="Link Leaver", phone="0100",
              message="see http://example.com/x")
with application.app_context():
    row = Lead.query.filter_by(name="Link Leaver").first()
check("a lead held for review is still saved", row is not None and row.flagged)
check("but is not counted as a lead in analytics", not EVENT.search(page))

bad = application.test_client()
token, stamp = fields(bad, "/contact")
page = bad.post("/contact", data={"csrf_token": token, "form_ts": stamp,
                                  "name": "Visit http://spam.example", "phone": "0100"},
                follow_redirects=True).get_data(as_text=True)
check("a rejected form saves nothing and produces no lead event",
      leads("Visit http://spam.example") == 0 and not EVENT.search(page))

# ---- a hostile value cannot break out of the script -------------------------
with application.app_context():
    db.session.add(Compound(name="Odd", slug="odd", is_published=True))
    db.session.commit()
with v.session_transaction() as sess:
    sess["ga_lead"] = {"lead_source": "compound", "lead_item": "</script><script>alert(1)</script>"}
page = v.get("/compound/odd").get_data(as_text=True)
check("event values are JSON-escaped inside the script",
      "</script><script>alert(1)" not in page and EVENT.search(page) is not None)

# ---- the site owner is not a visitor ---------------------------------------
admin = application.test_client()
login(admin)
page = admin.get("/").get_data(as_text=True)
check("a logged-in admin loads no analytics on public pages",
      "googletagmanager.com" not in page and "gtag(" not in page)
dash = admin.get("/admin").get_data(as_text=True)
check("admin pages mark the browser as not-a-visitor", "localStorage.setItem('mv_no_analytics', '1')" in dash)
check("public pages honour that mark before loading the tag",
      home.index("mv_no_analytics") < home.index("googletagmanager.com"))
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

raise SystemExit(finish("analytics"))
