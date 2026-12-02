#!/usr/bin/env python3
"""
Refreshes the WHOLE site from nawy.com in one run: every compound already on
meleveneg.com (prices, payment plans, units, delivery year, cover image, launch
flag) plus every nawy.com compound the site does not have yet.

It reuses the existing pipeline unchanged -- nawy_map_compounds.py's discovery
and nawy_to_csv.py's crawl/extraction, Primary-only filtering and all -- and
adds the three things a refresh needs that a first import did not:

  1. It reads what is live (the site's own public API), so each scraped
     compound is matched to the compound it would update.
  2. It writes the "update" CSVs with the LIVE slug, for /admin/import with
     "Update existing compounds" / "Replace existing units" ticked. Without
     those switches a re-import duplicates every compound at <slug>-2.
  3. It holds back any compound whose scrape came up short, so a bad crawl can
     never wipe a compound's units, and it writes a report of what changed.

SCRAPING IS OPT-IN: without --run this discovers, counts, prints and exits
without spending a Firecrawl credit. Forgetting a flag should cost nothing.

Usage:
    python scripts/nawy_refresh.py                   # count only -- scrapes NOTHING
    python scripts/nawy_refresh.py --plan            # the same, said explicitly
    python scripts/nawy_refresh.py --run             # scrape: existing, then new
    python scripts/nawy_refresh.py --run --only existing   # refresh what is on the site
    python scripts/nawy_refresh.py --run --only new        # only compounds not on the site
    python scripts/nawy_refresh.py --run --limit 20   # stop after 20 compounds
    python scripts/nawy_refresh.py --build-only      # rebuild the CSVs from saved state

The run is resumable: every scraped compound is appended to state.jsonl as soon
as it finishes, and a re-run skips whatever is already there. Ctrl-C is safe --
the CSVs are still built from everything scraped so far. Use --fresh to discard
the saved state and start again.

Everything is written to scripts/output/refresh/:

    compounds_update.csv     existing compounds   -> Step 1, "Update existing" ticked
    units_update.csv         their units          -> Step 2, "Replace existing" ticked
    compounds_new.csv        compounds not on the site yet (with units)  -> Step 1
    units_new.csv            their units                                  -> Step 2
    compounds_new_staging.csv   same rows + about_text_raw, to write descriptions from
    compounds_new_no_units.csv  new compounds with no Primary units -- not for import as-is
    held_for_review.csv      existing compounds whose units were NOT refreshed, and why
    not_on_nawy.csv          live compounds no scraped nawy.com page matched
    excluded_units.csv       every unit NOT imported, with listing_type and its page
    changes_report.csv       one row per compound: old vs new price, units, delivery
"""

import argparse
import csv
import json
import os
import re
import sys
import time
from pathlib import Path

import requests
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))

from nawy_to_csv import (  # noqa: E402 -- reuse the tested pipeline, never a second copy of it
    COMPOUND_FIELDS, COMPOUND_STAGING_FIELDS, EXCLUDED_UNIT_FIELDS, UNIT_FIELDS,
    build_excluded_rows, build_rows, compound_prefix, crawl_compound,
    slugify, unique_slug, write_csv,
)
from nawy_by_developer import developer_matches, normalize_name  # noqa: E402
from nawy_map_compounds import firecrawl_map  # noqa: E402

DEFAULT_SITE = "https://meleveneg.com"
DEFAULT_OUT = PROJECT_ROOT / "scripts" / "output" / "refresh"
URLS_FILE = PROJECT_ROOT / "scripts" / "output" / "all_compound_urls_top_level.txt"

# The site's public API allows 60 requests a minute. Stay under it.
LIVE_API_SLEEP = 1.1

# An existing compound's units are only replaced when the new scrape found at
# least this share of the units the site shows today. Below it, the likelier
# explanation is a crawl that stopped early, not a compound that sold out.
MIN_UNIT_RATIO = 0.5

# A starting price that moves this much between refreshes is flagged in the
# report. It is still written -- launches do reprice hard -- but it is also what
# a wrong match or a mixed-currency page looks like.
#
# 30, not the 50 this started at. The first full run moved 166 compounds'
# prices and flagged 14; another 14 moved between 30% and 50% and went by
# unmarked, including -42.8%, -42.6% and +49.5%. A threshold that lets half
# the large moves through unannotated is not doing the job the column exists
# for, and the cost of the lower number is reading a few more rows.
BIG_PRICE_CHANGE_PCT = 30

# Stop the run after this many failures in a row: that is an outage or an
# exhausted Firecrawl plan, and carrying on only burns the rest of the list.
MAX_CONSECUTIVE_FAILURES = 5

