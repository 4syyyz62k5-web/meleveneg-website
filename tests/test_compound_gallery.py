"""A compound's photo gallery, the one-time seed, and the automatic copy."""

import io
import json
import os

os.environ["FORM_MIN_SECONDS"] = "0"

import support
from support import application, check, fields, login, finish, assert_foreign_keys_enforced

assert_foreign_keys_enforced()

import app as appmod                                   # noqa: E402
import job_runner                                      # noqa: E402
from PIL import Image                                  # noqa: E402
from models import db, Compound, CompoundImage, Unit   # noqa: E402

A = "https://prod-images.nawy.com/g/a.webp"
B = "https://prod-images.nawy.com/g/b.webp"
C = "https://prod-images.nawy.com/g/c.webp"
DEAD = "https://prod-images.nawy.com/g/dead.webp"
COVER = "https://prod-images.nawy.com/cover.webp"
LOGO = "/uploads/logo-as-cover.jpg"
ELSEWHERE = "https://example.com/own-photo.jpg"


def picture():
    buffer = io.BytesIO()
    Image.new("RGB", (1200, 800), (20, 60, 120)).save(buffer, "JPEG")
    return buffer.getvalue()


def fake_fetch(url):
    if url == DEAD:
        return None, "HTTP 404"
    return picture(), None


appmod.fetch_remote_image = fake_fetch
SEED = {
    "_comment": "ignored",
    "seeded": {"replace_cover": LOGO, "photos": [A, B, C, DEAD]},
    "no-cover": {"photos": [A]},
    "not-on-site": {"photos": [A]},
}
SEED_FILE = os.path.join(support.UPLOADS, "seed-for-tests.json")
with open(SEED_FILE, "w", encoding="utf-8") as handle:
    json.dump(SEED, handle)
# The real gallery_seed.json is never read or written by this suite.
application.config["GALLERY_SEED_PATH"] = SEED_FILE
# These suites exercise the copy itself, so no host is treated as refusing.
application.config["IMAGE_COPY_REFUSED_HOSTS"] = []


with application.app_context():
    rows = [
        Compound(name="Seeded", slug="seeded", cover_image_url=LOGO, is_published=True),
        Compound(name="No Cover", slug="no-cover", is_published=True),
        Compound(name="Hand", slug="hand", cover_image_url="/uploads/hand.jpg", is_published=True),
        Compound(name="Units Only", slug="units-only", cover_image_url=COVER, is_published=True),
        Compound(name="Thin", slug="thin", cover_image_url=COVER, is_published=True),
    ]
    db.session.add_all(rows)
    db.session.commit()
    ids = {r.slug: r.id for r in rows}
    for n in range(3):
        db.session.add(Unit(compound_id=ids["units-only"], unit_type="Villa",
                            image_url=f"/uploads/unit-{n}.jpg"))
    db.session.add(Unit(compound_id=ids["thin"], unit_type="Villa",
                        image_url="https://prod-images.cooingestate.com/only.webp"))
    db.session.commit()

