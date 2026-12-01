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


def fake_crawl(url, api_key, max_pages, sleep_s, log=print):
    crawled.append(url)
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

raise SystemExit(finish("nawy_refresh"))
