# nawy_to_csv.py / nawy_by_developer.py

Scrapes nawy.com compound page(s) via the [Firecrawl](https://www.firecrawl.dev) API and writes, for
each compound, a `compound.csv` + `units.csv` pair in exactly the column order
`/admin/compounds/import` and `/admin/units/import` read (see `app.py`).

## Setup

```bash
pip install -r scripts/requirements.txt
cp scripts/.env.example .env      # then paste your real key into .env
```

`.env` lives in the project root (same place the Flask app already loads config from) and is
git-ignored — never commit it.

## Usage

```bash
python scripts/nawy_to_csv.py https://www.nawy.com/compound/530-silversands
python scripts/nawy_to_csv.py <url1> <url2> --max-pages 40

python scripts/nawy_by_developer.py "Palm Hills"
python scripts/nawy_by_developer.py https://www.nawy.com/developer/85-ora-developers
```

Each compound gets its own isolated set of files:

```
scripts/output/<compound_slug>/compound.csv
scripts/output/<compound_slug>/units.csv            # Primary (Developer Sale) units only
scripts/output/<compound_slug>/excluded_units.csv   # Resale / Nawy Now units — written only if any were found
```

Re-scraping the same compound later just refreshes its own folder — it doesn't append onto a shared
file. `nawy_by_developer.py` writes every compound it finds for that developer into this same
`scripts/output/` tree, one folder per compound, right alongside anything `nawy_to_csv.py` already
wrote there. Both scripts print every file path they wrote in their final report. Upload each
compound's pair into `/admin/import` — Step 1 (`compound.csv`) then Step 2 (`units.csv`).

## How it decides what counts as a "unit"

nawy's top-level compound page usually shows phase cards and aggregate counts (e.g. "77 Chalet for
sale"), not individually-priced unit cards — those tend to live one or two clicks deeper. So for each
URL you give it, the script asks Firecrawl to extract, from whatever page it's actually looking at:

- compound-level fields (name, developer, location/area, description, land area, delivery year, cover image)
- any individually-priced unit cards on *that* page
- if there are none: any "drill-in" links (by property type / by phase) it can see, plus their
  advertised counts
- pagination info (a real next-page URL), if present

It then follows drill-in links and pagination automatically, up to `--max-pages` Firecrawl requests
per compound URL, merging and de-duplicating units as it goes. This is driven entirely by what
Firecrawl reports on each page — nothing about nawy's URL scheme is hardcoded — so it adapts whether
the URL you pass in is a compound overview page or an already-deep listing page.

## Guardrails baked in

- **`delivery_year` is never guessed** — compound-level and per-unit — it's only filled in when a
  specific year is explicitly printed on the page; otherwise it's left blank.
- **Column count is enforced**: every CSV row is built as a dict with exactly the header's keys, and
  both `build_rows()` (assertions) and `write_csv()` (explicit length check) verify the column count
  matches the header before anything is written.
- **Under-extraction is flagged**: if a page states a total unit count higher than what was actually
  extracted (because of pagination or drill-in branches not fully crawled, or the `--max-pages`
  budget running out), the script prints an explicit `⚠️ Warning` naming the shortfall — it never
  silently under-reports.
- **`contact_phone` / `contact_whatsapp` / `is_featured` are left blank/false on purpose** — those are
  Meleven's own business fields, not something to copy from a competitor's listing. Fill them in via
  the CSV or the admin form.
- **Slugs use the same `slugify()` as `app.py`.** If a compound with the same slug already exists in
  the live DB, Step 1 of `/admin/import` will auto-suffix it (e.g. `-2`) — check the resulting slug in
  the admin dashboard and fix `compound_slug` in `units.csv` before running Step 2 if it changed.
- **Only Primary (Developer Sale) units land in `units.csv`.** nawy.com mixes Primary, Resale, and
  "Nawy Now" listings on the same compound page. Each unit card's real type is read deterministically
  from the page's own HTML (a colored tag/badge reading exactly "Resale" or "Nawy Now" — a card with
  no such tag at all is Primary) rather than trusted to the LLM extraction, which testing showed
  reliably notices a tag when present but is NOT reliable at concluding "no tag → Primary" on its
  own. Anything confirmed Resale/Nawy Now is excluded and written to that compound's own
  `excluded_units.csv` instead — never silently dropped. A unit whose type genuinely can't be
  determined is left in `units.csv` as-is (kept, not excluded) rather than guessed either way.
- **`nawy_by_developer.py` never writes a compound under the wrong developer.** A developer's own
  nawy.com page only surfaces a partial carousel (~12 compounds) plus whatever's mentioned in its
  "About" text — no real "view all" listing — so discovery there is best-effort. As a safety net, once
  a candidate compound is actually scraped, its own extracted `developer` field is checked against the
  developer you asked for; any mismatch is rejected and reported, never silently written. The final
  report also flags when the accepted count falls short of the site's own stated project count.

## nawy_map_compounds.py

Discovery-only: uses Firecrawl's `map` endpoint to find every nawy.com URL containing `/compound/`,
counts the distinct compounds, and writes `all_compound_urls.txt` (raw) + `all_compound_urls_top_level.txt`
(deduped, one per compound) — no scraping, no data extraction. Useful for sizing a job before running
either scraper above.

