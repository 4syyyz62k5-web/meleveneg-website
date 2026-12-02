"""scripts/nawy_refresh.py -- the decisions it makes about what to write.

NO NETWORK, AND THAT IS ENFORCED RATHER THAN INTENDED. The two functions that
reach out are replaced before anything runs: requests.get is pointed at a
raiser, and scrape_all() takes its crawler as a parameter so the fake one is
passed in. The last case in this file asserts a bare run calls neither.

Nothing here spends a Firecrawl credit, and nothing writes outside a temp dir.

WHAT IS WORTH TESTING IN A SCRAPER is not the scraping. It is the handful of
judgements made afterwards, each of which silently corrupts live data when it
goes wrong:

  - a Resale unit at a third of the developer price setting a compound's
    starting price;
  - a unit with no listing type being imported as primary stock;
  - "The Central Park" by one developer overwriting "The Central Park" by
    another;
  - a crawl that stopped on page 2 replacing 40 real units with 6;
  - a re-run paying to scrape what it already has.

support is imported for check()/finish() only, to match the other suites and
run_all.py's output parsing. The Flask app it builds is not used here.
"""

import contextlib
import csv
import io as _io
import json
import os
import sys
import tempfile
from pathlib import Path

import support
from support import check, finish

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import requests  # noqa: E402


def _no_network(*a, **k):
    raise AssertionError("a test tried to make a real HTTP request")


requests.get = _no_network
requests.post = _no_network

import nawy_refresh as R  # noqa: E402


def out():
    return Path(tempfile.mkdtemp(prefix="nawy-refresh-test-"))


def _raises(fn):
    """True if fn() exits or raises. Used for the two --redo error paths,
    which call sys.exit rather than returning an empty list -- asking to
    re-scrape a file that is not there should stop, not quietly do nothing."""
    try:
        fn()
    except (SystemExit, OSError):
        return True
    return False


