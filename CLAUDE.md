# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A Flask real estate listings site for Meleven Consultancy (Egyptian property advisory). Public pages showcase
"compounds" (developments) and their "units" (individual listings); a password-gated `/admin` area lets staff
manage compounds, units, developers, and leads, including bulk CSV import. Deployed on Render.

## Running locally

```bash
pip install -r requirements.txt
python app.py          # runs on debug mode, http://127.0.0.1:5000
```

No `.env` is required to start — `config.py` falls back to a local SQLite file (`meleveneg.db`) and default
dev secrets when `DATABASE_URL`, `SECRET_KEY`, `ADMIN_PASSWORD`, etc. aren't set as env vars.

Seed sample data (one compound with a few units) once the DB exists:

```bash
python seed.py
```

There is no linter or build step in this repo — don't invent commands for those.

There IS a test suite, in `tests/`:

```bash
python3 tests/run_all.py          # all of it, one total
python3 tests/run_all.py -v       # stream each suite's output
python3 tests/test_spam.py        # one suite on its own
```

It takes a couple of minutes: the timing-gate tests sleep for real, and the
gallery suite builds six 12MP JPEGs to measure the upload path.

Three things about it are load-bearing, and all three exist because something
got past the tests once:

- **`tests/support.py` must be imported before anything touches `app`.** It
  sets the environment `Config` reads at import time, registers a
  `PRAGMA foreign_keys=ON` listener, and hands back the app.
- **SQLite does not enforce foreign keys unless told.** Postgres always does.
  A live 500 (deleting a listing that had a Lead pointing at it) passed 195
  local tests because of that gap. The PRAGMA closes it — and it has to be
  registered before the first connection, or it silently does nothing.
- **Use the module-level `app`, never a second `create_app()`.** `app.py` ends
  with `app = create_app()`, so a second call re-registers every
  `@limiter.limit` and the limiter then counts each request twice — which made
  a correct "3 per minute" read as 1 per minute.

The gallery suite is run twice by `run_all.py`: once as installed, once with
`pillow_heif` hidden at import, because production has no cp314 wheel for it
and therefore takes the HEIC *refusal* branch rather than the conversion one.

## Deployment

Runs on Render via `gunicorn` (see `requirements.txt`) against Python 3.12.7 (`runtime.txt`). Render provides
`DATABASE_URL` (Postgres) once a DB is attached; locally/without one it falls back to SQLite. Uploaded photos
are expected to live on a Render persistent disk mounted at `UPLOAD_FOLDER` (default `/var/uploads`) so they
survive redeploys — don't assume local filesystem uploads persist in production.

## Architecture

**Everything lives in three top-level files**, not a package:

- `app.py` — the entire Flask app. `create_app()` builds the app, registers all routes as inline closures, and
  returns it; `app = create_app()` at module bottom is what gunicorn/`flask run` imports. There are no
  blueprints — all ~35 routes are defined inline inside `create_app()`.
- `models.py` — four SQLAlchemy models: `Compound`, `Unit` (FK to Compound), `Lead` (inquiry form submissions,
  optionally FK'd to a Compound), `Developer` (display logos, matched to `Compound.developer` by name string,
  not a FK — intentionally, so existing compound data never needs backfilling to get a logo).
- `config.py` — env-driven `Config` class. Normalizes `postgres://`/`postgresql://` URLs to
  `postgresql+psycopg://` (psycopg3) since Render's `DATABASE_URL` doesn't include a driver.

**Self-healing schema migrations**: there's no migration framework (no Alembic/Flask-Migrate). Instead,
`create_app()` runs `db.create_all()` then manually checks `inspector.get_columns(...)` for a few
columns (`compounds.location`, `compounds.is_launch`, `units.is_launch`) and runs raw `ALTER TABLE` if missing.
This pattern exists because there's no direct DB shell access in the deploy workflow — if you add a new
column to an existing table, follow the same pattern (check-then-`ALTER TABLE`) rather than assuming
`db.create_all()` covers it. This block also backfills `Compound.location` from `Compound.area` via a static
`AREA_TO_LOCATION` dict, on every startup, for any row where `location` is still empty.