if True:
    with application.app_context():
        # ---------- the seed ----------
        added = application.seed_compound_galleries()
        check("the seed adds every listed photo for compounds that exist", added == 5, str(added))
        check("and does it once: a second start adds nothing",
              application.seed_compound_galleries() == 0)
        seeded = Compound.query.filter_by(slug="seeded").one()
        check("photos keep the order they were listed in",
              [i.url for i in seeded.images] == [A, B, C, DEAD])

        # ---------- raising an entry's rev ----------
        SEED["no-cover"] = {"rev": 2, "photos": ["https://prod-images.nawy.com/g/second.webp"]}
        json.dump(SEED, open(SEED_FILE, "w", encoding="utf-8"))
        application.config["IMAGE_COPY_REFUSED_HOSTS"] = ["prod-images.cooingestate.com"]
        check("an entry whose rev is raised is applied again", application.seed_compound_galleries() == 1)
        check("and only once", application.seed_compound_galleries() == 0)
        application.config["IMAGE_COPY_REFUSED_HOSTS"] = []
        SEED["no-cover"] = {"photos": [A]}
        json.dump(SEED, open(SEED_FILE, "w", encoding="utf-8"))
        CompoundImage.query.filter_by(url="https://prod-images.nawy.com/g/second.webp").delete()
        db.session.commit()

        # ---------- nothing outside is shown before it is copied ----------
        check("a seeded photo still on the outside server is not shown",
              appmod.compound_gallery(seeded) == [])
        page = application.test_client().get("/compound/seeded").get_data(as_text=True)
        check("so the page has no gallery yet", "compound-gallery" not in page)
        check("and never links the outside address", A not in page)

        # ---------- the automatic copy ----------
        application.config["IMAGE_AUTO_COPY_BATCH"] = 3
        first = application.copy_outside_photos()
        check("a round copies up to its budget, gallery first", first["copied"] == 3, str(first))
        seeded = Compound.query.filter_by(slug="seeded").one()
        local = [i.url for i in seeded.images if i.url.startswith("/uploads/")]
        check("copied gallery photos point at our own disk", len(local) == 3, str(local))
        check("a cover named as wrong by the seed is replaced by the first gallery photo",
              seeded.cover_image_url == local[0] and "seeded" in first["covers_set"])
        no_cover = Compound.query.filter_by(slug="no-cover").one()
        check("a compound with no cover gets its first gallery photo",
              (no_cover.cover_image_url or "").startswith("/uploads/"))
        check("the same photo used by two compounds is copied once",
              no_cover.images[0].url == local[0])

        second = application.copy_outside_photos()
        check("a dead photo is recorded as failed, not retried forever",
              second["failed"] == 1 and second["copied"] == 2, str(second))
        third = application.copy_outside_photos()
        check("and the next round moves on past it", third["failed"] == 0, str(third))
        hand = Compound.query.filter_by(slug="hand").one()
        check("a cover uploaded by hand is never touched", hand.cover_image_url == "/uploads/hand.jpg")

        # ---------- the public page ----------
        seeded = Compound.query.filter_by(slug="seeded").one()
        gallery = appmod.compound_gallery(seeded)
        check("the gallery is the cover first, then the rest, without repeats",
              gallery == local, str(gallery))
        page = application.test_client().get("/compound/seeded").get_data(as_text=True)
        check("the English page shows the gallery", "compound-hero--slides" in page and local[1] in page and 'id="ch-count"' in page)
        check("the dead photo is not on the page", DEAD not in page)
        arabic = application.test_client().get("/ar/compound/seeded")
        check("the Arabic page shows it too",
              arabic.status_code == 200 and 'id="ch-count"' in arabic.get_data(as_text=True))

        units_only = Compound.query.filter_by(slug="units-only").one()
        check("with no gallery of its own, a compound falls back to its unit photos",
              appmod.compound_gallery(units_only)[-3:] == [f"/uploads/unit-{n}.jpg" for n in range(3)])
        dead = "https://prod-images.cooingestate.com/launches/cover_images/x/high.webp"
        check("an address known to be dead for visitors is never offered to the page",
              appmod.showable_photo(dead) is None
              and appmod.showable_photo(dead, "/uploads/x.jpg") == "/uploads/x.jpg")
        check("a photo that still loads for visitors is left alone",
              appmod.showable_photo("https://prod-images.nawy.com/a.webp")
              == "https://prod-images.nawy.com/a.webp")
        listing = application.test_client().get("/compounds").get_data(as_text=True)
        check("compounds with a photo of their own come first in the list",
              listing.index("Seeded") < listing.index("Thin"))
        thin = Compound.query.filter_by(slug="thin").one()
        check("two photos are not a gallery", appmod.compound_gallery(thin) == [])

        # ---------- the background job ----------
        application.config["IMAGE_AUTO_COPY_BATCH"] = 0
        called = []
        application.copy_outside_photos, kept = (lambda: called.append(1)), application.copy_outside_photos
        job_runner._copy_photos(application)
        check("a batch of 0 turns the automatic copy off", called == [])
        application.config["IMAGE_AUTO_COPY_BATCH"] = 3

        def boom():
            raise RuntimeError("disk on fire")
        application.copy_outside_photos = boom
        try:
            job_runner._copy_photos(application)
            survived = True
        except Exception:
            survived = False
        check("a failing photo round never escapes into the Circles sync", survived)
        application.copy_outside_photos = kept
        job_runner._copy_photos(application)
        # ---------- a source that refuses us ----------
        db.session.add(CompoundImage(compound_id=ids["thin"], url="https://prod-images.nawy.com/g/refused.webp"))
        db.session.commit()
        appmod.fetch_remote_image = lambda url: (None, "HTTP 403")
        job_runner._copy_photos(application)
        refused_note = job_runner.photo_status()["note"]
        check("a round the source refused entirely pauses the automatic copy",
              refused_note.startswith("PAUSED") and job_runner._photo_paused(), refused_note)
        check("and the refused photos are not written off as dead",
              "https://prod-images.nawy.com/g/refused.webp" not in
              json.load(open(os.path.join(support.UPLOADS, ".image-copy-failed.json"))))
        before = job_runner.photo_status()["runs"]
        job_runner._copy_photos(application)
        check("while paused, nothing is requested", job_runner.photo_status()["runs"] == before)
        appmod.fetch_remote_image = fake_fetch
        application.config["IMAGE_COPY_REFUSED_HOSTS"] = ["prod-images.nawy.com"]
        job_runner.release_photo_pause()
        asked = []
        appmod.fetch_remote_image = lambda url: (asked.append(url), (None, "HTTP 403"))[1]
        job_runner._copy_photos(application)
        check("a host known to refuse us is not asked at all by the automatic copy", asked == [], str(asked))
        application.config["IMAGE_COPY_REFUSED_HOSTS"] = []
        appmod.fetch_remote_image = fake_fetch
        check("every round, refused or not, leaves a readable note of what it did",
              before == 2 and "copied 0, failed 1" in refused_note, f"{before} {refused_note}")