REPORT_FIELDS = [
    "status", "slug", "name", "developer", "nawy_url",
    "old_min_price", "new_min_price", "min_price_change_pct",
    "old_max_price", "new_max_price", "currency",
    "old_units", "new_units", "excluded_resale_units", "unknown_units",
    "old_delivery_year", "new_delivery_year", "is_launch", "notes",
]
HELD_FIELDS = ["slug", "name", "nawy_url", "live_units", "scraped_units", "reason"]
NOT_ON_NAWY_FIELDS = ["slug", "name", "developer", "location", "area", "url"]

# EXCLUDED_UNIT_FIELDS (which is UNIT_FIELDS + listing_type) plus the page the
# unit came from. The url is the column that makes the file actionable: a unit
# dropped as "Unknown" is a question about one nawy.com page, and without the
# url there is no way to go and look.
REFRESH_EXCLUDED_UNIT_FIELDS = EXCLUDED_UNIT_FIELDS + ["nawy_url"]

# The only listing_type that may be imported. nawy_to_csv.filter_primary_units()
# is deliberately more generous -- it keeps "Unknown" as well, on the principle
# of dropping only what is EXPLICITLY confirmed non-Primary -- and that is the
# right default for a first import of a compound nobody has reviewed yet.
#
# A REFRESH IS THE OPPOSITE SITUATION, which is why this is here and not a
# change to that function. A refresh overwrites units and prices on compounds
# already published, with "Replace existing units" ticked; an Unknown unit that
# is really a resale listing then silently becomes a primary unit on the live
# site and drags the compound's starting price down with it. Here the cost of
# keeping a doubtful unit is higher than the cost of dropping a real one, so
# the rule inverts: only an explicit "Primary" is imported, and everything else
# is written to excluded_units.csv for a human to look at.
#
# nawy_to_csv.py is untouched -- its own output and its tests are unaffected.
PRIMARY_LISTING_TYPE = "Primary"


# --------------------------------------------------------------------------
# The live site
# --------------------------------------------------------------------------

def fetch_live_compounds(site, log=print):
    """Every PUBLISHED compound, via /api/public/compounds. Unpublished ones are
    not listed by the API; the import still matches them by slug, so they are
    updated rather than duplicated -- they just show up as 'new' in the report."""
    compounds, page = [], 1
    while True:
        resp = requests.get(f"{site}/api/public/compounds",
                            params={"page": page, "per_page": 100}, timeout=60)
        if resp.status_code != 200:
            raise RuntimeError(f"{site}/api/public/compounds returned {resp.status_code}: {resp.text[:300]}")
        payload = resp.json()
        batch = payload.get("compounds") or []
        compounds.extend(batch)
        total = payload.get("total") or 0
        log(f"  live compounds: {len(compounds)}/{total}")
        if not batch or len(compounds) >= total:
            return compounds
        page += 1
        time.sleep(LIVE_API_SLEEP)


def fetch_live_unit_count(site, slug):
    """Number of available units the site shows for one compound, or None if
    the call failed (None means 'unknown', never 'zero')."""
    try:
        resp = requests.get(f"{site}/api/public/compounds/{slug}/units", timeout=60)
    except requests.RequestException:
        return None
    if resp.status_code != 200:
        return None
    return len(resp.json().get("units") or [])


# --------------------------------------------------------------------------
# Matching a nawy.com compound to a live one
# --------------------------------------------------------------------------

SLUG_SUFFIX_RE = re.compile(r"-\d+$")


def url_slug(url):
    """'/compound/2881-the-central-park' -> 'the-central-park'."""
    prefix = compound_prefix(url) or ""
    return re.sub(r"^/compound/\d+-", "", prefix)