**Location model**: two-level geography. `Compound.location` is the top-level region shown in nav/footers
(e.g. "New Cairo", "North Coast"); `Compound.area` is the sub-area (e.g. "Mostakbal City", "Sidi Heneish").
The `/locations` page groups by `location` (falling back to `area` via `COALESCE` for rows not yet backfilled)
and lists each location's sub-areas. The homepage's "Explore Areas" cards group by `area` directly. Don't
conflate the two columns when adding features — check which one a given page already uses.

**"Launch" flagging**: a compound-wide `is_launch` boolean is a shortcut for flagging every unit at once;
a unit can also be flagged individually via `Unit.is_launch`. The homepage's "New Launches" section OR's both
together, then falls back to soonest-`delivery_year` sort if nothing is flagged, so the section is never empty.

**Investment calculator** (homepage "Plan Your Investment" panel): server-rendered initial figures (computed
in `home()`) plus a live AJAX endpoint, `GET /api/properties-count`, that re-runs the same filtered query
(budget + area/type/developer/bedrooms/delivery-year) and returns JSON (`count`, `projects`, `min_price`,
`suggested_areas`). Keep the filter logic in both places in sync if you change one.

**Admin auth**: a single shared password (`Config.ADMIN_PASSWORD`), no per-user accounts. `login_required` is
a local decorator (defined inside `create_app()`, not importable) checking `session["admin_logged_in"]`. There
is no CSRF protection despite `Flask-WTF` being installed — it's not currently wired into the admin forms.

**CSV bulk import** (`/admin/compounds/import`, `/admin/units/import`): by default both only ever add rows.
Compounds import generates a unique slug per row (via `slugify()`, disambiguated with a numeric suffix on
collision) and prints `slug` back to server logs so admins can line up a matching units CSV afterwards; units
import matches rows to an existing compound by `compound_slug` and skips + reports any unmatched slugs by name
rather than failing the whole import.

Each has an opt-in refresh switch (a checkbox on `/admin/import`), used to load a re-scrape over live data:
`update_existing` makes a compound row whose slug already exists update that compound via
`_update_compound_from_row()` — prices/currency/delivery year overwritten, cover replaced unless it is an
`/uploads/` file, other fields filled only when empty, name/slug/`is_featured`/`is_published` never touched;
`replace_existing` deletes the current units of every compound that appears in the units file before adding
the file's rows, and leaves every other compound alone. Both are covered by `tests/test_import.py`. The files
they expect are produced by `scripts/nawy_refresh.py` (see `scripts/README.md`).

**Image uploads**: `save_uploaded_image()` validates extension (`ALLOWED_IMAGE_EXTENSIONS`), writes to
`Config.UPLOAD_FOLDER` under a `uuid4`-based filename (collision-proof, discards the original name), and is
served back via the catch-all `/uploads/<path:filename>` route (not directly by a webserver).

**Compound galleries**: `CompoundImage` (table `compound_images`) holds a compound's own photos, managed on
the compound edit form. `compound_gallery()` builds what the public page shows: cover first, then the gallery,
falling back to the distinct unit photos when the compound has none of its own, and nothing at all below three
photos. A gallery photo that still sits on one of `IMAGE_IMPORT_HOSTS` is NOT shown until it has been copied to
our disk. `gallery_seed.json` lists photos to add once per compound at startup (`Compound.gallery_seeded`
makes it once); it can also name a wrong cover to replace. Covers are only ever changed automatically when
empty or when they equal that named value.

**Automatic photo copy**: `job_runner` calls `app.copy_outside_photos()` after the Circles sync, every five
minutes, copying `IMAGE_AUTO_COPY_BATCH` (default 4, 0 = off) outside photos per round: gallery, then covers,
then units. It shares `_copy_image_batch()` with the button on `/admin/images`.