```bash
python scripts/nawy_map_compounds.py
```

## nawy_refresh.py — refreshing everything that is already live

The scrapers above were built for a first import. Uploading their output a second time does not
update anything: `/admin/import` would create each compound again at `<slug>-2` and stack the new
units on top of the old ones. `nawy_refresh.py` is the refresh path, together with two switches on
`/admin/import`.

```bash
python scripts/nawy_refresh.py                   # count only -- SCRAPES NOTHING
python scripts/nawy_refresh.py --plan            # the same, said explicitly
python scripts/nawy_refresh.py --run             # scrape: existing, then new
python scripts/nawy_refresh.py --run --only existing   # refresh what is on the site
python scripts/nawy_refresh.py --run --only new        # compounds nawy.com has and the site doesn't
python scripts/nawy_refresh.py --run --limit 20   # a small trial run
python scripts/nawy_refresh.py --build-only      # rebuild the CSVs from what is already scraped
```

It reads the live compounds from the site's own `/api/public/compounds`, discovers every nawy.com
compound (same `map` call as `nawy_map_compounds.py`; it reuses `all_compound_urls_top_level.txt`
if that file exists — pass `--remap` to rediscover), scrapes each with the same `crawl_compound()`
as `nawy_to_csv.py`, and matches each result to a live compound by name **and** developer.

It is resumable. Each compound is appended to `scripts/output/refresh/state.jsonl` as it finishes;
a re-run skips what is there, retries what failed, and Ctrl-C still builds the CSVs from everything
scraped so far. It stops by itself on a Firecrawl 402 (out of credits) or five failures in a row.

Output, all in `scripts/output/refresh/`:

| File | What it is | Upload |
|---|---|---|
| `compounds_update.csv` | existing compounds, with their **live** slug | Step 1, **Update existing compounds** ticked |
| `units_update.csv` | their fresh units | Step 2, **Replace existing units** ticked |
| `compounds_new.csv` | compounds not on the site yet, that have Primary units | Step 1 |
| `units_new.csv` | their units | Step 2 |
| `compounds_new_staging.csv` | the new compounds + `about_text_raw`, to write descriptions from | — |
| `compounds_new_no_units.csv` | new compounds with no Primary units | not as-is |
| `held_for_review.csv` | existing compounds whose units were **not** refreshed, and why | — |
| `not_on_nawy.csv` | live compounds no scraped page matched | — |
| `excluded_units.csv` | every unit NOT imported — Resale, Nawy Now, and anything with no listing type — with the page it came from | — |
| `changes_report.csv` | per compound: old vs new starting price, unit count, delivery year, units excluded | — |

What the two switches do (see `_update_compound_from_row()` and `admin_units_import()` in `app.py`):

- **Update existing compounds** — a row whose slug exists refreshes that compound. Prices, their
  currency and delivery year are overwritten; the cover image is replaced unless the current one
  was uploaded through the admin (`/uploads/...`); developer, location, area, descriptions, land
  area and contact numbers are only filled in when empty; name, slug, Featured and Published are
  never touched; `is_launch` is only ever switched on. A blank cell never erases anything.
- **Replace existing units** — every compound with at least one row in the file gets its current
  units deleted and replaced by the file's rows. Compounds not in the file are untouched. This
  includes units that were added or edited by hand: there is no record of which those are.

Guardrails specific to the refresh:

- **Scraping is opt-in: without `--run` nothing is scraped.** A bare run discovers, counts, prints
  what it would do and exits, spending nothing (and not even asking for `FIRECRAWL_API_KEY` unless
  it has to rediscover the URL list). Every request costs credits against a finite plan, so the
  irreversible option is the one that needs the flag — forgetting a flag should cost nothing.
  `--plan` still works and still means the same thing; it is worth typing because a command in
  someone else's shell history says what it does, where a bare one only says what it does if you
  already know this default.

- **The refresh imports a unit only if nawy.com calls it `Primary`.** This is stricter than the
  first-import scrapers above, which keep a unit whose listing type could not be determined on the
  principle of dropping only what is *explicitly* confirmed Resale or Nawy Now. That is the right
  default when a compound is being added and a person is about to review it. A refresh is the
  opposite situation: it overwrites the units and prices of compounds that are already published,
  with **Replace existing units** ticked — so an `Unknown` unit that turns out to be a resale
  listing becomes a primary unit on the live site and drags the compound's starting price down with
  it. Here a doubtful unit costs more than a missed one, so only an explicit `Primary` is written
  to `units_update.csv` / `units_new.csv`.

  Everything else — Resale, Nawy Now, and every unit with no listing type — goes to
  `excluded_units.csv`, with the same columns as a unit row plus `listing_type` and the `nawy_url`
  it was scraped from. Nothing is silently dropped, and the url is there so a questionable row can
  be checked against the page.

  `changes_report.csv` counts the two separately, in `excluded_resale_units` and `unknown_units`.
  The distinction is the useful part: a compound whose units are all Resale is a resale page
  correctly identified, while one whose units are all `Unknown` is an extraction that failed to
  read the listing type — the same number of dropped units, two different things to do about it.
  A compound with any `Unknown` units also gets a note on its report row.

  `nawy_to_csv.py` is unchanged by this. It keeps its own looser rule and its own
  `excluded_units.csv` per compound (Resale / Nawy Now only).