class LiveIndex:
    """Looks a scraped compound up among the live ones by name, then checks the
    developer. The name alone is not enough: different developers reuse names
    ('The Central Park', 'Green Square'), and updating the wrong one would put
    another project's prices on it."""

    def __init__(self, live):
        self.live = live
        self.by_slug = {c["slug"]: c for c in live}
        self.by_name = {}
        for c in live:
            self.by_name.setdefault(normalize_name(c.get("name")), []).append(c)
            # 'azha-2' exists because 'azha' was taken: index it under 'azha' too.
            # Only when the base really is another live slug -- 'district-5' is a
            # name, not a collision suffix, and must not answer to 'district'.
            base = SLUG_SUFFIX_RE.sub("", c["slug"])
            if base != c["slug"] and base in self.by_slug:
                self.by_name.setdefault(normalize_name(base), []).append(c)

    def likely_live(self, url):
        """Cheap guess from the URL alone, before anything is scraped. Used only
        to decide what to scrape first; the real match happens on the name."""
        s = url_slug(url)
        return bool(s) and (s in self.by_slug or normalize_name(s) in self.by_name)

    def match(self, name, developer):
        """Returns (live_compound_or_None, note)."""
        seen, candidates = set(), []
        for key in (normalize_name(name), normalize_name(slugify(name))):
            for c in self.by_name.get(key, []):
                if c["slug"] not in seen:
                    seen.add(c["slug"])
                    candidates.append(c)
        if not candidates:
            return None, ""

        def score(c):
            live_dev = (c.get("developer") or "").strip()
            if not live_dev or not (developer or "").strip():
                return 1  # nothing to compare: accept, but after any real match
            a, b = normalize_name(developer), normalize_name(live_dev)
            if a in b or b in a:
                return 3  # 'Palm Hills' vs 'Palm Hills Developments'
            return 2 if developer_matches(developer, live_dev) else 0

        best = max(candidates, key=score)  # ties keep the first, i.e. the older slug
        if score(best) > 0:
            return best, ""
        others = ", ".join(sorted({(c.get("developer") or "?") for c in candidates}))
        return None, (f"same name as a live compound by a different developer ({others}) "
                      f"-- treated as a separate project")


# --------------------------------------------------------------------------
# Scraping, with saved state
# --------------------------------------------------------------------------

def load_state(path):
    """url -> record. A later line for the same URL replaces an earlier one."""
    state = {}
    if path.exists():
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue  # a line cut short by a crash mid-write; it will be re-scraped
                state[rec["url"]] = rec
    return state


def append_state(path, rec):
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def scrape_all(urls, api_key, state, state_path, max_pages, sleep_s, log=print,
               crawl=crawl_compound):
    """Scrapes each URL not already in `state`, appending every result to
    state.jsonl as it lands. Returns the reason the loop ended early, or ''."""
    todo = [u for u in urls if state.get(u, {}).get("status") != "ok"]
    log(f"\n{len(urls) - len(todo)} already scraped, {len(todo)} to go.")
    failures_in_a_row = 0
    for i, url in enumerate(todo, 1):
        log(f"\n=== [{i}/{len(todo)}] {url} ===")
        page_log = []
        try:
            fields, units, total_advertised, warnings, pages = crawl(
                url, api_key, max_pages, sleep_s, log=log, page_log=page_log)
        except KeyboardInterrupt:
            return "interrupted"
        except Exception as e:  # noqa: BLE001 -- one bad page must not end a multi-hour run
            failures_in_a_row += 1
            log(f"  failed: {e}")
            rec = {"url": url, "status": "failed", "error": str(e)[:500]}
            state[url] = rec
            append_state(state_path, rec)
            if "(402)" in str(e):
                return "Firecrawl returned 402 (out of credits) -- top up, then re-run to continue."
            if failures_in_a_row >= MAX_CONSECUTIVE_FAILURES:
                return (f"{MAX_CONSECUTIVE_FAILURES} failures in a row -- stopped. "
                        f"Check the last error, then re-run to continue.")
            continue
        failures_in_a_row = 0
        rec = {
            "url": url, "status": "ok", "fields": fields, "units": units,
            "total_advertised": total_advertised, "warnings": warnings, "pages": pages,
            # Per-request detail, so "did a full page end the chain?" is a
            # question the saved state can answer instead of one that has to
            # be inferred from an average. Costs nothing to collect.
            "page_log": page_log,
        }
        state[url] = rec
        append_state(state_path, rec)
        log(f"  -> '{fields.get('compound_name') or '?'}': {len(units)} unit card(s), {pages} page(s)")
    return ""


# --------------------------------------------------------------------------
# Building the CSVs
# --------------------------------------------------------------------------