**English text from the rows** (`en_content.py`): the English twin of `ar_content`. A compound whose stored
description is a stub (under 200 characters) gets an overview built from its own facts, and every compound page
gets an FAQ with `FAQPage` markup. Stored text is hidden only when it is the short description said again
(`restates()`); anything a person wrote always shows. `/area/<slug>` is the English area page and pairs with
`/ar/area/<slug>` by hreflang; `area_href()` links an area to its page when it has one. `_duplicate_of()` sends
a leftover copy (`creekview-2`: same name, no units) to the real page with a 301 without touching the row. At
startup a compound with no delivery year takes the earliest one its units state.

**Home page and calculator**: the investment calculator is no longer a section of the home page. `home(lang,
calc_only)` renders `index.html` either as the home page (with a link band, `.calc-teaser`) or, from `/calculator`
and `/ar/calculator`, as the calculator alone. The New Launches row sits straight under the hero.

**Static files and compression**: `url_for('static', ...)` gets a content hash as `?v=` (see `_static_version`), so
versioned static files and `/uploads/` are cached for a year; `_cache_and_compress` also gzips text responses.

**Templates**: Jinja2, no template inheritance beyond one shared `templates/base.html` (nav, footer, mobile
menu JS, all inlined `<style>` — there's no separate layout CSS file for header/footer chrome). Admin templates
inherit from their own `templates/admin/base.html`. `templates/index_v2.html` and `templates/base_v2.html` are
unused/orphaned — not referenced anywhere in `app.py`; don't assume they're live just because they exist.

**Styling**: two plain CSS files, no build step/preprocessor/bundler — `static/css/style.css` (public site,
uses CSS custom properties like `--color-navy`, `--color-gold`) and `static/css/admin.css` (admin area). Editing
either takes effect on refresh with no compile step.

**Home hero video**: the English home hero (`hero_motion` in `home()`) shows a silent looping brand video,
`static/video/meleven-brand.mp4` (phones get `meleven-brand-mobile.mp4`, a cut with larger small text). The poster
shows first; the file is fetched after `load`, and never for reduce-motion or data-saver. The slogan `<h1>` is kept
in the page with `sr-only`. The Arabic home keeps the photo hero because the video's words are English.

**Locations map**: `/locations` shows a Leaflet map with one marker per region (`REGION_COORDS`). Tapping a region
opens it into its sub-areas (`AREA_COORDS`, points looked up on OpenStreetMap; a sub-area missing from it has no
marker) plus a dot for every compound that has `latitude`/`longitude`. Those two columns are only ever filled from the
"Google Maps link" field on the admin compound form (`coords_from_maps_link()`; short share links are asked once where
they point, never followed; points outside Egypt are refused). The one other source is `map_seed.json`: points found by name on Google Maps and approved by the owner, given at startup only to a compound that has no point (`_seed_compound_points()`). Never fill them by guessing. Covered by `tests/test_map.py`.

**Dark mode (preview only)**: `static/css/dark.css` is generated by `scripts/build_dark_css.py` from `style.css` and the
templates' inline styles (the colour variables are not semantic, so it writes a dark twin per rule); hand corrections go
in that script's `EXTRA`, never in the generated file. A script at the top of `base.html` loads it only in a browser
that has opened any page with `?preview=dark`; nobody else gets the file or the sun/moon button in the header.

**"Notify me" alerts**: `PriceAlert` (table `price_alerts`) keeps visitors who asked to be told when a compound's
starting price changes (`compound_id` set) or a new launch is added (empty). `POST /alerts` saves one through the same
`public_form_gate()` as the lead forms. The site sends nothing: `/admin/alerts` lists who is due (price differs from
`last_price`, or a launch with a higher id than `last_launch_id`) with a wa.me link carrying the message, and "Sent"
records today's state. The box sits in the sidebar of the English compound page. Covered by `tests/test_alerts.py`.