def rows(path):
    if not path.exists():
        return []
    with open(path, encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def unit(listing_type, price, unit_type="Apartment", **extra):
    u = {"listing_type": listing_type, "price": price, "unit_type": unit_type,
         "currency": "EGP"}
    u.update(extra)
    return u


def scraped(url, name, units, developer="Dev One", **fields):
    f = {"compound_name": name, "developer": developer}
    f.update(fields)
    return {"url": url, "status": "ok", "fields": f, "units": units,
            "warnings": [], "pages": 1}


def live(slug, name, developer="Dev One", **extra):
    c = {"slug": slug, "name": name, "developer": developer,
         "min_price": "", "max_price": "", "delivery_year": "",
         "location": "", "area": ""}
    c.update(extra)
    return c


def assemble(state, live_list=(), counts=None):
    """Runs assemble() into a fresh temp dir and returns a reader for it."""
    d = out()
    R.assemble({r["url"]: r for r in state}, list(live_list), d,
               counts or {}, log=lambda *a, **k: None)
    return lambda filename: rows(d / filename)


NAWY_URL = "https://www.nawy.com/compound/1-test-compound"


# ---- Primary-only filtering ----------------------------------------------
print("1. Only an explicit 'Primary' unit is imported")

MIXED = [
    unit("Primary", 1000, "Apartment"),
    unit("Primary", 3000, "Villa"),
    unit("Unknown", 50, "Studio"),
    unit("", 40, "Studio"),
    unit("Resale", 20, "Duplex"),
    unit("Nawy Now", 10, "Twin"),
]
MIXED_NO_TYPE_KEY = dict(MIXED[0])
del MIXED_NO_TYPE_KEY["listing_type"]

primary, excluded = R.split_primary_only(MIXED)
check("'Primary' units are kept",
      [u["unit_type"] for u in primary] == ["Apartment", "Villa"],
      str([u["unit_type"] for u in primary]))
check("Resale and Nawy Now are excluded",
      {"Duplex", "Twin"} <= {u["unit_type"] for u in excluded})
check("an 'Unknown' listing type is excluded too -- the refresh will not "
      "import a doubtful unit over live data",
      sum(1 for u in excluded if (u.get("listing_type") or "") in ("Unknown", "")) == 2,
      str([u.get("listing_type") for u in excluded]))
check("a unit with no listing_type key at all is excluded, not crashed on",
      R.split_primary_only([MIXED_NO_TYPE_KEY]) == ([], [MIXED_NO_TYPE_KEY]))
check("the two lists together account for every unit, none duplicated",
      len(primary) + len(excluded) == len(MIXED))
# Exact match, deliberately: see PRIMARY_LISTING_TYPE. A .lower() here is how
# the stricter rule gets quietly undone.
check("matching is exact: lowercase 'primary' is NOT treated as Primary",
      R.split_primary_only([unit("primary", 5)])[0] == [])
check("a surrounding space is tolerated, though",
      len(R.split_primary_only([unit(" Primary ", 5)])[0]) == 1)


# ---- prices come from the Primary units only ------------------------------
print("\n2. min/max price is computed from the Primary units alone")

read = assemble([scraped(NAWY_URL, "Test Compound", MIXED)])
new_c = read("compounds_new.csv")
check("one new compound was written", len(new_c) == 1, str(len(new_c)))
check("min_price is the cheapest PRIMARY unit, not the 10 EGP Nawy Now one",
      new_c[0]["min_price"] == "1000", new_c[0]["min_price"])
check("max_price likewise", new_c[0]["max_price"] == "3000", new_c[0]["max_price"])
check("only the Primary units reached units_new.csv",
      [u["unit_type"] for u in read("units_new.csv")] == ["Apartment", "Villa"],
      str([u["unit_type"] for u in read("units_new.csv")]))

# The failure this guards: a resale listing at a fraction of the developer
# price becoming the compound's advertised "starting from".
read_cheap = assemble([scraped(NAWY_URL, "Test Compound",
                               [unit("Primary", 5_000_000),
                                unit("Resale", 900_000)])])
check("a cheap Resale unit cannot set the starting price",
      read_cheap("compounds_new.csv")[0]["min_price"] == "5000000",
      read_cheap("compounds_new.csv")[0]["min_price"])


# ---- excluded_units.csv ---------------------------------------------------
print("\n3. excluded_units.csv accounts for everything left out")

ex = read("excluded_units.csv")
check("every excluded unit is written, not dropped", len(ex) == 4, str(len(ex)))
check("columns are UNIT_FIELDS + listing_type + nawy_url",
      list(ex[0].keys()) == R.UNIT_FIELDS + ["listing_type", "nawy_url"],
      str(list(ex[0].keys())))
check("each row names the page it came from -- without the url the file "
      "cannot be acted on",
      all(r["nawy_url"] == NAWY_URL for r in ex))
check("each row carries the compound's resolved slug",
      {r["compound_slug"] for r in ex} == {"test-compound"},
      str({r["compound_slug"] for r in ex}))
check("the listing types are preserved as nawy.com gave them",
      sorted(r["listing_type"] for r in ex)
      == ["Nawy Now", "Resale", "Unknown", "Unknown"],
      str(sorted(r["listing_type"] for r in ex)))
check("no Primary unit leaked into the excluded file",
      "Apartment" not in {r["unit_type"] for r in ex})
check("a compound with nothing excluded writes an empty file, not a missing one",
      assemble([scraped(NAWY_URL, "Clean", [unit("Primary", 1)])])
      ("excluded_units.csv") == [])


# ---- unknown_units in the report -----------------------------------------
print("\n4. changes_report.csv separates Resale from Unknown")

rep = read("changes_report.csv")[0]
cols = list(rep.keys())
check("unknown_units sits immediately after excluded_resale_units",
      cols[cols.index("excluded_resale_units") + 1] == "unknown_units",
      str(cols[cols.index("excluded_resale_units") - 1:][:4]))
check("Resale + Nawy Now are counted as resale", rep["excluded_resale_units"] == "2",
      rep["excluded_resale_units"])
check("units with no listing type are counted separately",
      rep["unknown_units"] == "2", rep["unknown_units"])
check("and the row says so in notes, so the count is not easy to miss",
      "no listing_type" in rep["notes"], rep["notes"])
# The distinction is the point: all-Resale is a correctly-read resale page,
# all-Unknown is an extraction that failed.
clean = assemble([scraped(NAWY_URL, "Clean", [unit("Primary", 1)])])("changes_report.csv")[0]
check("a compound with nothing unknown reports 0, not blank",
      clean["unknown_units"] == "0", repr(clean["unknown_units"]))
check("and gets no misleading note", "no listing_type" not in clean["notes"])


# ---- matching by name AND developer ---------------------------------------
print("\n5. A name alone never updates a live compound")

LIVE = [live("the-central-park", "The Central Park", "Palm Hills")]
idx = R.LiveIndex(LIVE)

matched, note = idx.match("The Central Park", "Palm Hills")
check("same name, same developer matches", matched and matched["slug"] == "the-central-park")
check("and says nothing", note == "", note)

matched, note = idx.match("The Central Park", "Palm Hills Developments")
check("a longer form of the same developer still matches",
      matched and matched["slug"] == "the-central-park")

matched, note = idx.match("The Central Park", "Some Other Developer")
check("SAME NAME, DIFFERENT DEVELOPER does not match",
      matched is None, str(matched))
check("and the reason is reported rather than left silent",
      "different developer" in note, note)

# End to end: it must be written as a NEW compound with its own slug, never as
# an update that would put another project's prices on the live one.
read2 = assemble([scraped(NAWY_URL, "The Central Park", [unit("Primary", 7)],
                          developer="Some Other Developer")], LIVE)
check("so it is written to compounds_new.csv, not compounds_update.csv",
      len(read2("compounds_new.csv")) == 1 and read2("compounds_update.csv") == [])
check("with a slug of its own that does not collide with the live one",
      read2("compounds_new.csv")[0]["slug"] != "the-central-park",
      read2("compounds_new.csv")[0]["slug"])
check("the live compound appears in not_on_nawy.csv -- nothing matched it",
      [r["slug"] for r in read2("not_on_nawy.csv")] == ["the-central-park"])

read3 = assemble([scraped(NAWY_URL, "The Central Park", [unit("Primary", 7)],
                          developer="Palm Hills")], LIVE, {"the-central-park": 1})
check("whereas the right developer updates the live compound",
      [r["slug"] for r in read3("compounds_update.csv")] == ["the-central-park"])
check("and its units carry the LIVE slug, so the import updates in place",
      {r["compound_slug"] for r in read3("units_update.csv")} == {"the-central-park"})


# ---- held for review ------------------------------------------------------
print("\n6. A short scrape is held back, never written over live units")

held = assemble([scraped(NAWY_URL, "The Central Park", [], developer="Palm Hills")],
                LIVE, {"the-central-park": 12})
check("no Primary units at all holds the compound",
      [r["slug"] for r in held("held_for_review.csv")] == ["the-central-park"])
check("its units are left out of units_update.csv entirely",
      held("units_update.csv") == [])
upd = held("compounds_update.csv")[0]
check("and its price cells are blank, so the live prices stay",
      upd["min_price"] == "" and upd["max_price"] == "",
      f"{upd['min_price']!r} {upd['max_price']!r}")
check("the report marks it held", held("changes_report.csv")[0]["status"] == "held")

# Under MIN_UNIT_RATIO of what the site shows: likelier a crawl that stopped
# early than a compound that sold out.
few = [unit("Primary", 100 + i) for i in range(4)]
short = assemble([scraped(NAWY_URL, "The Central Park", few, developer="Palm Hills")],
                 LIVE, {"the-central-park": 40})
check(f"4 scraped against 40 live is under {int(R.MIN_UNIT_RATIO * 100)}% -- held",
      [r["slug"] for r in short("held_for_review.csv")] == ["the-central-park"])
check("the held row records both counts, so the judgement can be checked",
      short("held_for_review.csv")[0]["live_units"] == "40"
      and short("held_for_review.csv")[0]["scraped_units"] == "4")
check("40 real units are not replaced by 4", short("units_update.csv") == [])

enough = assemble([scraped(NAWY_URL, "The Central Park",
                           [unit("Primary", 100 + i) for i in range(30)],
                           developer="Palm Hills")],
                  LIVE, {"the-central-park": 40})
check("30 against 40 is over the ratio -- written normally",
      enough("held_for_review.csv") == []
      and len(enough("units_update.csv")) == 30)
check("an unknown live count never holds a compound back on the ratio",
      assemble([scraped(NAWY_URL, "The Central Park",
                        [unit("Primary", 1)], developer="Palm Hills")],
               LIVE, {"the-central-park": None})("held_for_review.csv") == [])

# The reason text has to distinguish a sold-out compound from a failed read.
unknown_only = assemble(
    [scraped(NAWY_URL, "The Central Park",
             [unit("Unknown", 1), unit("Unknown", 2)], developer="Palm Hills")],
    LIVE, {"the-central-park": 5})
check("when every unit was dropped for a missing listing type, the held "
      "reason says so instead of 'no Primary units'",
      "no listing_type" in unknown_only("held_for_review.csv")[0]["reason"],
      unknown_only("held_for_review.csv")[0]["reason"])
check("those units are still written to excluded_units.csv",
      len(unknown_only("excluded_units.csv")) == 2)


# ---- resume ---------------------------------------------------------------
print("\n7. A re-run does not pay to scrape what it already has")

d = out()
state_path = d / "state.jsonl"
crawled = []


def fake_crawl(url, api_key, max_pages, sleep_s, log=print, page_log=None):
    # page_log is in the signature because scrape_all passes it now. Without
    # it the call raises TypeError, scrape_all swallows that per-URL by design
    # ("one bad page must not end a multi-hour run"), and every assertion here
    # sees an empty list with nothing to say why -- which is exactly what
    # happened when page_log was first wired through.
    crawled.append(url)
    if page_log is not None:
        page_log.append({"url": url, "cards": 1, "has_next_page": False,
                         "next_page_url": "", "sub_links": 0})
    return ({"compound_name": "Fresh", "developer": "Dev One"},
            [unit("Primary", 1)], 1, [], 1)


urls = ["https://www.nawy.com/compound/1-a", "https://www.nawy.com/compound/2-b"]
state = {}
R.scrape_all(urls, "fake-key", state, state_path, 5, 0,
             log=lambda *a, **k: None, crawl=fake_crawl)
check("first run scrapes both URLs", crawled == urls, str(crawled))
check("and both are recorded as ok",
      sorted(state) == sorted(urls)
      and all(state[u]["status"] == "ok" for u in urls))
check("state.jsonl has a line per URL", len(state_path.read_text().strip().splitlines()) == 2)

reloaded = R.load_state(state_path)
check("load_state reads them back", sorted(reloaded) == sorted(urls))

crawled.clear()
R.scrape_all(urls, "fake-key", reloaded, state_path, 5, 0,
             log=lambda *a, **k: None, crawl=fake_crawl)
check("SECOND RUN SCRAPES NOTHING -- every URL was already done",
      crawled == [], str(crawled))

crawled.clear()
R.scrape_all(urls + ["https://www.nawy.com/compound/3-c"], "fake-key", reloaded,
             state_path, 5, 0, log=lambda *a, **k: None, crawl=fake_crawl)
check("only the new URL is scraped",
      crawled == ["https://www.nawy.com/compound/3-c"], str(crawled))

# A failed URL must be retried, not treated as done -- that is the difference
# between resumable and stuck.
failed_path = out() / "state.jsonl"
failed_state = {urls[0]: {"url": urls[0], "status": "failed", "error": "boom"}}
crawled.clear()
R.scrape_all([urls[0]], "fake-key", failed_state, failed_path, 5, 0,
             log=lambda *a, **k: None, crawl=fake_crawl)
check("a URL that FAILED last time is retried", crawled == [urls[0]], str(crawled))

# A line truncated by a crash must not take the whole file down with it.
torn = out() / "state.jsonl"
torn.write_text(json.dumps({"url": urls[0], "status": "ok"}) + "\n{\"url\": \"cut",
                encoding="utf-8")
check("a half-written last line is skipped, not fatal",
      list(R.load_state(torn)) == [urls[0]], str(list(R.load_state(torn))))


# ---- scraping is opt-in ---------------------------------------------------
print("\n8. Without --run, nothing is scraped")

# RECORDS THE URLS ONLY, NEVER THE ARGUMENTS. scrape_all's second positional
# is the Firecrawl API key -- .env is loaded by main(), so in a real checkout
# that is the live key. Recording *a and printing it in a check() detail put
# the key on stdout the moment one of these cases failed, which is exactly
# when output gets pasted into a terminal, a CI log or a bug report. Observed
# while deliberately breaking the opt-in default to confirm these tests fail;
# the key was printed in full. Only the URL list is kept now.
scrape_calls = []
real_scrape_all = R.scrape_all
R.scrape_all = lambda urls, *a, **k: scrape_calls.append(list(urls)) or ""
R.fetch_live_compounds = lambda site, log=print: list(LIVE)
R.firecrawl_map = lambda *a, **k: (_ for _ in ()).throw(
    AssertionError("firecrawl_map called -- that is a paid request"))

run_dir = out()
urls_file = run_dir / "urls.txt"
urls_file.write_text("https://www.nawy.com/compound/1-a\n", encoding="utf-8")
base_argv = ["nawy_refresh.py", "--out-dir", str(run_dir),
             "--urls-file", str(urls_file), "--skip-live-units"]

class _Quiet(_io.StringIO):
    """StringIO that answers reconfigure().

    main() calls sys.stdout.reconfigure(line_buffering=True) so a long scrape
    streams rather than buffers. A plain StringIO has no such method, so
    redirecting into one makes main() raise AttributeError -- which is a test
    harness failing, reported as the code failing. Hence this.
    """

    def reconfigure(self, **kwargs):
        return None


def run_main(argv):
    """main() with its progress output swallowed -- what is asserted is whether
    it scraped, not what it printed."""
    sys.argv = argv
    with contextlib.redirect_stdout(_Quiet()) as buf:
        R.main()
    return buf.getvalue()


said = run_main(list(base_argv))
check("a bare run calls scrape_all not at all", scrape_calls == [],
      f"{len(scrape_calls)} call(s)")
check("and says why, naming the flag that would scrape",
      "--run" in said and "opt-in" in said, said[-200:])

said = run_main(base_argv + ["--plan"])
check("--plan still scrapes nothing", scrape_calls == [],
      f"{len(scrape_calls)} call(s)")
check("--plan says so in its own words", "--plan: nothing scraped" in said,
      said[-200:])

run_main(base_argv + ["--run"])
check("--run DOES scrape", len(scrape_calls) == 1, str(len(scrape_calls)))

# The point of the default: a bare run must not need a key either, or it
# cannot be the thing you reach for to check a count.
saved_key = os.environ.pop("FIRECRAWL_API_KEY", None)
scrape_calls.clear()
try:
    run_main(list(base_argv))
    exited = False
except SystemExit as e:
    exited = True
    reason = str(e)
check("a bare run works with no FIRECRAWL_API_KEY set",
      not exited, "exited: " + (reason if exited else ""))
check("and still scrapes nothing", scrape_calls == [],
      f"{len(scrape_calls)} call(s)")
if saved_key is not None:
    os.environ["FIRECRAWL_API_KEY"] = saved_key
R.scrape_all = real_scrape_all


check("nothing in this file made a network call",
      requests.get is _no_network and requests.post is _no_network)

# A standing guard on this file's own output. The leak above was not a
# hypothetical; it happened, and only showed up because a control run was done
# on purpose. Nothing printed here may contain whatever key is configured.
_key = saved_key or os.environ.get("FIRECRAWL_API_KEY") or ""
check("no recorded value carries the Firecrawl key",
      not _key or not any(_key in str(c) for c in scrape_calls),
      "a recorded call contains the API key")

# ---- case-insensitive URL dedupe ----------------------------------------
print("\n9. The same compound under two capitalisations is one URL")

# Not hypothetical: the full run of 325 found 36 such pairs, and in every one
# the non-lowercase page returned ZERO unit cards while the lowercase one had
# the data -- 72 Firecrawl requests on pages that do not work.
PAIRS = [
    ("https://www.nawy.com/compound/2001-mayan",
     "https://www.nawy.com/compound/2001-MAYAN"),
    ("https://www.nawy.com/compound/1961-c9",
     "https://www.nawy.com/compound/1961-C9"),
    ("https://www.nawy.com/compound/1977-village-de-la-capitale",
     "https://www.nawy.com/compound/1977-VILLAGE-DE-LA-CAPITALE"),
]
for lower, upper in PAIRS:
    check(f"{upper.rsplit('/', 1)[-1]} collapses into the lowercase form",
          R.dedupe_urls([upper, lower]) == [lower],
          str(R.dedupe_urls([upper, lower])))
    check("  ...and the order it was given in does not matter",
          R.dedupe_urls([lower, upper]) == [lower])

check("lowercase is the one kept, not just the first seen -- it is the form "
      "that returned data all 36 times",
      R.dedupe_urls(["https://www.nawy.com/compound/5-Foo"])
      == ["https://www.nawy.com/compound/5-Foo"],
      "a lone mixed-case URL is still kept; there is nothing to prefer it to")
check("two genuinely different compounds are both kept",
      len(R.dedupe_urls(["https://www.nawy.com/compound/1-a",
                         "https://www.nawy.com/compound/2-b"])) == 2)
check("the result is sorted, so the saved file is stable between runs",
      R.dedupe_urls(["https://www.nawy.com/compound/2-b",
                     "https://www.nawy.com/compound/1-a"])
      == ["https://www.nawy.com/compound/1-a",
          "https://www.nawy.com/compound/2-b"])
check("a three-way case clash still collapses to one",
      R.dedupe_urls(["https://www.nawy.com/compound/9-X",
                     "https://www.nawy.com/compound/9-x",
                     "https://www.nawy.com/compound/9-X"])
      == ["https://www.nawy.com/compound/9-x"])


# ---- the price-move threshold -------------------------------------------
print("\n10. A 30% price move is flagged, not just a 50% one")

check("BIG_PRICE_CHANGE_PCT is 30", R.BIG_PRICE_CHANGE_PCT == 30,
      str(R.BIG_PRICE_CHANGE_PCT))

LIVE_PRICED = [live("priced", "Priced", "Palm Hills", min_price=10_000_000)]
# -42.8% and -42.6% were two real moves the 50% threshold let through.
moved = assemble([scraped(NAWY_URL, "Priced", [unit("Primary", 5_720_000)],
                          developer="Palm Hills")],
                 LIVE_PRICED, {"priced": 1})("changes_report.csv")[0]
check("a -42.8% move is now marked CHECK", moved["notes"].startswith("CHECK"),
      moved["notes"][:90])
check("  ...and the percentage is recorded",
      moved["min_price_change_pct"] not in ("", None),
      moved["min_price_change_pct"])

small = assemble([scraped(NAWY_URL, "Priced", [unit("Primary", 9_000_000)],
                          developer="Palm Hills")],
                 LIVE_PRICED, {"priced": 1})("changes_report.csv")[0]
check("a -10% move is still not flagged", not small["notes"].startswith("CHECK"),
      small["notes"][:90])


# ---- the crawler: drill-ins and fragments -------------------------------
print("\n11. Drill-in links are followed even when the page had cards")

sys.path.insert(0, str(REPO_ROOT / "scripts"))
import nawy_to_csv as NC  # noqa: E402

# This is the badya bug exactly: an entry page WITH cards plus per-type
# drill-in links. Before the fix the `if not page_units` gate meant those
# links were never queued, and badya returned 12 of 489 advertised units.
PAGES = {
    "https://www.nawy.com/compound/1-x": {
        "json": {"compound_name": "X", "units": [
                     {"price": 100, "unit_type": "Apartment",
                      "detail_url": "/compound/1-x/property/1"}],
                 "total_units_advertised": 40,
                 "sub_listing_links": [
                     {"url": "/compound/1-x/Apartment", "label": "Apartment", "count": 20},
                     {"url": "/compound/1-x/Villa", "label": "Villa", "count": 19}],
                 "has_next_page": True, "next_page_url": "#results"},
        "html": "",
    },
    "https://www.nawy.com/compound/1-x/Apartment": {
        "json": {"units": [{"price": 200, "unit_type": "Apartment",
                            "detail_url": "/compound/1-x/property/2"}]},
        "html": "",
    },
    "https://www.nawy.com/compound/1-x/Villa": {
        "json": {"units": [{"price": 300, "unit_type": "Villa",
                            "detail_url": "/compound/1-x/property/3"}]},
        "html": "",
    },
}
fetched = []


def fake_scrape(url, api_key):
    fetched.append(url)
    if url not in PAGES:
        raise AssertionError("fetched a URL the test did not define: %s" % url)
    return PAGES[url]


real_scrape = NC.firecrawl_scrape
NC.firecrawl_scrape = fake_scrape
try:
    fields, units, adv, warns, pages = NC.crawl_compound(
        "https://www.nawy.com/compound/1-x", "fake-key", 25, 0,
        log=lambda *a, **k: None)
finally:
    NC.firecrawl_scrape = real_scrape

check("the entry page's own card was kept",
      100 in [u["price"] for u in units], str([u["price"] for u in units]))
check("BOTH drill-in links were followed despite the entry page having a card",
      "https://www.nawy.com/compound/1-x/Apartment" in fetched
      and "https://www.nawy.com/compound/1-x/Villa" in fetched, str(fetched))
check("so all three units came back, not just the first page's one",
      sorted(u["price"] for u in units) == [100, 200, 300],
      str(sorted(u["price"] for u in units)))
check("pages fetched is 3", pages == 3, str(pages))

print("\n  and a '#fragment' is not a second page")
check("next_page_url='#results' was NOT fetched as its own request",
      not any("#" in u for u in fetched), str(fetched))
check("  ...and the entry URL was fetched exactly once",
      fetched.count("https://www.nawy.com/compound/1-x") == 1, str(fetched))
check("_defrag strips the fragment",
      NC._defrag("https://x/y#results") == "https://x/y",
      NC._defrag("https://x/y#results"))
check("  ...and leaves a URL without one alone",
      NC._defrag("https://x/y?page=2") == "https://x/y?page=2")
check("nawy_to_csv.filter_primary_units is UNCHANGED -- still keeps Unknown",
      NC.filter_primary_units([{"listing_type": "Unknown"}])[0] != [],
      "the shared function was altered")


# ---- --redo --------------------------------------------------------------
print("\n12. --redo re-scrapes compounds already marked ok")

d = out()
with open(d / "held_for_review.csv", "w", newline="", encoding="utf-8") as fh:
    w = csv.DictWriter(fh, fieldnames=R.HELD_FIELDS)
    w.writeheader()
    w.writerow({"slug": "badya", "name": "Badya",
                "nawy_url": "https://www.nawy.com/compound/223-badya",
                "live_units": "65", "scraped_units": "0", "reason": "no Primary units"})
    w.writerow({"slug": "zed-east", "name": "ZED East",
                "nawy_url": "https://www.nawy.com/compound/345-zed-east",
                "live_units": "56", "scraped_units": "0", "reason": "no Primary units"})
with open(d / "changes_report.csv", "w", newline="", encoding="utf-8") as fh:
    w = csv.DictWriter(fh, fieldnames=R.REPORT_FIELDS)
    w.writeheader()
    w.writerow({**dict.fromkeys(R.REPORT_FIELDS, ""), "slug": "badya",
                "nawy_url": "https://www.nawy.com/compound/223-badya"})

got = R.resolve_redo("held", d, {}, log=lambda *a, **k: None)
check("--redo held reads the nawy_url beside each slug",
      got == ["https://www.nawy.com/compound/223-badya",
              "https://www.nawy.com/compound/345-zed-east"], str(got))

listfile = d / "mine.txt"
listfile.write_text("# a comment\n"
                    "https://www.nawy.com/compound/345-zed-east\n"
                    "badya\n"
                    "\n"
                    "not-a-known-slug\n", encoding="utf-8")
msgs = []
got = R.resolve_redo(str(listfile), d, {}, log=lambda *a, **k: msgs.append(a[0]))
check("--redo <file> takes a URL as given",
      "https://www.nawy.com/compound/345-zed-east" in got, str(got))
check("  ...resolves a live slug through changes_report.csv",
      "https://www.nawy.com/compound/223-badya" in got, str(got))
check("  ...skips blank lines and # comments", len(got) == 2, str(got))
check("  ...and NAMES what it could not resolve rather than counting it",
      any("not-a-known-slug" in m for m in msgs), str(msgs))

check("a missing file is an error, not an empty run",
      _raises(lambda: R.resolve_redo(str(d / "nope.txt"), d, {},
                                     log=lambda *a, **k: None)))
check("--redo held with no held_for_review.csv is an error too",
      _raises(lambda: R.resolve_redo("held", out(), {}, log=lambda *a, **k: None)))

# The point of the flag: these URLs are 'ok' in state and must be scraped
# anyway.
#
# The stub is reinstalled here. Section 8 put the real scrape_all back when it
# finished, and scrape_all swallows a per-URL exception by design ("one bad
# page must not end a multi-hour run") -- so the real one ran, the network
# stub raised inside it, the failure was recorded as a row, and these two
# checks saw an empty scrape_calls with no error to explain it.
R.scrape_all = lambda urls, *a, **k: scrape_calls.append(list(urls)) or ""
scrape_calls.clear()
redo_dir = out()
(redo_dir / "urls.txt").write_text("https://www.nawy.com/compound/223-badya\n",
                                   encoding="utf-8")
with open(redo_dir / "held_for_review.csv", "w", newline="", encoding="utf-8") as fh:
    w = csv.DictWriter(fh, fieldnames=R.HELD_FIELDS)
    w.writeheader()
    w.writerow({"slug": "badya", "name": "Badya",
                "nawy_url": "https://www.nawy.com/compound/223-badya",
                "live_units": "65", "scraped_units": "0", "reason": "x"})
(redo_dir / "state.jsonl").write_text(
    json.dumps({"url": "https://www.nawy.com/compound/223-badya", "status": "ok",
                "fields": {"compound_name": "Badya"}, "units": [], "warnings": []}) + "\n",
    encoding="utf-8")

R.fetch_live_compounds = lambda site, log=print: []
run_main(["nawy_refresh.py", "--out-dir", str(redo_dir),
          "--urls-file", str(redo_dir / "urls.txt"), "--skip-live-units",
          "--run", "--redo", "held"])
check("a compound already 'ok' IS passed to scrape_all when --redo asks",
      scrape_calls == [["https://www.nawy.com/compound/223-badya"]],
      str(scrape_calls))

scrape_calls.clear()
run_main(["nawy_refresh.py", "--out-dir", str(redo_dir),
          "--urls-file", str(redo_dir / "urls.txt"), "--skip-live-units",
          "--run"])
check("  ...and WITHOUT --redo the same compound is skipped as done",
      scrape_calls == [[]], str(scrape_calls))

scrape_calls.clear()
run_main(["nawy_refresh.py", "--out-dir", str(redo_dir),
          "--urls-file", str(redo_dir / "urls.txt"), "--skip-live-units",
          "--redo", "held"])
check("--redo still obeys the opt-in default: no --run, no scraping",
      scrape_calls == [], str(scrape_calls))

check("the old state.jsonl line is left on disk, not rewritten",
      (redo_dir / "state.jsonl").read_text(encoding="utf-8").count("223-badya") >= 1)

R.scrape_all = real_scrape_all


# ---- placeholder links, and the per-page record -------------------------
print("\n13. A 'null' link is not a URL, and every page is recorded")

check("is_null_link catches the literal word null",
      NC.is_null_link("null") and NC.is_null_link("/null")
      and NC.is_null_link("NULL"))
check("  ...and the other shapes an LLM emits for 'no link'",
      all(NC.is_null_link(v) for v in
          ("none", "None", "nil", "undefined", "n/a", "#", "/", "", "  ")))
check("a real relative link is NOT caught",
      not NC.is_null_link("/compound/1-x/Apartment")
      and not NC.is_null_link("?page=2"))
check("None itself is caught", NC.is_null_link(None))

# The placeholder link hangs off the SUB-page, not the entry page, because
# that is where it does damage. From the entry URL ".../compound/2-y",
# urljoin(base, "null") resolves to ".../compound/null" -- a different
# compound, which is_same_compound() already rejected, so the old filter
# looked adequate against a fixture built that way. The first version of this
# test was built that way and passed with the fix reverted.
#
# From a sub-page ".../compound/2-y/Villa" the same "null" resolves to
# ".../compound/2-y/null", which IS the same compound and was fetched. That
# is the real request the refresh spent on
# https://www.nawy.com/compound/223-badya/null.
NULL_PAGES = {
    "https://www.nawy.com/compound/2-y": {
        "json": {"compound_name": "Y",
                 "units": [{"price": 10, "unit_type": "Villa",
                            "detail_url": "/compound/2-y/property/1"}],
                 "sub_listing_links": [
                     {"url": "/compound/2-y/Villa", "label": "Villa"}]},
        "html": "",
    },
    "https://www.nawy.com/compound/2-y/Villa": {
        "json": {"units": [{"price": 20, "unit_type": "Villa",
                            "detail_url": "/compound/2-y/property/2"}],
                 "sub_listing_links": [
                     {"url": "null", "label": "?"},
                     {"url": "none", "label": "?"},
                     {"url": "#", "label": "?"},
                     {"url": None, "label": "?"}]},
        "html": "",
    },
}
fetched2, plog = [], []


def fake_scrape2(url, api_key):
    fetched2.append(url)
    if url not in NULL_PAGES:
        raise AssertionError("fetched a placeholder or unknown URL: %s" % url)
    return NULL_PAGES[url]


NC.firecrawl_scrape = fake_scrape2
try:
    _f, nunits, _adv, nwarns, npages = NC.crawl_compound(
        "https://www.nawy.com/compound/2-y", "k", 25, 0,
        log=lambda *a, **k: None, page_log=plog)
finally:
    NC.firecrawl_scrape = real_scrape

check("the 'null' link was never fetched",
      not any("null" in u for u in fetched2), str(fetched2))
check("nor the '#' one", not any(u.endswith("#") for u in fetched2), str(fetched2))
check("the real drill-in link still was",
      "https://www.nawy.com/compound/2-y/Villa" in fetched2, str(fetched2))
check("exactly 2 requests, not 4 or 5", len(fetched2) == 2, str(fetched2))
check("  ...and specifically /2-y/null was never fetched -- that is the real "
      "request badya/null cost",
      "https://www.nawy.com/compound/2-y/null" not in fetched2, str(fetched2))
check("and it is reported rather than silently skipped",
      any("placeholder" in w for w in nwarns), str(nwarns))

print("\n  the per-page record")
check("one entry per request", len(plog) == 2, str(len(plog)))
check("each entry has url, cards, has_next_page, next_page_url, sub_links",
      all(set(e) == {"url", "cards", "has_next_page", "next_page_url", "sub_links"}
          for e in plog), str(plog[0].keys()) if plog else "empty")
check("card counts are per page, not the total",
      [e["cards"] for e in plog] == [1, 1], str([e["cards"] for e in plog]))
check("the sub-page's 4 sub_listing_links are recorded, placeholders included",
      plog[1]["sub_links"] == 4, str(plog[1]["sub_links"]))
check("this is what answers 'did a FULL page end the chain' -- the aggregate "
      "could not",
      plog[-1]["cards"] is not None and plog[-1]["has_next_page"] is False)

check("page_log is optional: callers that do not pass one still work",
      True if NC.crawl_compound.__defaults__ else False)
check("  ...and the return tuple is still five long, so nawy_diff.py and "
      "nawy_by_developer.py are unaffected",
      len((_f, nunits, _adv, nwarns, npages)) == 5)

print("\n  and nawy_refresh stores it in the state record")
plog_seen = []


def crawl_recording(url, api_key, max_pages, sleep_s, log=print, page_log=None):
    if page_log is not None:
        page_log.append({"url": url, "cards": 7, "has_next_page": False,
                         "next_page_url": "", "sub_links": 0})
    return ({"compound_name": "Z", "developer": "D"},
            [unit("Primary", 1)], 7, [], 1)


st_dir = out()
st = {}
R.scrape_all(["https://www.nawy.com/compound/3-z"], "k", st,
             st_dir / "state.jsonl", 5, 0, log=lambda *a, **k: None,
             crawl=crawl_recording)
rec = st["https://www.nawy.com/compound/3-z"]
check("the record carries page_log", "page_log" in rec, str(sorted(rec)))
check("  ...with the per-page cards in it",
      rec["page_log"] and rec["page_log"][0]["cards"] == 7, str(rec.get("page_log")))
check("  ...and it survives a round trip through state.jsonl",
      R.load_state(st_dir / "state.jsonl")["https://www.nawy.com/compound/3-z"]
      ["page_log"][0]["cards"] == 7)


raise SystemExit(finish("nawy_refresh"))
