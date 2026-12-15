"""Copying outside photos onto our own disk, and pages of results on /compounds."""

import io
import os
import re

os.environ["FORM_MIN_SECONDS"] = "0"

import support
from support import application, check, fields, login, finish, assert_foreign_keys_enforced

assert_foreign_keys_enforced()

import app as appmod                       # noqa: E402
from PIL import Image                      # noqa: E402
from models import db, Compound, Unit      # noqa: E402

NAWY = "https://prod-images.nawy.com/a/high.webp"
SHARED = "https://prod-images.cooingestate.com/b/high.webp"
DEAD = "https://prod-images.nawy.com/dead/high.webp"
ELSEWHERE = "https://example.com/photo.jpg"


def picture(width=2400, height=1200, fmt="JPEG"):
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), (20, 60, 120)).save(buffer, fmt)
    return buffer.getvalue()


with application.app_context():
    rows = [
        Compound(name="Alpha", slug="alpha", cover_image_url=NAWY, is_published=True),
        Compound(name="Beta", slug="beta", cover_image_url=SHARED, is_published=True),
        Compound(name="Gamma", slug="gamma", cover_image_url=SHARED, is_published=True),
        Compound(name="Dead", slug="dead", cover_image_url=DEAD, is_published=True),
        Compound(name="Other Host", slug="other-host", cover_image_url=ELSEWHERE, is_published=True),
        Compound(name="Mine", slug="mine", cover_image_url="/uploads/mine.jpg", is_published=True),
        Compound(name="Bare", slug="bare", is_published=True),
    ]
    db.session.add_all(rows)
    db.session.commit()
    db.session.add(Unit(compound_id=rows[0].id, unit_type="Villa", image_url=NAWY))
    db.session.commit()

fetched = []


def fake_fetch(url):
    fetched.append(url)
    if url == DEAD:
        return None, "HTTP 404"
    return picture(), None


real_fetch = appmod.fetch_remote_image
appmod.fetch_remote_image = fake_fetch

c = application.test_client()
check("the photo tool needs a login", c.get("/admin/images").status_code in (302, 401, 403))
login(c)

page = c.get("/admin/images").get_data(as_text=True)
check("the page loads for the admin", "Copy outside photos" in page)
status = c.get("/admin/images?format=json").get_json()
check("it counts distinct outside cover photos on allowed hosts only",
      status["scopes"]["covers"] == {"photos": 3, "rows": 4, "waiting": 3}, str(status["scopes"]))
check("and unit photos separately", status["scopes"]["units"] == {"photos": 1, "rows": 1, "waiting": 1})

token, _ = fields(c, "/admin/images")
result = c.post("/admin/images?format=json", data={"csrf_token": token, "scope": "covers"}).get_json()
check("one press copies the cover photos", result["copied"] == 2 and result["rows_updated"] == 3, str(result))
check("a photo two compounds share is downloaded once", fetched.count(SHARED) == 1, str(fetched))
check("the dead photo is reported, not fatal",
      result["failed"] == [{"url": DEAD, "reason": "HTTP 404"}] and result["remaining"] == 0, str(result))
check("an address on another host is never fetched", ELSEWHERE not in fetched)

with application.app_context():
    by = {x.slug: x.cover_image_url for x in Compound.query.all()}
    folder = application.config["UPLOAD_FOLDER"]
    local = by["alpha"]
    check("the compound now points at our copy", re.fullmatch(r"/uploads/[0-9a-f]{32}\.jpg", local or "") is not None, str(local))
    check("both compounds that shared a photo share the copy", by["beta"] == by["gamma"] and by["beta"].startswith("/uploads/"))
    check("the dead one keeps its old address", by["dead"] == DEAD)
    check("another host's photo is left alone", by["other-host"] == ELSEWHERE)
    check("a photo uploaded by hand is untouched", by["mine"] == "/uploads/mine.jpg")
    check("a compound with no photo stays without one", by["bare"] is None)
    path = os.path.join(folder, local.split("/")[-1])
    check("the copy is on the upload disk", os.path.exists(path))
    with Image.open(path) as im:
        check("and was shrunk to the site's maximum width", im.width == application.config["IMAGE_MAX_WIDTH"], str(im.size))
    check("unit photos wait for their own press", Unit.query.first().image_url == NAWY)

fetched.clear()
token, _ = fields(c, "/admin/images")
result = c.post("/admin/images?format=json", data={"csrf_token": token, "scope": "covers"}).get_json()
check("a second press does not retry the dead photo", fetched == [] and result["copied"] == 0, str(fetched))
check("the dead address is listed on the page", DEAD in c.get("/admin/images").get_data(as_text=True))
token, _ = fields(c, "/admin/images")
result = c.post("/admin/images?format=json", data={"csrf_token": token, "scope": "units"}).get_json()
check("unit photos copy on their own press", result["copied"] == 1 and result["remaining"] == 0, str(result))
token, _ = fields(c, "/admin/images")
check("an unknown scope is refused",
      c.post("/admin/images", data={"csrf_token": token, "scope": "everything"}).status_code == 400)

# ---- memory safety and the remembered failures ------------------------------
check("the batch is small enough for the 512 MB instance", application.config["IMAGE_IMPORT_BATCH"] <= 5)
failed_file = os.path.join(application.config["UPLOAD_FOLDER"], ".image-copy-failed.json")
check("failures are remembered in a file on the upload disk, not in the cookie",
      os.path.exists(failed_file) and DEAD in open(failed_file).read())