- **Compound prices come from the Primary units only.** `min_price` / `max_price` are computed from
  exactly the units that get written, so a resale listing at a fraction of the developer price can
  never set a compound's starting price.

- **A short scrape never wipes a compound.** If the scrape found no Primary units, or fewer than
  half of what the site shows now, the compound goes to `held_for_review.csv`: its units are left
  out of `units_update.csv` and its price cells are left blank, so both stay as they are. When the
  reason was that every unit was dropped for a missing listing type, the reason column says so —
  "no Primary units" on its own reads like a compound that has sold out.
- **A name is not enough to match.** Different developers reuse compound names. A scraped compound
  only updates a live one when the developers agree; otherwise it is written as a new compound
  with its own slug and the report says why.
- **Starting-price moves of 30% or more are marked `CHECK`** in `changes_report.csv`. They are
  still written — read those rows before uploading. 30 rather than the 50 this started at: the
  first full run moved 166 compounds' prices and flagged 14, while another 14 moved between 30%
  and 50% unmarked, including -42.8% and +49.5%. A threshold that lets half the large moves past
  is not doing the job the column exists for.

- **`--redo` re-scrapes compounds state already calls done.** A resumable run skips anything
  marked ok, which is right until the scraper itself changes — after the drill-in fix below, the
  held compounds were worth another look, and the only alternatives were `--fresh` (pay to
  re-scrape all 325) or editing `state.jsonl` by hand. `--redo held` takes them from
  `held_for_review.csv`; `--redo <file>` takes one nawy.com URL or live slug per line. The old
  `state.jsonl` line stays on disk and is superseded by the new one, so the previous attempt is
  still there to compare against. Still needs `--run`.

- **Drill-in links are followed whether or not a page already had unit cards.** They used to be
  queued only when a page produced none, and that is why `badya` returned 12 of the 489 units its
  page advertises: its entry page showed 12 resale cards, so the per-type links (`/Apartment`,
  `/Villa`, ...) were judged unnecessary and never fetched — and the stock is behind exactly
  those links. Measured on the two worst cases at `--max-pages 60`: badya 12 → 52 units
  (3 → 13 pages), zed-east 11 → 48 (3 → 15), 28 requests for both.

  Worth knowing what that did NOT fix: both still come back with zero *Primary* units, because
  all 52 and all 48 are Resale. Those two really are resale-only pages now; the earlier diagnosis
  that primary stock was hidden behind the drill-ins was wrong for them specifically. The fix
  matters for the other 46 compounds in the same state, which may well have primary stock.

- **A drill-in link whose URL is the word `null` is not a link.** The schema asks for a URL and
  the model sometimes answers with the literal word rather than omitting the field, so a plain
  truthiness check lets it through: the refresh fetched
  `https://www.nawy.com/compound/223-badya/null` as a page. `null`, `none`, `nil`, `undefined`,
  `n/a`, `#` and `/` are all treated as "no link" and reported in the warnings. It only matters
  from a sub-page -- from the entry URL the same value resolves to a different compound, which
  the existing check already rejected, which is why this went unnoticed.

- **Every request is recorded in `state.jsonl` under `page_log`**: the url, how many unit cards
  it yielded, whether it claimed a next page, and how many drill-in links it offered. The
  aggregate `pages` count cannot answer the question that matters when a compound comes back
  short -- did a FULL page end the chain, or a half-empty one -- and that had to be guessed from
  an average once already. Collected for free on every run from now on, so the pagination
  question can be answered from data next time rather than inferred.

- **A `#fragment` is not another page.** Every URL is stripped of its fragment before being
  queued or compared, so the existing "already seen" check catches it. zed-east's entry page
  reported `next_page_url: '#results'`, which was being fetched as a whole extra Firecrawl
  request that re-scraped the page it came from.

- **Compound URLs are deduplicated case-insensitively, keeping the lowercase form.** nawy.com
  serves the same compound id under more than one capitalisation and the map returns both. The
  full run scraped 36 such pairs, and in all 36 the non-lowercase page returned zero unit cards
  while the lowercase one had the data — 72 requests, about 14% of that run, spent on pages
  that do not work. Nothing was imported wrongly (the report already called the second one
  `duplicate-match` and kept the fuller scrape) — this is purely about not paying for them.
- **Descriptions are never taken from nawy.com**, same as the scrapers above. Update rows carry
  empty description cells (existing copy is kept); new compounds are imported with empty
  descriptions, to be written from `about_text_raw`. The import also drops the literal
  `[REWRITE NEEDED]` placeholder if a staging file is uploaded by mistake.

The live API lists published compounds only. An unpublished compound therefore shows up under
"new" in the report, but its row still carries the slug the site would give it, so with **Update
existing compounds** ticked it is updated in place (and stays unpublished) rather than duplicated.