def _num(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _fmt(value):
    n = _num(value)
    if n is None:
        return ""
    return str(int(n)) if n == int(n) else str(n)


def _pct(old, new):
    old, new = _num(old), _num(new)
    if not old or new is None:
        return ""
    return f"{(new - old) / old * 100:+.1f}"


def dedupe_urls(urls):
    """One URL per compound, case-insensitively, keeping the lowercase form.

    nawy.com serves the same compound under more than one capitalisation of
    its slug -- /compound/2001-mayan and /compound/2001-MAYAN, same id -- and
    firecrawl_map returns both. They are not two compounds: the full refresh
    scraped 36 such pairs, and in every one of the 36 the non-lowercase URL
    came back with ZERO unit cards while the lowercase one had the data. So
    the uppercase variant is not an alternative spelling of a live page, it
    is a page that does not work, and the run spent two Firecrawl requests on
    each of them -- 72 requests, about 14% of that run, on empty pages.

    They were not silently wrong, because assemble() already reports the
    second page as duplicate-match and keeps whichever scrape found more
    units -- which chose correctly all 36 times. This is purely about not
    paying to fetch them.

    LOWERCASE WINS ON PURPOSE, not just because it is tidier: it is the form
    that returned data every time. Comparing on the id alone would be
    narrower, but the id is nawy's and this only needs to not fetch the same
    page twice.

    compound_prefix() in nawy_to_csv.py is deliberately left alone: it is
    shared with the other scrapers and their own output and tests depend on
    what it returns today.
    """
    best = {}
    for u in urls:
        key = u.lower()
        # A lowercase URL replaces a mixed-case one for the same key; the
        # first of two equal-case URLs wins, so the result is stable.
        if key not in best or (u == key and best[key] != key):
            best[key] = u
    return sorted(best.values())


def split_primary_only(units):
    """(primary, excluded) -- primary is ONLY listing_type == "Primary".

    Stricter than nawy_to_csv.filter_primary_units(), on purpose; see
    PRIMARY_LISTING_TYPE for why a refresh needs the opposite default to a
    first import. The comparison is exact after a strip: "primary" lowercase
    or " Primary " would be a change in what nawy.com emits, and guessing at a
    variant is how the looser rule gets reinstated by accident. If that ever
    shows up it belongs here as a deliberate addition, not as a .lower().
    """
    primary, excluded = [], []
    for u in units:
        if (u.get("listing_type") or "").strip() == PRIMARY_LISTING_TYPE:
            primary.append(u)
        else:
            excluded.append(u)
    return primary, excluded


def assemble(state, live, out_dir, live_unit_counts=None, log=print):
    """Turns everything scraped so far into the import CSVs + reports.
    `live_unit_counts` is slug -> count (or None when unknown)."""
    live_unit_counts = live_unit_counts or {}
    index = LiveIndex(live)
    used_new_slugs = set(index.by_slug)  # a new compound must never take a live slug

    compounds_update, units_update = [], []
    compounds_new, units_new, staging_new, new_no_units = [], [], [], []
    held, report = [], []
    excluded_units = []
    matched_live = {}  # live slug -> nawy url that claimed it

    # Biggest scrape first, so when two nawy.com pages resolve to the same live
    # compound the fuller one wins and the other is reported, not merged.
    ok = [r for r in state.values() if r.get("status") == "ok"]
    ok.sort(key=lambda r: (-len(r.get("units") or []), r["url"]))

    for rec in ok:
        fields = rec.get("fields") or {}
        name = (fields.get("compound_name") or "").strip()
        notes = list(rec.get("warnings") or [])
        if not name:
            report.append({**dict.fromkeys(REPORT_FIELDS, ""), "status": "no-name",
                           "nawy_url": rec["url"], "notes": "no compound name extracted"})
            continue

        primary, excluded = split_primary_only(rec.get("units") or [])
        # Counted by reason rather than lumped together: a compound whose units
        # are all Resale is a correctly-identified resale page, while one whose
        # units are all Unknown is an extraction that did not read the listing
        # type -- the same number of dropped units, two completely different
        # things to do about it.
        n_resale = sum(1 for u in excluded
                       if (u.get("listing_type") or "").strip()
                       in ("Resale", "Nawy Now"))
        n_unknown = len(excluded) - n_resale
        # build_rows() takes min/max price from exactly what it is handed, so
        # passing the narrowed list is also what makes the compound's price
        # range Primary-only. There is no separate price calculation to keep in
        # step with this.
        crow, urows, about_text_raw, mixed = build_rows(fields, primary, set())
        exrows = build_excluded_rows(excluded, "")
        for row in exrows:
            row["nawy_url"] = rec["url"]
        if mixed:
            notes.append(f"units in more than one currency ({', '.join(mixed)})")
        # Never the placeholder in an import file: the site would show it as-is.
        crow["short_description"] = ""
        crow["full_description"] = ""

        def keep_excluded(for_slug):
            """Stamps the resolved slug on this page's excluded rows and files
            them. Called on the paths that write the compound, and NOT on the
            duplicate-match path -- that page is reported as "not written", so
            emitting its units here would contradict the report."""
            for row in exrows:
                row["compound_slug"] = for_slug
            excluded_units.extend(exrows)

        if n_unknown:
            notes.append(f"{n_unknown} unit(s) dropped with no listing_type "
                         f"-- see excluded_units.csv")

        live_c, match_note = index.match(name, crow["developer"])
        if match_note:
            notes.append(match_note)

        base_report = {
            **dict.fromkeys(REPORT_FIELDS, ""),
            "name": name, "developer": crow["developer"], "nawy_url": rec["url"],
            "new_min_price": _fmt(crow["min_price"]), "new_max_price": _fmt(crow["max_price"]),
            "currency": crow["currency"], "new_units": len(urows),
            "excluded_resale_units": n_resale, "unknown_units": n_unknown,
            "new_delivery_year": crow["delivery_year"], "is_launch": crow["is_launch"],
        }

        if live_c and live_c["slug"] in matched_live:
            report.append({**base_report, "status": "duplicate-match", "slug": live_c["slug"],
                           "notes": f"also matched by {matched_live[live_c['slug']]} (which had more units) "
                                    f"-- not written"})
            continue

        if live_c:
            slug = live_c["slug"]
            matched_live[slug] = rec["url"]
            live_units = live_unit_counts.get(slug)
            crow["slug"] = slug
            crow["name"] = live_c["name"]  # the import keeps the live name anyway
            keep_excluded(slug)

            reason = ""
            if not urows:
                # Naming the cause: "no Primary units" reads like a sold-out
                # compound, and when every unit was dropped for a missing
                # listing_type it is an extraction problem instead. The two
                # need different work, so the reason says which it was.
                reason = ("scrape found no Primary units"
                          + (f" ({n_unknown} dropped with no listing_type)"
                             if n_unknown else ""))
            elif live_units and len(urows) < live_units * MIN_UNIT_RATIO:
                reason = (f"scrape found {len(urows)} unit(s), the site shows {live_units} "
                          f"-- under {int(MIN_UNIT_RATIO * 100)}%, likely an incomplete crawl")

            if reason:
                # Prices come from the units, so a short scrape gives wrong ones too.
                crow["min_price"] = crow["max_price"] = ""
                held.append({"slug": slug, "name": live_c["name"], "nawy_url": rec["url"],
                             "live_units": "" if live_units is None else live_units,
                             "scraped_units": len(urows), "reason": reason})
                notes.insert(0, f"HELD: {reason}; units and prices left as they are")
                status = "held"
            else:
                for u in urows:
                    u["compound_slug"] = slug
                units_update.extend(urows)
                status = "updated"

            compounds_update.append(crow)
            report.append({
                **base_report, "status": status, "slug": slug, "name": live_c["name"],
                "old_min_price": _fmt(live_c.get("min_price")),
                "old_max_price": _fmt(live_c.get("max_price")),
                "new_min_price": _fmt(crow["min_price"]), "new_max_price": _fmt(crow["max_price"]),
                "min_price_change_pct": _pct(live_c.get("min_price"), crow["min_price"]),
                "old_units": "" if live_units is None else live_units,
                "old_delivery_year": live_c.get("delivery_year") or "",
                "notes": " | ".join(notes),
            })
            change = _pct(live_c.get("min_price"), crow["min_price"])
            if change and abs(float(change)) >= BIG_PRICE_CHANGE_PCT:
                report[-1]["notes"] = (f"CHECK: starting price moved {change}% | "
                                       + report[-1]["notes"]).rstrip(" |")
            continue

        slug = unique_slug(slugify(name), used_new_slugs)
        crow["slug"] = slug
        for u in urows:
            u["compound_slug"] = slug
        keep_excluded(slug)
        if urows:
            compounds_new.append(crow)
            units_new.extend(urows)
            staging_new.append({**crow, "about_text_raw": about_text_raw})
            status = "new"
        else:
            new_no_units.append({**crow, "about_text_raw": about_text_raw})
            status = "new-no-units"
        report.append({**base_report, "status": status, "slug": slug, "notes": " | ".join(notes)})

    for rec in state.values():
        if rec.get("status") == "failed":
            report.append({**dict.fromkeys(REPORT_FIELDS, ""), "status": "failed",
                           "nawy_url": rec["url"], "notes": rec.get("error", "")})

    not_on_nawy = [
        {k: (c.get(k) or "") for k in NOT_ON_NAWY_FIELDS}
        for c in live if c["slug"] not in matched_live
    ]

    order = {"updated": 0, "held": 1, "new": 2, "new-no-units": 3}
    report.sort(key=lambda r: (order.get(r["status"], 9), r["slug"] or r["nawy_url"]))

    out_dir.mkdir(parents=True, exist_ok=True)
    files = [
        ("compounds_update.csv", COMPOUND_FIELDS, compounds_update),
        ("units_update.csv", UNIT_FIELDS, units_update),
        ("compounds_new.csv", COMPOUND_FIELDS, compounds_new),
        ("units_new.csv", UNIT_FIELDS, units_new),
        ("compounds_new_staging.csv", COMPOUND_STAGING_FIELDS, staging_new),
        ("compounds_new_no_units.csv", COMPOUND_STAGING_FIELDS, new_no_units),
        ("held_for_review.csv", HELD_FIELDS, held),
        ("not_on_nawy.csv", NOT_ON_NAWY_FIELDS, not_on_nawy),
        ("excluded_units.csv", REFRESH_EXCLUDED_UNIT_FIELDS, excluded_units),
        ("changes_report.csv", REPORT_FIELDS, report),
    ]
    for filename, header, rows in files:
        write_csv(out_dir / filename, header, rows)

    counts = {
        "updated": sum(1 for r in report if r["status"] == "updated"),
        "held": len(held),
        "new": len(compounds_new),
        "new_no_units": len(new_no_units),
        "failed": sum(1 for r in report if r["status"] == "failed"),
        "not_on_nawy": len(not_on_nawy),
        "units_update": len(units_update),
        "units_new": len(units_new),
        "excluded_units": len(excluded_units),
        "unknown_units": sum(int(r["unknown_units"] or 0) for r in report
                             if r["unknown_units"] != ""),
    }
    log(f"\nWrote {out_dir}/")
    log(f"  compounds_update.csv   {len(compounds_update)} existing compound(s) "
        f"({counts['updated']} with fresh units, {counts['held']} held)")
    log(f"  units_update.csv       {counts['units_update']} unit(s)")
    log(f"  compounds_new.csv      {counts['new']} new compound(s)")
    log(f"  units_new.csv          {counts['units_new']} unit(s)")
    log(f"  compounds_new_no_units.csv  {counts['new_no_units']} (no Primary units -- not for import as-is)")
    log(f"  held_for_review.csv    {counts['held']}")
    log(f"  not_on_nawy.csv        {counts['not_on_nawy']} live compound(s) not matched")
    log(f"  excluded_units.csv     {counts['excluded_units']} unit(s) not imported "
        f"({counts['unknown_units']} of them for a missing listing_type)")
    log(f"  changes_report.csv     {len(report)} row(s), {counts['failed']} failed")
    return counts


# --------------------------------------------------------------------------

def resolve_redo(what, out_dir, state, log=print):
    """URLs to scrape again even though state says they are done.

    `what` is either the word "held" -- read held_for_review.csv, which
    already carries the nawy_url beside each slug -- or a path to a file of
    one URL or live slug per line. A slug is resolved through
    changes_report.csv, because that is where the mapping from a live slug to
    the nawy page that claimed it is written.

    WHY THIS IS NEEDED AT ALL: a resumable run skips anything already marked
    ok, which is exactly right until the scraper itself changes. After the
    drill-in fix, 46 compounds held for review would be worth another look --
    and without this the only ways to get them were --fresh (re-scrape all
    325, paying for 279 that were fine) or editing state.jsonl by hand.

    Returns a list of URLs. The caller removes them from the in-memory state
    so the normal skip-if-ok logic lets them through; their old state.jsonl
    line stays on disk and is superseded by the new one, since load_state
    keeps the last line for a URL. That leaves the previous attempt readable
    rather than destroying it.
    """
    def slug_to_url():
        mapping = {}
        path = out_dir / "changes_report.csv"
        if path.exists():
            with open(path, newline="", encoding="utf-8") as fh:
                for row in csv.DictReader(fh):
                    if row.get("slug") and row.get("nawy_url"):
                        mapping.setdefault(row["slug"], row["nawy_url"])
        return mapping

    urls, unresolved = [], []
    if what == "held":
        path = out_dir / "held_for_review.csv"
        if not path.exists():
            raise SystemExit(f"--redo held needs {path}, which does not exist. "
                             f"Run a refresh first.")
        with open(path, newline="", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                if row.get("nawy_url"):
                    urls.append(row["nawy_url"])
                else:
                    unresolved.append(row.get("slug") or "?")
        log(f"--redo held: {len(urls)} compound(s) from {path}")
    else:
        path = Path(what)
        if not path.exists():
            raise SystemExit(f"--redo {what!r} is neither 'held' nor a file that exists.")
        mapping = slug_to_url()
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("http"):
                urls.append(line)
            elif line in mapping:
                urls.append(mapping[line])
            else:
                unresolved.append(line)
        log(f"--redo {path}: {len(urls)} compound(s)")

    if unresolved:
        # Named, not counted. A slug that silently did not resolve is a
        # compound somebody asked to re-scrape and did not get.
        log(f"  {len(unresolved)} entr(ies) could not be resolved to a nawy.com "
            f"URL and will NOT be scraped: {', '.join(unresolved[:8])}"
            + (", ..." if len(unresolved) > 8 else ""))
    return dedupe_urls(urls)


def main():
    sys.stdout.reconfigure(line_buffering=True)

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--site", default=DEFAULT_SITE, help=f"Live site to refresh (default: {DEFAULT_SITE})")
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT))
    parser.add_argument("--only", choices=["all", "existing", "new"], default="all",
                        help="existing = only nawy.com pages whose URL matches a live compound; "
                             "new = only the rest; all = both, existing first (default)")
    parser.add_argument("--limit", type=int, default=0, help="Scrape at most this many compounds this run")
    parser.add_argument("--max-pages", type=int, default=25,
                        help="Max Firecrawl requests per compound (default: 25)")
    parser.add_argument("--sleep", type=float, default=1.0, help="Seconds between Firecrawl requests")
    parser.add_argument("--run", action="store_true",
                        help="Actually scrape. WITHOUT THIS NOTHING IS SCRAPED: the default is "
                             "the same discover-and-count as --plan.")
    parser.add_argument("--plan", action="store_true",
                        help="Discover and count only; scrape nothing. Now the default, kept "
                             "because it says so out loud in a command someone else reads.")
    parser.add_argument("--build-only", action="store_true",
                        help="Rebuild the CSVs from the saved state; scrape nothing")
    parser.add_argument("--fresh", action="store_true", help="Discard saved state and start again")
    parser.add_argument("--remap", action="store_true",
                        help="Re-run URL discovery even if all_compound_urls_top_level.txt exists")
    parser.add_argument("--urls-file", default=str(URLS_FILE),
                        help="One nawy.com compound URL per line (written by nawy_map_compounds.py)")
    parser.add_argument("--redo", metavar="WHAT",
                        help="Re-scrape compounds that are ALREADY done. 'held' takes them "
                             "from held_for_review.csv in the output dir; anything else is "
                             "read as a path to a file of one nawy.com URL or live slug per "
                             "line. Still needs --run.")
    parser.add_argument("--skip-live-units", action="store_true",
                        help="Don't fetch each live compound's unit count (faster; the under-50%% "
                             "guard is then off, only 'no units at all' holds a compound back)")
    args = parser.parse_args()

    # SCRAPING IS OPT-IN. Every Firecrawl request costs credits against a
    # finite plan, and the shape of this script invites an accident: the
    # expensive thing used to be what you got for typing the command with no
    # arguments, and the safe thing needed a flag. That is the wrong way round
    # for the irreversible option -- forgetting a flag should cost nothing.
    #
    # --plan still works and still means the same thing. It is not redundant:
    # a command someone else reads, or finds in their shell history, says what
    # it does, where a bare invocation only says what it does if you know this
    # default.
    plan_only = not args.run or args.plan

    load_dotenv(PROJECT_ROOT / ".env")
    load_dotenv()
    api_key = os.environ.get("FIRECRAWL_API_KEY")
    # Discovery itself needs a key when there is no saved URL list, so a plan
    # run is not always key-free -- but it must not demand one for the common
    # case of counting against a list that already exists.
    needs_map = args.remap or not Path(args.urls_file).exists()
    needs_key = not args.build_only and (not plan_only or needs_map)
    if not api_key and needs_key:
        sys.exit("FIRECRAWL_API_KEY not found -- see scripts/.env.example.")

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    state_path = out_dir / "state.jsonl"
    if args.fresh and state_path.exists():
        state_path.rename(out_dir / f"state.{int(time.time())}.jsonl.bak")
    state = load_state(state_path)

    print(f"Reading what is live on {args.site} ...")
    live = fetch_live_compounds(args.site)
    (out_dir / "live_compounds.json").write_text(json.dumps(live, ensure_ascii=False, indent=1), encoding="utf-8")
    index = LiveIndex(live)

    stop_reason = ""
    if not args.build_only:
        urls_file = Path(args.urls_file)
        if urls_file.exists() and not args.remap:
            raw = [u.strip() for u in urls_file.read_text(encoding="utf-8").splitlines() if u.strip()]
            # Deduped on load as well as after a map, because the saved file
            # was written by an earlier run that did not do this -- reading it
            # back unfiltered would pay for the duplicates all over again.
            urls = dedupe_urls(raw)
            dropped = len(raw) - len(urls)
            print(f"Using {len(urls)} compound URL(s) from {urls_file} (pass --remap to rediscover).")
            if dropped:
                print(f"  ({dropped} case-duplicate URL(s) in that file ignored -- "
                      f"same compound, different capitalisation)")
        else:
            print("Discovering every compound on nawy.com ...")
            links = firecrawl_map("https://www.nawy.com", api_key, 50000)
            by_prefix = {}
            for link in links:
                u = link.get("url") if isinstance(link, dict) else link
                p = compound_prefix(u) if u else None
                if p and p not in by_prefix:
                    by_prefix[p] = "https://www.nawy.com" + p
            urls = dedupe_urls(by_prefix.values())
            dropped = len(by_prefix) - len(urls)
            urls_file.parent.mkdir(parents=True, exist_ok=True)
            urls_file.write_text("\n".join(urls) + "\n", encoding="utf-8")
            print(f"Found {len(urls)} distinct compound(s) -> {urls_file}")
            if dropped:
                print(f"  ({dropped} case-duplicate URL(s) collapsed -- same compound, "
                      f"different capitalisation; the lowercase form is kept)")

        existing_urls = [u for u in urls if index.likely_live(u)]
        new_urls = [u for u in urls if not index.likely_live(u)]
        print(f"\n{len(live)} compound(s) live. On nawy.com: {len(existing_urls)} look like live ones, "
              f"{len(new_urls)} look new.")

        if args.redo:
            selected = resolve_redo(args.redo, out_dir, state)
            # Dropped from the in-memory state only, so scrape_all stops
            # skipping them. The old line stays in state.jsonl and is
            # superseded by the new one -- load_state keeps the last line for
            # a URL -- so the previous attempt is still there to compare
            # against rather than overwritten in place.
            for u in selected:
                state.pop(u, None)
            pending = list(selected)
        else:
            selected = {"existing": existing_urls, "new": new_urls,
                        "all": existing_urls + new_urls}[args.only]
            pending = [u for u in selected if state.get(u, {}).get("status") != "ok"]
        if args.limit:
            pending = pending[:args.limit]
        print(f"This run: {len(pending)} compound(s) to scrape, at most {args.max_pages} Firecrawl "
              f"request(s) each -- up to {len(pending) * args.max_pages} request(s), usually far fewer.")

        if plan_only:
            if args.plan:
                print("\n--plan: nothing scraped.")
            else:
                print("\nNothing scraped: scraping is opt-in. Re-run with --run to spend "
                      "Firecrawl credits,\nor --plan to say explicitly that you only wanted "
                      "the counts above.")
            return

        stop_reason = scrape_all(pending, api_key, state, state_path, args.max_pages, args.sleep)

    live_unit_counts = {}
    if not args.skip_live_units:
        cache_path = out_dir / "live_unit_counts.json"
        if cache_path.exists() and not args.fresh:
            live_unit_counts = json.loads(cache_path.read_text(encoding="utf-8"))
        scraped_names = [
            ((r.get("fields") or {}).get("compound_name") or "", (r.get("fields") or {}).get("developer") or "")
            for r in state.values() if r.get("status") == "ok"
        ]
        needed = []
        for name, dev in scraped_names:
            c, _ = index.match(name, dev) if name.strip() else (None, "")
            if c and c["slug"] not in live_unit_counts and c["slug"] not in needed:
                needed.append(c["slug"])
        if needed:
            print(f"\nReading current unit counts for {len(needed)} live compound(s) "
                  f"(~{int(len(needed) * LIVE_API_SLEEP / 60) + 1} min) ...")
            for slug in needed:
                live_unit_counts[slug] = fetch_live_unit_count(args.site, slug)
                time.sleep(LIVE_API_SLEEP)
            cache_path.write_text(json.dumps(live_unit_counts), encoding="utf-8")

    assemble(state, live, out_dir, live_unit_counts)

    if stop_reason == "interrupted":
        print("\nInterrupted -- the CSVs above cover everything scraped so far. Re-run to continue.")
    elif stop_reason:
        print(f"\n⚠️  Stopped early: {stop_reason}")

    print(
        "\nNext, in /admin/import:\n"
        "  1. Step 1: compounds_update.csv with 'Update existing compounds' TICKED\n"
        "  2. Step 2: units_update.csv with 'Replace existing units' TICKED\n"
        "  3. Step 1: compounds_new.csv (tick 'Update existing compounds' here too -- it makes a\n"
        "     re-upload harmless instead of creating duplicates)\n"
        "  4. Step 2: units_new.csv with 'Replace existing units' TICKED\n"
        "Read held_for_review.csv and changes_report.csv first. New compounds are imported with\n"
        "empty descriptions -- write them from compounds_new_staging.csv's about_text_raw column.\n"
        "excluded_units.csv lists every unit left out: Resale, Nawy Now, and any whose listing\n"
        "type nawy.com did not state. The unknown_units column in changes_report.csv counts the\n"
        "last group per compound -- a high number there is an extraction problem, not a sold-out\n"
        "compound."
    )


if __name__ == "__main__":
    main()