other = application.test_client()
login(other)
fetched.clear()
token, _ = fields(other, "/admin/images")
other.post("/admin/images?format=json", data={"csrf_token": token, "scope": "covers"})
check("so a different login skips them too", DEAD not in fetched, str(fetched))
check("the status counts them apart from the ones still waiting",
      other.get("/admin/images?format=json").get_json()["scopes"]["covers"] == {"photos": 1, "rows": 1, "waiting": 0})

with application.app_context():
    huge = Compound(name="Huge", slug="huge", cover_image_url="https://prod-images.nawy.com/huge/high.webp", is_published=False)
    crash = Compound(name="Crash", slug="crash", cover_image_url="https://prod-images.nawy.com/crash/high.webp", is_published=False)
    db.session.add_all([huge, crash])
    db.session.commit()


class WorkerDied(BaseException):
    pass


def harsh_fetch(url):
    if "/huge/" in url:
        return picture(6000, 5000), None          # 30 megapixels
    if "/crash/" in url:
        raise WorkerDied()                         # stands in for the process being killed
    return fake_fetch(url)


appmod.fetch_remote_image = harsh_fetch
token, _ = fields(other, "/admin/images")
try:
    other.post("/admin/images?format=json", data={"csrf_token": token, "scope": "covers"})
except WorkerDied:
    pass
remembered = open(failed_file).read()
check("a photo that kills the worker is already written down when it does",
      "/crash/" in remembered and "did not finish" in remembered)
token, _ = fields(other, "/admin/images")
result = other.post("/admin/images?format=json", data={"csrf_token": token, "scope": "covers"}).get_json()
check("so the next press goes past it instead of dying on it again",
      result is not None and not any("/crash/" in f["url"] for f in result["failed"]), str(result))
check("a photo with too many pixels is refused before it is decoded",
      any("/huge/" in f["url"] and "pixels" in f["reason"] for f in result["failed"]), str(result))
with application.app_context():
    check("and its row is left as it was",
          Compound.query.filter_by(slug="huge").first().cover_image_url.endswith("/huge/high.webp"))
token, _ = fields(other, "/admin/images")
other.post("/admin/images", data={"csrf_token": token, "action": "retry_failed"})
check("'try these again' empties the failed list",
      other.get("/admin/images?format=json").get_json()["failed"] == 0)
check("the page shows why each one failed", "Could not be copied" not in other.get("/admin/images").get_data(as_text=True))

appmod.fetch_remote_image = real_fetch
with application.app_context(), application.test_request_context("/"):
    check("only allowed hosts count as importable",
          appmod.is_importable_image_url(NAWY) and not appmod.is_importable_image_url(ELSEWHERE)
          and not appmod.is_importable_image_url("file:///etc/passwd")
          and not appmod.is_importable_image_url("https://prod-images.nawy.com.evil.example/x.jpg")
          and not appmod.is_importable_image_url("/uploads/x.jpg"))
    raw, error = appmod.fetch_remote_image("http://127.0.0.1:1/x.jpg")
    check("the real fetcher refuses a host off the list without connecting",
          raw is None and error == "not an allowed image host", str(error))

# ---- pages of results ------------------------------------------------------
with application.app_context():
    db.session.add_all([Compound(name=f"Paged {i:03d}", slug=f"paged-{i:03d}", area="Zone A" if i % 2 else "Zone B",
                                 is_published=True) for i in range(60)])
    db.session.commit()

v = application.test_client()
per = application.config["COMPOUNDS_PER_PAGE"]
page = v.get("/compounds").get_data(as_text=True)
check("the list shows one screenful of cards", page.count('class="compound-card') == per or page.count("compound-card") >= per,
      str(page.count("compound-card")))
check("but reports the full total", "67 properties found" in page and "page 1 of 3" in page,
      re.search(r'browse-count">([^<]*)', page).group(1))
check("page one links to the next and not to a previous", 'rel="next"' in page and 'rel="prev"' not in page)
check("page one's next link is page 2", 'href="/compounds?page=2" rel="next"' in page)
second = v.get("/compounds?page=2").get_data(as_text=True)
check("page two shows different compounds", "/compound/paged-030" in second and "/compound/paged-030" not in page)
check("no compound is lost between pages",
      len({s for n in (1, 2, 3) for s in re.findall(r'href="/compound/([a-z0-9-]+)"', v.get(f"/compounds?page={n}").get_data(as_text=True))}) == 67)
check("the first page link drops the page number", 'href="/compounds">1</a>' in second)
filtered = v.get("/compounds?area=Zone+A&page=2").get_data(as_text=True)
check("filters survive paging", "30 properties found" in filtered and "page 2 of 2" in filtered
      and 'href="/compounds?area=Zone+A" rel="prev"' in filtered, re.search(r'browse-count">([^<]*)', filtered).group(1))
check("a page past the end shows the last page", "page 3 of 3" in v.get("/compounds?page=99").get_data(as_text=True))
check("a nonsense page number shows the first", "page 1 of 3" in v.get("/compounds?page=abc").get_data(as_text=True))
few = v.get("/compounds?area=Zone+B&q=Paged+00").get_data(as_text=True)
check("a short list has no pager", 'class="pager"' not in few)
check("each page is much lighter than the whole list used to be", len(second) < 400 * 1024, f"{len(second) // 1024} KB")

raise SystemExit(finish("images_paging"))