# ---------- the admin form ----------
c = application.test_client()
login(c)
edit = f"/admin/compounds/{ids['hand']}/edit"
token, _ = fields(c, edit)
check("the edit form offers the gallery", "gallery_files" in c.get(edit).get_data(as_text=True))
values = {}
values.update({"csrf_token": token, "name": "Hand", "is_published": "on",
               "cover_image_url": "/uploads/hand.jpg",
               "gallery_urls": f"{ELSEWHERE}\nnot a url\n{ELSEWHERE}",
               "gallery_files": (io.BytesIO(picture()), "one.jpg")})
c.post(edit, data=values, content_type="multipart/form-data")
with application.app_context():
    hand = Compound.query.filter_by(slug="hand").one()
    urls = [i.url for i in hand.images]
    check("an upload and a pasted address are both added, junk and repeats dropped",
          len(urls) == 2 and urls[0].startswith("/uploads/") and urls[1] == ELSEWHERE, str(urls))
    check("a photo on a host we do not import from is shown as it is",
          appmod.compound_gallery(hand) == ["/uploads/hand.jpg"] + urls)
    remove_id = hand.images[1].id

token, _ = fields(c, edit)
values = {}
values.update({"csrf_token": token, "name": "Hand", "is_published": "on",
               "cover_image_url": "/uploads/hand.jpg", "gallery_remove": str(remove_id)})
c.post(edit, data=values, content_type="multipart/form-data")
with application.app_context():
    hand = Compound.query.filter_by(slug="hand").one()
    check("ticking Remove takes that photo out and keeps the other", len(hand.images) == 1)

token, _ = fields(c, edit)
response = c.post(f"/admin/compounds/{ids['seeded']}/delete", data={"csrf_token": token})
with application.app_context():
    check("a compound with gallery photos can still be deleted",
          Compound.query.filter_by(slug="seeded").first() is None
          and CompoundImage.query.filter_by(compound_id=ids["seeded"]).count() == 0,
          str(response.status_code))
    check("its upload is still counted as referenced by the other compound that shares it",
          appmod.upload_references(Compound.query.filter_by(slug="no-cover").one().images[0].url))

import sys                                             # noqa: E402
sys.exit(finish("compound gallery"))
