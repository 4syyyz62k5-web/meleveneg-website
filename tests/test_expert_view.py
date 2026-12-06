"""Meleven's View: the consultancy's own note on a compound, in English and
Arabic. Covers the three ways it gets in (admin form, import, startup
migration) and that the page shows it safely, in the right direction.
"""

import io
import os
import re

os.environ["FORM_MIN_SECONDS"] = "0"

import support
from support import application, check, fields, finish, login, assert_foreign_keys_enforced

assert_foreign_keys_enforced()

from models import db, Compound   # noqa: E402

c = application.test_client()
login(c)

AR = "ده رأي ميليفين.\nسطر تاني."

with application.app_context():
    db.session.add(Compound(name="Plain", slug="plain", developer="Dev", area="5th Settlement",
                            short_description="Short.", full_description="Long.", is_published=True))
    db.session.add(Compound(name="Has View", slug="has-view", developer="Dev", area="5th Settlement",
                            expert_view="Written by hand.", expert_view_ar="مكتوب باليد.", is_published=True))
    db.session.commit()
    plain_id = Compound.query.filter_by(slug="plain").one().id

# ---- nothing to show ---------------------------------------------------------
page = c.get("/compound/plain").get_data(as_text=True)
check("a compound with no view shows no empty box", 'class="expert-view"' not in page)

# ---- admin form --------------------------------------------------------------
form = c.get(f"/admin/compounds/{plain_id}/edit").get_data(as_text=True)
check("admin form has both fields, the Arabic one right-to-left",
      'name="expert_view"' in form and re.search(r'name="expert_view_ar"[^>]*dir="rtl"', form) is not None)

token, _ = fields(c, f"/admin/compounds/{plain_id}/edit")
r = c.post(f"/admin/compounds/{plain_id}/edit", data={
    "csrf_token": token, "name": "Plain", "developer": "Dev", "area": "5th Settlement",
    "short_description": "Short.", "full_description": "Long.",
    "expert_view": "First paragraph.\n\nSecond <b>paragraph</b> & more.", "expert_view_ar": AR,
    "currency": "EGP", "is_published": "on",
}, follow_redirects=True)
with application.app_context():
    row = Compound.query.filter_by(slug="plain").one()
    check("admin form saves both views", row.expert_view.startswith("First paragraph.") and row.expert_view_ar == AR,
          str(r.status_code))
    check("saving the view did not disturb the descriptions",
          row.short_description == "Short." and row.full_description == "Long.")

page = c.get("/compound/plain").get_data(as_text=True)
box = page[page.index('class="expert-view"'):page.index("</aside>")]
check("the page shows the view under its own heading", "Meleven&#39;s View" in box or "Meleven's View" in box)
check("blank lines become separate paragraphs",
      "<p>First paragraph.</p>" in box and box.count("<p>") >= 4)
check("the view is escaped, never rendered as HTML",
      "<b>paragraph</b>" not in box and "&lt;b&gt;paragraph&lt;/b&gt; &amp; more." in box)
check("the Arabic block is marked right-to-left Arabic",
      re.search(r'<div class="expert-view__text expert-view__text--ar" dir="rtl" lang="ar">', box) is not None
      and "ده رأي ميليفين." in box and "سطر تاني." in box)

# ---- import ------------------------------------------------------------------
def post_csv(text, **extra):
    token, _ = fields(c, "/admin/import")
    data = {"csrf_token": token, "csv_file": (io.BytesIO(text.encode("utf-8-sig")), "f.csv")}
    data.update(extra)
    return c.post("/admin/compounds/import", data=data, content_type="multipart/form-data",
                  follow_redirects=True)

with application.app_context():
    db.session.add(Compound(name="Empty View", slug="empty-view", developer="Dev", area="New Zayed",
                            short_description="Keep me.", min_price=5000000, is_featured=True, is_published=True))
    db.session.commit()

csv_text = ("name,slug,expert_view,expert_view_ar\n"
            'Empty View,empty-view,"Imported view, with a comma.","رأي مستورد."\n'
            'Has View,has-view,"Should not replace.","مش المفروض يستبدل."\n')
r = post_csv(csv_text, update_existing="1")
html = r.get_data(as_text=True)
check("a views-only file updates and creates nothing", "created 0 new" in html, html[:300])
with application.app_context():
    e = Compound.query.filter_by(slug="empty-view").one()
    check("import fills an empty view in both languages",
          e.expert_view == "Imported view, with a comma." and e.expert_view_ar == "رأي مستورد.")
    check("a views-only file leaves price, description and flags alone",
          int(e.min_price) == 5000000 and e.short_description == "Keep me." and e.is_featured is True
          and e.is_published is True)
    h = Compound.query.filter_by(slug="has-view").one()
    check("import never replaces a view that was already written",
          h.expert_view == "Written by hand." and h.expert_view_ar == "مكتوب باليد.")
    check("no duplicate compound was created", Compound.query.filter(Compound.slug.like("empty-view%")).count() == 1)

r = post_csv("name,slug,expert_view,expert_view_ar\nBrand New,brand-new,New view.,رأي جديد.\n")
with application.app_context():
    n = Compound.query.filter_by(slug="brand-new").first()
    check("a new compound created by import carries its view",
          n is not None and n.expert_view == "New view." and n.expert_view_ar == "رأي جديد.")

page = c.get("/admin/import").get_data(as_text=True)
check("import page lists the two new columns", "expert_view, expert_view_ar" in page)

# ---- startup migration on a database that predates the columns --------------
import sqlite3, tempfile, subprocess, sys, textwrap   # noqa: E402
tmp = os.path.join(tempfile.mkdtemp(), "old.db")
con = sqlite3.connect(tmp)
con.execute("CREATE TABLE compounds (id INTEGER PRIMARY KEY, name VARCHAR(150) NOT NULL, slug VARCHAR(150),"
            " developer VARCHAR(150), location VARCHAR(150), area VARCHAR(150), location_detail VARCHAR(255),"
            " short_description VARCHAR(500), full_description TEXT, min_price NUMERIC, max_price NUMERIC,"
            " currency VARCHAR(10), land_area_acres NUMERIC, delivery_year INTEGER, cover_image_url VARCHAR(500),"
            " contact_phone VARCHAR(50), contact_whatsapp VARCHAR(50), is_featured BOOLEAN, is_launch BOOLEAN,"
            " is_published BOOLEAN, created_at DATETIME)")
con.execute("INSERT INTO compounds (name, slug, is_published) VALUES ('Old Row', 'old-row', 1)")
con.commit(); con.close()
probe = textwrap.dedent(f"""
    import os, sys, sqlite3
    os.environ["DATABASE_URL"] = "sqlite:///{tmp}"
    os.environ.setdefault("SECRET_KEY", "x"); os.environ.setdefault("ADMIN_PASSWORD", "x")
    sys.path.insert(0, ".")
    import app
    cols = [r[1] for r in sqlite3.connect("{tmp}").execute("PRAGMA table_info(compounds)")]
    rows = sqlite3.connect("{tmp}").execute("SELECT name, expert_view FROM compounds").fetchall()
    print("COLS", "expert_view" in cols and "expert_view_ar" in cols, "ROWS", rows)
""")
out = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True,
                     cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
check("startup adds the columns to an existing database and keeps its rows",
      "COLS True" in out.stdout and "Old Row" in out.stdout, (out.stdout + out.stderr)[-400:])

raise SystemExit(finish("expert_view"))
