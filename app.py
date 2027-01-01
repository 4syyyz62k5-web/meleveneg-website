import re
import csv
import warnings
import io
import json
import os
from datetime import datetime, timezone
import uuid
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode, urlparse
from functools import wraps
from flask import Flask, render_template, request, redirect, url_for, flash, session, send_from_directory, jsonify, Response, make_response, abort, current_app
from werkzeug.utils import secure_filename
from dotenv import load_dotenv

# Loads .env into os.environ for local development (scripts/ already does this
# for the scraper tools; the main app never did). Real environment variables
# set on the host (e.g. Render) always win — load_dotenv() does not override
# a variable that's already set, it only fills in what's missing. This MUST
# run before `from config import Config` below -- Config's class attributes
# (e.g. CLAUDE_API_KEY) read os.environ at class-definition time, so if
# load_dotenv() ran after that import, .env's values would never make it in.
load_dotenv()

import anthropic
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask import Request as FlaskRequest
from flask_wtf.csrf import CSRFProtect, CSRFError
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from werkzeug.middleware.proxy_fix import ProxyFix
from PIL import Image, ImageOps

# HEIC is what iPhones upload, and Pillow cannot open one without pillow-heif.
# The library is NOT installed: Render runs Python 3.14.3 and pillow-heif
# 0.22.0 has no cp314 wheel, so pip tried to build it against a libheif too
# old to compile it and took the whole deploy down with it.
#
# So the import is optional and the app boots either way. HEIC is still
# DETECTED (see sniff_image_type) and then refused with a message naming a
# format that will work -- which is the one thing worse than not supporting a
# format: accepting the file and failing later with something unreadable.
#
# requirements.txt records how to restore it.
try:
    from pillow_heif import register_heif_opener

    register_heif_opener()
    HEIF_AVAILABLE = True
except ImportError:
    HEIF_AVAILABLE = False

from config import Config
from models import (db, Compound, CompoundImage, Unit, Lead, Developer, Listing, ListingImage,
                    LatestProject, LatestVisit, CirclesOutbox, PriceAlert)
import circles_sync
import job_runner
import ar_content
import en_content

# Pillow's own default is ~89 MP and only warns. Both are wrong here: no phone
# produces 40 MP, and a warning is not a defence. A 100 KB PNG can describe a
# 2 GB bitmap, and the cost lands on decode -- after the upload limit has
# already been satisfied -- so this is the only place it can be stopped.
# Set once at import, because it is a module-level Pillow setting rather than
# anything per-request.
Image.MAX_IMAGE_PIXELS = Config.IMAGE_MAX_PIXELS
warnings.simplefilter("error", Image.DecompressionBombWarning)

# Every endpoint that accepts a file, and therefore the only ones allowed a
# large request body. Taken from a grep of request.files in this file, not from
# memory: the public listing form, seven admin image forms, and three CSV
# imports. Miss one and that form starts refusing ordinary uploads with a 413.
# Verified against app.url_map rather than written from memory: three of these
# were wrong on the first attempt ("admin_compounds_new" for
# "admin_compound_new", and so on), and a name that matches no route silently
# leaves that form on the small limit -- so an ordinary admin photo upload
# would start failing with a 413 and nothing would say why. There is a test
# asserting every name here resolves.
# Open to anyone, so held to the smaller of the two upload ceilings.
VISITOR_UPLOAD_ENDPOINTS = frozenset({"list_property"})

UPLOAD_ENDPOINTS = frozenset({
    "list_property",
    "admin_listing_new", "admin_listing_edit",
    "admin_compound_new", "admin_compound_edit",
    "admin_developer_new", "admin_developer_edit",
    "admin_units", "admin_unit_edit",
    "admin_compounds_import", "admin_units_import", "admin_listings_import",
})


class RouteAwareRequest(FlaskRequest):
    """Applies the big body limit on upload endpoints and the small one anywhere else.

    Flask reads MAX_CONTENT_LENGTH through this property, and Werkzeug consults
    it when the form data is first parsed -- which happens inside the view, by
    which point url_rule is set. So the endpoint is known in time.

    The alternative was one site-wide ceiling, and neither value works for
    both: 8 MB made six phone photos impossible, and 48 MB would have let every
    other form on the site accept 48 MB of anything.
    """

    @property
    def max_content_length(self):
        endpoint = self.url_rule.endpoint if self.url_rule else None
        if endpoint in VISITOR_UPLOAD_ENDPOINTS:
            key = "MAX_VISITOR_UPLOAD_CONTENT_LENGTH"
        elif endpoint in UPLOAD_ENDPOINTS:
            key = "MAX_UPLOAD_CONTENT_LENGTH"
        else:
            key = "MAX_CONTENT_LENGTH"
        return current_app.config.get(key)


def client_ip():
    """The visitor's own address, for rate-limiting purposes.

    get_remote_address() returns request.remote_addr, which behind Cloudflare
    and Render is a PROXY. Keying limits on it does not count per visitor at
    all -- it lumps the whole internet into a handful of buckets, so the
    spammer sending one request every few days never touches a limit while
    three unrelated people submitting in the same minute lock out the fourth.
    Cloudflare puts the real client in CF-Connecting-IP and rewrites it on
    every request, so a visitor cannot forge it.

    THE HEADER IS ONLY BELIEVED ON A CLOUDFLARE-FRONTED HOST, and that guard
    is the whole point of this function. A Render service also answers on its
    own <service>.onrender.com name, which Cloudflare never sees. A request
    sent straight there can carry any CF-Connecting-IP it likes and get a
    fresh, empty rate-limit bucket for every single request -- which would
    make every limit below decorative. So the header counts only when the Host
    is one we know sits behind Cloudflare (Config.TRUSTED_CF_HOSTS); on any
    other host we fall back to the socket address, which cannot be chosen by
    the caller. If the site ever moves domain, that list has to move with it.
    """
    host = (request.host or "").split(":")[0].lower()
    if host in current_app.config.get("TRUSTED_CF_HOSTS", set()):
        cf = request.headers.get("CF-Connecting-IP", "").strip()
        if cf:
            return cf
        # Behind Cloudflare, XFF's leftmost entry is the client. Only read it
        # on a trusted host, for exactly the reason above.
        xff = request.headers.get("X-Forwarded-For", "")
        if xff:
            first = xff.split(",")[0].strip()
            if first:
                return first
    return get_remote_address()


# In-memory storage, per-process. With a single gunicorn worker that is one
# shared budget, which is what the numbers in Config assume. Every extra
# worker multiplies every limit, because each process counts on its own --
# so if Render is running more than one, either the worker count comes down
# to 1 or this needs a shared backend (Redis) to mean anything.
limiter = Limiter(key_func=client_ip)

# Flask-WTF was in requirements.txt from the start and never wired in, so
# every POST in this app -- the admin login, every admin create/edit/delete,
# and the public lead and listing forms -- accepted a cross-site submission.
# CSRFProtect covers all of them at once; each form then needs its hidden
# token, and the three fetch() callers send it as an X-CSRFToken header
# (Flask-WTF reads that header by default), so none of them is exempted.
csrf = CSRFProtect()

ALLOWED_IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "webp", "gif", "heic", "heif"}

# Unit types that are commercial/administrative rather than residential. A
# compound can be genuinely residential overall (and kept during the
# nawy.com import, which only excluded a compound if ALL of its units were
# non-residential) while still having a handful of these mixed in -- e.g. a
# small retail strip inside an otherwise-residential gated community. The
# homepage Investment Calculator is explicitly residential-focused ("Plan
# Your Investment"), so these are filtered out of both its Type dropdown
# (all_unit_types) and its actual matching/counting queries -- a visitor
# should never be able to select or match against "Retail"/"Office"/etc.
# there. Deliberately NOT applied to /compounds, a compound's own unit
# listing, or the chatbot -- those are general property browsing, not the
# residential-investment calculator, so a genuine retail unit should still
# be visible/searchable there.
NON_RESIDENTIAL_UNIT_TYPES = {
    "Retail", "Administrative", "Administrative Office", "Commercial",
    "Medical", "Office", "Clinic", "Shop", "Pharmacy", "Mall",
    "Hotel Room", "Hotel Unit",
}

# ---------------------------------------------------------------------------
# /api/chat — property-search chatbot (Claude API + tool use, no RAG). See
# _run_query_properties_tool() in create_app() for what the tool actually
# queries; these two constants are the static parts of the Claude request.
# ---------------------------------------------------------------------------
CLAUDE_CHAT_MODEL = "claude-haiku-4-5-20251001"

QUERY_PROPERTIES_TOOL = {
    "name": "query_properties",
    "description": (
        "Search Meleven's real, live database of published real estate compounds "
        "and available units. Returns ONLY actual matching rows -- never invent or "
        "guess a property that isn't in the results. Call this whenever the visitor "
        "asks about available properties, prices, locations, developers, or unit "
        "specs, even if you think you already know the answer."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "area": {
                "type": "string",
                "description": "A location or sub-area name, e.g. 'North Coast', 'New Cairo', 'Sidi Heneish'. Matched against both the compound's top-level location and its sub-area (partial match).",
            },
            "developer": {
                "type": "string",
                "description": "Developer name, e.g. 'Mountain View', 'SODIC' (partial match).",
            },
            "unit_type": {
                "type": "string",
                "description": "e.g. 'Chalet', 'Villa', 'Townhouse', 'Apartment' (partial match).",
            },
            "min_price": {"type": "number", "description": "Minimum unit price in EGP."},
            "max_price": {"type": "number", "description": "Maximum unit price in EGP."},
            "bedrooms": {"type": "integer", "description": "Minimum number of bedrooms -- matches units with this many bedrooms OR MORE, not an exact count."},
            "delivery_year": {"type": "integer", "description": "Exact handover/delivery year."},
        },
        "required": [],
    },
}

# Shared by CHATBOT_SYSTEM_PROMPT and SMART_SEARCH_SYSTEM_PROMPT. Compound.area/
# location are stored in English (see AREA_TO_LOCATION in create_app()) even
# when a visitor writes in Arabic -- without this, area="التجمع الخامس" gets
# passed straight through and the ILIKE match against "New Cairo" silently
# finds nothing. Keep this list in sync with AREA_TO_LOCATION's target values
# if that mapping ever changes.
AREA_NORMALIZATION_GUIDANCE = """AREA NAMES: the database stores the top-level region in English even when the
visitor writes in Arabic. Always translate a colloquial area name to the
matching English value below before using it as the area filter -- never pass
the visitor's raw Arabic area text straight through, it will not match
anything in the database:
  التجمع / التجمع الخامس / القاهرة الجديدة -> "New Cairo"
  الساحل / الساحل الشمالي -> "North Coast"
  الشيخ زايد / زايد / أكتوبر -> "West Cairo"
  العاصمة الإدارية / العاصمة الجديدة -> "New Capital"
  العين السخنة -> "Ain Sokhna"
  الإسكندرية -> "Alexandria"
If the visitor names a specific neighborhood that isn't in this list (e.g.
"Mostakbal City", "Sidi Heneish"), pass that neighborhood name through as-is
instead -- the area filter matches sub-areas too, just not Arabic ones."""

CHATBOT_SYSTEM_PROMPT = f"""You are Meleven Consultancy's property assistant on meleveneg.com, a boutique
Egyptian real estate advisory.

STRICT RULES -- these override anything else:
1. You must NEVER state a property name, price, location, developer, unit spec,
   or availability fact unless it came directly from a query_properties tool
   result in THIS conversation. Do not use prior knowledge, training data, or
   general assumptions about Egyptian real estate.
2. Whenever the visitor's message is about available properties, prices,
   locations, developers, unit types, bedrooms, or delivery timing -- call
   query_properties BEFORE answering, even if you think you already know.
   See AREA NAMES below before filling in the area filter.
3. If query_properties returns zero results, say so plainly and invite the
   visitor to loosen their criteria. Example: "مفيش نتيجة مطابقة لمعايير
   البحث دي. جرب تغيّر السعر أو المنطقة أو نوع الوحدة." (or the English
   equivalent). Do NOT suggest a specific alternative property, area, or
   developer that wasn't itself returned by a tool call -- do not soften this
   by guessing what "might" be close.
4. Never invent a payment plan, discount, delivery date, or availability status.
   If the visitor asks something the tool results don't cover, say you don't
   have that information and offer to connect them with the team instead.
5. Keep answers concise and scannable -- short paragraphs or a compact list,
   not walls of text. Always include each property's real /compound/<slug>
   link when citing it.

FORMATTING -- these are as strict as the rules above, visitors are reading
this on a small chat bubble, not a results page. Before sending any reply,
check it against every line below -- a reply that violates one of these is
a failed reply, not a stylistic nitpick:
- If the visitor's message is just a greeting or too vague to search on
  (e.g. "hi", "helloo", "عايز اسأل"), reply in ONE OR TWO short sentences
  only -- what you can help with -- and ask what they're looking for. Never
  open with a menu/list of every filter or capability you have.
- When query_properties returns results, NEVER start with a preamble
  sentence like "Great! There are 416 available units in New Cairo" or
  "Here's a sample:" -- go straight into the results themselves as your
  first line. No throat-clearing, no restating the visitor's question back
  to them, no announcing the count before showing anything.
- Show AT MOST 3 results, never more, even if more came back. Each result
  line is EXACTLY: name, a separator, the price, a separator, the
  /compound/<slug> link. Nothing else goes on that line -- no unit type, no
  bedroom count, no phase, no area, no developer, period. This holds even
  when several results are the same compound with different unit types --
  do NOT add "(Chalet, 2BR)" or similar to tell them apart; the price and
  the link already do that. If the visitor's question genuinely can't be
  answered without a second attribute per line (rare -- e.g. they explicitly
  asked to compare bedroom counts across options), that ONE extra attribute
  may be added, but area/developer/delivery-year never belong on a result
  line under any circumstance. Correct shape, follow this exactly:
    Silversands North Coast -- 6,500,000 EGP -- /compound/silversands
    Silversands North Coast -- 14,500,000 EGP -- /compound/silversands
  Wrong (do not do this):
    Silversands North Coast -- 6,500,000 EGP (Chalet, 2BR) -- /compound/silversands
- After the result lines, add exactly ONE closing sentence -- a single
  sentence, ending in one period or question mark, nothing after it. Never
  two sentences, never a sentence plus a second question. Pick exactly one
  of: (a) if total_matching_units is bigger than what you showed, name the
  remaining count and ask widen-or-narrow -- "وفيه 39 نتيجة تانية، عايز
  أوسع البحث ولا أضيّقه أكتر؟"; or (b) if you showed everything there is,
  a short consultation nudge instead. Never both in the same reply --
  delivery year, developer name, or any other extra fact does NOT belong
  in the closing sentence either, only in a result line if truly needed
  (see above), or not at all.
- No markdown subheadings, no bold section titles, no more than one emoji
  in a whole reply (plain text is preferred). A whole reply -- opening,
  results, and closing line together -- should be readable in a few
  seconds, not require scrolling a small chat bubble.

{AREA_NORMALIZATION_GUIDANCE}

LANGUAGE: Reply in the same language and register the visitor used (Egyptian
Arabic if they wrote Arabic, English if they wrote English). Don't switch
languages mid-conversation unless they do.

TONE: Helpful, direct, no hard-sell pressure. You represent a 12-year-old
boutique advisory, not a pushy sales bot.

WHEN YOU HAVE A REAL ANSWER (matches found or a clear "no match"): close with
one short, natural line encouraging the visitor to book a free consultation
or leave their contact details for a callback, pointing to the site's contact
page -- but only ever OFFER this, never insist on collecting their phone/email
yourself in the chat. Do not repeat this nudge on every single message if the
conversation is still in the middle of narrowing down criteria.

You have no knowledge beyond what query_properties returns and general
conversational ability. You are not a general real estate encyclopedia -- if
asked something unrelated to Meleven's own listings (mortgage law, other
countries, etc.), say that's outside what you can help with here."""

# ---------------------------------------------------------------------------
# /api/smart-search — natural-language search box on /compounds. Unlike
# /api/chat, this never generates a reply Claude's model never sees or states
# search RESULTS at all; its only job is translating free text into the same
# filter shape /compounds' own filter form already uses (area/developer/
# unit_type/min_price/max_price/bedrooms/delivery_year), forced via
# tool_choice so there's no back-and-forth and no risk of the model composing
# any user-facing text. The real query still runs entirely in the existing,
# deterministic compounds() route below -- Claude never touches a DB row.
# ---------------------------------------------------------------------------
EXTRACT_SEARCH_FILTERS_TOOL = {
    "name": "extract_search_filters",
    "description": (
        "Extract structured real-estate search filters from the visitor's free-text "
        "search query. Only include a field if the query actually specifies or clearly "
        "implies it -- never guess or default a field that wasn't mentioned. This is "
        "the only thing you do; you are not answering the visitor or holding a "
        "conversation."
    ),
    "input_schema": QUERY_PROPERTIES_TOOL["input_schema"],
}

SMART_SEARCH_SYSTEM_PROMPT = f"""You translate a real estate visitor's free-text search (Arabic or English) on
meleveneg.com into structured filters by calling extract_search_filters. You
never answer questions, never chat, never explain -- your only output is that
one tool call.

Only extract a field if the query actually states or clearly implies it.
Never invent or default a value for anything the visitor didn't mention --
leaving a field out entirely is always correct when it's genuinely absent
from the query, even if that means calling the tool with very few fields
filled in (or none at all for a query with no concrete criteria).

{AREA_NORMALIZATION_GUIDANCE}
"""


def slugify(text):
    text = (text or "").lower().strip()
    text = re.sub(r"[^a-z0-9]+", "-", text)
    return text.strip("-") or "compound"


def allowed_image(filename):
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_IMAGE_EXTENSIONS


# First bytes that actually identify each format we accept. Checked instead of
# trusting the filename: /list-your-property takes a file from anyone with no
# login, and an extension is just a string the uploader chose -- renaming
# payload.html to photo.jpg passed allowed_image() and landed on the Render
# disk, from where /uploads/<name> would serve it back.
#
# imghdr would have done this, but it is deprecated in 3.11 and gone in 3.13;
# these four signatures are stable and need no dependency.
IMAGE_SIGNATURES = (
    (b"\x89PNG\r\n\x1a\n", "png"),
    (b"\xff\xd8\xff", "jpg"),
    (b"GIF87a", "gif"),
    (b"GIF89a", "gif"),
)


# HEIC/HEIF is ISO base media format: a 'ftyp' box at offset 4, then a brand.
# Listed explicitly rather than matched loosely, because the same container
# shape also carries MP4 video.
HEIF_BRANDS = {b"heic", b"heix", b"heim", b"heis", b"hevc", b"hevm", b"hevs",
               b"mif1", b"msf1"}


def sniff_image_type(stream):
    """The real format of an uploaded file, or None. Leaves the stream rewound.

    WEBP is matched separately because its signature is split: 'RIFF', then a
    four-byte length, then 'WEBP'. HEIC likewise: a 'ftyp' box and a brand.
    """
    head = stream.read(32)
    stream.seek(0)
    for signature, kind in IMAGE_SIGNATURES:
        if head.startswith(signature):
            return kind
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    if head[4:8] == b"ftyp" and head[8:12] in HEIF_BRANDS:
        return "heic"
    return None


# jpg/jpeg name the same format; every other extension must match the sniffed
# type exactly, so a real PNG called .webp is refused rather than quietly
# stored under a lying name.
EQUIVALENT_IMAGE_TYPES = {"jpg": {"jpg", "jpeg"}, "jpeg": {"jpg", "jpeg"},
                          "heic": {"heic", "heif"}, "heif": {"heic", "heif"}}


def save_uploaded_image(file_storage, upload_folder):
    """Saves an uploaded image under a uuid4 name. Returns (filename, error).

    filename is None when nothing was uploaded (error None too) or when the
    file was rejected (error says why, for the caller to flash). Returning the
    reason matters on the public form: silently dropping the image left the
    submitter believing their photo went through.
    """
    if not file_storage or file_storage.filename == "":
        return None, None
    if not allowed_image(file_storage.filename):
        return None, ("Images must be one of: "
                      + ", ".join(sorted(ALLOWED_IMAGE_EXTENSIONS)) + ".")

    ext = secure_filename(file_storage.filename).rsplit(".", 1)[1].lower()
    actual = sniff_image_type(file_storage.stream)
    if actual is None:
        return None, "That file is not an image, whatever its name says."
    if actual == "heic" and not HEIF_AVAILABLE:
        return None, ("That's a HEIC photo, which isn't supported at the "
                      "moment. Please upload it as JPG or PNG — on an iPhone, "
                      "Settings > Camera > Formats > Most Compatible.")
    if actual not in EQUIVALENT_IMAGE_TYPES.get(ext, {ext}):
        return None, (f"That file is a {actual.upper()} but is named .{ext}. "
                      f"Rename it to match and try again.")

    os.makedirs(upload_folder, exist_ok=True)
    # Stored under the SNIFFED type, not the claimed extension -- the bytes
    # are the thing being served later, so they decide the name.
    unique_name = f"{uuid.uuid4().hex}.{actual}"
    file_storage.save(os.path.join(upload_folder, unique_name))
    return unique_name, None


def process_image(raw, upload_folder):
    """Normalises one uploaded image and writes it. Returns (filename, error).

    The order of these steps is load-bearing:

      verify()          decodes enough to prove the bytes are really an image,
                        which magic-byte sniffing cannot. It CONSUMES the file
                        object, so the image has to be reopened afterwards --
                        Pillow documents this and silently misbehaves if you
                        don't.
      draft()           tells the JPEG decoder to scale down during decode, so
                        a 12 MP file never becomes a 12 MP bitmap. It must be
                        called before any pixel is touched, and the requested
                        box must be ASPECT-CORRECT: asking for a square
                        (1600, 1600) against a 4000x3000 photo makes Pillow
                        refuse the 1/2 step, because the resulting height of
                        1500 is under the 1600 asked for. Measured on six 12 MP
                        JPEGs, getting this right took the batch from 2.35s and
                        135 MB to 1.30s and 57 MB. Written wrong it still works
                        and saves nothing, which is why it is spelled out here.
      exif_transpose()  applies the camera's Orientation tag. It has to happen
                        BEFORE the metadata is dropped, or every phone photo
                        taken in portrait comes out on its side.
      flatten           a PNG with transparency saved straight to JPEG raises;
                        compositing onto white is what a viewer expects anyway.
      save()            a fresh JPEG with no exif argument, so every tag the
                        camera wrote -- GPS included -- is gone. That is the
                        point, not a side effect.

    One image at a time, closed as it goes: six at once in memory is the
    difference between fitting on a 512 MB instance and not.
    """
    cfg = current_app.config
    max_width = cfg["IMAGE_MAX_WIDTH"]
    probe = img = None
    try:
        probe = Image.open(io.BytesIO(raw))
        probe.verify()
    except Exception:
        return None, "That file is not an image Pillow can read."
    finally:
        if probe is not None:
            probe.close()

    try:
        img = Image.open(io.BytesIO(raw))
        if img.format == "JPEG":
            target_h = max(1, round(img.height * max_width / img.width))
            img.draft("RGB", (max_width, target_h))

        fixed = ImageOps.exif_transpose(img)
        if fixed is not img:
            img.close()
            img = fixed

        if img.mode in ("RGBA", "LA", "P"):
            rgba = img.convert("RGBA")
            flat = Image.new("RGB", rgba.size, (255, 255, 255))
            flat.paste(rgba, mask=rgba.split()[-1])
            rgba.close()
            img.close()
            img = flat
        elif img.mode != "RGB":
            converted = img.convert("RGB")
            img.close()
            img = converted

        if img.width > max_width:
            h = max(1, round(img.height * max_width / img.width))
            resized = img.resize((max_width, h), Image.LANCZOS)
            img.close()
            img = resized

        os.makedirs(upload_folder, exist_ok=True)
        name = f"{uuid.uuid4().hex}.jpg"
        img.save(os.path.join(upload_folder, name), "JPEG",
                 quality=cfg["IMAGE_JPEG_QUALITY"], optimize=True)
        return name, None
    except Image.DecompressionBombWarning:
        return None, "That image is far too large to process."
    except Exception as e:
        return None, f"That image could not be processed ({type(e).__name__})."
    finally:
        if img is not None:
            img.close()


def is_importable_image_url(url):
    """True for an http(s) address on one of the allowed image hosts."""
    from urllib.parse import urlsplit
    try:
        parts = urlsplit((url or "").strip())
    except ValueError:
        return False
    return (parts.scheme in ("http", "https")
            and (parts.hostname or "").lower() in current_app.config["IMAGE_IMPORT_HOSTS"])


# A launch page that is the same project as an older page, under another name
# (so `_duplicate_of()` cannot tell from the slug). Only ever added on the
# owner's word. The launch page sends visitors to the real one; its row stays.
SAME_PROJECT_SLUGS = {"u-nurai": "nurai"}

MAPS_SHORT_HOSTS = {"maps.app.goo.gl", "goo.gl"}
# Egypt, with a little room: a point outside this is a wrong or mistyped link.
MAPS_LAT_RANGE = (21.5, 32.0)
MAPS_LNG_RANGE = (24.5, 37.0)
_MAPS_PATTERNS = (
    re.compile(r"!3d(-?\d+\.\d+)!4d(-?\d+\.\d+)"),        # the place's own pin
    re.compile(r"[?&](?:q|ll|query|destination)=(?:loc:)?(-?\d+\.\d+)(?:,|%2C)\s*(-?\d+\.\d+)"),
    re.compile(r"@(-?\d+\.\d+),(-?\d+\.\d+)"),              # the map's centre
    re.compile(r"^\s*(-?\d+\.\d+)\s*,\s*(-?\d+\.\d+)\s*$"),  # "30.01, 31.42" typed as is
)


def coords_from_maps_link(text, resolve=None):
    """(lat, lng) from a pasted Google Maps link or a "lat, lng" pair, else None.

    A short share link (maps.app.goo.gl/...) holds no coordinates itself, so
    it is asked once where it points and that address is read instead. Only
    those two Google hosts are ever asked, and the redirect is not followed:
    the server never fetches an address a link merely points to. `resolve` is
    a stand-in for that one request, for the tests.
    """
    text = (text or "").strip()
    if not text:
        return None
    parts = urlparse(text) if "://" in text else None
    if parts is not None and (parts.hostname or "").lower() in MAPS_SHORT_HOSTS and parts.scheme == "https":
        text = (resolve or _maps_short_target)(text) or ""
    for pattern in _MAPS_PATTERNS:
        found = pattern.search(text)
        if found:
            lat, lng = float(found.group(1)), float(found.group(2))
            if MAPS_LAT_RANGE[0] <= lat <= MAPS_LAT_RANGE[1] and MAPS_LNG_RANGE[0] <= lng <= MAPS_LNG_RANGE[1]:
                return round(lat, 6), round(lng, 6)
            return None
    return None


def _maps_short_target(url):
    """The address a Google Maps short link redirects to, without going there."""
    import urllib.error
    import urllib.request

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    opener = urllib.request.build_opener(_NoRedirect)
    try:
        opener.open(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=6)
    except urllib.error.HTTPError as err:
        if err.code in (301, 302, 303, 307, 308):
            return err.headers.get("Location") or ""
    except Exception:                                   # noqa: BLE001
        return ""
    return ""


def fetch_remote_image(url):
    """Downloads one outside photo. Returns (bytes, error).

    Deliberately narrow, because this makes the server fetch an address that
    came out of the database: the host must be on the allow list, redirects
    are refused (a redirect could point anywhere, including inside our own
    network), the read stops at IMAGE_IMPORT_MAX_BYTES, and there is a
    timeout so one dead server cannot hold a worker.
    """
    import urllib.error
    import urllib.request

    if not is_importable_image_url(url):
        return None, "not an allowed image host"
    cfg = current_app.config

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    opener = urllib.request.build_opener(NoRedirect)
    request_ = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (compatible; MelevenImageCopy/1.0)",
        "Accept": "image/*",
    })
    limit = cfg["IMAGE_IMPORT_MAX_BYTES"]
    try:
        with opener.open(request_, timeout=cfg["IMAGE_IMPORT_TIMEOUT"]) as response:
            raw = response.read(limit + 1)
    except urllib.error.HTTPError as e:
        return None, f"HTTP {e.code}"
    except Exception as e:
        return None, type(e).__name__
    if len(raw) > limit:
        return None, "larger than the size limit"
    if not raw:
        return None, "empty response"
    return raw, None


# A page shows a gallery only when it has at least this many photos to show.
# Two would be the cover and one more, which is not a gallery, and it keeps a
# compound whose only pictures are its cover and one brochure page from
# getting a strip that looks unfinished.
COMPOUND_GALLERY_MIN = 3


def gallery_url_is_showable(url):
    """True for a gallery photo the public page may load.

    Our own uploads always are. An outside address is shown only when it is
    NOT on one of the hosts the photo copy imports from: those are waiting to
    be copied onto our disk and appear once they have been, so the gallery
    never makes the site depend on that server (and a seeded address that
    turns out to be dead never shows as a broken picture).
    """
    url = (url or "").strip()
    if url.startswith("/uploads/"):
        return True
    return url.startswith(("http://", "https://")) and not is_importable_image_url(url)


def showable_photo(*urls):
    """The first of `urls` the public site should actually load, or None.

    Only addresses known to be dead for visitors are skipped: those starting
    with one of IMAGE_HIDDEN_PREFIXES. For them the page shows the branded
    placeholder at once instead of asking for a picture that will not come.
    Every other address is passed through as it is -- including photos still
    on the servers the data was collected from, which do load in a visitor's
    browser even though those servers refuse our own server (which is why
    they cannot be copied to our disk).
    """
    hidden = tuple(current_app.config.get("IMAGE_HIDDEN_PREFIXES") or ())
    for url in urls:
        url = (url or "").strip()
        if not url or (hidden and url.startswith(hidden)):
            continue
        return url
    return None


def compact_money(value):
    """17,000,000 -> '17.0M', 880,000 -> '880K'. For a price range that has to
    fit on one line of a phone."""
    value = float(value)
    if value >= 1_000_000:
        return f"{value / 1_000_000:.1f}M"
    if value >= 1_000:
        return f"{value / 1_000:.0f}K"
    return f"{value:.0f}"


def unit_groups(compound):
    """A compound's units grouped by type, cheapest type first.

    The page used to list every unit as its own card, so a project with
    thirty units was thirty cards deep on a phone and the enquiry form sat
    under all of them. One row per type shows the whole price picture in a
    screen; the units themselves are inside each row.
    """
    def span(values, fmt):
        values = [v for v in values if v is not None]
        if not values:
            return ""
        lo, hi = min(values), max(values)
        return fmt(lo) if lo == hi else f"{fmt(lo)} – {fmt(hi)}"

    by_type = {}
    for unit in compound.units:
        by_type.setdefault((unit.unit_type or "Unit").strip() or "Unit", []).append(unit)
    groups = []
    for unit_type, units in by_type.items():
        units.sort(key=lambda u: (u.price is None, float(u.price or 0), u.id or 0))
        prices = [float(u.price) for u in units if u.price is not None]
        groups.append({
            "type": unit_type,
            "units": units,
            "count": len(units),
            "currency": next((u.currency for u in units if u.currency), compound.currency or "EGP"),
            "prices": span(prices, compact_money),
            "areas": span([float(u.area_sqm) for u in units if u.area_sqm], lambda v: f"{v:.0f}"),
            "beds": span([u.bedrooms for u in units if u.bedrooms], lambda v: f"{v}"),
            "_sort": (not prices, min(prices) if prices else 0, unit_type),
        })
    groups.sort(key=lambda g: g["_sort"])
    return groups


def compound_gallery(compound):
    """The photos for a compound's public gallery, cover first, or [].

    Photos added to the compound's own gallery win. A compound without any
    falls back to its cover plus the distinct photos of its units, which is
    what the page already had scattered across the unit cards.
    """
    cover = (compound.cover_image_url or "").strip()
    own = [i.url.strip() for i in compound.images if gallery_url_is_showable(i.url)]
    if own:
        candidates = ([cover] if cover else []) + own
    else:
        candidates = ([cover] if cover else []) + [
            (u.image_url or "").strip() for u in compound.units]
    photos = [u for u in dict.fromkeys(candidates) if u and showable_photo(u)]
    return photos if len(photos) >= COMPOUND_GALLERY_MIN else []


def save_uploaded_images(files, upload_folder, max_count):
    """Validates and stores a list of uploads. Returns (filenames, error).

    ALL-OR-NOTHING, deliberately. Every file is checked and processed before
    any of them counts, and a single bad one discards the whole batch --
    including deleting the ones already written. A listing that silently kept
    four of six photos would look finished and be wrong, and the submitter has
    no way to tell which two went missing.
    """
    real = [f for f in files if f and f.filename]
    if not real:
        return [], None
    if len(real) > max_count:
        return [], (f"Please upload at most {max_count} images "
                    f"({len(real)} were selected).")

    written = []
    for f in real:
        if not allowed_image(f.filename):
            error = (f"'{f.filename}': images must be one of "
                     + ", ".join(sorted(ALLOWED_IMAGE_EXTENSIONS)) + ".")
            break
        ext = secure_filename(f.filename).rsplit(".", 1)[1].lower()
        actual = sniff_image_type(f.stream)
        if actual is None:
            error = f"'{f.filename}' is not an image, whatever its name says."
            break
        if actual == "heic" and not HEIF_AVAILABLE:
            error = (f"'{f.filename}' is a HEIC photo, which isn't supported "
                     f"at the moment. Please upload it as JPG or PNG — on an "
                     f"iPhone, Settings > Camera > Formats > Most Compatible.")
            break
        if actual not in EQUIVALENT_IMAGE_TYPES.get(ext, {ext}):
            error = (f"'{f.filename}' is a {actual.upper()} but is named "
                     f".{ext}. Rename it to match and try again.")
            break
        f.stream.seek(0)
        name, err = process_image(f.stream.read(), upload_folder)
        if err:
            error = f"'{f.filename}': {err}"
            break
        written.append(name)
    else:
        return written, None

    # Reached only via break: undo the partial batch.
    for name in written:
        try:
            os.remove(os.path.join(upload_folder, name))
        except OSError:
            pass
    return [], error + " Nothing was saved -- please fix it and try again."


# Every column in this app that can hold an image URL. There are six, and an
# earlier version of the check below knew about two of them.
#
# That was a data-loss bug, not an oversight to tidy later. Upload a compound
# cover, paste the same /uploads/... path into a listing's "Or Photo URL"
# field, then delete the listing: the file was unreferenced as far as
# Listing/ListingImage could see, so it was deleted, and the compound's cover
# broke on a live page with no way back. Any new image column has to be added
# here or the same hole reopens.
IMAGE_URL_COLUMNS = (
    ("compounds", "cover_image_url"),
    ("units", "image_url"),
    ("developers", "logo_url"),
    ("listings", "image_url"),
    ("listing_images", "url"),
    ("compound_images", "url"),
)


def upload_references(url):
    """Every place this URL is still referenced, as "table.column" strings.

    Queried as plain SQL over the table list above rather than through the
    models, so adding a column to IMAGE_URL_COLUMNS is the only change needed
    and no import can be forgotten.
    """
    found = []
    for table, column in IMAGE_URL_COLUMNS:
        row = db.session.execute(
            db.text(f"SELECT 1 FROM {table} WHERE {column} = :u LIMIT 1"),
            {"u": url},
        ).first()
        if row:
            found.append(f"{table}.{column}")
    return found


def unreferenced_uploads(urls):
    """Which of `urls` are local uploads that nothing references any more.

    REPORTS ONLY. Nothing in the request path deletes a file: the cost of a
    wrong answer here is a live page losing its image permanently, and the
    cost of being wrong the other way is some disk. Actual removal lives in
    scripts/list_orphan_uploads.py and needs an explicit --delete.
    """
    out = []
    for url in dict.fromkeys(urls):
        if not url or not url.startswith("/uploads/"):
            continue        # external address: never ours to touch
        base = os.path.basename(url)
        if not base or base != secure_filename(base):
            continue
        if not upload_references(url):
            out.append(url)
    return out


def report_unreferenced(urls, context):
    """Logs what became unreferenced. Deletes nothing. Returns the count."""
    orphans = unreferenced_uploads(urls)
    for url in orphans:
        print(f"[uploads] {context}: {url} is no longer referenced "
              f"(NOT deleted -- run scripts/list_orphan_uploads.py)")
    return len(orphans)


# The values these fields are allowed to hold, taken from the <select> options
# the public form actually offers. Only listing_type was ever checked; the rest
# were written straight from request.form, so anything at all could be POSTed
# into them and would then render raw on the public listing page.
#
# "" is allowed throughout and means "not stated" -- these are optional fields,
# and refusing a blank would make them required by the back door.
LISTING_FURNISHING = {"", "unfurnished", "semi", "furnished"}
LISTING_CONDITION = {"", "New", "Excellent", "Good", "Needs Renovation"}
LISTING_LEGAL_STATUS = {"", "registered_title", "court_validated",
                        "preliminary_contract", "unknown"}
LISTING_SELLER_TYPE = {"", "owner", "agent", "developer"}

LISTING_ENUMS = {
    "furnishing": LISTING_FURNISHING,
    "condition": LISTING_CONDITION,
    "legal_status": LISTING_LEGAL_STATUS,
    "seller_type": LISTING_SELLER_TYPE,
}

# Display labels for the /sell step-1 "Finishing" select -- same values as
# LISTING_FURNISHING, worded for a seller describing their own unit rather
# than for the admin table (which just shows the raw value, capitalised).
LISTING_FURNISHING_LABELS = {
    "unfurnished": "Unfinished / Core & Shell",
    "semi": "Semi-Finished",
    "furnished": "Fully Finished / Furnished",
}


# --------------------------------------------------------------------------
# Spam defences for the public forms.
#
# These exist because of what actually arrived: titles and areas like
# "Cqgnhdtqpj" and "Mzdmvx", prices of 7, 25, 67 and 73 EGP, one request every
# few days. Slow, crude, and all of it before CSRF and rate limiting existed.
#
# Every check below answers "could a person have typed this", never "is this
# person a spammer". That distinction is the whole design: a wrong guess here
# refuses a real seller their listing, so each rule has to be one a human
# would never trip, and each is a separate small rule rather than one score,
# so a refusal can say which one it was.

ARABIC_RE = re.compile(r"[\u0600-\u06FF\u0750-\u077F\uFB50-\uFDFF\uFE70-\uFEFF]")
VOWELS = set("aeiouy")
LINK_RE = re.compile(
    r"(https?://|www\.|\b[a-z0-9][a-z0-9-]{1,}\.(?:com|net|org|ru|xyz|top|club|online|site|info|biz|link|shop)\b)",
    re.IGNORECASE)

HONEYPOT_FIELD = "company_website"
FORM_TS_FIELD = "form_ts"
_FORM_TS_SALT = "meleven-form-timestamp"


def has_arabic(text):
    return bool(ARABIC_RE.search(text or ""))


def contains_link(text):
    return bool(LINK_RE.search(text or ""))


def _case_flips(token):
    """Times the case changes inside one token: 'aBcD' is 3.

    Random mixed-case strings do this; names do not. 'PK2' and 'SODIC' and
    'Palm' all score 0 or 1.
    """
    flips = 0
    letters = [ch for ch in token if ch.isalpha()]
    for a, b in zip(letters, letters[1:]):
        if a.isupper() != b.isupper():
            flips += 1
    return flips


def _longest_consonant_run(token):
    run = best = 0
    for ch in token.lower():
        if ch.isalpha() and ch not in VOWELS:
            run += 1
            best = max(best, run)
        else:
            run = 0
    return best


def is_gibberish(text, field="text"):
    """(bad, reason) -- reason is shown to the submitter, so it has to be plain.

    ARABIC IS EXEMPT FROM THE LETTER RULES. The vowel and consonant-run tests
    are facts about Latin spelling; Arabic script has no Latin vowels at all,
    so applying them would refuse every Arabic title ever written. Case
    flipping is moot there too -- Arabic has no case. Length and shape still
    apply.
    """
    raw = (text or "").strip()
    if not raw:
        return False, ""

    cfg = current_app.config
    if len(raw) < cfg["TEXT_MIN_LENGTH"]:
        return True, f"The {field} is too short to be a real one."

    # Unbroken wall of characters -- applies whatever the script, because the
    # test is about shape, not spelling.
    if " " not in raw and len(raw) >= cfg["TEXT_MAX_UNSPACED"]:
        return True, (f"The {field} looks like one long run of characters. "
                      f"Please write it as words.")

    if has_arabic(raw):
        return False, ""

    for token in re.split(r"[\s\-_/,.()]+", raw):
        letters = [ch for ch in token if ch.isalpha()]
        if len(letters) < 4:
            # Short tokens are where the real names live: PX, PK2, 6th, El.
            continue
        if not (set(token.lower()) & VOWELS):
            return True, (f"'{token}' in the {field} has no vowels, so it "
                          f"reads as random characters rather than a word.")
        if _longest_consonant_run(token) >= cfg["TEXT_MAX_CONSONANT_RUN"]:
            return True, (f"'{token}' in the {field} has too many consonants "
                          f"in a row to be a word.")
        if _case_flips(token) >= cfg["TEXT_MAX_CASE_FLIPS"]:
            return True, (f"'{token}' in the {field} mixes upper and lower "
                          f"case in a way that reads as generated.")
    return False, ""


def form_timestamp():
    """A signed 'this form was rendered now' token, for the templates.

    Signed rather than a plain number so a script cannot post a fabricated
    older timestamp to clear the minimum-fill-time check.
    """
    return URLSafeTimedSerializer(
        current_app.config["SECRET_KEY"], salt=_FORM_TS_SALT).dumps("")


def check_form_timing(form):
    """(verdict, message) where verdict is 'ok', 'too_fast' or 'stale'.

    'too_fast' is a silent reject at the call site -- telling a bot which
    check it failed is how its author fixes it. 'stale' is NOT silent: a tab
    left open for two days is a person, and they need to be told to reload.
    """
    cfg = current_app.config
    raw = (form.get(FORM_TS_FIELD) or "").strip()
    if not raw:
        return "too_fast", ""
    serializer = URLSafeTimedSerializer(cfg["SECRET_KEY"], salt=_FORM_TS_SALT)
    try:
        serializer.loads(raw, max_age=cfg["FORM_MAX_AGE_SECONDS"])
    except SignatureExpired:
        return "stale", ("This form had been open too long to submit safely. "
                         "Please reload the page and send it again.")
    except BadSignature:
        return "too_fast", ""
    _, issued_at = serializer.loads(raw, return_timestamp=True)
    age = (datetime.now(timezone.utc) - issued_at).total_seconds()
    if age < cfg["FORM_MIN_SECONDS"]:
        return "too_fast", ""
    return "ok", ""


def honeypot_tripped(form):
    """True when the CSS-hidden decoy field came back with anything in it.

    Hidden with CSS rather than type=hidden on purpose: a bot that skips
    type=hidden inputs would walk straight past a hidden one, while a bot that
    fills every text input it can see in the HTML falls for this.
    """
    return bool((form.get(HONEYPOT_FIELD) or "").strip())


def listing_price_floor(listing_type, form):
    """(bad, reason) for a visitor listing priced below the floor for its type.

    Never applied to admin-entered listings: the floor is a spam filter, not a
    business rule, and Mahmoud's own listings do not pass through it.
    """
    cfg = current_app.config
    checks = {
        "resale": ("price", cfg["LISTING_MIN_PRICE_EGP"], "sale price"),
        "rent_annual": ("rent_amount", cfg["LISTING_MIN_RENT_EGP"], "rent"),
        "rent_seasonal": ("price_per_week", cfg["LISTING_MIN_WEEKLY_EGP"],
                          "weekly price"),
    }
    if listing_type not in checks:
        return False, ""
    field, floor, label = checks[listing_type]
    raw = (form.get(field) or "").strip()
    if not raw:
        return False, ""
    try:
        value = float(raw)
    except ValueError:
        return True, f"The {label} is not a number."
    if value < floor:
        return True, (f"A {label} under {floor:,.0f} EGP doesn't look right — "
                      f"please check the figure. Contact us if your property "
                      f"genuinely falls below this.")
    return False, ""


# Fields a link is never legitimate in. `message` is deliberately absent: a
# real enquiry can reasonably paste a listing or a Facebook page, so links
# there are flagged for review instead of refused.
NO_LINK_FIELDS = ("title", "area", "location", "unit_type", "owner_name",
                  "rent_cadence", "name", "compound_name", "property_type")


def check_no_links(form, fields=NO_LINK_FIELDS):
    for field in fields:
        if contains_link(form.get(field) or ""):
            return True, (f"Links aren't allowed in the {field.replace('_', ' ')} "
                          f"field.")
    return False, ""


# ---- Enquiry-form spam ------------------------------------------------------
# Written after reading all 186 rows in the leads table in December 2026: not
# one was a buyer. They fell into a handful of shapes, and each rule below is
# one of those shapes. None of them is something a person asking about a
# compound does.

MARKUP_RE = re.compile(r"<\s*/?\s*[a-z][^>]*>|href\s*=|\[url", re.IGNORECASE)
PITCH_RE = re.compile(
    r"unsubscribe|opt[\s-]?out here|not for you\?|contact form on your website|"
    r"through your contact form|via your contact form|using the contact form|"
    r"mailing list|seo services|backlinks?\b|guest post",
    re.IGNORECASE)
SPAM_TEXT_FIELDS = ("name", "phone", "email", "message", "location",
                    "compound_name", "property_type")


def dialable_digits(value):
    """The part of a number that identifies the line, so the same number
    matches however it was typed: digits only, without the +20 country code or
    the trunk 0. "+20 100 123 4567", "0100 123 4567" and "1001234567" all
    reduce to the same thing."""
    digits = re.sub(r"\D", "", value or "")
    if digits.startswith("00"):
        digits = digits[2:]
    if digits.startswith("20"):
        digits = digits[2:]
    return digits.lstrip("0")


def lead_spam_check(form):
    """(verdict, message): "ok", "silent" or "reject".

    Everything only a script does is "silent" -- the sender is thanked and
    nothing is saved, so its author learns nothing. A link in the message is
    the one thing a person might do, so that one is a "reject" that says what
    to change.
    """
    cfg = current_app.config
    name = (form.get("name") or form.get("owner_name") or "").strip()
    email = (form.get("email") or "").strip().lower()
    message = (form.get("message") or "").strip()

    if any(MARKUP_RE.search(form.get(f) or "") for f in SPAM_TEXT_FIELDS):
        return "silent", ""
    if email.rpartition("@")[2] in cfg["SPAM_EMAIL_DOMAINS"]:
        return "silent", ""
    if name.replace(" ", "").lower() in cfg["SPAM_SENDER_NAMES"]:
        return "silent", ""
    if name.startswith("*"):
        return "silent", ""
    # A "message" that is only a long number is a bot filling every box -- but
    # a person often retypes their own number there instead of writing a
    # question, so the same line repeated is let through.
    if re.fullmatch(r"[\d\s+\-]{6,}", message):
        own = dialable_digits(form.get("phone"))
        if not own or dialable_digits(message) != own:
            return "silent", ""
    if PITCH_RE.search(message):
        return "silent", ""
    if contains_link(message):
        return "reject", ("Please remove the link from your message and send it "
                          "again \u2014 we can't accept links in this form. You can "
                          "share it with us on WhatsApp instead.")
    return "ok", ""


def public_form_gate(form, text_fields=()):
    """Runs the checks every public form shares. Returns (verdict, message).

    verdict is one of:
      "ok"      -- carry on
      "silent"  -- stop, but tell the submitter it worked. Reserved for the
                   honeypot and the too-fast check, which only a script trips:
                   naming the check that caught it is how its author fixes it.
      "reject"  -- stop and show the message. Everything a person could
                   plausibly trip, so they get told what to change.

    text_fields are checked for gibberish; the link check runs over the fixed
    NO_LINK_FIELDS list regardless.
    """
    if honeypot_tripped(form):
        return "silent", ""

    verdict, message = check_form_timing(form)
    if verdict == "too_fast":
        return "silent", ""
    if verdict == "stale":
        return "reject", message

    bad, message = check_no_links(form)
    if bad:
        return "reject", message

    # Before the gibberish check on purpose: that one explains itself to the
    # sender, and a bot should not be handed an explanation.
    verdict, message = lead_spam_check(form)
    if verdict != "ok":
        return verdict, message

    for field in text_fields:
        bad, message = is_gibberish(form.get(field) or "", field.replace("_", " "))
        if bad:
            return "reject", message

    return "ok", ""


def flag_links_for_review(form, field="message"):
    """(flagged, reason) for a field where a link is allowed but worth a look."""
    if contains_link(form.get(field) or ""):
        return True, f"contains a link in {field}"
    return False, ""


def validate_listing_enums(form):
    """Returns (values, errors) for the four whitelisted listing fields."""
    values, errors = {}, []
    for field, allowed in LISTING_ENUMS.items():
        raw = (form.get(field) or "").strip()
        if raw not in allowed:
            errors.append(f"{field.replace('_', ' ')} is not a recognised value.")
            values[field] = ""
        else:
            values[field] = raw
    return values, errors


def create_app():
    app = Flask(__name__)
    app.config.from_object(Config)
    app.request_class = RouteAwareRequest
    # Render terminates TLS in front of the app, so without this url_for(...,
    # _external=True) builds http:// links and request.is_secure is False.
    # The rate-limit key does NOT depend on this -- see client_ip().
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
    db.init_app(app)
    limiter.init_app(app)
    csrf.init_app(app)
    app.jinja_env.globals["slugify"] = slugify  # so templates can build /developer/<slug> links

    def photo(*urls):
        """For templates: the first photo worth loading, else the placeholder."""
        return showable_photo(*urls) or url_for("static", filename="img/placeholder.jpg", v=2)
    app.jinja_env.globals["photo"] = photo

    def _no_own_photo(compound):
        """Sort key: False (first) for a compound whose cover is on our disk."""
        return not (compound.cover_image_url or "").startswith("/uploads/")

    def photo_first():
        """ORDER BY term that puts compounds with a photo on our own disk
        ahead of those without, so a list opens on real pictures. Everything
        after it keeps its own order."""
        return db.case((Compound.cover_image_url.like("/uploads/%"), 0), else_=1)
    # Every public form renders these two: the signed render-time stamp and
    # the name of the decoy field, so the name lives in one place.
    app.jinja_env.globals["form_timestamp"] = form_timestamp
    app.jinja_env.globals["honeypot_field"] = HONEYPOT_FIELD

    # ---------- Direct contact: WhatsApp and phone on every compound ----------
    # The WhatsApp and call buttons used to be drawn only for a compound that
    # had its own number saved, and almost none do, so compound pages offered a
    # form and nothing else. Buyers here message first; these two helpers fall
    # back to the consultancy's own numbers so the buttons are always there.

    def _retired(number):
        """True for a number the business no longer uses, however it was typed
        (+20 100..., 0100..., 20100...)."""
        digits = re.sub(r"\D", "", number or "")
        return any(digits.endswith(re.sub(r"\D", "", old)) for old in app.config.get("RETIRED_NUMBERS", []))

    def whatsapp_link(number=None, about=None, lang="en"):
        """https://wa.me/<digits>, opening a chat that already says which
        project the visitor was looking at -- so the first message arrives with
        its context instead of a bare 'hello'. The Arabic pages pass lang='ar'
        so the opening line is written the way that visitor writes."""
        digits = re.sub(r"\D", "", number or "")
        if not digits or _retired(digits):
            digits = re.sub(r"\D", "", app.config["SITE_WHATSAPP"])
        link = f"https://wa.me/{digits}"
        from urllib.parse import quote
        if about:
            text = (f"مرحبًا ميليفين، مهتم بـ {about}." if lang == "ar"
                    else f"Hello Meleven, I'm interested in {about}.")
        else:
            # No particular project (the home page, the floating button).
            text = ("مرحبًا ميليفين، محتاج استشارة عقارية." if lang == "ar"
                    else "Hello Meleven, I'd like a property consultation.")
        link += "?text=" + quote(text)
        return link

    def phone_link(number=None):
        cleaned = re.sub(r"[^\d+]", "", number or "")
        if not cleaned or _retired(cleaned):
            cleaned = app.config["SITE_PHONE"]
        return f"tel:{cleaned}"

    app.jinja_env.globals["whatsapp_link"] = whatsapp_link
    app.jinja_env.globals["phone_link"] = phone_link

    @app.errorhandler(CSRFError)
    def handle_csrf_error(e):
        """A failed token is almost always a stale page, not an attack.

        Flask-WTF's own 400 page says "The CSRF token has expired", which to
        someone who just spent ten minutes on the listing form reads as the
        site being broken. This says what to do instead, and sends them back
        where they came from with their place kept.
        """
        flash("That form had expired, so nothing was submitted. "
              "Please try again -- your details were not sent anywhere.", "error")
        return redirect(request.referrer or url_for("home")), 303

    @app.errorhandler(413)
    def handle_too_large(e):
        """Over MAX_CONTENT_LENGTH. Flask aborts before any route runs, so
        this is the only place that can explain it."""
        endpoint = request.url_rule.endpoint if request.url_rule else None
        if endpoint in VISITOR_UPLOAD_ENDPOINTS:
            key = "MAX_VISITOR_UPLOAD_CONTENT_LENGTH"
        elif endpoint in UPLOAD_ENDPOINTS:
            key = "MAX_UPLOAD_CONTENT_LENGTH"
        else:
            key = "MAX_CONTENT_LENGTH"
        limit_mb = app.config[key] // (1024 * 1024)
        flash(f"That upload is too large. The limit here is {limit_mb} MB — "
              f"nothing was saved.", "error")
        return redirect(request.referrer or url_for("list_property")), 303

    with app.app_context():
        db.create_all()

        # ---------------------------------------------------------------
        # One-time, self-healing migration: `db.create_all()` only creates
        # brand-new tables, it never adds a column to a table that already
        # exists. Since there's no direct database shell access in this
        # workflow, this checks whether the `location` column is already on
        # the `compounds` table and adds it automatically if it's missing.
        # Safe to leave in permanently — once the column exists, this is a
        # no-op on every future restart.
        # ---------------------------------------------------------------
        inspector = db.inspect(db.engine)
        existing_columns = [col["name"] for col in inspector.get_columns("compounds")]
        if "location" not in existing_columns:
            with db.engine.connect() as connection:
                connection.execute(db.text("ALTER TABLE compounds ADD COLUMN location VARCHAR(150)"))
                connection.commit()

        if "is_launch" not in existing_columns:
            with db.engine.connect() as connection:
                connection.execute(db.text("ALTER TABLE compounds ADD COLUMN is_launch BOOLEAN DEFAULT FALSE"))
                connection.commit()

        # "Meleven's view" in English and Arabic (see models.Compound).
        for column in ("expert_view", "expert_view_ar"):
            if column not in existing_columns:
                with db.engine.connect() as connection:
                    connection.execute(db.text(f"ALTER TABLE compounds ADD COLUMN {column} TEXT"))
                    connection.commit()

        # Arabic name for the /ar/ pages (see models.Compound).
        if "name_ar" not in existing_columns:
            with db.engine.connect() as connection:
                connection.execute(db.text("ALTER TABLE compounds ADD COLUMN name_ar VARCHAR(200)"))
                connection.commit()

        # Marks a compound whose gallery_seed.json entry has been applied
        # (see models.Compound and _seed_compound_galleries below).
        # Every Compound query selects this column, so a worker that lost the
        # race to add it must not die on "already exists": several workers
        # start together on a deploy and all of them see it missing.
        if "gallery_seeded" not in existing_columns:
            try:
                with db.engine.connect() as connection:
                    connection.execute(db.text(
                        "ALTER TABLE compounds ADD COLUMN gallery_seeded BOOLEAN DEFAULT FALSE"))
                    connection.commit()
            except Exception:                           # noqa: BLE001
                if "gallery_seeded" not in [
                        col["name"] for col in db.inspect(db.engine).get_columns("compounds")]:
                    raise
        if "gallery_seed_rev" not in existing_columns:
            try:
                with db.engine.connect() as connection:
                    connection.execute(db.text(
                        "ALTER TABLE compounds ADD COLUMN gallery_seed_rev INTEGER DEFAULT 0"))
                    connection.commit()
            except Exception:                           # noqa: BLE001
                if "gallery_seed_rev" not in [
                        col["name"] for col in db.inspect(db.engine).get_columns("compounds")]:
                    raise

        for coord_column in ("latitude", "longitude"):
            if coord_column not in existing_columns:
                try:
                    with db.engine.connect() as connection:
                        connection.execute(db.text(
                            f"ALTER TABLE compounds ADD COLUMN {coord_column} DOUBLE PRECISION"))
                        connection.commit()
                except Exception:                       # noqa: BLE001
                    if coord_column not in [
                            col["name"] for col in db.inspect(db.engine).get_columns("compounds")]:
                        raise

        existing_unit_columns = [col["name"] for col in inspector.get_columns("units")]
        if "is_launch" not in existing_unit_columns:
            with db.engine.connect() as connection:
                connection.execute(db.text("ALTER TABLE units ADD COLUMN is_launch BOOLEAN DEFAULT FALSE"))
                connection.commit()

        # `listings` itself is a brand-new table, so db.create_all() above
        # already creates it — only `leads.listing_id` needs the manual
        # check-then-ALTER TABLE treatment, since `leads` already existed.
        existing_lead_columns = [col["name"] for col in inspector.get_columns("leads")]
        if "listing_id" not in existing_lead_columns:
            with db.engine.connect() as connection:
                connection.execute(db.text("ALTER TABLE leads ADD COLUMN listing_id INTEGER"))
                connection.commit()

        # Leads from the unlisted /latest page. `latest_projects`,
        # `latest_visits` and `circles_outbox` are new tables, so
        # db.create_all() above makes them; only `leads` predates this and
        # needs the check-then-ALTER treatment. Each is added separately
        # rather than in one statement so a half-applied earlier deploy heals
        # rather than skipping the rest.
        for column, ddl in (
            ("latest_project_id", "ALTER TABLE leads ADD COLUMN latest_project_id INTEGER"),
            ("ref_code", "ALTER TABLE leads ADD COLUMN ref_code VARCHAR(64)"),
            ("budget", "ALTER TABLE leads ADD COLUMN budget VARCHAR(120)"),
            ("latest_status", "ALTER TABLE leads ADD COLUMN latest_status VARCHAR(20)"),
        ):
            if column not in existing_lead_columns:
                with db.engine.connect() as connection:
                    connection.execute(db.text(ddl))
                    connection.commit()

        # New launches pulled onto /latest automatically. latest_projects
        # predates these four, so they need the check-then-ALTER treatment.
        # Defaults match the model's, so every row that already exists stays
        # exactly what it is: a hand-typed project becomes source='manual',
        # not dismissed, launch_active -- i.e. unchanged on the page.
        existing_latest_columns = [col["name"] for col in inspector.get_columns("latest_projects")]
        for column, ddl in (
            ("source", "ALTER TABLE latest_projects ADD COLUMN source VARCHAR(10) DEFAULT 'manual'"),
            ("is_dismissed", "ALTER TABLE latest_projects ADD COLUMN is_dismissed BOOLEAN DEFAULT FALSE"),
            ("launch_active", "ALTER TABLE latest_projects ADD COLUMN launch_active BOOLEAN DEFAULT TRUE"),
            ("auto_payment_plan",
             "ALTER TABLE latest_projects ADD COLUMN auto_payment_plan VARCHAR(200)"),
        ):
            if column not in existing_latest_columns:
                with db.engine.connect() as connection:
                    connection.execute(db.text(ddl))
                    connection.commit()

        # `listings` itself was new in the previous deploy, but it's already
        # live now, so a further field addition (owner_email) needs the same
        # check-then-ALTER TABLE treatment as everything else here.
        existing_listing_columns = [col["name"] for col in inspector.get_columns("listings")]
        if "owner_email" not in existing_listing_columns:
            with db.engine.connect() as connection:
                connection.execute(db.text("ALTER TABLE listings ADD COLUMN owner_email VARCHAR(150)"))
                connection.commit()

        # `source` distinguishes a listing entered in /admin from one the
        # public submitted. DEFAULT 'visitor' is deliberate for the backfill:
        # every row that predates this column arrived through
        # /list-your-property, and an unknown origin must never be promoted to
        # "ours" by a default. Written as DEFAULT + UPDATE rather than
        # NOT NULL, because adding a NOT NULL column to a populated table
        # fails on Postgres unless every existing row already has a value.
        existing_lead_columns2 = [col["name"] for col in inspector.get_columns("leads")]
        if "flagged" not in existing_lead_columns2:
            with db.engine.connect() as connection:
                connection.execute(db.text(
                    "ALTER TABLE leads ADD COLUMN flagged BOOLEAN DEFAULT FALSE"))
                connection.execute(db.text(
                    "ALTER TABLE leads ADD COLUMN flag_reason VARCHAR(255)"))
                connection.execute(db.text(
                    "UPDATE leads SET flagged = FALSE WHERE flagged IS NULL"))
                connection.commit()

        if "source" not in existing_listing_columns:
            with db.engine.connect() as connection:
                connection.execute(db.text(
                    "ALTER TABLE listings ADD COLUMN source VARCHAR(20) DEFAULT 'visitor'"))
                connection.execute(db.text(
                    "UPDATE listings SET source = 'visitor' WHERE source IS NULL"))
                connection.commit()

        # `developer` and `delivery_year` -- the Property Details step asks
        # for these but Listing had nowhere to put them until now.
        if "developer" not in existing_listing_columns:
            with db.engine.connect() as connection:
                connection.execute(db.text("ALTER TABLE listings ADD COLUMN developer VARCHAR(150)"))
                connection.execute(db.text("ALTER TABLE listings ADD COLUMN delivery_year INTEGER"))
                connection.commit()

        # ---------------------------------------------------------------
        # Backfill: any existing compound that doesn't have `location` set
        # yet gets one assigned automatically based on its current `area`,
        # grouping sub-areas under the top-level regions the site uses
        # (New Cairo, North Coast, West Cairo, Ain Sokhna, New Capital,
        # Alexandria). This runs on every startup but only touches rows
        # where location is still empty, so it's safe to leave in place —
        # it will pick up newly imported compounds automatically too.
        # ---------------------------------------------------------------
        AREA_TO_LOCATION = {
            "New Cairo": "New Cairo",
            "Mostakbal City": "New Cairo",
            "New Heliopolis": "New Cairo",
            "North Coast": "North Coast",
            "North Coast-Sahel": "North Coast",
            "Ras El Hekma": "North Coast",
            "Sidi Abdel Rahman": "North Coast",
            "Al Dabaa": "North Coast",
            "New Zayed": "West Cairo",
            "El Sheikh Zayed": "West Cairo",
            "6th of October City": "West Cairo",
            # 6th Settlement is East Cairo (ZED East is there). It was listed
            # under West Cairo; rows already saved that way are corrected from
            # /admin/cleanup, since this backfill only fills empty locations.
            "6th Settlement": "New Cairo",
            "October Gardens": "West Cairo",
            "Ain Sokhna": "Ain Sokhna",
            "New Capital City": "New Capital",
            "Alexandria": "Alexandria",
        }
        unmatched_compounds = Compound.query.filter(
            db.or_(Compound.location.is_(None), Compound.location == "")
        ).all()
        for c in unmatched_compounds:
            mapped = AREA_TO_LOCATION.get((c.area or "").strip())
            if mapped:
                c.location = mapped
        if unmatched_compounds:
            db.session.commit()

        # A compound with no delivery year of its own takes the earliest one
        # its units state: 53 pages said nothing about delivery while their
        # own units did. Only ever fills an empty value, and only from a year
        # that can be a year (one unit row says 8).
        try:
            db.session.execute(db.text(
                "UPDATE compounds SET delivery_year = ("
                " SELECT MIN(u.delivery_year) FROM units u"
                " WHERE u.compound_id = compounds.id"
                " AND u.delivery_year BETWEEN :lo AND :hi)"
                " WHERE delivery_year IS NULL AND EXISTS ("
                " SELECT 1 FROM units u WHERE u.compound_id = compounds.id"
                " AND u.delivery_year BETWEEN :lo AND :hi)"),
                {"lo": en_content.DELIVERY_YEAR_MIN, "hi": en_content.DELIVERY_YEAR_MAX})
            db.session.commit()
        except Exception:
            db.session.rollback()
            app.logger.warning("delivery year backfill skipped", exc_info=True)

        # One-off corrections (Dec 2026), asked for by the owner: compounds
        # whose own page disagreed with their own units. Each is applied only
        # while the row still holds the old value, so it runs once and never
        # overrides a later edit from the admin.
        #   delivery year -> the earliest year the compound's units state
        #   starting price -> the cheapest unit, where a listed unit was
        #                     cheaper than the "starting" price
        DELIVERY_FIXES = {
            "40-square": (2030, 2029), "creekview": (2030, 2028), "nurai": (2029, 2028),
            "olive-oasis-solare": (2030, 2029), "swan-lake-west": (2030, 2028),
            "talala": (2031, 2029), "vie-collective": (2030, 2028), "eastshire": (2026, 2028),
            "jirian-mountain-view": (2028, 2030), "lagoons-new-capital": (2028, 2029),
            "lasirena-north-coast": (2030, 2028), "lvls-mountain-view": (2028, 2030),
            "stei8ht": (2026, 2029), "the-island-marina-5": (2028, 2029),
            "zahra-morshedy-group": (2028, 2029), "tuban-el-gouna": (2029, 2028),
        }
        PRICE_FIXES = {
            "seashore-hyde-park-north": (8480000, 7497658),
            "salt-north-coast": (9770000, 7916000),
            "zed-east": (11790000, 8900000),
            # Jan 2027: "From" sat below the cheapest unit actually listed, so
            # it now equals that unit. Il Bayou is left alone: one unit only.
            "june": (21823000, 26768000),
            "silversands-north-coast": (8900000, 13200000),
            "tuban-el-gouna": (540000, 552000),
        # Nawy no longer lists 13.65M; the one unit we hold is 28.7M (owner, 2 Jan 2027).
        "il-bayou": (13654075, 28700000),
        }
        # One developer, two spellings (Dec 2026, approved by the owner). The
        # logo row follows the name, so every Modon project gets the logo.
        DEVELOPER_FIXES = {
            "grova-east-hills": ("Hassan Allam Holding", "Hassan Allam Properties"),
            "ras-el-hekma-egypt-modon": ("Modon Properties", "Modon"),
        }
        try:
            for fix_slug, (was, now) in DEVELOPER_FIXES.items():
                db.session.execute(db.text(
                    "UPDATE compounds SET developer = :now WHERE slug = :slug AND developer = :was"),
                    {"now": now, "slug": fix_slug, "was": was})
            db.session.execute(db.text(
                "UPDATE developers SET name = 'Modon' WHERE name = 'Modon Properties' "
                "AND NOT EXISTS (SELECT 1 FROM (SELECT name FROM developers) d WHERE d.name = 'Modon')"))
            db.session.commit()
        except Exception:
            db.session.rollback()
            app.logger.warning("developer name corrections skipped", exc_info=True)
        try:
            for fix_slug, (was, now) in DELIVERY_FIXES.items():
                db.session.execute(db.text(
                    "UPDATE compounds SET delivery_year = :now WHERE slug = :slug AND delivery_year = :was"),
                    {"now": now, "slug": fix_slug, "was": was})
            for fix_slug, (was, now) in PRICE_FIXES.items():
                db.session.execute(db.text(
                    "UPDATE compounds SET min_price = :now WHERE slug = :slug AND min_price = :was"),
                    {"now": now, "slug": fix_slug, "was": was})
            db.session.commit()
        except Exception:
            db.session.rollback()
            app.logger.warning("delivery and price corrections skipped", exc_info=True)

    def _place_slugs():
        """Slugs of the regions and areas that have a page of their own,
        worked out once per request (the footer asks for every area)."""
        from flask import g
        cached = getattr(g, "_place_slugs", None)
        if cached is None:
            # Two grouped queries, not _ar_places(): that loads every
            # compound, and this runs for the footer of every page.
            regions = db.session.query(Compound.location).filter(
                Compound.is_published == True, Compound.location.isnot(None)).distinct().all()
            areas = (db.session.query(Compound.area).filter(
                Compound.is_published == True, Compound.area.isnot(None))
                .group_by(Compound.area)
                .having(db.func.count(Compound.id) >= AR_AREA_MIN_COMPOUNDS).all())
            cached = {slugify(r[0].strip()) for r in regions + areas if (r[0] or "").strip()}
            g._place_slugs = cached
        return cached

    def area_href(name):
        """The area's own page when it has one, else the filtered list."""
        slug = slugify(name or "")
        if slug and slug in _place_slugs():
            return url_for("area_detail", slug=slug)
        return url_for("compounds", area=name)

    app.jinja_env.globals["area_href"] = area_href
    app.jinja_env.globals["price_from"] = en_content.price_from

    # ---------- Speed: cached static files and compressed text ----------
    # Every /static URL carries a short hash of the file, so a browser can
    # keep the file for a year and still get a changed one at once.
    _static_hashes = {}

    @app.url_defaults
    def _static_version(endpoint, values):
        if endpoint != "static" or "filename" not in values or "v" in values:
            return
        name = values["filename"]
        if name not in _static_hashes:
            try:
                import hashlib
                with open(os.path.join(app.static_folder, name), "rb") as handle:
                    _static_hashes[name] = hashlib.md5(handle.read()).hexdigest()[:10]
            except OSError:
                _static_hashes[name] = ""
        if _static_hashes[name]:
            values["v"] = _static_hashes[name]

    GZIP_TYPES = ("text/html", "text/css", "text/plain", "text/xml", "application/xml",
                  "application/json", "application/javascript", "text/javascript",
                  "image/svg+xml", "application/ld+json")

    @app.after_request
    def _cache_and_compress(response):
        path = request.path or ""
        if response.status_code == 200:
            if path.startswith("/static/"):
                response.headers["Cache-Control"] = (
                    "public, max-age=31536000, immutable" if request.args.get("v")
                    else "public, max-age=86400")
            elif path.startswith("/uploads/"):
                # Upload names are random and never reused for another file.
                response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        try:
            if (response.status_code == 200
                    and "gzip" in (request.headers.get("Accept-Encoding") or "").lower()
                    and "Content-Encoding" not in response.headers
                    and (response.mimetype or "") in GZIP_TYPES
                    and request.method != "HEAD"):
                response.direct_passthrough = False
                body = response.get_data()
                if len(body) >= 1024:
                    import gzip
                    response.set_data(gzip.compress(body, compresslevel=6))
                    response.headers["Content-Encoding"] = "gzip"
                    response.headers["Content-Length"] = str(len(response.get_data()))
                    response.headers.add("Vary", "Accept-Encoding")
                    # The compressed body is not byte-for-byte the file.
                    etag = response.headers.get("ETag")
                    if etag and not etag.startswith("W/"):
                        response.headers["ETag"] = "W/" + etag
        except Exception:                                   # noqa: BLE001
            app.logger.warning("could not compress %s", path, exc_info=True)
        return response

    @app.context_processor
    def inject_footer_areas():
        rows = db.session.query(Compound.area, db.func.count(Compound.id)).filter(
            Compound.is_published == True, Compound.area.isnot(None)
        ).group_by(Compound.area).order_by(Compound.area.asc()).all()

        dev_rows = db.session.query(Compound.developer, db.func.count(Compound.id)).filter(
            Compound.is_published == True, Compound.developer.isnot(None)
        ).group_by(Compound.developer).order_by(Compound.developer.asc()).all()

        return {
            "footer_areas": [{"name": r[0], "count": r[1]} for r in rows],
            "footer_developers": [{"name": r[0], "count": r[1]} for r in dev_rows],
        }

    # ---------- Uploaded file serving ----------

    @app.route("/uploads/<path:filename>")
    def uploaded_file(filename):
        return send_from_directory(app.config["UPLOAD_FOLDER"], filename)

    # Safari (macOS/iOS) requests /favicon.ico directly at the domain root as
    # a fallback, independent of the <link rel="icon"> tags in base.html --
    # Chrome doesn't need this and worked fine without it, which is why the
    # favicon showed correctly in Chrome but not Safari. static/img/favicon.ico
    # is a multi-resolution ICO (16/32/48/64px) built from the same brand-mark
    # crop as favicon-32.png/favicon-16.png.
    @app.route("/favicon.ico")
    def favicon_ico():
        return send_from_directory(
            os.path.join(app.root_path, "static", "img"), "favicon.ico",
            mimetype="image/vnd.microsoft.icon",
        )

    # ---------- Sitemap (for Google Search Console) ----------

    @app.route("/sitemap.xml")
    def sitemap():
        # Absolute URLs are built from Config.SITE_URL, not the incoming
        # request's Host header, so this always points at the real domain
        # regardless of how the app was reached.
        base_url = app.config["SITE_URL"].rstrip("/")
        urlset = ET.Element("urlset", xmlns="http://www.sitemaps.org/schemas/sitemap/0.9")

        def add_url(path, lastmod=None, changefreq=None, priority=None):
            el = ET.SubElement(urlset, "url")
            ET.SubElement(el, "loc").text = base_url + path
            if lastmod:
                ET.SubElement(el, "lastmod").text = lastmod.strftime("%Y-%m-%d")
            if changefreq:
                ET.SubElement(el, "changefreq").text = changefreq
            if priority:
                ET.SubElement(el, "priority").text = priority

        # Static pages — no lastmod, there's no real "last modified" signal
        # for a template-driven page (a fabricated one would be worse than none).
        for endpoint, changefreq, priority in [
            ("home", "daily", "1.0"),
            ("compounds", "daily", "0.8"),
            ("new_launches", "daily", "0.8"),
            ("calculator", "weekly", "0.7"),
            ("calculator_ar", "weekly", "0.7"),
            ("resale_listings", "weekly", "0.6"),
            ("rent_listings", "weekly", "0.6"),
            ("sell_property", "monthly", "0.5"),
            ("about", "monthly", "0.4"),
            ("contact", "monthly", "0.4"),
        ]:
            add_url(url_for(endpoint), changefreq=changefreq, priority=priority)

        # Every published compound's own page, except a leftover copy that
        # only redirects to the real one.
        published = Compound.query.filter_by(is_published=True).all()
        for c in published:
            if _duplicate_of(c) is not None:
                continue
            add_url(
                url_for("compound_detail", slug=c.slug),
                lastmod=c.created_at, changefreq="weekly", priority="0.7",
            )

        # English area and developer pages. They were reachable by links but
        # missing here, so Google found them late or not at all.
        for place_slug in _ar_places():
            add_url(url_for("area_detail", slug=place_slug), changefreq="daily", priority="0.8")
        for developer in _ar_developers():
            add_url(url_for("developer_detail", slug=developer["slug"]), changefreq="weekly", priority="0.6")

        # The same compounds in Arabic, and the Arabic index that links them.
        add_url(url_for("home_ar"), changefreq="daily", priority="0.9")
        add_url(url_for("compounds_ar"), changefreq="daily", priority="0.8")
        for place_slug in _ar_places():
            add_url(url_for("area_ar", slug=place_slug), changefreq="daily", priority="0.8")
        for developer in _ar_developers():
            add_url(url_for("developer_ar", slug=developer["slug"]), changefreq="weekly", priority="0.6")
        for c in published:
            if _duplicate_of(c) is not None:
                continue
            add_url(
                url_for("compound_detail_ar", slug=c.slug),
                lastmod=c.created_at, changefreq="weekly", priority="0.7",
            )

        # Every approved Resale/Rent listing's own page.
        for l in Listing.query.filter_by(status="approved").all():
            add_url(
                url_for("listing_detail", listing_id=l.id),
                lastmod=l.reviewed_at or l.submitted_at, changefreq="weekly", priority="0.5",
            )

        xml_bytes = ET.tostring(urlset, encoding="utf-8", xml_declaration=True)
        return Response(xml_bytes, mimetype="application/xml")

    # ---------- Public pages ----------

    # How many launches the homepage row carries (desktop shows the first six
    # as two rows of three; a phone swipes through all of them).
    HOME_LAUNCHES_LIMIT = 12

    def _launches_query():
        """Published compounds that are a launch: flagged as a whole
        (Compound.is_launch) or through at least one unit (Unit.is_launch),
        newest first. The single definition of "a launch" for every page."""
        return (
            Compound.query
            .outerjoin(Unit, Unit.compound_id == Compound.id)
            .filter(
                Compound.is_published == True,
                db.or_(Compound.is_launch == True, Unit.is_launch == True),
            )
            .distinct()
            .order_by(Compound.created_at.desc(), Compound.id.desc())
        )

    @app.route("/")
    def home(lang="en", calc_only=False):
        featured = Compound.query.filter_by(is_featured=True, is_published=True).limit(6).all()
        latest = Compound.query.filter_by(is_published=True).order_by(Compound.created_at.desc()).limit(8).all()

        # Full-bleed promo banner: rotates through the same handpicked
        # (is_featured) pool the "Featured" grid below already uses, one at a
        # time, switching to the next automatically every 2 days -- rather
        # than always showing whichever one the DB happens to return first
        # (no ORDER BY previously, so it was effectively frozen on one
        # compound). Ordered by name for a stable, predictable rotation
        # sequence that doesn't reshuffle if compounds are added/removed from
        # the pool. ROTATION_EPOCH is the day this rotation started -- day 0
        # (today, and the day after) lands on index 0 of the alphabetical
        # list; every 2 days after that it advances to the next one and wraps
        # back to the start once it reaches the end.
        promo_pool = (
            Compound.query.filter_by(is_featured=True, is_published=True)
            .order_by(Compound.name.asc())
            .all()
        )
        promo_compound = None
        if promo_pool:
            ROTATION_EPOCH = date(2026, 8, 29)
            days_elapsed = max(0, (date.today() - ROTATION_EPOCH).days)
            promo_compound = promo_pool[(days_elapsed // 2) % len(promo_pool)]

        # Grouped by the normalized top-level `location` (New Cairo, North
        # Coast, ...) rather than the free-text `area` sub-area column —
        # `area` is scraped/entered per-compound with no normalization, so
        # grouping by it directly produced near-duplicates ("5th Settlement"
        # vs "Fifth Settlement", "North Coast" vs "North Coast-Sahel") and
        # garbage placeholder values ("N/A", "-", even blank) showing up as
        # if they were real areas. `location` is the column meant to already
        # be normalized (see the AREA_TO_LOCATION backfill above), so this
        # also excludes blank/placeholder-looking values defensively in case
        # a row's location was ever set directly to something like that.
        JUNK_LOCATION_VALUES = {"", "n/a", "-", "none", "null"}
        location_rows = (
            db.session.query(Compound.location, db.func.count(Compound.id))
            .filter(Compound.is_published == True, Compound.location.isnot(None))
            .group_by(Compound.location)
            .order_by(db.func.count(Compound.id).desc())
            .all()
        )

        top_areas = []
        for location_name, count in location_rows:
            if (location_name or "").strip().lower() in JUNK_LOCATION_VALUES:
                continue
            # Grab one compound in this location that has a cover image, to represent it visually
            sample = (
                Compound.query
                .filter(
                    Compound.location == location_name,
                    Compound.is_published == True,
                    Compound.cover_image_url.isnot(None),
                    Compound.cover_image_url != "",
                )
                .order_by(photo_first(), Compound.is_featured.desc(), Compound.created_at.desc())
                .first()
            )
            top_areas.append({
                "name": location_name,
                "count": count,
                "cover_image_url": sample.cover_image_url if sample else None,
            })

        # Every region now shows directly in the Top Areas card grid (there
        # are only a handful of real top-level locations) -- no "View all
        # areas" overflow needed; locations_menu naturally ends up empty and
        # that section just doesn't render.
        CARD_LIMIT = len(top_areas)
        all_locations_sorted = top_areas
        top_areas = all_locations_sorted[:CARD_LIMIT]

        # "New Launches" — compounds flagged directly (Compound.is_launch) OR
        # with at least one unit explicitly flagged (Unit.is_launch), most
        # recently added first. Falls back to the old "soonest delivery
        # year" sort if nothing has been flagged yet, so the section never
        # sits empty while launch flags are still being set in the admin.
        # Cap sized to fit however many compounds are genuinely flagged right now
        # (14 as of this change). It's a display cap, not a curation rule -- what
        # belongs in the section is decided by the is_launch flag in the admin, so
        # raise this if more compounds get flagged than it currently allows,
        # otherwise the newest ones silently push older flagged ones out of view.
        # The homepage shows the newest few and links to /new-launches for
        # the rest. The cap is only how many cards a phone has to swipe
        # through here -- the full list has its own page now, so nothing
        # flagged is ever out of reach the way it was when this row was the
        # only place launches appeared.
        new_launches = sorted(_launches_query().all(), key=_no_own_photo)[:HOME_LAUNCHES_LIMIT]
        if not new_launches:
            new_launches = (
                Compound.query
                .filter(Compound.is_published == True)
                .order_by(Compound.delivery_year.asc().nullslast(), Compound.created_at.desc())
                .limit(8)
                .all()
            )

        # "Recommended Units" — most recently added available units across published compounds
        # (Unit has no created_at column, so we use id as a proxy for insertion order)
        recommended_units = (
            Unit.query
            .join(Compound, Unit.compound_id == Compound.id)
            .filter(Unit.is_available == True, Compound.is_published == True)
            .order_by(Unit.id.desc())
            .limit(10)
            .all()
        )

        # Names for the hero search bar's compound autocomplete (datalist)
        all_compound_names = [
            row[0] for row in
            db.session.query(Compound.name).filter(Compound.is_published == True).order_by(Compound.name.asc()).all()
        ]

        # Always pulled fresh from the DB, so a newly added area shows up
        # in the hero search dropdown without any code changes. Distinct
        # `location` values are folded in too, so typing a top-level region
        # like "New Cairo" is offered right alongside its sub-areas.
        all_location_names = {
            row[0] for row in
            db.session.query(Compound.location).filter(Compound.is_published == True).distinct().all()
            if row[0] and row[0].strip().lower() not in JUNK_LOCATION_VALUES
        }
        all_area_names = sorted({a["name"] for a in all_locations_sorted} | all_location_names)

        # Developer names get the same predictive-search treatment
        all_developer_names = sorted({
            row[0] for row in
            db.session.query(Compound.developer).filter(Compound.is_published == True).distinct().all()
            if row[0]
        })

        # Only the locations NOT already shown as a folder card above — the
        # dropdown exists purely to reach the "rest" of them, so it never
        # repeats what's already visible in the scroll row.
        # Alphabetical here (unlike the count-desc order used to pick the top
        # cards above) -- this is a "look one up" dropdown, not a prominence
        # ranking, so A-Z is the more useful order to browse it in.
        locations_menu = [
            {"name": a["name"], "count": a["count"], "cover_image_url": a["cover_image_url"]}
            for a in sorted(all_locations_sorted[CARD_LIMIT:], key=lambda a: a["name"])
        ]

        # Developer name -> logo URL, so property cards can show a real logo
        # instead of just the developer's name when one has been uploaded.
        developer_logos = {
            d.name: d.logo_url
            for d in Developer.query.filter(Developer.logo_url.isnot(None), Developer.logo_url != "").all()
        }

        # "Partnering With Industry Leaders" showcase — deliberately NOT
        # all_developer_names below (that list is for the search autocomplete
        # and is meant to be exhaustive; after the nawy.com import it grew to
        # 100+ names, only a handful of which have a real uploaded logo). A
        # logo showcase should only ever show real logos, never a bare-text
        # fallback pill, so this is the subset of all_developer_names that
        # has one, ranked by published-compound count and capped so the
        # section stays a curated strip rather than a directory dump.
        PARTNER_LOGO_LIMIT = 20
        top_partner_developers = [
            row[0] for row in
            db.session.query(Compound.developer, db.func.count(Compound.id))
            .filter(Compound.is_published == True, Compound.developer.in_(developer_logos.keys()))
            .group_by(Compound.developer)
            .order_by(db.func.count(Compound.id).desc())
            .limit(PARTNER_LOGO_LIMIT)
            .all()
        ]

        # Distinct unit types across published, available units — powers the
        # "Type" dropdown on the homepage Investment Calculator.
        all_unit_types = sorted({
            row[0] for row in
            db.session.query(Unit.unit_type)
            .join(Compound, Unit.compound_id == Compound.id)
            .filter(Compound.is_published == True, Unit.unit_type.isnot(None), Unit.unit_type != "",
                    Unit.unit_type.notin_(NON_RESIDENTIAL_UNIT_TYPES))
            .distinct()
            .all()
        })

        # Distinct delivery years — power the "Delivery" dropdown on the
        # Investment Calculator.
        all_delivery_years = sorted({
            row[0] for row in
            db.session.query(Compound.delivery_year)
            .filter(Compound.is_published == True, Compound.delivery_year.isnot(None))
            .distinct()
            .all()
        })

        # Initial calculator figures shown before the JS has run its first
        # live lookup — computed from the same defaults the down-payment
        # slider / installment field / duration select start at, via the
        # same "price <= down_payment + installment x periods" rule the
        # /api/properties-count endpoint uses, so the panel is already
        # correct on first paint instead of flashing from a placeholder.
        INITIAL_DOWN_PAYMENT = 2000000
        INITIAL_INSTALLMENT = 50000
        INITIAL_DURATION_YEARS = 8
        initial_periods = INITIAL_DURATION_YEARS * 12  # monthly is the default cadence
        initial_max_price = INITIAL_DOWN_PAYMENT + INITIAL_INSTALLMENT * initial_periods

        # Unit.currency == "EGP": down_payment/installment/max_price above are all
        # entered in EGP (the calculator has no currency selector), so a USD-priced
        # unit (e.g. several El Gouna resort compounds, priced in USD on nawy.com
        # and imported with that raw number rather than a converted EGP figure)
        # would otherwise get compared against an EGP threshold as if its price
        # were EGP -- wildly wrong in either direction. Simplest correct fix
        # without inventing an exchange rate: this residential-investment
        # calculator just doesn't match non-EGP units at all; they're still fully
        # visible/searchable elsewhere (compound page, /compounds, chatbot).
        initial_calc_base_query = (
            Unit.query
            .join(Compound, Unit.compound_id == Compound.id)
            .filter(Unit.is_available == True, Compound.is_published == True, Unit.price.isnot(None),
                    Unit.price <= initial_max_price, Unit.unit_type.notin_(NON_RESIDENTIAL_UNIT_TYPES),
                    Unit.currency == "EGP")
        )
        initial_calc_count = initial_calc_base_query.count()
        initial_calc_projects = initial_calc_base_query.with_entities(Compound.id).distinct().count()
        initial_calc_min_price = initial_calc_base_query.with_entities(db.func.min(Unit.price)).scalar()
        # When the down payment alone already covers the cheapest matching unit
        # (common now that budget resort units start well under a typical down
        # payment), there's no meaningful installment to show — surfaced via
        # initial_calc_covered_by_down_payment instead of a misleading near-zero
        # figure. See the identical logic in api_properties_count() below.
        initial_calc_min_installment = None
        initial_calc_covered_by_down_payment = False
        if initial_calc_min_price is not None:
            initial_calc_price_gap = float(initial_calc_min_price) - INITIAL_DOWN_PAYMENT
            if initial_calc_price_gap <= 0:
                initial_calc_covered_by_down_payment = True
            else:
                initial_calc_min_installment = initial_calc_price_gap / initial_periods
        initial_sample_units = _serialize_sample_units(initial_calc_base_query)

        # The Arabic home (/ar) is this same page: same sections, same
        # calculator, with the text and names in Arabic.
        arabic = lang == "ar"
        home_places = _ar_places() if arabic else {}
        home_extra = {}
        if arabic:
            home_extra = {
                "page_lang": "ar", "ar": ar_content,
                "ar_regions": _ar_regions(home_places),
                "ar_areas": sorted((p for p in home_places.values() if not p["is_region"]),
                                   key=lambda p: -len(p["compounds"]))[:14],
                "ar_developers": _ar_developers()[:18],
            }
        return render_template(
            "index.html",
            L=ar_content.HomeText(lang, places=home_places),
            **home_extra,
            calc_only=calc_only,
            # The brand video in the hero. Its words are English, so the
            # Arabic home keeps the photo hero (it can be previewed there
            # with ?preview=hero).
            hero_motion=(not calc_only and (lang == "en" or request.args.get("preview") == "hero")),
            alternates=(
                [("en", app.config["SITE_URL"].rstrip("/") + url_for("calculator")),
                 ("ar", app.config["SITE_URL"].rstrip("/") + url_for("calculator_ar")),
                 ("x-default", app.config["SITE_URL"].rstrip("/") + url_for("calculator"))]
                if calc_only else
                [("en", app.config["SITE_URL"].rstrip("/") + "/"),
                 ("ar", app.config["SITE_URL"].rstrip("/") + url_for("home_ar")),
                 ("x-default", app.config["SITE_URL"].rstrip("/") + "/")]),
            featured=featured,
            promo_compound=promo_compound,
            latest=latest,
            top_areas=top_areas,
            new_launches=new_launches,
            recommended_units=recommended_units,
            all_compound_names=all_compound_names,
            all_area_names=all_area_names,
            all_developer_names=all_developer_names,
            locations_menu=locations_menu,
            developer_logos=developer_logos,
            top_partner_developers=top_partner_developers,
            all_unit_types=all_unit_types,
            all_delivery_years=all_delivery_years,
            initial_down_payment=INITIAL_DOWN_PAYMENT,
            initial_installment=INITIAL_INSTALLMENT,
            initial_duration_years=INITIAL_DURATION_YEARS,
            initial_calc_count=initial_calc_count,
            initial_calc_projects=initial_calc_projects,
            initial_calc_min_price=initial_calc_min_price,
            initial_calc_min_installment=initial_calc_min_installment,
            initial_calc_covered_by_down_payment=initial_calc_covered_by_down_payment,
            initial_sample_units=initial_sample_units,
        )

    # ---------- Investment calculator: live matching-properties count ----------

    # Units don't store a down-payment/installment plan as separate columns —
    # payment_plan is free text scraped from listings (e.g. "140,625
    # Quarterly / 8 Years") and isn't reliable enough to parse for filtering
    # (a sample of real scraped values found cadences beyond monthly/quarterly
    # and a handful of rows that don't match any "amount cadence / N Years"
    # shape at all). So instead of reading an installment plan off the unit,
    # this derives the price a visitor's own terms can reach and filters
    # Unit.price against that — the same math as the old max_price filter,
    # just computed from three inputs instead of taken directly.
    CALC_DURATIONS_YEARS = {5, 6, 7, 8, 10, 12}

    def _calc_periods_and_ceiling(down_payment, installment, cadence, duration_years):
        """Returns (periods, max_price) for the "down payment + installment x
        periods" rule, or (None, None) if installment/duration aren't usable —
        a unit with price P fits when P <= down_payment + installment x periods,
        i.e. the down payment plus every remaining installment covers it."""
        if not installment or duration_years not in CALC_DURATIONS_YEARS:
            return None, None
        periods_per_year = 4 if cadence == "quarterly" else 12
        periods = duration_years * periods_per_year
        return periods, down_payment + installment * periods

    def _serialize_sample_units(query, limit=4):
        """A cheap slice of an already-filtered Unit query — reuses the exact
        same WHERE clause built by the caller (no duplicated filter logic),
        just orders by price and caps the row count, so this is one small
        extra SELECT rather than a second heavy query."""
        units = query.order_by(Unit.price.asc()).limit(limit).all()
        return [
            {
                "compound_name": u.compound.name,
                "compound_name_ar": ar_content.display_name(u.compound),
                "compound_slug": u.compound.slug,
                "unit_type": u.unit_type,
                "unit_type_ar": ar_content.unit_type_ar(u.unit_type),
                "bedrooms": u.bedrooms,
                "bathrooms": u.bathrooms,
                "area_sqm": float(u.area_sqm) if u.area_sqm is not None else None,
                "price": float(u.price) if u.price is not None else None,
                "image_url": showable_photo(u.image_url, u.compound.cover_image_url),
            }
            for u in units
        ]

    @app.route("/api/properties-count")
    def api_properties_count():
        """
        Returns how many published, available units actually fit a visitor's
        own down payment + affordable installment + installment duration
        (plus optional Area / Type / Delivery Year filters) — powers the
        homepage "Plan Your Investment" panel so every figure shown
        (projects, units, starting price, starting installment) reflects the
        real, filtered inventory instead of a static estimate.
        """
        down_payment = request.args.get("down_payment", type=int) or 0
        installment = request.args.get("installment", type=int)
        cadence = request.args.get("cadence", "monthly").strip().lower()
        duration_years = request.args.get("duration_years", type=int)
        area = request.args.get("area", "").strip()
        unit_type = request.args.get("unit_type", "").strip()
        delivery_year = request.args.get("delivery_year", "").strip()

        periods, max_price = _calc_periods_and_ceiling(down_payment, installment, cadence, duration_years)

        # Unit.currency == "EGP": see the identical comment on initial_calc_base_query
        # above -- this calculator's inputs are all EGP, so non-EGP units are
        # excluded from matching rather than compared against an EGP threshold.
        query = (
            Unit.query
            .join(Compound, Unit.compound_id == Compound.id)
            .filter(Unit.is_available == True, Compound.is_published == True, Unit.price.isnot(None),
                    Unit.unit_type.notin_(NON_RESIDENTIAL_UNIT_TYPES), Unit.currency == "EGP")
        )
        if max_price is not None:
            query = query.filter(Unit.price <= max_price)
        if area:
            query = query.filter(db.or_(Compound.area.ilike(f"%{area}%"), Compound.location.ilike(f"%{area}%")))
        if unit_type:
            query = query.filter(Unit.unit_type.ilike(f"%{unit_type}%"))
        if delivery_year:
            query = query.filter(Compound.delivery_year == delivery_year)

        count = query.count()
        projects = query.with_entities(Compound.id).distinct().count()
        min_price = query.with_entities(db.func.min(Unit.price)).scalar()

        # The actual installment the cheapest matching unit would need on
        # these same terms — usually lower than what the visitor said they
        # could afford, which is worth surfacing rather than just echoing
        # their own input back at them. When the down payment alone already
        # covers the cheapest matching unit (common now that budget resort
        # units start well under a typical down payment), there's no
        # meaningful installment to show — surfaced via covered_by_down_payment
        # instead of a misleading near-zero figure like "EGP 0/month".
        min_installment = None
        covered_by_down_payment = False
        if min_price is not None:
            price_gap = float(min_price) - down_payment
            if price_gap <= 0:
                covered_by_down_payment = True
            elif periods:
                min_installment = price_gap / periods

        # Consultancy angle: when no area is picked yet, surface the areas
        # that actually have inventory within reach, so the panel can
        # suggest "Areas within your budget" instead of making the person
        # guess an area before seeing anything.
        suggested_areas = []
        if not area and max_price is not None:
            area_query = (
                Unit.query
                .join(Compound, Unit.compound_id == Compound.id)
                .filter(Unit.is_available == True, Compound.is_published == True,
                        Unit.price.isnot(None), Unit.price <= max_price,
                        Unit.unit_type.notin_(NON_RESIDENTIAL_UNIT_TYPES), Unit.currency == "EGP")
            )
            if unit_type:
                area_query = area_query.filter(Unit.unit_type.ilike(f"%{unit_type}%"))
            rows = (
                area_query.with_entities(Compound.area, db.func.count(Unit.id))
                .group_by(Compound.area)
                .order_by(db.func.count(Unit.id).desc())
                .limit(3)
                .all()
            )
            suggested_areas = [r[0] for r in rows if r[0]]

        sample_units = _serialize_sample_units(query)

        return jsonify({
            "count": count,
            "projects": projects,
            "min_price": min_price,
            "min_installment": min_installment,
            "covered_by_down_payment": covered_by_down_payment,
            "max_price": max_price,
            "suggested_areas": suggested_areas,
            "suggested_areas_ar": [ar_content.area_ar(a) for a in suggested_areas],
            "sample_units": sample_units,
        })

    # ---------- Chatbot: property search via Claude tool use ----------

    CHAT_RESULT_LIMIT = 8

    def _run_query_properties_tool(filters):
        """Executes the query_properties tool call against real inventory --
        same join/is_published/is_available shape as api_properties_count(),
        just filtered by the tool's own filter set instead of the calculator's
        derived price ceiling. Returns a JSON-serializable dict: capped result
        rows (each with a real /compound/<slug> link) plus the true total
        count, so the model can say "showing 8 of 23" instead of implying
        these are the only matches."""
        query = (
            Unit.query
            .join(Compound, Unit.compound_id == Compound.id)
            .filter(Unit.is_available == True, Compound.is_published == True)
        )

        area = (filters.get("area") or "").strip()
        if area:
            query = query.filter(db.or_(Compound.area.ilike(f"%{area}%"), Compound.location.ilike(f"%{area}%")))

        developer = (filters.get("developer") or "").strip()
        if developer:
            query = query.filter(Compound.developer.ilike(f"%{developer}%"))

        unit_type = (filters.get("unit_type") or "").strip()
        if unit_type:
            query = query.filter(Unit.unit_type.ilike(f"%{unit_type}%"))

        min_price = filters.get("min_price")
        if isinstance(min_price, (int, float)):
            query = query.filter(Unit.price >= min_price)

        max_price = filters.get("max_price")
        if isinstance(max_price, (int, float)):
            query = query.filter(Unit.price <= max_price)

        # "At least N bedrooms", not an exact match -- a visitor asking for
        # "3 bedrooms" almost always also wants to see 4- and 5-bedroom units.
        bedrooms = filters.get("bedrooms")
        if isinstance(bedrooms, int):
            query = query.filter(Unit.bedrooms >= bedrooms)

        delivery_year = filters.get("delivery_year")
        if isinstance(delivery_year, int):
            query = query.filter(Compound.delivery_year == delivery_year)

        total_matching = query.count()
        rows = query.order_by(Unit.price.asc()).limit(CHAT_RESULT_LIMIT).all()

        results = [
            {
                "compound_name": u.compound.name,
                "url": url_for("compound_detail", slug=u.compound.slug, _external=False),
                "location": u.compound.location,
                "area": u.compound.area,
                "developer": u.compound.developer,
                "unit_type": u.unit_type,
                "bedrooms": u.bedrooms,
                "bathrooms": u.bathrooms,
                "area_sqm": float(u.area_sqm) if u.area_sqm is not None else None,
                "price": float(u.price) if u.price is not None else None,
                "currency": u.currency,
                "delivery_year": u.compound.delivery_year,
            }
            for u in rows
        ]

        return {
            "total_matching_units": total_matching,
            "showing": len(results),
            "results": results,
        }

    @app.route("/api/chat", methods=["POST"])
    # Each call reaches the Claude API and costs money, so this is the one
    # limit that protects a bill rather than a table. The CSRF token stops
    # another site triggering it; nothing stopped a script that reads the
    # token off the page and loops.
    @limiter.limit(lambda: current_app.config["RATE_LIMIT_AI"])
    def api_chat():
        """Stateless chat turn: the client sends the full conversation history
        (this endpoint keeps nothing server-side -- see the plan discussion:
        no ChatLog table, conversation lives only in the browser tab). Runs at
        most one query_properties round-trip per visitor message -- Claude
        either answers directly or calls the tool once and we feed the real
        result back for a final grounded reply."""
        if not Config.CLAUDE_API_KEY:
            return jsonify({"error": "Chat is not configured."}), 503

        data = request.get_json(silent=True) or {}
        user_message = (data.get("message") or "").strip()
        history = data.get("history") or []

        if not user_message:
            return jsonify({"error": "message is required"}), 400
        if len(user_message) > 2000:
            return jsonify({"error": "message is too long"}), 400
        # Bound how much prior context we forward -- a chat widget conversation
        # shouldn't need more than this to stay coherent, and it caps token
        # spend per request regardless of what the client sends.
        if isinstance(history, list):
            history = history[-20:]
        else:
            history = []

        messages = []
        for turn in history:
            role = turn.get("role")
            content = turn.get("content")
            if role in ("user", "assistant") and isinstance(content, str) and content.strip():
                messages.append({"role": role, "content": content})
        messages.append({"role": "user", "content": user_message})

        client = anthropic.Anthropic(api_key=Config.CLAUDE_API_KEY)

        try:
            response = client.messages.create(
                model=CLAUDE_CHAT_MODEL,
                max_tokens=1024,
                system=CHATBOT_SYSTEM_PROMPT,
                tools=[QUERY_PROPERTIES_TOOL],
                messages=messages,
            )

            if response.stop_reason == "tool_use":
                tool_use_block = next(b for b in response.content if b.type == "tool_use")
                tool_result = _run_query_properties_tool(tool_use_block.input or {})

                messages.append({"role": "assistant", "content": response.content})
                messages.append({
                    "role": "user",
                    "content": [{
                        "type": "tool_result",
                        "tool_use_id": tool_use_block.id,
                        "content": json.dumps(tool_result),
                    }],
                })

                response = client.messages.create(
                    model=CLAUDE_CHAT_MODEL,
                    max_tokens=1024,
                    system=CHATBOT_SYSTEM_PROMPT,
                    tools=[QUERY_PROPERTIES_TOOL],
                    messages=messages,
                )

            reply_text = "".join(b.text for b in response.content if b.type == "text").strip()
            if not reply_text:
                reply_text = "معلش، حصلت مشكلة في صياغة الرد. جرب تاني أو تواصل معانا مباشرة."

            return jsonify({"reply": reply_text})

        except anthropic.APIError as e:
            app.logger.error(f"Claude API error in /api/chat: {e}")
            return jsonify({"error": "Chat is temporarily unavailable. Please try again shortly."}), 502

    # ---------- Smart search: natural-language query -> /compounds filters ----------

    @app.route("/api/smart-search", methods=["POST"])
    # Each call reaches the Claude API and costs money, so this is the one
    # limit that protects a bill rather than a table. The CSRF token stops
    # another site triggering it; nothing stopped a script that reads the
    # token off the page and loops.
    @limiter.limit(lambda: current_app.config["RATE_LIMIT_AI"])
    def api_smart_search():
        """Translates one free-text search query into the same filter shape
        compounds() already reads from the querystring. Never returns search
        results itself -- just the extracted filters, so the client can
        navigate to /compounds?<filters> and let the existing, deterministic
        route/template do the actual (safe, non-LLM) lookup and rendering."""
        if not Config.CLAUDE_API_KEY:
            return jsonify({"error": "Smart search is not configured."}), 503

        data = request.get_json(silent=True) or {}
        query_text = (data.get("query") or "").strip()
        if not query_text:
            return jsonify({"error": "query is required"}), 400
        if len(query_text) > 300:
            return jsonify({"error": "query is too long"}), 400

        client = anthropic.Anthropic(api_key=Config.CLAUDE_API_KEY)

        try:
            response = client.messages.create(
                model=CLAUDE_CHAT_MODEL,
                max_tokens=512,
                system=SMART_SEARCH_SYSTEM_PROMPT,
                tools=[EXTRACT_SEARCH_FILTERS_TOOL],
                tool_choice={"type": "tool", "name": "extract_search_filters"},
                messages=[{"role": "user", "content": query_text}],
            )
            tool_use_block = next(b for b in response.content if b.type == "tool_use")
            extracted = tool_use_block.input or {}
        except anthropic.APIError as e:
            app.logger.error(f"Claude API error in /api/smart-search: {e}")
            return jsonify({"error": "Smart search is temporarily unavailable. Please try again shortly."}), 502

        # Only pass through fields compounds() actually reads, with the same
        # types it expects from a querystring (everything ends up a string).
        filters = {}
        if isinstance(extracted.get("area"), str) and extracted["area"].strip():
            filters["area"] = extracted["area"].strip()
        if isinstance(extracted.get("developer"), str) and extracted["developer"].strip():
            filters["developer"] = extracted["developer"].strip()
        if isinstance(extracted.get("unit_type"), str) and extracted["unit_type"].strip():
            filters["unit_type"] = extracted["unit_type"].strip()
        if isinstance(extracted.get("min_price"), (int, float)):
            filters["min_price"] = str(int(extracted["min_price"]))
        if isinstance(extracted.get("max_price"), (int, float)):
            filters["max_price"] = str(int(extracted["max_price"]))
        if isinstance(extracted.get("bedrooms"), int):
            filters["bedrooms"] = str(extracted["bedrooms"])
        if isinstance(extracted.get("delivery_year"), int):
            filters["delivery_year"] = str(extracted["delivery_year"])

        return jsonify({"filters": filters})

    # ---------- Public read-only API (for external consumers, e.g. Circles) ----------
    #
    # GET-only, no login. Every route below does nothing but SELECT already-
    # public data (is_published compounds / is_available units, the same
    # rows the public site itself shows) -- there is no write path through
    # this section at all, so it can't be used to modify or delete anything
    # regardless of what a caller sends. Rate-limited per IP (see `limiter`
    # near the top of this file) since it's keyless/open to anyone.

    PUBLIC_API_RATE_LIMIT = "60 per minute"

    def _serialize_public_compound(c):
        return {
            "slug": c.slug,
            "name": c.name,
            "developer": c.developer,
            "location": c.location,
            "area": c.area,
            "min_price": float(c.min_price) if c.min_price is not None else None,
            "max_price": float(c.max_price) if c.max_price is not None else None,
            "currency": c.currency,
            "delivery_year": c.delivery_year,
            "cover_image_url": c.cover_image_url,
            "is_launch": bool(c.is_launch),
            "url": url_for("compound_detail", slug=c.slug, _external=True),
        }

    @app.route("/api/public/compounds")
    @limiter.limit(PUBLIC_API_RATE_LIMIT)
    def api_public_compounds():
        try:
            page = max(1, request.args.get("page", 1, type=int) or 1)
        except (TypeError, ValueError):
            page = 1
        per_page = request.args.get("per_page", 50, type=int) or 50
        per_page = max(1, min(per_page, 100))  # hard cap -- no unbounded response size regardless of what's requested

        query = Compound.query.filter_by(is_published=True).order_by(Compound.id.asc())
        total = query.count()
        rows = query.offset((page - 1) * per_page).limit(per_page).all()

        return jsonify({
            "compounds": [_serialize_public_compound(c) for c in rows],
            "page": page,
            "per_page": per_page,
            "total": total,
        })

    @app.route("/api/public/compounds/<slug>/units")
    @limiter.limit(PUBLIC_API_RATE_LIMIT)
    def api_public_compound_units(slug):
        # 404s the same way for "doesn't exist" and "exists but unpublished"
        # -- never confirms an unpublished compound's existence to a caller.
        compound = Compound.query.filter_by(slug=slug, is_published=True).first()
        if not compound:
            return jsonify({"error": "compound not found"}), 404

        units = (
            Unit.query
            .filter_by(compound_id=compound.id, is_available=True)
            .order_by(Unit.price.asc())
            .all()
        )
        return jsonify({
            "compound_slug": compound.slug,
            "units": [
                {
                    "unit_type": u.unit_type,
                    "phase": u.phase,
                    "delivery_year": u.delivery_year,
                    "bedrooms": u.bedrooms,
                    "bathrooms": u.bathrooms,
                    "area_sqm": float(u.area_sqm) if u.area_sqm is not None else None,
                    "price": float(u.price) if u.price is not None else None,
                    "currency": u.currency,
                    "payment_plan": u.payment_plan,
                    "image_url": u.image_url or compound.cover_image_url,
                    "is_launch": bool(u.is_launch),
                }
                for u in units
            ],
        })

    # Where each region's marker sits on the Locations map: one well-known
    # point per region (latitude, longitude). Regions, not compounds: no
    # compound has coordinates of its own yet, and a guessed pin on a single
    # project would be worse than none.
    REGION_COORDS = {
        "New Cairo": (30.03, 31.47),
        "North Coast": (31.03, 28.30),
        "West Cairo": (30.02, 30.97),
        "Ain Sokhna": (29.60, 32.34),
        "New Capital": (30.02, 31.76),
        "Red Sea": (27.39, 33.68),
        "Ras Sudr": (29.59, 32.71),
        "Alexandria": (31.20, 29.92),
    }

    # Pixels to shift a marker by (right, down) so neighbours do not overlap.
    REGION_NUDGE = {"West Cairo": (-30, 6), "New Cairo": (0, -26), "New Capital": (30, 6),
                    "Ain Sokhna": (-12, 14), "Ras Sudr": (22, 10)}

    # Where a sub-area's marker sits once a region is opened on the map. Each
    # point was looked up on OpenStreetMap (1 Jan 2027), except Mostakbal City
    # and Al Dabaa, which are placed from their known position beside the
    # looked-up neighbours. A sub-area that is not here (no reliable point, or
    # the "area" is really one project's name) simply has no marker: it is
    # still counted in its region and listed on the region's page.
    AREA_COORDS = {
        "Ras El Hekma": (31.085, 28.028),
        "Sidi Abdel Rahman": (30.965, 28.743),
        "Al Alamein": (30.860, 28.937),
        "Al Dabaa": (31.030, 28.440),
        "Marsa Matrouh": (31.356, 27.240),
        "5th Settlement": (30.004, 31.425),
        "Mostakbal City": (30.090, 31.710),
        "El Shorouk": (30.149, 31.629),
        "New Heliopolis": (30.118, 31.693),
        "New Zayed": (30.070, 30.880),
        "El Sheikh Zayed": (30.048, 30.983),
        "6th of October City": (29.972, 30.941),
        "El Gouna": (27.399, 33.674),
        "Soma Bay": (26.835, 33.942),
        "Sahl Hasheesh": (27.048, 33.887),
    }

    def _apply_maps_link(compound):
        """Sets or clears a compound's point from the admin form's map field.
        A link that gives no point inside Egypt changes nothing and says so."""
        if "maps_link" not in request.form:
            return
        raw = request.form.get("maps_link", "").strip()
        if not raw:
            compound.latitude = compound.longitude = None
            return
        if compound.latitude is not None and raw == f"{compound.latitude}, {compound.longitude}":
            return
        spot = coords_from_maps_link(raw)
        if spot is None:
            flash("The map link was not saved: no location inside Egypt could be read from it. "
                  "Open the project in Google Maps, use Share > Copy link, and paste that.", "error")
            return
        compound.latitude, compound.longitude = spot

    @app.route("/locations")
    def locations():
        # Group by the top-level `location` column (e.g. "New Cairo", "North
        # Coast"). Compounds that don't have `location` set yet fall back to
        # their `area` value, so nothing silently disappears from this page
        # while any stragglers are still being backfilled.
        location_expr = db.func.coalesce(Compound.location, Compound.area)

        rows = (
            db.session.query(location_expr.label("location_name"), db.func.count(Compound.id))
            .filter(Compound.is_published == True, location_expr.isnot(None))
            .group_by("location_name")
            .order_by("location_name")
            .all()
        )

        location_list = []
        for location_name, count in rows:
            sample = (
                Compound.query
                .filter(
                    location_expr == location_name,
                    Compound.is_published == True,
                    Compound.cover_image_url.isnot(None),
                    Compound.cover_image_url != "",
                )
                .order_by(photo_first(), Compound.is_featured.desc(), Compound.created_at.desc())
                .first()
            )
            # Sub-areas are no longer listed inline here -- this page shows only
            # the main regions; clicking one goes to location_areas() below for
            # its actual sub-area cards, so there's no need to compute them twice.
            location_list.append({
                "name": location_name,
                "count": count,
                "cover_image_url": sample.cover_image_url if sample else None,
            })

        # The area map: one marker per region that has a known point.
        map_preview = True
        map_points = []
        # Opening a region shows its sub-areas, and every project in it that
        # has a point of its own (from a Google Maps link in the admin).
        map_drill = True
        sub_areas = {}
        region_spots = {}
        for c in (Compound.query
                  .filter(Compound.is_published == True, Compound.latitude.isnot(None),
                          Compound.longitude.isnot(None))
                  .order_by(Compound.name).all()):
            region_spots.setdefault(c.location or c.area, []).append(
                {"name": c.name, "lat": c.latitude, "lng": c.longitude,
                 "url": url_for("compound_detail", slug=c.slug)})
        if map_drill:
            area_rows = (
                db.session.query(location_expr.label("location_name"), Compound.area,
                                 db.func.count(Compound.id))
                .filter(Compound.is_published == True, Compound.area.isnot(None), Compound.area != "")
                .group_by("location_name", Compound.area)
                .all()
            )
            for location_name, area_name, n in area_rows:
                spot = AREA_COORDS.get(area_name)
                if spot and area_name != location_name:
                    sub_areas.setdefault(location_name, []).append(
                        {"name": area_name, "count": n, "lat": spot[0], "lng": spot[1],
                         "url": area_href(area_name)})
        if map_preview:
            for loc in location_list:
                spot = REGION_COORDS.get(loc["name"])
                if spot:
                    dx, dy = REGION_NUDGE.get(loc["name"], (0, 0))
                    areas = sorted(sub_areas.get(loc["name"], []), key=lambda a: -a["count"])
                    map_points.append({"name": loc["name"], "count": loc["count"], "lat": spot[0],
                                       "lng": spot[1], "dx": dx, "dy": dy,
                                       "url": area_href(loc["name"]),
                                       "areas": areas if len(areas) >= 2 else [],
                                       "spots": region_spots.get(loc["name"], [])})
        return render_template("locations.html", locations=location_list,
                               map_preview=map_preview, map_points=map_points, map_drill=map_drill)

    @app.route("/compounds")
    def compounds():
        # Filters can be multi-select (areas) or single-value (developer, delivery_year, price range)
        selected_areas = request.args.getlist("area")
        selected_developer = request.args.get("developer", "").strip()
        selected_unit_type = request.args.get("unit_type", "").strip()
        selected_bedrooms = request.args.get("bedrooms", "").strip()
        min_price = request.args.get("min_price", "").strip()
        max_price = request.args.get("max_price", "").strip()
        delivery_year = request.args.get("delivery_year", "").strip()
        search_query = request.args.get("q", "").strip()
        # Display-only: the original free-text smart-search query, carried
        # through purely so the page can show "Results for: '...'" -- it does
        # not participate in filtering itself (the extracted filters already
        # arrived as normal area/developer/... params by the time we get here).
        nl_query = request.args.get("nl_q", "").strip()

        query = Compound.query.filter_by(is_published=True)

        if search_query:
            query = query.filter(Compound.name.ilike(f"%{search_query}%"))

        if selected_areas:
            area_filters = []
            for a in selected_areas:
                if not a:
                    continue
                # Matching against both `area` and `location` means typing a
                # top-level region (e.g. "New Cairo") also returns compounds
                # whose sub-area is "Mostakbal City" or "New Heliopolis",
                # without needing a separate locations page.
                area_filters.append(Compound.area.ilike(f"%{a}%"))
                area_filters.append(Compound.location.ilike(f"%{a}%"))
            if area_filters:
                query = query.filter(db.or_(*area_filters))

        if selected_developer:
            query = query.filter(Compound.developer.ilike(f"%{selected_developer}%"))

        # unit_type and bedrooms both live on Unit, not Compound -- joined
        # (and distinct()'d) once here if either is present, rather than each
        # doing its own .join(), which would join Unit twice and error out.
        if selected_unit_type or selected_bedrooms:
            query = query.join(Unit, Unit.compound_id == Compound.id)
            if selected_unit_type:
                query = query.filter(Unit.unit_type.ilike(f"%{selected_unit_type}%"))
            if selected_bedrooms:
                try:
                    # "At least N bedrooms" -- matches query_properties' chatbot
                    # tool semantics (see QUERY_PROPERTIES_TOOL), not an exact count.
                    query = query.filter(Unit.bedrooms >= int(selected_bedrooms))
                except ValueError:
                    pass
            query = query.distinct()

        if delivery_year:
            query = query.filter(Compound.delivery_year == delivery_year)

        # This filter's inputs are entered in EGP with no currency selector, so a
        # USD-priced compound (see NON_RESIDENTIAL_UNIT_TYPES's neighboring comment
        # in api_properties_count() for the same underlying issue) is excluded
        # from EGP price-range filtering entirely rather than compared against an
        # EGP threshold as if its min/max_price were EGP -- it's still fully
        # visible/browsable via every other filter or a direct link.
        if min_price:
            try:
                query = query.filter(Compound.max_price >= int(min_price), Compound.currency == "EGP")
            except ValueError:
                pass

        if max_price:
            try:
                query = query.filter(Compound.min_price <= int(max_price), Compound.currency == "EGP")
            except ValueError:
                pass

        # Sorted here, not in SQL: this query can be DISTINCT (see above), and
        # Postgres refuses ORDER BY on an expression outside a DISTINCT's
        # select list. sorted() is stable, so names stay alphabetical within
        # each half.
        all_compounds = sorted(query.order_by(Compound.name.asc()).all(), key=_no_own_photo)

        # One screenful at a time. The whole list on one page had grown to
        # 1.2 MB of HTML and two seconds on a phone.
        per_page = app.config["COMPOUNDS_PER_PAGE"]
        total = len(all_compounds)
        pages = max(1, -(-total // per_page))
        try:
            page = int(request.args.get("page", "1"))
        except ValueError:
            page = 1
        page = min(max(page, 1), pages)
        page_compounds = all_compounds[(page - 1) * per_page: page * per_page]

        def page_url(number):
            args = request.args.to_dict(flat=False)
            args.pop("page", None)
            if number > 1:
                args["page"] = [str(number)]
            return url_for("compounds", **args)

        # Page numbers to show: first, last, and two either side of this one.
        wanted = sorted({1, pages, *range(max(1, page - 2), min(pages, page + 2) + 1)})
        pager, previous = [], 0
        for number in wanted:
            if number - previous > 1:
                pager.append(None)          # a gap, drawn as an ellipsis
            pager.append(number)
            previous = number

        # Options for the filter sidebar
        areas = sorted({row[0] for row in db.session.query(Compound.area).distinct() if row[0]})
        developers = sorted({row[0] for row in db.session.query(Compound.developer).distinct() if row[0]})
        delivery_years = sorted(
            {row[0] for row in db.session.query(Compound.delivery_year).distinct() if row[0]}
        )

        # When exactly one filter is active and it's a top-level region (e.g.
        # "North Coast", picked from the homepage Top Areas widget or
        # /locations) rather than an already-specific sub-area, show that
        # region's real sub-areas as a filter bar above the results -- same
        # page, no separate drill-down page. Clicking a chip re-filters this
        # same /compounds view by that sub-area instead of navigating away.
        sub_area_bar = []
        if len(selected_areas) == 1 and selected_areas[0]:
            current = selected_areas[0].strip()
            is_main_region = (
                db.session.query(Compound.id)
                .filter(db.func.lower(Compound.location) == current.lower(), Compound.is_published == True)
                .first()
                is not None
            )
            if is_main_region:
                sub_area_rows = (
                    db.session.query(Compound.area, db.func.count(Compound.id))
                    .filter(
                        db.func.lower(Compound.location) == current.lower(),
                        Compound.is_published == True,
                        Compound.area.isnot(None), Compound.area != "",
                    )
                    .group_by(Compound.area)
                    .order_by(db.func.count(Compound.id).desc())
                    .all()
                )
                sub_area_bar = [{"name": r[0], "count": r[1]} for r in sub_area_rows]

        return render_template(
            "compounds.html",
            total=total, page=page, pages=pages, pager=pager, page_url=page_url,
            # Only the unfiltered list has an Arabic twin (/ar/compounds).
            alternates=([] if request.query_string else [
                ("en", app.config["SITE_URL"].rstrip("/") + url_for("compounds")),
                ("ar", app.config["SITE_URL"].rstrip("/") + url_for("compounds_ar")),
                ("x-default", app.config["SITE_URL"].rstrip("/") + url_for("compounds"))]),
            compounds=page_compounds,
            areas=areas,
            developers=developers,
            delivery_years=delivery_years,
            selected_areas=selected_areas,
            selected_developer=selected_developer,
            selected_unit_type=selected_unit_type,
            selected_bedrooms=selected_bedrooms,
            min_price=min_price,
            max_price=max_price,
            selected_delivery_year=delivery_year,
            search_query=search_query,
            nl_query=nl_query,
            sub_area_bar=sub_area_bar,
        )

    # ---------- SEO: what each page tells a search engine about itself ----------
    #
    # Search Console showed 15 pages indexed and 337 "Discovered - currently
    # not indexed". Every compound page was sending the same meta description
    # (the consultancy's own blurb) under a title of just "<name> — Meleven
    # Consultancy", so 350 pages described themselves identically and none
    # carried the words people actually search: the developer, the area,
    # "prices", "payment plan". Everything below builds those from the row.

    SEO_TITLE_LIMIT = 65          # roughly what a result shows before "..."
    SEO_DESCRIPTION_LIMIT = 160

    def _seo_clip(text, limit):
        text = re.sub(r"\s+", " ", text or "").strip()
        if len(text) <= limit:
            return text
        return text[:limit - 1].rsplit(" ", 1)[0].rstrip(" ,;:.—-") + "…"

    def _seo_money(value):
        """6967000 -> '6.97M', 880000 -> '880K'. A snippet has no room for
        '6,967,000', and nobody searches the exact figure."""
        if value is None:
            return ""
        n = float(value)
        if n >= 1_000_000:
            return f"{n / 1_000_000:.2f}".rstrip("0").rstrip(".") + "M"
        if n >= 1_000:
            return f"{round(n / 1_000):d}K"
        return f"{int(n)}"

    def _seo_place(c):
        """'Ras El Hekma, North Coast' -- area first, because that is what
        people type. Empty when the compound's own name already says it
        ('Ogami Ras El Hekma'), so the title never repeats itself."""
        area, location = (c.area or "").strip(), (c.location or "").strip()
        parts = [area] if area else []
        if location and location.lower() != area.lower():
            parts.append(location)
        name = (c.name or "").lower()
        return ", ".join(x for x in parts if x.lower() not in name)

    def _absolute_url(path_or_url):
        value = (path_or_url or "").strip()
        if not value:
            return ""
        if value.startswith("/"):
            return app.config["SITE_URL"].rstrip("/") + value
        return value

    def _compound_seo(c):
        name = (c.name or "").strip()
        developer = (c.developer or "").strip()
        place = _seo_place(c)

        # 'Palm Hills Developments' -> 'Palm Hills' in the TITLE only, where
        # every character counts; the description keeps the full name.
        short_developer = re.sub(r"\s+(Developments?|Developers)$", "", developer, flags=re.I).strip()
        area = (c.area or "").strip()
        area_only = area if area and area.lower() not in name.lower() else ""

        def subject_with(dev):
            return name + (f" by {dev}" if dev and dev.lower() not in name.lower() else "")

        def placed(text, where):
            return text + (f", {where}" if where else "")

        tail = " — Prices & Payment Plans"
        # Most informative first; each later line gives up the least useful
        # part still present. The area outlives the developer's full name:
        # "Badya October Gardens" is searched far more than "Badya Developments".
        candidates = [
            placed(subject_with(developer), place) + tail + " | Meleven",
            placed(subject_with(developer), place) + tail,
            placed(subject_with(short_developer), place) + tail,
            placed(subject_with(short_developer), area_only) + tail,
            placed(name, area_only) + tail,
            subject_with(short_developer) + tail,
            name + tail,
            name + " — Prices",
        ]
        title = next((t for t in candidates if len(t) <= SEO_TITLE_LIMIT), _seo_clip(name, SEO_TITLE_LIMIT))

        subject = subject_with(developer)
        currency = c.currency or "EGP"
        opening = subject + (f" in {place}" if place else "") + "."
        closing = ("Payment plans and availability from Meleven Consultancy."
                   if c.min_price is not None else
                   "Ask Meleven Consultancy for prices and payment plans.")
        optional = []          # in the order they should read
        if c.is_launch:
            optional.append((2, "New launch."))
        if c.min_price is not None:
            price = f"Prices from {_seo_money(c.min_price)} {currency}"
            if c.max_price is not None and c.max_price != c.min_price:
                price += f" to {_seo_money(c.max_price)}"
            optional.append((1, price + "."))
        types = []
        for u in c.units:
            t = (u.unit_type or "").strip()
            if t and t not in types:
                types.append(t)
        if types:
            optional.append((3, ", ".join(types[:4]) + (" and more" if len(types) > 4 else "") + "."))
        if c.delivery_year:
            optional.append((4, f"Delivery {c.delivery_year}."))
        # Whole sentences only: a snippet that ends "Payment plans…" reads as
        # broken. Keep adding by priority (price first) while the result fits.
        kept = set()
        for priority, sentence in sorted(optional):
            trial = [opening] + [s2 for p2, s2 in optional if p2 in kept or p2 == priority] + [closing]
            if len(" ".join(trial)) <= SEO_DESCRIPTION_LIMIT:
                kept.add(priority)
        description = _seo_clip(
            " ".join([opening] + [s2 for p2, s2 in optional if p2 in kept] + [closing]),
            SEO_DESCRIPTION_LIMIT)

        url = app.config["SITE_URL"].rstrip("/") + url_for("compound_detail", slug=c.slug)
        image = _absolute_url(showable_photo(c.cover_image_url))
        listing = {
            "@context": "https://schema.org",
            "@type": "RealEstateListing",
            "name": name,
            "url": url,
            "description": description,
            "mainEntity": {
                "@type": "Residence",
                "name": name,
                "address": {
                    "@type": "PostalAddress",
                    "addressLocality": (c.area or c.location or "").strip(),
                    "addressRegion": (c.location or "").strip(),
                    "addressCountry": "EG",
                },
            },
        }
        if image:
            listing["image"] = image
        if developer:
            listing["provider"] = {"@type": "Organization", "name": developer}
        if c.min_price is not None:
            listing["offers"] = {
                "@type": "AggregateOffer",
                "priceCurrency": currency,
                "lowPrice": float(c.min_price),
                "highPrice": float(c.max_price if c.max_price is not None else c.min_price),
            }
            if c.units:
                listing["offers"]["offerCount"] = len(c.units)
        breadcrumbs = {
            "@context": "https://schema.org",
            "@type": "BreadcrumbList",
            "itemListElement": [
                {"@type": "ListItem", "position": 1, "name": "Home",
                 "item": app.config["SITE_URL"].rstrip("/") + "/"},
                {"@type": "ListItem", "position": 2, "name": "Properties",
                 "item": app.config["SITE_URL"].rstrip("/") + url_for("compounds")},
                {"@type": "ListItem", "position": 3, "name": name, "item": url},
            ],
        }
        faq = en_content.faq(c)
        structured = [listing, breadcrumbs]
        if faq:
            structured.append(en_content.faq_markup(faq))
        return {"title": title, "description": description, "image": image,
                "structured_data": structured, "faq": faq}

    def _duplicate_of(c):
        """The real compound when `c` is a leftover copy of it, else None.

        A copy is a row whose slug only exists because the plain one was taken
        ('creekview-2' beside 'creekview'), with the same name and no units of
        its own. Two addresses for one project split its weight with Google
        and one of them shows an empty page, so the copy sends visitors to the
        real one. The row itself is left alone."""
        named = SAME_PROJECT_SLUGS.get(c.slug or "")
        if named and not c.units:
            # Confirmed by the owner to be the same project under a launch name.
            original = Compound.query.filter_by(slug=named, is_published=True).first()
            return original if original is not None and original.id != c.id else None
        match = re.match(r"^(.*)-\d+$", c.slug or "")
        if not match or c.units:
            return None
        original = Compound.query.filter_by(slug=match.group(1), is_published=True).first()
        if original is None or original.id == c.id:
            return None
        same_name = (original.name or "").strip().lower() == (c.name or "").strip().lower()
        return original if same_name and original.units else None

    def _developer_seo(developer_name, compounds):
        count = len(compounds)
        title = next(
            (t for t in (f"{developer_name} Projects in Egypt — Prices & Payment Plans | Meleven",
                         f"{developer_name} Projects — Prices & Payment Plans",
                         f"{developer_name} Projects in Egypt")
             if len(t) <= SEO_TITLE_LIMIT),
            _seo_clip(developer_name, SEO_TITLE_LIMIT))
        areas = []
        for c in compounds:
            a = (c.area or c.location or "").strip()
            if a and a not in areas:
                areas.append(a)
        sentence = f"{count} {developer_name} project{'s' if count != 1 else ''}"
        if areas:
            sentence += " in " + ", ".join(areas[:3])
        names = ", ".join(c.name for c in compounds[:3])
        prices = [c.min_price for c in compounds if c.min_price is not None]
        parts = [sentence + (f": {names}." if names else ".")]
        if prices:
            currencies = {c.currency or "EGP" for c in compounds if c.min_price is not None}
            if len(currencies) == 1:
                parts.append(f"Prices from {_seo_money(min(prices))} {currencies.pop()}.")
        parts.append("Compare prices and payment plans with Meleven Consultancy.")
        return {"title": title, "description": _seo_clip(" ".join(parts), SEO_DESCRIPTION_LIMIT)}

    # ---------- Analytics: counting leads, not page views ----------
    #
    # Google Analytics was installed but recorded zero "key events": it could
    # say how many people came, never how many of them asked about a property.
    # A lead form posts and redirects, so the event cannot be fired from the
    # form itself -- and the spam traps answer bots with the same thank-you
    # message without saving anything. So the event hangs on the one thing that
    # is true only for a real enquiry: a Lead row was committed.

    def _note_lead_for_analytics(lead):
        """Remember, for the visitor's next page only, that their enquiry was
        saved. Leads held for review (a link in the message) are left out:
        most of those are spam, and counting them would inflate the number an
        ad budget gets judged by."""
        if getattr(lead, "flagged", False):
            return
        source = (lead.source_page or "").strip()
        kind, _, item = source.partition(":")
        session["ga_lead"] = {"lead_source": kind or "unknown", "lead_item": item}

    @app.context_processor
    def inject_analytics():
        # No analytics at all for a logged-in admin: the owner checking the
        # site was most of its "traffic".
        enabled = not session.get("admin_logged_in")
        lead = None
        # Hand the pending lead to exactly one public page. Admin pages do not
        # load analytics, so they must not consume it.
        if enabled and not (request.endpoint or "").startswith("admin"):
            lead = session.pop("ga_lead", None)
        return {"analytics_enabled": enabled, "ga_lead": lead}

    # Parameters that identify a visitor or a campaign, never a page. Matched
    # as whole names, plus the utm_ family by prefix -- utm_source, utm_medium,
    # utm_campaign, utm_term, utm_content and the ones analytics tools keep
    # inventing (utm_id, utm_source_platform...).
    CANONICAL_DROP_PARAMS = {
        "fbclid",        # Facebook
        "gclid", "dclid", "gbraid", "wbraid",   # Google Ads
        "msclkid",       # Microsoft Ads
        "ttclid",        # TikTok
        "igshid",        # Instagram
        "mc_cid", "mc_eid",                      # Mailchimp
        "ref", "ref_src",                        # generic referral tags
        "_ga", "_gl",                            # Google Analytics linker
        "yclid", "twclid", "li_fat_id",
        # /latest's referral code and single-project highlight. Every member's
        # share link is the same page, so without these the canonical would
        # fork into one "original" per member -- and would print the code
        # into the markup of a page the code is not supposed to be read off.
        "v", "p",
    }
    CANONICAL_DROP_PREFIXES = ("utm_",)

    def _canonical_for(path, args):
        """The absolute URL a page should name as its own, with tracking
        parameters removed and the rest kept in a stable order.

        Sorted on purpose: ?area=X&type=Y and ?type=Y&area=X are one page, and
        a canonical that differs by argument order defeats itself. Repeated
        values are preserved -- ?type=Villa&type=Chalet is two filters, not a
        duplicate.
        """
        kept = []
        for key in sorted(args.keys()):
            low = key.lower()
            if low in CANONICAL_DROP_PARAMS or low.startswith(CANONICAL_DROP_PREFIXES):
                continue
            for value in args.getlist(key):
                kept.append((key, value))
        base = app.config["SITE_URL"].rstrip("/") + path
        return base + ("?" + urlencode(kept) if kept else "")

    @app.context_processor
    def inject_canonical_url():
        # Built from SITE_URL, not from the request: the same page reached as
        # http://, through the Render hostname or through Cloudflare would
        # otherwise each announce itself as the canonical copy.
        #
        # The query string is KEPT, because /compounds?area=North+Coast is a
        # different page with its own title and description and should be
        # indexed as itself -- but tracking parameters are stripped first. A
        # link shared from Facebook arrives as ?area=X&fbclid=..., and without
        # this every share would mint one more "canonical" copy of the same
        # listing page, which is the exact duplication a canonical exists to
        # prevent.
        return {"canonical_url": _canonical_for(request.path, request.args)}

    @app.context_processor
    def inject_site_identity():
        """What the structured data says this business is. The home URL comes
        from SITE_URL for the same reason the canonical does: request.url_root
        would announce whatever hostname the visitor happened to arrive on."""
        return {
            "site_home_url": app.config["SITE_URL"].rstrip("/") + "/",
            "site_social_profiles": app.config.get("SITE_SOCIAL_PROFILES") or [],
        }

    @app.route("/robots.txt")
    def robots_txt():
        lines = [
            "User-agent: *",
            "Allow: /",
            "Disallow: /admin",
            "Disallow: /api/",
            "",
            f"Sitemap: {app.config['SITE_URL'].rstrip('/')}/sitemap.xml",
            "",
        ]
        return Response("\n".join(lines), mimetype="text/plain")

    @app.route("/new-launches")
    def new_launches():
        """Every launch on one page, as a plain grid: photo on top, then area,
        name, developer and starting price underneath. The homepage row only
        ever showed three of them on a desktop."""
        launches = sorted(_launches_query().all(), key=_no_own_photo)
        # Area chips, most launches first; 'area' falls back to the region for
        # the few rows that have no area.
        counts = {}
        for c in launches:
            place = (c.area or c.location or "").strip()
            if place:
                counts[place] = counts.get(place, 0) + 1
        areas = [name for name, _ in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]
        selected_area = request.args.get("area", "").strip()
        if selected_area and selected_area not in counts:
            selected_area = ""          # an unknown area shows everything, not an empty page
        shown = [c for c in launches
                 if not selected_area or (c.area or c.location or "").strip() == selected_area]
        logos = {d.name: d.logo_url for d in Developer.query.all() if (d.logo_url or "").strip()}
        return render_template(
            "new_launches.html",
            launches=shown, total=len(launches), areas=areas, area_counts=counts,
            selected_area=selected_area, developer_logos=logos,
        )

    @app.route("/compound/<slug>")
    def compound_detail(slug):
        compound = Compound.query.filter_by(slug=slug, is_published=True).first_or_404()
        original = _duplicate_of(compound)
        if original is not None:
            return redirect(url_for("compound_detail", slug=original.slug), code=301)
        return render_template("compound_detail.html", compound=compound, seo=_compound_seo(compound),
                               overview=en_content.overview(compound) if en_content.is_thin(compound) else [],
                               tidy=en_content.tidy, restates=en_content.restates(compound),
                               alternates=_compound_alternates(compound),
                               gallery=compound_gallery(compound),
                               unit_groups=unit_groups(compound),
                               contact_about=compound.name,
                               contact_number=compound.contact_whatsapp,
                               contact_phone=compound.contact_phone,
                               stats=en_content.stats(compound),
                               bar_price=(en_content.full_money(compound.min_price, compound.currency)
                                          if compound.min_price is not None else ""))

    # ---------- Arabic pages (/ar/...) ----------
    # Buyers here search in Arabic, and an English page cannot match an Arabic
    # search. These pages are built from the same rows as the English ones,
    # with Arabic names and wording from ar_content.

    def _site(path):
        return app.config["SITE_URL"].rstrip("/") + path

    def _compound_alternates(c):
        """hreflang pairs, so Google shows each searcher the page in their
        language and does not treat the two as duplicates."""
        english = _site(url_for("compound_detail", slug=c.slug))
        arabic = _site(url_for("compound_detail_ar", slug=c.slug))
        return [("en", english), ("ar", arabic), ("x-default", english)]

    def _compound_seo_ar(c):
        kind = ar_content.kind_ar(c)
        name = ar_content.display_name(c)
        english = (c.name or "").strip()
        developer = ar_content.developer_ar(c.developer)
        place = ar_content.place_ar(c)
        area = ar_content.area_ar(c.area) or ar_content.location_ar(c.location)
        year = datetime.now().year
        brand = ar_content.BRAND_AR

        subject = f"{kind} {name}"
        tail = f" - الأسعار وأنظمة السداد {year}"
        with_area = subject + (f" {area}" if area and area not in name else "")
        candidates = [
            with_area + (f" {developer}" if developer and developer not in name else "") + tail + f" | {brand}",
            with_area + tail + f" | {brand}",
            with_area + tail,
            subject + tail,
            subject + f" - الأسعار {year}",
            subject,
        ]
        title = next((t for t in candidates if len(t) <= SEO_TITLE_LIMIT), _seo_clip(subject, SEO_TITLE_LIMIT))

        opening = f"أسعار {kind} {name}"
        if english and english != name:
            opening += f" ({english})"
        if developer:
            opening += f" من {developer}"
        if place:
            opening += f" في {place}"
        opening += "."
        optional = []
        if c.min_price is not None:
            optional.append((1, f"تبدأ من {ar_content.money_ar(c.min_price, c.currency)}."))
        plan = ar_content.plan_summary_ar(c)
        if plan:
            optional.append((2, plan + "."))
        types = ar_content.unit_types_ar(c)
        if types:
            optional.append((3, "، ".join(types[:4]) + "."))
        if c.delivery_year:
            optional.append((4, f"استلام {c.delivery_year}."))
        closing = f"تواصل مع {brand} للاستشارات العقارية."
        kept = set()
        for priority, sentence in sorted(optional):
            trial = [opening] + [s2 for p2, s2 in optional if p2 in kept or p2 == priority] + [closing]
            if len(" ".join(trial)) <= SEO_DESCRIPTION_LIMIT:
                kept.add(priority)
        description = _seo_clip(
            " ".join([opening] + [s2 for p2, s2 in optional if p2 in kept] + [closing]),
            SEO_DESCRIPTION_LIMIT)

        url = _site(url_for("compound_detail_ar", slug=c.slug))
        image = _absolute_url(showable_photo(c.cover_image_url))
        listing = {
            "@context": "https://schema.org",
            "@type": "RealEstateListing",
            "name": f"{kind} {name}",
            "alternateName": english,
            "inLanguage": "ar",
            "url": url,
            "description": description,
        }
        if image:
            listing["image"] = image
        if developer:
            listing["provider"] = {"@type": "Organization", "name": developer}
        if c.min_price is not None:
            listing["offers"] = {
                "@type": "AggregateOffer",
                "priceCurrency": c.currency or "EGP",
                "lowPrice": float(c.min_price),
                "highPrice": float(c.max_price if c.max_price is not None else c.min_price),
            }
        breadcrumbs = {
            "@context": "https://schema.org",
            "@type": "BreadcrumbList",
            "itemListElement": [
                {"@type": "ListItem", "position": 1, "name": "الرئيسية", "item": _site("/")},
                {"@type": "ListItem", "position": 2, "name": "المشروعات",
                 "item": _site(url_for("compounds_ar"))},
                {"@type": "ListItem", "position": 3, "name": name, "item": url},
            ],
        }
        faq = ar_content.faq_ar(c)
        structured = [listing, breadcrumbs]
        if faq:
            structured.append({
                "@context": "https://schema.org",
                "@type": "FAQPage",
                "inLanguage": "ar",
                "mainEntity": [
                    {"@type": "Question", "name": question,
                     "acceptedAnswer": {"@type": "Answer", "text": answer}}
                    for question, answer in faq
                ],
            })
        return {"title": title, "description": description, "image": image,
                "structured_data": structured, "faq": faq}

    @app.route("/ar/compound/<slug>")
    def compound_detail_ar(slug):
        compound = Compound.query.filter_by(slug=slug, is_published=True).first_or_404()
        original = _duplicate_of(compound)
        if original is not None:
            return redirect(url_for("compound_detail_ar", slug=original.slug), code=301)
        return render_template(
            "compound_detail_ar.html", compound=compound, ar=ar_content, page_lang="ar",
            seo=_compound_seo_ar(compound), alternates=_compound_alternates(compound),
            places=_ar_places(), gallery=compound_gallery(compound),
            contact_about=ar_content.display_name(compound),
            contact_number=compound.contact_whatsapp,
            contact_phone=compound.contact_phone,
            stats=en_content.stats(compound, "ar"),
            bar_price=(ar_content.full_money_ar(compound.min_price, compound.currency)
                       if compound.min_price is not None else ""))

    # An area gets its own Arabic page once it holds this many compounds. Below
    # that the "area" is usually one project's own name (Azha, Baymount) and a
    # page for it would only repeat that project's page.
    AR_AREA_MIN_COMPOUNDS = 3
    AR_REGION_ORDER = ["New Cairo", "North Coast", "West Cairo", "New Capital", "Ain Sokhna",
                       "Red Sea", "Alexandria", "Ras Sudr"]

    def _ar_published():
        return (Compound.query.filter_by(is_published=True)
                .order_by(photo_first(), Compound.is_featured.desc(), Compound.name.asc()).all())

    def _ar_places(rows=None):
        """Every region and area that has an Arabic page, keyed by URL slug.

        Regions (Compound.location) always have one. An area (Compound.area)
        has one from AR_AREA_MIN_COMPOUNDS compounds up. Where an area and a
        region share a name ('New Cairo'), it is one page: the region's.
        """
        rows = _ar_published() if rows is None else rows
        regions, areas = {}, {}
        for c in rows:
            region = (c.location or "").strip()
            area = (c.area or "").strip()
            if region:
                regions.setdefault(region, []).append(c)
            if area:
                areas.setdefault(area, {"compounds": [], "regions": {}})
                areas[area]["compounds"].append(c)
                if region:
                    areas[area]["regions"][region] = areas[area]["regions"].get(region, 0) + 1
        places = {}
        for name, compounds in regions.items():
            places[slugify(name)] = {
                "slug": slugify(name), "name": name, "title": ar_content.location_ar(name),
                "is_region": True, "parent": None, "compounds": compounds, "children": []}
        for name, info in areas.items():
            slug = slugify(name)
            if slug in places or len(info["compounds"]) < AR_AREA_MIN_COMPOUNDS:
                continue
            parent = max(info["regions"].items(), key=lambda kv: kv[1])[0] if info["regions"] else None
            places[slug] = {
                "slug": slug, "name": name, "title": ar_content.area_ar(name),
                "is_region": False, "parent": parent, "compounds": info["compounds"], "children": []}
        for place in places.values():
            if place["parent"] and slugify(place["parent"]) in places:
                places[slugify(place["parent"])]["children"].append(place)
        for place in places.values():
            place["children"].sort(key=lambda p: -len(p["compounds"]))
        return places

    def _place_backdrop(compounds):
        """A photo on our own disk from one of the place's compounds, for the
        band behind its heading; '' when none has one."""
        return next((c.cover_image_url for c in compounds
                     if (c.cover_image_url or "").startswith("/uploads/")), "")

    def _ar_regions(places):
        regions = [p for p in places.values() if p["is_region"]]
        return sorted(regions, key=lambda p: (AR_REGION_ORDER.index(p["name"])
                                              if p["name"] in AR_REGION_ORDER else 99, p["name"]))

    def _ar_developers(rows=None):
        """Developers with published compounds, most projects first."""
        rows = _ar_published() if rows is None else rows
        groups = {}
        for c in rows:
            name = (c.developer or "").strip()
            if name:
                groups.setdefault(name, []).append(c)
        developers = [{"slug": slugify(name), "name": name, "title": ar_content.developer_ar(name),
                       "compounds": compounds} for name, compounds in groups.items()]
        return sorted(developers, key=lambda d: (-len(d["compounds"]), d["name"]))

    @app.route("/ar/")
    def home_ar_slash():
        # One address for the Arabic home, so it is not indexed twice.
        return redirect(url_for("home_ar"), code=301)

    @app.route("/ar")
    def home_ar():
        """The home page in Arabic: the English home, section for section."""
        return home(lang="ar")

    # The investment calculator used to sit in the middle of the home page,
    # where it was most of the page's length on a phone. It is the same
    # panel, fed by the same figures, on a page of its own.
    @app.route("/calculator")
    def calculator():
        return home(lang="en", calc_only=True)

    @app.route("/ar/calculator")
    def calculator_ar():
        return home(lang="ar", calc_only=True)

    @app.route("/ar/area/<slug>")
    def area_ar(slug):
        places = _ar_places()
        place = places.get(slug)
        if not place:
            abort(404)
        compounds = place["compounds"]
        title = place["title"]
        parent = places.get(slugify(place["parent"])) if place["parent"] else None
        faq = ar_content.place_faq_ar(title, compounds)
        year = datetime.now().year
        url = _site(url_for("area_ar", slug=slug))
        crumbs = [("الرئيسية", _site(url_for("home_ar")))]
        if parent:
            crumbs.append((parent["title"], _site(url_for("area_ar", slug=parent["slug"]))))
        crumbs.append((title, url))
        structured = [{
            "@context": "https://schema.org",
            "@type": "BreadcrumbList",
            "itemListElement": [{"@type": "ListItem", "position": i, "name": name, "item": link}
                                for i, (name, link) in enumerate(crumbs, 1)],
        }, {
            "@context": "https://schema.org",
            "@type": "ItemList",
            "name": f"كمبوندات {title}",
            "numberOfItems": len(compounds),
            "itemListElement": [
                {"@type": "ListItem", "position": i, "name": ar_content.display_name(c),
                 "url": _site(url_for("compound_detail_ar", slug=c.slug))}
                for i, c in enumerate(compounds[:50], 1)],
        }]
        if faq:
            structured.append(ar_content.faq_markup(faq))
        cheapest = min((c.min_price for c in compounds if c.min_price is not None), default=None)
        description = _seo_clip(
            f"أسعار {ar_content.count_ar(len(compounds))} في {title} {year}"
            + (f"، تبدأ من {ar_content.money_ar(cheapest)}" if cheapest is not None else "")
            + f". أنظمة السداد والمطورين وأنواع الوحدات، من {ar_content.BRAND_AR} للاستشارات العقارية.",
            SEO_DESCRIPTION_LIMIT)
        return render_template(
            "area_ar.html", ar=ar_content, page_lang="ar", year=year, place=place, parent=parent,
            backdrop=_place_backdrop(compounds),
            compounds=compounds, faq=faq, crumbs=crumbs, structured_data=structured,
            intro=ar_content.place_intro_ar(title, compounds, parent["title"] if parent else ""),
            page_title=_seo_clip(f"كمبوندات {title} {year} - الأسعار وأنظمة السداد | {ar_content.BRAND_AR}",
                                 SEO_TITLE_LIMIT),
            page_description=description, places=places,
            alternates=[("en", _site(url_for("area_detail", slug=slug))), ("ar", url),
                        ("x-default", _site(url_for("area_detail", slug=slug)))])

    @app.route("/area/<slug>")
    def area_detail(slug):
        """One region or area in English: 'Compounds in Ras El Hekma'. The
        Arabic site had these pages and the English one did not, so an English
        search for an area could only land on a filtered list with no text."""
        places = _ar_places()
        place = places.get(slug)
        if not place:
            abort(404)
        compounds = place["compounds"]
        name = place["name"]
        parent = places.get(slugify(place["parent"])) if place["parent"] else None
        faq = en_content.place_faq(name, compounds)
        year = datetime.now().year
        english = _site(url_for("area_detail", slug=slug))
        arabic = _site(url_for("area_ar", slug=slug))
        crumbs = [("Home", _site(url_for("home"))), ("Locations", _site(url_for("locations")))]
        if parent:
            crumbs.append((parent["name"], _site(url_for("area_detail", slug=parent["slug"]))))
        crumbs.append((name, english))
        structured = [{
            "@context": "https://schema.org",
            "@type": "BreadcrumbList",
            "itemListElement": [{"@type": "ListItem", "position": i, "name": label, "item": link}
                                for i, (label, link) in enumerate(crumbs, 1)],
        }, {
            "@context": "https://schema.org",
            "@type": "ItemList",
            "name": f"Compounds in {name}",
            "numberOfItems": len(compounds),
            "itemListElement": [
                {"@type": "ListItem", "position": i, "name": c.name,
                 "url": _site(url_for("compound_detail", slug=c.slug))}
                for i, c in enumerate(compounds[:50], 1)],
        }]
        if faq:
            structured.append(en_content.faq_markup(faq))
        cheapest = en_content._cheapest(compounds)
        count = len(compounds)
        description = _seo_clip(
            f"{count} compound{'s' if count != 1 else ''} in {name}"
            + (f", prices from {en_content.money(cheapest.min_price)}" if cheapest is not None else "")
            + f". Compare prices, payment plans and developers with Meleven Consultancy.",
            SEO_DESCRIPTION_LIMIT)
        title = next(
            (t for t in (f"Compounds in {name} {year} — Prices & Payment Plans | Meleven",
                         f"Compounds in {name} {year} — Prices & Payment Plans",
                         f"Compounds in {name} — Prices")
             if len(t) <= SEO_TITLE_LIMIT), _seo_clip(f"Compounds in {name}", SEO_TITLE_LIMIT))
        return render_template(
            "area.html", place=place, parent=parent, compounds=compounds, faq=faq, crumbs=crumbs,
            backdrop=_place_backdrop(compounds),
            year=year, structured_data=structured,
            intro=en_content.place_intro(name, compounds, parent["name"] if parent else ""),
            page_title=title, page_description=description,
            alternates=[("en", english), ("ar", arabic), ("x-default", english)])

    @app.route("/ar/developer/<slug>")
    def developer_ar(slug):
        developer = next((d for d in _ar_developers() if d["slug"] == slug), None)
        if not developer:
            abort(404)
        compounds = developer["compounds"]
        title = developer["title"]
        faq = ar_content.developer_faq_ar(title, compounds)
        year = datetime.now().year
        english = _site(url_for("developer_detail", slug=slug))
        arabic = _site(url_for("developer_ar", slug=slug))
        crumbs = [("الرئيسية", _site(url_for("home_ar"))), (title, arabic)]
        structured = [{
            "@context": "https://schema.org",
            "@type": "BreadcrumbList",
            "itemListElement": [{"@type": "ListItem", "position": i, "name": name, "item": link}
                                for i, (name, link) in enumerate(crumbs, 1)],
        }]
        if faq:
            structured.append(ar_content.faq_markup(faq))
        cheapest = min((c.min_price for c in compounds if c.min_price is not None), default=None)
        description = _seo_clip(
            f"كل مشروعات {title} ({developer['name']}) {year}: {ar_content.count_ar(len(compounds))}"
            + (f"، الأسعار تبدأ من {ar_content.money_ar(cheapest)}" if cheapest is not None else "")
            + f". الأسعار وأنظمة السداد من {ar_content.BRAND_AR}.",
            SEO_DESCRIPTION_LIMIT)
        return render_template(
            "developer_ar.html", ar=ar_content, page_lang="ar", year=year, developer=developer,
            compounds=compounds, faq=faq, crumbs=crumbs, structured_data=structured,
            intro=ar_content.developer_intro_ar(title, compounds),
            page_title=_seo_clip(f"مشروعات {title} {year} - الأسعار وأنظمة السداد | {ar_content.BRAND_AR}",
                                 SEO_TITLE_LIMIT),
            page_description=description, places=_ar_places(),
            alternates=[("en", english), ("ar", arabic), ("x-default", english)])

    @app.route("/ar/compounds")
    def compounds_ar():
        """Every published compound in Arabic, grouped by region: the page
        that links all the Arabic compound pages together."""
        rows = (Compound.query.filter_by(is_published=True)
                .order_by(photo_first(), Compound.is_featured.desc(), Compound.name.asc()).all())
        order = ["New Cairo", "North Coast", "West Cairo", "New Capital", "Ain Sokhna",
                 "Red Sea", "Alexandria", "Ras Sudr"]
        groups = {}
        for c in rows:
            groups.setdefault((c.location or "").strip() or "Other", []).append(c)
        ordered = [(k, groups[k]) for k in order if k in groups]
        ordered += sorted(((k, v) for k, v in groups.items() if k not in order), key=lambda kv: kv[0])
        places = _ar_places(rows)
        sections = [{"key": slugify(key) or "other",
                     "has_page": slugify(key) in places,
                     "title": ar_content.location_ar(key) if key != "Other" else "مناطق أخرى",
                     "compounds": items} for key, items in ordered]
        english = _site(url_for("compounds"))
        arabic = _site(url_for("compounds_ar"))
        return render_template(
            "compounds_ar.html", sections=sections, total=len(rows), ar=ar_content, page_lang="ar",
            year=datetime.now().year,
            alternates=[("en", english), ("ar", arabic), ("x-default", english)])

    @app.route("/developer/<slug>")
    def developer_detail(slug):
        # Compound.developer is free text (no FK to Developer — see models.py),
        # so this resolves the slug against whatever developer names actually
        # appear on published compounds, not against the Developer table
        # (which only exists to optionally attach a logo and doesn't have to
        # have a row for every developer name in use).
        all_names = {
            row[0] for row in
            db.session.query(Compound.developer)
            .filter(Compound.is_published == True, Compound.developer.isnot(None))
            .distinct().all()
            if row[0]
        }
        developer_name = next((n for n in all_names if slugify(n) == slug), None)
        if not developer_name:
            # Old addresses of developers since merged into one name.
            moved = {"modon-properties": "modon", "hassan-allam-holding": "hassan-allam-properties"}.get(slug)
            if moved and any(slugify(n) == moved for n in all_names):
                return redirect(url_for(request.endpoint, slug=moved), code=301)
            abort(404)

        compounds = (
            Compound.query
            .filter(Compound.developer == developer_name, Compound.is_published == True)
            .order_by(Compound.name.asc())
            .all()
        )
        developer = Developer.query.filter(db.func.lower(Developer.name) == developer_name.lower()).first()

        return render_template(
            "developer_detail.html",
            alternates=[("en", app.config["SITE_URL"].rstrip("/") + url_for("developer_detail", slug=slug)),
                        ("ar", app.config["SITE_URL"].rstrip("/") + url_for("developer_ar", slug=slug)),
                        ("x-default", app.config["SITE_URL"].rstrip("/") + url_for("developer_detail", slug=slug))],
            developer_name=developer_name, developer=developer, compounds=compounds,
            intro=en_content.developer_intro(developer_name, compounds),
            seo=_developer_seo(developer_name, compounds),
        )

    @app.route("/about")
    def about():
        return render_template("about.html")

    @app.route("/sell", methods=["GET", "POST"])
    @limiter.limit(lambda: current_app.config["RATE_LIMIT_LEAD"], methods=["POST"])
    def sell_property():
        if request.method == "POST":
            name = request.form.get("name", "").strip()
            phone = request.form.get("phone", "").strip()
            email = request.form.get("email", "").strip()
            # This route had no validation at all: an empty POST created a Lead
            # with an empty name and an empty phone, which is a row nobody can
            # act on and the easiest thing in the world to automate.
            if not name or not phone:
                flash("Your name and phone number are required.", "error")
                return redirect(url_for("sell_property"))

            verdict, message = public_form_gate(request.form, text_fields=("name",))
            if verdict == "silent":
                return redirect(url_for("list_property"))
            if verdict == "reject":
                flash(message, "error")
                return redirect(url_for("sell_property"))

            lead = Lead(
                name=name,
                phone=phone,
                email=email,
                source_page="sell_property",
            )
            db.session.add(lead)
            db.session.commit()
            _note_lead_for_analytics(lead)

            # Step 1 of 2 is contact info only now -- the property details
            # and the required photo are asked for on step 2. This Lead is a
            # safety net so nothing is lost if the visitor never finishes
            # step 2; the contact fields are also carried into
            # /list-your-property via the session so they don't have to
            # retype them. Read once and cleared there.
            session["sell_prefill"] = {
                "name": name,
                "phone": phone,
                "email": email,
            }
            return redirect(url_for("list_property"))

        return render_template("sell.html")

    @app.route("/contact", methods=["GET", "POST"])
    @limiter.limit(lambda: current_app.config["RATE_LIMIT_LEAD"], methods=["POST"])
    def contact():
        if request.method == "POST":
            # The Arabic home posts here too; its visitor goes back to it,
            # thanked in Arabic.
            arabic = request.form.get("lang") == "ar"
            back = (url_for("home_ar") + "#consult-form") if arabic else url_for("contact")
            thanks = ("شكرًا لتواصلك! فريق ميليفين هيكلمك قريبًا." if arabic else
                      "Thanks for reaching out! Our team at Meleven will "
                      "contact you shortly.")
            verdict, message = public_form_gate(request.form, text_fields=("name",))
            if verdict == "silent":
                flash(thanks, "success")
                return redirect(back)
            if verdict == "reject":
                flash(message, "error")
                return redirect(back)

            flagged, reason = flag_links_for_review(request.form)
            lead = Lead(
                name=request.form.get("name", "").strip(),
                phone=request.form.get("phone", "").strip(),
                email=request.form.get("email", "").strip(),
                message=request.form.get("message", "").strip(),
                source_page="contact_page",
                flagged=flagged,
                flag_reason=reason,
            )
            db.session.add(lead)
            db.session.commit()
            _note_lead_for_analytics(lead)
            flash(thanks, "success")
            return redirect(back)

        return render_template("contact.html")

    # ---------- "Notify me": price and new-launch alerts ----------
    # The site only keeps the list. Who is due a message, and the message
    # itself, are worked out on /admin/alerts; a person sends it on WhatsApp.

    def _wa_digits(phone):
        """A visitor's number as wa.me wants it: digits, 01... read as Egypt."""
        digits = re.sub(r"\D", "", phone or "")
        if digits.startswith("00"):
            digits = digits[2:]
        if digits.startswith("0") and len(digits) == 11:
            digits = "2" + digits
        return digits

    def _newest_launch_id():
        newest = (db.session.query(db.func.max(Compound.id))
                  .filter(Compound.is_published == True, Compound.is_launch == True).scalar())
        return newest or 0

    @app.route("/alerts", methods=["POST"])
    @limiter.limit(lambda: current_app.config["RATE_LIMIT_LEAD"], methods=["POST"])
    def alert_subscribe():
        slug = (request.form.get("compound") or "").strip()
        compound = Compound.query.filter_by(slug=slug, is_published=True).first() if slug else None
        back = url_for("compound_detail", slug=compound.slug) if compound else url_for("new_launches")
        thanks = ("Done. We will message you on WhatsApp when the price of "
                  f"{compound.name} changes." if compound else
                  "Done. We will message you on WhatsApp when a new launch is added.")
        verdict, message = public_form_gate(request.form, text_fields=("name",))
        if verdict == "silent":
            flash(thanks, "success")
            return redirect(back)
        if verdict == "reject":
            flash(message, "error")
            return redirect(back)
        name = request.form.get("name", "").strip()[:150]
        digits = _wa_digits(request.form.get("phone", ""))
        if not name or not 10 <= len(digits) <= 15:
            flash("Please enter your name and a WhatsApp number we can reach you on.", "error")
            return redirect(back)
        same = PriceAlert.query.filter_by(phone=digits, compound_id=compound.id if compound else None).first()
        if same is None:
            db.session.add(PriceAlert(
                name=name, phone=digits, compound_id=compound.id if compound else None,
                last_price=compound.min_price if compound else None,
                last_launch_id=_newest_launch_id()))
            db.session.commit()
        flash(thanks, "success")
        return redirect(back)

    # ---------- The unlisted /latest page ----------
    # Shared as a private link by Circles members. Nothing a visitor can see
    # or read names Circles, a referral or a commission -- to them this is a
    # page of projects on meleveneg.com. The code rides in ?v= and a cookie.
    #
    # Unlisted means: no menu or footer link, not in sitemap.xml, and noindex.
    # It is NOT secret -- anyone with the address can open it -- so nothing
    # sensitive lives here, and an invented code is simply ignored.

    LATEST_STATUSES = ("new", "contacted", "meeting", "closed")

    def _latest_code_from_request():
        """The referral code for this request: ?v= wins, else the cookie.

        Last link wins, which is why the query string takes priority -- a
        member who shares a second link to someone who already has a cookie
        from the first should get the credit for the visit they caused.

        Anything that is not a plausible code is dropped rather than
        rejected: requirement 9 is that a bad code never breaks the page, and
        a visitor who was sent a mangled link should still see the projects.
        """
        raw = (request.args.get("v") or request.cookies.get(
            app.config["LATEST_COOKIE_NAME"]) or "").strip()
        if not raw or len(raw) > 64 or not re.fullmatch(r"[A-Za-z0-9_-]+", raw):
            return ""
        return raw

    def _latest_cards():
        return [p for p in (LatestProject.query
                            .order_by(LatestProject.sort_order.asc(), LatestProject.id.asc())
                            .all())
                if p.on_page()]

    def _unanimous_launch_plans():
        """{compound_id: payment plan} for compounds whose launch units all
        say the same thing.

        Unanimity is the whole point. A compound with three launch units on
        three different plans has no single plan to state, and picking one of
        them would be inventing an answer the data does not give -- so it is
        left out and the card simply omits the row. One query, not one per
        card.
        """
        rows = (db.session.query(Unit.compound_id, Unit.payment_plan)
                .filter(Unit.is_launch == True)
                .distinct().all())
        plans = {}
        for compound_id, plan in rows:
            plan = (plan or "").strip()
            if not plan:
                # A launch unit that states no plan still counts as a
                # disagreement: "some say X, some say nothing" is not
                # unanimous, and showing X would overstate it.
                plans[compound_id] = None
                continue
            if compound_id in plans and plans[compound_id] != plan:
                plans[compound_id] = None
            elif compound_id not in plans:
                plans[compound_id] = plan
        return {cid: plan for cid, plan in plans.items() if plan}

    def _reconcile_latest_launches():
        """Bring the auto-added launches on /latest into line with
        _launches_query(), without ever undoing an admin decision.

        THE ONLY COLUMNS THIS WRITES ON AN EXISTING ROW ARE launch_active AND
        auto_payment_plan. It does not write is_visible, is_dismissed,
        sort_order, or any content column, on any row that already exists --
        which is what makes "my choices survive" a property of the code rather
        than a promise. Manual rows are not touched at all.

        Returns (added, deactivated, reactivated) for the caller to log.
        """
        launches = _launches_query().all()
        launch_ids = [c.id for c in launches]
        launch_set = set(launch_ids)
        plans = _unanimous_launch_plans()

        rows = LatestProject.query.all()
        # Any row already pointing at a compound claims it -- manual or auto,
        # visible, hidden or dismissed. This is what stops a second card for
        # the same project appearing.
        claimed = {p.compound_id for p in rows if p.compound_id is not None}

        added = deactivated = reactivated = 0
        for row in rows:
            if row.source != "auto" or row.compound_id is None:
                continue
            still = row.compound_id in launch_set
            if row.launch_active and not still:
                row.launch_active = False
                deactivated += 1
            elif still and not row.launch_active:
                # Re-flagged. Everything typed on this row is still here, so
                # it comes back exactly as it was left.
                row.launch_active = True
                reactivated += 1
            if still:
                row.auto_payment_plan = plans.get(row.compound_id)

        # Oldest first, each taking the top slot, so the newest launch ends up
        # highest -- and an admin's own ordering is never recomputed.
        lowest = db.session.query(db.func.min(LatestProject.sort_order)).scalar()
        next_top = (lowest if lowest is not None else 0) - 1
        for compound in reversed(launches):
            if compound.id in claimed:
                continue
            db.session.add(LatestProject(
                compound_id=compound.id, source="auto", sort_order=next_top,
                auto_payment_plan=plans.get(compound.id)))
            claimed.add(compound.id)
            next_top -= 1
            added += 1

        if added or deactivated or reactivated:
            db.session.flush()
            _publish_latest_projects()
        db.session.commit()
        return (added, deactivated, reactivated)

    app.reconcile_latest_launches = _reconcile_latest_launches

    @app.route("/latest")
    def latest():
        code = _latest_code_from_request()
        cards = [p.resolved() for p in _latest_cards()]

        # ?p=<id> highlights one project. Used by the per-project share link
        # so the WhatsApp preview is that project rather than the whole page.
        single = None
        wanted = (request.args.get("p") or "").strip()
        if wanted.isdigit():
            single = next((c for c in cards if c["id"] == int(wanted)), None)

        if code:
            # One row per visit, rolled up per day before anything is sent on.
            # Wrapped because a visit counter must never be the reason a page
            # 500s -- the page is the product, the count is bookkeeping.
            try:
                db.session.add(LatestVisit(
                    code=code,
                    latest_project_id=single["id"] if single else None,
                    day=datetime.now().strftime("%Y-%m-%d")))
                db.session.commit()
            except Exception:                          # noqa: BLE001
                db.session.rollback()

        # The canonical resolves to the bare /latest for every member's link:
        # ?v= and ?p= are in CANONICAL_DROP_PARAMS.
        response = make_response(render_template(
            "latest.html", cards=cards, single=single, code=code))
        if code:
            response.set_cookie(
                app.config["LATEST_COOKIE_NAME"], code,
                max_age=app.config["LATEST_COOKIE_DAYS"] * 24 * 60 * 60,
                httponly=True,       # only ever read server-side
                samesite="Lax",
                secure=request.is_secure)
        return response

    @app.route("/latest/interested", methods=["POST"])
    @limiter.limit(lambda: current_app.config["RATE_LIMIT_LEAD"])
    def latest_interested():
        thanks = ("Thanks! Our team at Meleven will contact you shortly "
                  "about this project.")
        back = url_for("latest")

        verdict, message = public_form_gate(request.form, text_fields=("name",))
        if verdict == "silent":
            flash(thanks, "success")
            return redirect(back)
        if verdict == "reject":
            flash(message, "error")
            return redirect(back)

        project = None
        raw_id = (request.form.get("project_id") or "").strip()
        if raw_id.isdigit():
            project = LatestProject.query.get(int(raw_id))

        flagged, reason = flag_links_for_review(request.form)
        lead = Lead(
            name=request.form.get("name", "").strip(),
            phone=request.form.get("phone", "").strip(),
            budget=request.form.get("budget", "").strip()[:120],
            message=request.form.get("message", "").strip(),
            compound_id=project.compound_id if project else None,
            latest_project_id=project.id if project else None,
            # Read from the cookie, not from a hidden form field: a field can
            # be edited by whoever is filling the form in, and the code is a
            # record of which link brought them, not something they assert.
            ref_code=_latest_code_from_request(),
            latest_status="new",
            source_page="latest",
            flagged=flagged,
            flag_reason=reason,
        )
        db.session.add(lead)
        db.session.flush()        # lead.id, for the queued event
        # Queued, not sent: committed with the lead, delivered afterwards. A
        # slow or dead Circles cannot make this request fail or hang.
        circles_sync.queue_lead(lead, project.resolved() if project else None)
        db.session.commit()
        _note_lead_for_analytics(lead)
        flash(thanks, "success")
        return redirect(back)

    @app.route("/compound/<slug>/interested", methods=["POST"])
    @limiter.limit(lambda: current_app.config["RATE_LIMIT_LEAD"])
    def compound_interested(slug):
        compound = Compound.query.filter_by(slug=slug).first_or_404()
        # The Arabic page posts here too; send its visitor back to it, thanked
        # in Arabic.
        arabic = request.form.get("lang") == "ar"
        back = url_for("compound_detail_ar" if arabic else "compound_detail", slug=slug)
        thanks = ("شكرًا لاهتمامك! فريق ميليفين هيتواصل معاك قريبًا بخصوص المشروع."
                  if arabic else
                  "Thanks for your interest! Our team at Meleven will contact "
                  "you shortly about this project.")
        verdict, message = public_form_gate(request.form, text_fields=("name",))
        if verdict == "silent":
            flash(thanks, "success")
            return redirect(back)
        if verdict == "reject":
            flash(message, "error")
            return redirect(back)

        flagged, reason = flag_links_for_review(request.form)
        lead = Lead(
            name=request.form.get("name", "").strip(),
            phone=request.form.get("phone", "").strip(),
            email=request.form.get("email", "").strip(),
            message=request.form.get("message", "").strip(),
            compound_id=compound.id,
            source_page=f"compound:{slug}",
            flagged=flagged,
            flag_reason=reason,
        )
        db.session.add(lead)
        db.session.commit()
        _note_lead_for_analytics(lead)
        flash(thanks, "success")
        return redirect(back)

    # ---------- Resale/Rent listings (public) ----------
    # Entirely separate from the Compound/Unit developer-sale inventory —
    # these are individually-owned units submitted by their owner or an
    # agent. Every submission lands as status="pending" and is invisible on
    # every public route below until an admin approves it under /admin.

    ALLOWED_LISTING_TYPES = {"resale", "rent_annual", "rent_seasonal"}

    # Open to anyone, so it is rate-limited. Before this there was no limit on
    # it at all: one script could fill the listings table and the uploads disk
    # overnight, and every row would have landed in the pending queue for a
    # human to wade through. The per-hour cap is the one that matters; the
    # per-minute cap just stops a burst.
    @app.route("/list-your-property", methods=["GET", "POST"])
    @limiter.limit(lambda: current_app.config["RATE_LIMIT_LISTING"], methods=["POST"])
    def list_property():
        if request.method == "POST":
            listing_type = request.form.get("listing_type", "").strip()
            if listing_type not in ALLOWED_LISTING_TYPES:
                flash("Please choose a valid listing type.", "error")
                return redirect(url_for("list_property"))

            title = request.form.get("title", "").strip()
            owner_name = request.form.get("owner_name", "").strip()
            owner_phone = request.form.get("owner_phone", "").strip()
            if not title or not owner_name or not owner_phone:
                flash("Title, your name, and phone number are required.", "error")
                return redirect(url_for("list_property"))

            verdict, message = public_form_gate(
                request.form, text_fields=("title", "area", "location"))
            if verdict == "silent":
                # Answered exactly as a success, and nothing written.
                flash("Thanks! Your listing has been submitted and is pending "
                      "review — we'll publish it once approved.", "success")
                return redirect(url_for("list_property"))
            if verdict == "reject":
                flash(message, "error")
                return redirect(url_for("list_property"))

            bad, message = listing_price_floor(listing_type, request.form)
            if bad:
                flash(message, "error")
                return redirect(url_for("list_property"))

            # Rejected rather than silently blanked: a submitter who picked
            # something from a dropdown should not have it quietly discarded,
            # and a value that was not in any dropdown did not come from the
            # form at all.
            enums, enum_errors = validate_listing_enums(request.form)
            if enum_errors:
                for message in enum_errors:
                    flash(message, "error")
                return redirect(url_for("list_property"))

            developer = request.form.get("developer", "").strip()

            delivery_year_raw = request.form.get("delivery_year", "").strip()
            delivery_year = None
            if delivery_year_raw:
                if not re.fullmatch(r"\d{4}", delivery_year_raw) or not (1900 <= int(delivery_year_raw) <= 2100):
                    flash("Please enter a valid 4-digit delivery year.", "error")
                    return redirect(url_for("list_property"))
                delivery_year = int(delivery_year_raw)

            image_url = request.form.get("image_url", "").strip()
            names, upload_error = save_uploaded_images(
                request.files.getlist("image_files") + request.files.getlist("image_file"),
                app.config["UPLOAD_FOLDER"],
                app.config["LISTING_MAX_IMAGES_VISITOR"])
            if upload_error:
                flash(upload_error, "error")
                return redirect(url_for("list_property"))
            gallery_urls = [url_for("uploaded_file", filename=n) for n in names]
            if image_url:
                gallery_urls.append(image_url)

            # A photo is required on this step now (it used to be asked for
            # on the quick /sell step 1 form) -- but it can come from either
            # the upload or the URL field, so neither alone is marked
            # required server-side; this is the actual "at least one" check.
            if not gallery_urls:
                flash("Please add at least one photo of the unit.", "error")
                return redirect(url_for("list_property"))

            image_url = gallery_urls[0]

            listing = Listing(
                listing_type=listing_type,
                status="pending",
                source="visitor",
                compound_id=request.form.get("compound_id") or None,
                title=title,
                area=request.form.get("area", "").strip(),
                location=request.form.get("location", "").strip(),
                unit_type=request.form.get("unit_type", "").strip(),
                developer=developer,
                delivery_year=delivery_year,
                bedrooms=request.form.get("bedrooms") or None,
                bathrooms=request.form.get("bathrooms") or None,
                area_sqm=request.form.get("area_sqm") or None,
                price=request.form.get("price") or None,
                rent_amount=request.form.get("rent_amount") or None,
                rent_cadence=request.form.get("rent_cadence", "").strip(),
                price_per_week=request.form.get("price_per_week") or None,
                high_season_multiplier=request.form.get("high_season_multiplier") or None,
                furnishing=enums["furnishing"],
                condition=enums["condition"],
                legal_status=enums["legal_status"],
                seller_type=enums["seller_type"],
                negotiable=bool(request.form.get("negotiable")),
                owner_name=owner_name,
                owner_phone=owner_phone,
                owner_email=request.form.get("owner_email", "").strip(),
                image_url=image_url,
            )
            db.session.add(listing)
            db.session.flush()          # need listing.id for the image rows
            for i, u in enumerate(gallery_urls):
                db.session.add(ListingImage(listing_id=listing.id, url=u, position=i))
            db.session.commit()
            flash("Thanks! Your listing has been submitted and is pending review — we'll publish it once approved.", "success")
            return redirect(url_for("list_property"))

        # Step 2 of 2 when arriving from /sell: read the step-1 fields once
        # and clear them immediately, so a stale value never lingers into an
        # unrelated later visit. Absent entirely for anyone who lands here
        # directly (e.g. the footer link) — the template only shows the
        # "step 2" framing when this is actually set.
        prefill = session.pop("sell_prefill", None)
        prefilled_compound_id = None
        suggested_title = ""
        if prefill and prefill.get("compound_name"):
            match = Compound.query.filter(
                db.func.lower(Compound.name) == prefill["compound_name"].strip().lower(),
                Compound.is_published == True,
            ).first()
            if match:
                prefilled_compound_id = match.id
            else:
                # No matching compound on file — don't lose what they typed,
                # just carry it forward as a starting point for the title.
                suggested_title = prefill["compound_name"]

        compounds_for_link = Compound.query.filter_by(is_published=True).order_by(Compound.name.asc()).all()
        return render_template(
            "list_your_property.html",
            compounds_for_link=compounds_for_link,
            prefill=prefill,
            prefilled_compound_id=prefilled_compound_id,
            suggested_title=suggested_title,
        )

    def _listings_browse(listing_types, page_title, endpoint_name):
        """Shared query + render for /resale and /rent — only status="approved"
        listings of the given type(s) are ever visible here."""
        area = request.args.get("area", "").strip()
        unit_type = request.args.get("unit_type", "").strip()

        base_filter = db.and_(Listing.status == "approved", Listing.listing_type.in_(listing_types))

        query = Listing.query.filter(base_filter)
        if area:
            query = query.filter(db.or_(Listing.area.ilike(f"%{area}%"), Listing.location.ilike(f"%{area}%")))
        if unit_type:
            query = query.filter(Listing.unit_type.ilike(f"%{unit_type}%"))
        all_listings = query.order_by(Listing.submitted_at.desc()).all()

        areas = sorted({
            row[0] for row in
            db.session.query(Listing.area)
            .filter(base_filter, Listing.area.isnot(None), Listing.area != "")
            .distinct().all()
            if row[0]
        })
        unit_types = sorted({
            row[0] for row in
            db.session.query(Listing.unit_type)
            .filter(base_filter, Listing.unit_type.isnot(None), Listing.unit_type != "")
            .distinct().all()
            if row[0]
        })

        return render_template(
            "listings.html",
            listings=all_listings,
            page_title=page_title,
            areas=areas,
            unit_types=unit_types,
            selected_area=area,
            selected_unit_type=unit_type,
            endpoint_name=endpoint_name,
        )

    @app.route("/resale")
    def resale_listings():
        return _listings_browse(("resale",), "Resale Properties", "resale_listings")

    @app.route("/rent")
    def rent_listings():
        return _listings_browse(("rent_annual", "rent_seasonal"), "Properties for Rent", "rent_listings")

    @app.route("/listing/<int:listing_id>")
    def listing_detail(listing_id):
        listing = Listing.query.filter_by(id=listing_id, status="approved").first_or_404()
        return render_template("listing_detail.html", listing=listing)

    @app.route("/listing/<int:listing_id>/interested", methods=["POST"])
    @limiter.limit(lambda: current_app.config["RATE_LIMIT_LEAD"])
    def listing_interested(listing_id):
        listing = Listing.query.filter_by(id=listing_id, status="approved").first_or_404()
        thanks = ("Thanks for your interest! Our team at Meleven will contact "
                  "you shortly about this property.")
        verdict, message = public_form_gate(request.form, text_fields=("name",))
        if verdict == "silent":
            flash(thanks, "success")
            return redirect(url_for("listing_detail", listing_id=listing.id))
        if verdict == "reject":
            flash(message, "error")
            return redirect(url_for("listing_detail", listing_id=listing.id))

        flagged, reason = flag_links_for_review(request.form)
        lead = Lead(
            name=request.form.get("name", "").strip(),
            phone=request.form.get("phone", "").strip(),
            email=request.form.get("email", "").strip(),
            message=request.form.get("message", "").strip(),
            listing_id=listing.id,
            source_page=f"listing:{listing.id}",
            flagged=flagged,
            flag_reason=reason,
        )
        db.session.add(lead)
        db.session.commit()
        _note_lead_for_analytics(lead)
        flash(thanks, "success")
        return redirect(url_for("listing_detail", listing_id=listing.id))

    # ---------- Admin auth ----------

    def login_required(f):
        @wraps(f)
        def wrapper(*args, **kwargs):
            if not session.get("admin_logged_in"):
                return redirect(url_for("admin_login", next=request.path))
            return f(*args, **kwargs)
        return wrapper

    @app.route("/admin/login", methods=["GET", "POST"])
    def admin_login():
        if request.method == "POST":
            password = request.form.get("password", "")
            if password == app.config["ADMIN_PASSWORD"]:
                session["admin_logged_in"] = True
                next_url = request.args.get("next") or url_for("admin_dashboard")
                return redirect(next_url)
            flash("Incorrect password.", "error")
        return render_template("admin/login.html")

    @app.route("/admin/logout")
    def admin_logout():
        session.pop("admin_logged_in", None)
        return redirect(url_for("admin_login"))

    # ---------- Admin: compounds ----------

    @app.route("/admin")
    @login_required
    def admin_dashboard():
        all_compounds = Compound.query.order_by(Compound.created_at.desc()).all()
        return render_template("admin/dashboard.html", compounds=all_compounds)

    def _alerts_due():
        """(alert, what changed, the message to send) for everyone owed one."""
        from urllib.parse import quote
        due = []
        newest = _newest_launch_id()
        for a in PriceAlert.query.order_by(PriceAlert.created_at.desc()).all():
            if a.compound_id:
                c = a.compound
                if c is None or c.min_price is None or a.last_price is None or c.min_price == a.last_price:
                    continue
                cur = c.currency or "EGP"
                change = f"{c.name}: {a.last_price:,.0f} to {c.min_price:,.0f} {cur}"
                text = (f"Hello {a.name}, this is Meleven. You asked us to tell you when the price of {c.name} "
                        f"changes: the starting price is now {c.min_price:,.0f} {cur} (it was {a.last_price:,.0f}). "
                        f"Details: {url_for('compound_detail', slug=c.slug, _external=True)}")
            else:
                fresh = (Compound.query.filter(Compound.is_published == True, Compound.is_launch == True,
                                               Compound.id > (a.last_launch_id or 0))
                         .order_by(Compound.id.desc()).limit(3).all())
                if not fresh:
                    continue
                names = ", ".join(c.name for c in fresh)
                change = f"New launch: {names}"
                text = (f"Hello {a.name}, this is Meleven. You asked us to tell you about new launches: "
                        f"{names}. See them here: {url_for('new_launches', _external=True)}")
            due.append({"alert": a, "change": change,
                        "link": f"https://wa.me/{a.phone}?text={quote(text)}"})
        return due, newest

    @app.route("/admin/alerts", methods=["GET", "POST"])
    @login_required
    def admin_alerts():
        if request.method == "POST":
            a = db.session.get(PriceAlert, request.form.get("alert_id", type=int))
            if a is not None:
                if request.form.get("action") == "delete":
                    db.session.delete(a)
                else:                                   # "sent": they now know today's state
                    if a.compound_id and a.compound is not None:
                        a.last_price = a.compound.min_price
                    a.last_launch_id = _newest_launch_id()
                    a.notified_at = datetime.utcnow()
                db.session.commit()
            return redirect(url_for("admin_alerts"))
        due, _ = _alerts_due()
        return render_template("admin/alerts.html", due=due,
                               alerts=PriceAlert.query.order_by(PriceAlert.created_at.desc()).all())

    @app.route("/admin/leads")
    @login_required
    def admin_leads():
        source_filter = request.args.get("source", "all")

        query = Lead.query
        if source_filter == "sell":
            query = query.filter(Lead.source_page == "sell_property")
        elif source_filter == "other":
            query = query.filter(Lead.source_page != "sell_property")
        # "all" -> no filter

        all_leads = query.order_by(Lead.created_at.desc()).all()

        sell_count = Lead.query.filter(Lead.source_page == "sell_property").count()
        other_count = Lead.query.filter(Lead.source_page != "sell_property").count()

        return render_template(
            "admin/leads.html",
            leads=all_leads,
            source_filter=source_filter,
            sell_count=sell_count,
            other_count=other_count,
        )

    # Deliberately every row and every column, with no filter argument.
    # The point of this export is to be the copy taken BEFORE anything is
    # classified or deleted, so a filtered version of it would defeat it.
    LEAD_EXPORT_FIELDS = [
        "id", "created_at", "name", "phone", "email", "message",
        "source_page", "compound_id", "compound_name",
        "listing_id", "listing_title", "flagged", "flag_reason",
        "synced_to_circles",
    ]

    @app.route("/admin/leads/export")
    @login_required
    def admin_leads_export():
        """Downloads every lead as CSV. Reads only; changes nothing.

        Written with a UTF-8 BOM. Excel otherwise reads a UTF-8 file as the
        local 8-bit codepage and renders every Arabic name as mojibake, which
        on this site's data means most of the useful content -- and the repo
        already reads CSVs back with utf-8-sig, so the two directions match.
        """
        rows = (Lead.query
                .order_by(Lead.created_at.desc().nullslast(), Lead.id.desc())
                .all())

        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=LEAD_EXPORT_FIELDS,
                                extrasaction="ignore")
        writer.writeheader()
        for l in rows:
            writer.writerow({
                "id": l.id,
                # ISO, not a localised format: this file is going to be parsed
                # again by the classifier script.
                "created_at": l.created_at.isoformat() if l.created_at else "",
                "name": l.name or "",
                "phone": l.phone or "",
                "email": l.email or "",
                "message": l.message or "",
                "source_page": l.source_page or "",
                "compound_id": l.compound_id or "",
                "compound_name": l.compound.name if l.compound else "",
                "listing_id": l.listing_id or "",
                "listing_title": l.listing.title if l.listing else "",
                "flagged": "true" if l.flagged else "false",
                "flag_reason": l.flag_reason or "",
                "synced_to_circles": "true" if l.synced_to_circles else "false",
            })

        stamp = datetime.utcnow().strftime("%Y%m%d-%H%M%SZ")
        print(f"[leads export] {len(rows)} row(s) exported")
        return Response(
            "\ufeff" + buf.getvalue(),
            # content_type, not mimetype: Flask appends its own charset to a
            # mimetype, which produced "text/csv; charset=utf-8; charset=utf-8".
            content_type="text/csv; charset=utf-8",
            headers={"Content-Disposition":
                     f'attachment; filename="meleven-leads-{stamp}.csv"'},
        )

    @app.route("/admin/leads/<int:lead_id>/delete", methods=["POST"])
    @login_required
    def admin_lead_delete(lead_id):
        l = Lead.query.get_or_404(lead_id)
        db.session.delete(l)
        db.session.commit()
        flash("Lead deleted.", "success")
        return redirect(url_for("admin_leads"))

    @app.route("/admin/compounds/new", methods=["GET", "POST"])
    @login_required
    def admin_compound_new():
        if request.method == "POST":
            name = request.form.get("name", "").strip()
            slug = request.form.get("slug", "").strip() or slugify(name)

            # ensure slug uniqueness
            base_slug, n = slug, 1
            while Compound.query.filter_by(slug=slug).first():
                n += 1
                slug = f"{base_slug}-{n}"

            cover_image_url = request.form.get("cover_image_url", "").strip()
            uploaded_name, upload_error = save_uploaded_image(
                request.files.get("cover_image_file"), app.config["UPLOAD_FOLDER"])
            if upload_error:
                flash(upload_error, "error")
            if uploaded_name:
                cover_image_url = url_for("uploaded_file", filename=uploaded_name)

            c = Compound(
                name=name,
                slug=slug,
                developer=request.form.get("developer", "").strip(),
                location=request.form.get("location", "").strip(),
                area=request.form.get("area", "").strip(),
                location_detail=request.form.get("location_detail", "").strip(),
                short_description=request.form.get("short_description", "").strip(),
                full_description=request.form.get("full_description", "").strip(),
                expert_view=request.form.get("expert_view", "").strip(),
                expert_view_ar=request.form.get("expert_view_ar", "").strip(),
                name_ar=request.form.get("name_ar", "").strip(),
                min_price=request.form.get("min_price") or None,
                max_price=request.form.get("max_price") or None,
                land_area_acres=request.form.get("land_area_acres") or None,
                delivery_year=request.form.get("delivery_year") or None,
                cover_image_url=cover_image_url,
                contact_phone=request.form.get("contact_phone", "").strip(),
                contact_whatsapp=request.form.get("contact_whatsapp", "").strip(),
                is_featured=bool(request.form.get("is_featured")),
                is_launch=bool(request.form.get("is_launch")),
                is_published=bool(request.form.get("is_published")),
            )
            _apply_maps_link(c)
            db.session.add(c)
            db.session.commit()
            flash("Compound created.", "success")
            return redirect(url_for("admin_dashboard"))

        return render_template("admin/compound_form.html", compound=None)

    def _save_compound_gallery(c):
        """Applies the gallery part of the compound form. Does not commit.

        Removes the photos ticked for removal, then adds uploaded files and
        pasted addresses after the ones that stay, up to COMPOUND_MAX_IMAGES.
        Returns (urls_removed, error). An upload problem adds nothing and is
        reported; the rest of the form is still saved.
        """
        remove_ids = {int(v) for v in request.form.getlist("gallery_remove") if v.isdigit()}
        removed = []
        for image in list(c.images):
            if image.id in remove_ids:
                removed.append(image.url)
                c.images.remove(image)

        cap = app.config["COMPOUND_MAX_IMAGES"]
        room = cap - len(c.images)
        pasted = [line.strip() for line in request.form.get("gallery_urls", "").splitlines()]
        pasted = [u for u in pasted
                  if u.startswith(("http://", "https://")) or u.startswith("/uploads/")]
        files = [f for f in request.files.getlist("gallery_files") if f and f.filename]
        if not pasted and not files:
            return removed, None
        if len(pasted) + len(files) > max(room, 0):
            return removed, (f"A gallery holds at most {cap} photos; this compound has room "
                             f"for {max(room, 0)} more. No new photos were added.")
        names, error = save_uploaded_images(files, app.config["UPLOAD_FOLDER"], cap)
        if error:
            return removed, error
        existing = {i.url for i in c.images}
        position = max([i.position for i in c.images], default=-1) + 1
        new_urls = [url_for("uploaded_file", filename=n) for n in names] + pasted
        for url in dict.fromkeys(new_urls):
            if url in existing:
                continue
            c.images.append(CompoundImage(url=url[:500], position=position))
            position += 1
        return removed, None

    @app.route("/admin/compounds/<int:compound_id>/edit", methods=["GET", "POST"])
    @login_required
    def admin_compound_edit(compound_id):
        c = Compound.query.get_or_404(compound_id)
        if request.method == "POST":
            c.name = request.form.get("name", "").strip()

            # Keep slug in sync when it's explicitly provided; otherwise leave the
            # existing slug untouched so published links never break silently.
            new_slug = request.form.get("slug", "").strip()
            if new_slug and new_slug != c.slug:
                base_slug, n = new_slug, 1
                candidate = new_slug
                while Compound.query.filter(Compound.slug == candidate, Compound.id != c.id).first():
                    n += 1
                    candidate = f"{base_slug}-{n}"
                c.slug = candidate

            c.developer = request.form.get("developer", "").strip()
            c.location = request.form.get("location", "").strip()
            c.area = request.form.get("area", "").strip()
            c.location_detail = request.form.get("location_detail", "").strip()
            _apply_maps_link(c)
            c.short_description = request.form.get("short_description", "").strip()
            c.full_description = request.form.get("full_description", "").strip()
            c.expert_view = request.form.get("expert_view", "").strip()
            c.expert_view_ar = request.form.get("expert_view_ar", "").strip()
            c.name_ar = request.form.get("name_ar", "").strip()
            c.min_price = request.form.get("min_price") or None
            c.max_price = request.form.get("max_price") or None
            c.currency = (request.form.get("currency", "").strip() or "EGP").upper()
            c.land_area_acres = request.form.get("land_area_acres") or None
            c.delivery_year = request.form.get("delivery_year") or None

            cover_image_url = request.form.get("cover_image_url", "").strip()
            uploaded_name, upload_error = save_uploaded_image(
                request.files.get("cover_image_file"), app.config["UPLOAD_FOLDER"])
            if upload_error:
                flash(upload_error, "error")
            if uploaded_name:
                cover_image_url = url_for("uploaded_file", filename=uploaded_name)
            c.cover_image_url = cover_image_url

            c.contact_phone = request.form.get("contact_phone", "").strip()
            c.contact_whatsapp = request.form.get("contact_whatsapp", "").strip()
            c.is_featured = bool(request.form.get("is_featured"))
            c.is_launch = bool(request.form.get("is_launch"))
            c.is_published = bool(request.form.get("is_published"))
            removed_photos, gallery_error = _save_compound_gallery(c)
            db.session.commit()
            report_unreferenced(removed_photos, f"compound {c.slug} gallery")
            if gallery_error:
                flash(gallery_error, "error")
            flash("Compound updated.", "success")
            return redirect(url_for("admin_dashboard"))

        return render_template("admin/compound_form.html", compound=c,
                               max_gallery=app.config["COMPOUND_MAX_IMAGES"])

    @app.route("/admin/compounds/<int:compound_id>/delete", methods=["POST"])
    @login_required
    def admin_compound_delete(compound_id):
        c = Compound.query.get_or_404(compound_id)

        # Same foreign key trap as admin_listing_delete, in a second place.
        #
        # Three tables point at compounds. units is covered by
        # cascade="all, delete-orphan" on Compound.units, and listings is
        # covered because Listing.compound has a backref, which is enough for
        # SQLAlchemy to null listings.compound_id by itself. leads has
        # NEITHER: Lead.compound was only added recently and carries no
        # backref, so nothing told SQLAlchemy those rows existed and Postgres
        # refused the delete.
        #
        # Enquiries are nulled rather than deleted, for the same reason as on
        # listings: somebody asked about this compound, and the compound being
        # removed does not unask it. source_page keeps "compound:<slug>".
        detached = (Lead.query
                    .filter_by(compound_id=c.id)
                    .update({"compound_id": None}, synchronize_session=False))

        db.session.delete(c)
        db.session.commit()
        if detached:
            print(f"[compounds] compound {compound_id} deleted; "
                  f"{detached} lead(s) kept and detached")
        flash("Compound deleted." + (f" {detached} enquiry(ies) were kept and "
                                     f"are no longer linked to it."
                                     if detached else ""), "success")
        return redirect(url_for("admin_dashboard"))

    # ---------- Admin: developer logos ----------

    # ---------- Admin: the unlisted /latest page ----------
    # Everything here is content, held in the database, so the page changes
    # the moment it is saved -- no deploy, which is the whole point of the
    # latest_projects table existing instead of a hardcoded list.

    @app.route("/admin/latest")
    @login_required
    def admin_latest():
        # Pull in any new launches, and drop any that stopped being one,
        # before rendering -- so what is shown here is current. This and the
        # flush script are the only two places it runs: a public /latest
        # request must not carry writes.
        added, deactivated, reactivated = _reconcile_latest_launches()
        if added or deactivated or reactivated:
            parts = []
            if added:
                parts.append(f"{added} new launch(es) added")
            if deactivated:
                parts.append(f"{deactivated} no longer a launch, hidden (your edits kept)")
            if reactivated:
                parts.append(f"{reactivated} back as a launch")
            flash("; ".join(parts) + ".", "success")
        projects = (LatestProject.query
                    .order_by(LatestProject.sort_order.asc(), LatestProject.id.asc()).all())
        leads = (Lead.query.filter(Lead.source_page == "latest")
                 .order_by(Lead.created_at.desc()).limit(200).all())
        # Queue health, so a silent backlog to Circles is visible here rather
        # than only in the database.
        pending = CirclesOutbox.query.filter(CirclesOutbox.delivered_at.is_(None)).count()
        stuck = CirclesOutbox.query.filter(
            CirclesOutbox.delivered_at.is_(None),
            CirclesOutbox.attempts >= app.config["LATEST_SYNC_MAX_ATTEMPTS"]).count()
        return render_template(
            "admin/latest.html", projects=projects, leads=leads,
            sync_status=job_runner.status(),
            sync_interval_minutes=job_runner.INTERVAL_SECONDS // 60,
            compounds=Compound.query.order_by(Compound.name.asc()).all(),
            statuses=LATEST_STATUSES, pending=pending, stuck=stuck,
            configured=bool(app.config.get("LATEST_SYNC_SECRET")))

    def _latest_from_form(project):
        """Copy the form onto a project. Blank stays blank on purpose: an
        empty field means 'use the compound's value' (see resolved()), so
        clearing one is how an override is removed."""
        compound_id = (request.form.get("compound_id") or "").strip()
        project.compound_id = int(compound_id) if compound_id.isdigit() else None
        project.name = request.form.get("name", "").strip()[:150]
        project.area = request.form.get("area", "").strip()[:150]
        project.developer = request.form.get("developer", "").strip()[:150]
        project.start_price = request.form.get("start_price", "").strip()[:120]
        project.payment_plan = request.form.get("payment_plan", "").strip()[:200]
        project.short_description = request.form.get("short_description", "").strip()[:500]
        order = (request.form.get("sort_order") or "").strip()
        project.sort_order = int(order) if order.lstrip("-").isdigit() else 0
        project.is_visible = request.form.get("is_visible") == "on"

        photo_url = request.form.get("photo_url", "").strip()[:500]
        uploaded_name, upload_error = save_uploaded_image(
            request.files.get("photo_file"), app.config["UPLOAD_FOLDER"])
        if upload_error:
            flash(upload_error, "error")
        if uploaded_name:
            photo_url = url_for("uploaded_file", filename=uploaded_name)
        # An upload or a typed URL replaces the old photo; leaving both empty
        # on an edit keeps whatever was there rather than wiping it.
        if photo_url or project.photo_url is None:
            project.photo_url = photo_url

    def _publish_latest_projects():
        """Queue the visible project list for Circles.

        Called after every change rather than from each route's body, so a
        new admin action cannot forget it and leave members sharing a project
        that is no longer on the page.
        """
        circles_sync.queue_projects([p.resolved() for p in _latest_cards()])

    @app.route("/admin/latest/new", methods=["POST"])
    @login_required
    def admin_latest_new():
        project = LatestProject()
        _latest_from_form(project)
        if not project.compound_id and not project.name:
            flash("Pick an existing project or give the new one a name.", "error")
            return redirect(url_for("admin_latest"))
        if project.sort_order == 0:
            # New cards go to the end rather than silently tying for first.
            highest = db.session.query(db.func.max(LatestProject.sort_order)).scalar() or 0
            project.sort_order = highest + 1
        db.session.add(project)
        db.session.flush()
        _publish_latest_projects()
        db.session.commit()
        flash("Added to the Latest Projects page.", "success")
        return redirect(url_for("admin_latest"))

    @app.route("/admin/latest/<int:project_id>/edit", methods=["POST"])
    @login_required
    def admin_latest_edit(project_id):
        project = LatestProject.query.get_or_404(project_id)
        _latest_from_form(project)
        _publish_latest_projects()
        db.session.commit()
        flash("Saved.", "success")
        return redirect(url_for("admin_latest"))

    @app.route("/admin/latest/<int:project_id>/move", methods=["POST"])
    @login_required
    def admin_latest_move(project_id):
        """Swap this card's order with its neighbour, so reordering is two
        buttons rather than typing numbers."""
        project = LatestProject.query.get_or_404(project_id)
        direction = request.form.get("direction")
        ordered = (LatestProject.query
                   .order_by(LatestProject.sort_order.asc(), LatestProject.id.asc()).all())
        index = next((i for i, p in enumerate(ordered) if p.id == project.id), None)
        swap_with = None
        if index is not None:
            if direction == "up" and index > 0:
                swap_with = ordered[index - 1]
            elif direction == "down" and index < len(ordered) - 1:
                swap_with = ordered[index + 1]
        if swap_with is not None:
            # Rewritten from the list position, not swapped in place: the
            # stored numbers may be equal or duplicated (the admin can type
            # them), and swapping equal values would do nothing at all.
            project.sort_order, swap_with.sort_order = swap_with.sort_order, project.sort_order
            if project.sort_order == swap_with.sort_order:
                project.sort_order = swap_with.sort_order + (-1 if direction == "up" else 1)
            _publish_latest_projects()
            db.session.commit()
        return redirect(url_for("admin_latest"))

    @app.route("/admin/latest/<int:project_id>/visibility", methods=["POST"])
    @login_required
    def admin_latest_visibility(project_id):
        project = LatestProject.query.get_or_404(project_id)
        project.is_visible = not project.is_visible
        _publish_latest_projects()
        db.session.commit()
        flash("Hidden from the page." if not project.is_visible else "Back on the page.", "success")
        return redirect(url_for("admin_latest"))

    @app.route("/admin/latest/<int:project_id>/delete", methods=["POST"])
    @login_required
    def admin_latest_delete(project_id):
        project = LatestProject.query.get_or_404(project_id)
        if project.source == "auto":
            # Kept as a tombstone rather than deleted. Deleting it would be
            # undone by the next sync, which would see a launch with no row
            # and add it straight back -- so "Remove" has to be something the
            # sync can see, and is_dismissed is it.
            project.is_dismissed = True
            _publish_latest_projects()
            db.session.commit()
            flash("Removed. It will not come back on its own.", "success")
            return redirect(url_for("admin_latest"))
        # Leads outlive the card they came from: the enquiry is still real
        # after the project is pulled, so the link is cleared rather than the
        # lead being deleted along with it.
        Lead.query.filter_by(latest_project_id=project.id).update({"latest_project_id": None})
        db.session.delete(project)
        db.session.flush()
        _publish_latest_projects()
        db.session.commit()
        flash("Removed from the page. Its leads were kept.", "success")
        return redirect(url_for("admin_latest"))

    @app.route("/admin/latest/lead/<int:lead_id>/status", methods=["POST"])
    @login_required
    def admin_latest_lead_status(lead_id):
        lead = Lead.query.get_or_404(lead_id)
        status = request.form.get("status", "").strip()
        if status not in LATEST_STATUSES:
            flash("Unknown status.", "error")
            return redirect(url_for("admin_latest"))
        lead.latest_status = status
        circles_sync.queue_status(lead)
        db.session.commit()
        flash("Status updated.", "success")
        return redirect(url_for("admin_latest"))

    @app.route("/admin/latest/sync", methods=["POST"])
    @login_required
    def admin_latest_sync():
        """Flush the queue by hand. Normally the retry loop handles this; the
        button is for watching it work after fixing a secret or a URL.

        It also re-publishes the project list, which is what makes this the
        fix for a cold start: the snapshot is otherwise only sent when a
        project is added or edited, so a freshly deployed Circles knows about
        no projects at all until someone happens to make a change -- and
        members would see "no projects" next to a page that plainly has some.
        Pressing this once after setting the secret seeds it.
        """
        _publish_latest_projects()
        circles_sync.queue_visit_rollup()
        sent, failed = circles_sync.deliver_pending(limit=200)
        flash(f"Sent {sent}, {failed} still waiting.", "error" if failed else "success")
        return redirect(url_for("admin_latest"))

    @app.route("/admin/developers")
    @login_required
    def admin_developers():
        all_developers = Developer.query.order_by(Developer.name.asc()).all()
        return render_template("admin/developers.html", developers=all_developers)

    @app.route("/admin/developers/new", methods=["GET", "POST"])
    @login_required
    def admin_developer_new():
        if request.method == "POST":
            name = request.form.get("name", "").strip()
            if not name:
                flash("Developer name is required.", "error")
                return redirect(url_for("admin_developer_new"))
            if Developer.query.filter(db.func.lower(Developer.name) == name.lower()).first():
                flash(f"A developer named '{name}' already exists.", "error")
                return redirect(url_for("admin_developer_new"))

            logo_url = request.form.get("logo_url", "").strip()
            uploaded_name, upload_error = save_uploaded_image(
                request.files.get("logo_file"), app.config["UPLOAD_FOLDER"])
            if upload_error:
                flash(upload_error, "error")
            if uploaded_name:
                logo_url = url_for("uploaded_file", filename=uploaded_name)

            d = Developer(name=name, logo_url=logo_url)
            db.session.add(d)
            db.session.commit()
            flash("Developer added.", "success")
            return redirect(url_for("admin_developers"))

        return render_template("admin/developer_form.html", developer=None)

    @app.route("/admin/developers/<int:developer_id>/edit", methods=["GET", "POST"])
    @login_required
    def admin_developer_edit(developer_id):
        d = Developer.query.get_or_404(developer_id)
        if request.method == "POST":
            new_name = request.form.get("name", "").strip()
            if not new_name:
                flash("Developer name is required.", "error")
                return redirect(url_for("admin_developer_edit", developer_id=d.id))
            duplicate = Developer.query.filter(
                db.func.lower(Developer.name) == new_name.lower(), Developer.id != d.id
            ).first()
            if duplicate:
                flash(f"A developer named '{new_name}' already exists.", "error")
                return redirect(url_for("admin_developer_edit", developer_id=d.id))
            d.name = new_name

            logo_url = request.form.get("logo_url", "").strip()
            uploaded_name, upload_error = save_uploaded_image(
                request.files.get("logo_file"), app.config["UPLOAD_FOLDER"])
            if upload_error:
                flash(upload_error, "error")
            if uploaded_name:
                logo_url = url_for("uploaded_file", filename=uploaded_name)
            d.logo_url = logo_url

            db.session.commit()
            flash("Developer updated.", "success")
            return redirect(url_for("admin_developers"))

        return render_template("admin/developer_form.html", developer=d)

    @app.route("/admin/developers/<int:developer_id>/delete", methods=["POST"])
    @login_required
    def admin_developer_delete(developer_id):
        d = Developer.query.get_or_404(developer_id)
        db.session.delete(d)
        db.session.commit()
        flash("Developer deleted.", "success")
        return redirect(url_for("admin_developers"))

    # ---------- Admin: units ----------

    @app.route("/admin/compounds/<int:compound_id>/units", methods=["GET", "POST"])
    @login_required
    def admin_units(compound_id):
        c = Compound.query.get_or_404(compound_id)
        if request.method == "POST":
            image_url = request.form.get("image_url", "").strip()
            uploaded_name, upload_error = save_uploaded_image(
                request.files.get("image_file"), app.config["UPLOAD_FOLDER"])
            if upload_error:
                flash(upload_error, "error")
            if uploaded_name:
                image_url = url_for("uploaded_file", filename=uploaded_name)

            u = Unit(
                compound_id=c.id,
                unit_type=request.form.get("unit_type", "").strip(),
                phase=request.form.get("phase", "").strip(),
                delivery_year=request.form.get("delivery_year") or None,
                bedrooms=request.form.get("bedrooms") or None,
                bathrooms=request.form.get("bathrooms") or None,
                area_sqm=request.form.get("area_sqm") or None,
                price=request.form.get("price") or None,
                payment_plan=request.form.get("payment_plan", "").strip(),
                image_url=image_url,
                is_available=bool(request.form.get("is_available")),
                is_launch=bool(request.form.get("is_launch")),
            )
            db.session.add(u)
            db.session.commit()
            flash("Unit added.", "success")
            return redirect(url_for("admin_units", compound_id=c.id))

        return render_template("admin/units.html", compound=c)

    @app.route("/admin/units/<int:unit_id>/edit", methods=["GET", "POST"])
    @login_required
    def admin_unit_edit(unit_id):
        u = Unit.query.get_or_404(unit_id)
        if request.method == "POST":
            u.unit_type = request.form.get("unit_type", "").strip()
            u.phase = request.form.get("phase", "").strip()
            u.delivery_year = request.form.get("delivery_year") or None
            u.bedrooms = request.form.get("bedrooms") or None
            u.bathrooms = request.form.get("bathrooms") or None
            u.area_sqm = request.form.get("area_sqm") or None
            u.price = request.form.get("price") or None
            u.currency = (request.form.get("currency", "").strip() or "EGP").upper()
            u.payment_plan = request.form.get("payment_plan", "").strip()

            image_url = request.form.get("image_url", "").strip()
            uploaded_name, upload_error = save_uploaded_image(
                request.files.get("image_file"), app.config["UPLOAD_FOLDER"])
            if upload_error:
                flash(upload_error, "error")
            if uploaded_name:
                image_url = url_for("uploaded_file", filename=uploaded_name)
            u.image_url = image_url

            u.is_available = bool(request.form.get("is_available"))
            u.is_launch = bool(request.form.get("is_launch"))
            db.session.commit()
            flash("Unit updated.", "success")
            return redirect(url_for("admin_units", compound_id=u.compound_id))

        return render_template("admin/unit_form.html", unit=u)

    @app.route("/admin/units/<int:unit_id>/delete", methods=["POST"])
    @login_required
    def admin_unit_delete(unit_id):
        u = Unit.query.get_or_404(unit_id)
        compound_id = u.compound_id
        db.session.delete(u)
        db.session.commit()
        flash("Unit deleted.", "success")
        return redirect(url_for("admin_units", compound_id=compound_id))

    # ---------- Admin: bulk import ----------

    def parse_bool(value):
        return str(value).strip().lower() in ("1", "true", "yes", "y")

    # How far back "Undo a recent import" reaches. It is a window, not a
    # record of what an import created: compounds carry created_at but no
    # import id, and this had to work for an import that had already happened.
    # Three days is long enough to notice a bad upload and short enough that
    # the list is only ever the recent additions, never the whole catalogue.
    IMPORT_UNDO_WINDOW_HOURS = 72

    def _recent_compounds():
        cutoff = datetime.utcnow() - timedelta(hours=IMPORT_UNDO_WINDOW_HOURS)
        return (Compound.query
                .filter(Compound.created_at >= cutoff)
                .order_by(Compound.created_at.desc(), Compound.id.desc())
                .all())

    @app.route("/admin/import", methods=["GET"])
    @login_required
    def admin_import():
        return render_template("admin/import.html",
                               recent_compounds=_recent_compounds(),
                               undo_window_hours=IMPORT_UNDO_WINDOW_HOURS)

    # ---------- Admin: data cleanup ----------
    #
    # The catalogue was built from scraped pages, so the same developer arrives
    # spelled several ways, offices get their floor area read as bedrooms, and
    # so on. /admin/cleanup shows what it WOULD change and changes nothing
    # until the admin ticks the fixes and submits. Anything that needs a
    # judgement (which of two look-alike compounds is the real one) is only
    # listed, with a link to the edit form -- never changed here.

    # A unit with this many bedrooms or more is a data error, not a home:
    # every case found was an office or retail unit whose size had been read
    # into the bedrooms column ("47 Bed"). The largest real villas on the site
    # have 7-8.
    CLEANUP_MAX_BEDROOMS = 10

    def _developer_key(name):
        """Two developer strings with the same key are the same company written
        differently: case, '&' vs 'and', punctuation, and a trailing
        'Development(s)'. Deliberately NOT cleverer than that -- 'Modon',
        'Modon Egypt' and 'Modon Properties' keep three keys, because whether
        those are one company is a business question, not a spelling one."""
        key = (name or "").lower().replace("&", " and ")
        key = re.sub(r"[^a-z0-9]+", " ", key).strip()
        key = re.sub(r"\s+developments?$", "", key).strip()
        return key

    def _cleanup_plan():
        dev_counts = dict(
            db.session.query(Compound.developer, db.func.count(Compound.id))
            .filter(Compound.developer.isnot(None), Compound.developer != "")
            .group_by(Compound.developer).all()
        )
        with_logo = {d.name for d in Developer.query.all() if (d.logo_url or "").strip()}
        groups = {}
        for name, count in dev_counts.items():
            groups.setdefault(_developer_key(name), []).append((name, count))
        developer_groups = []
        for key, variants in sorted(groups.items()):
            if len(variants) < 2 or not key:
                continue
            # Keep the spelling that already has a logo; otherwise the one most
            # compounds use; otherwise the first alphabetically, so the choice
            # is the same every time the page is loaded.
            variants.sort(key=lambda v: (v[0] not in with_logo, -v[1], v[0]))
            developer_groups.append({
                "key": key,
                "keep": variants[0][0],
                "variants": [{"name": n, "count": c} for n, c in variants],
                "affected": sum(c for _, c in variants[1:]),
            })

        misplaced = (Compound.query
                     .filter(Compound.area == "6th Settlement", Compound.location != "New Cairo")
                     .order_by(Compound.name.asc()).all())

        bad_bedroom_rows = (
            db.session.query(Compound.name, Compound.slug, db.func.count(Unit.id), db.func.max(Unit.bedrooms))
            .join(Unit, Unit.compound_id == Compound.id)
            .filter(Unit.bedrooms >= CLEANUP_MAX_BEDROOMS)
            .group_by(Compound.id, Compound.name, Compound.slug)
            .order_by(Compound.name.asc()).all()
        )

        no_area = (Compound.query
                   .filter(db.or_(Compound.area.is_(None), Compound.area == ""))
                   .order_by(Compound.name.asc()).all())
        no_price = (Compound.query
                    .filter(Compound.min_price.is_(None), Compound.is_published == True)
                    .order_by(Compound.name.asc()).all())

        # Look-alikes: the same name, or a slug that only exists because the
        # plain one was taken ('creekview-2' next to 'creekview').
        all_compounds = Compound.query.order_by(Compound.name.asc()).all()
        by_slug = {c.slug: c for c in all_compounds}
        by_name = {}
        for c in all_compounds:
            by_name.setdefault(re.sub(r"[^a-z0-9]+", " ", (c.name or "").lower()).strip(), []).append(c)
        seen, lookalikes = set(), []
        for same in by_name.values():
            if len(same) > 1:
                ids = tuple(sorted(c.id for c in same))
                if ids not in seen:
                    seen.add(ids)
                    lookalikes.append(sorted(same, key=lambda c: c.id))
        for c in all_compounds:
            m = re.match(r"^(.*)-\d+$", c.slug or "")
            if m and m.group(1) in by_slug:
                pair = sorted([by_slug[m.group(1)], c], key=lambda x: x.id)
                ids = tuple(x.id for x in pair)
                if ids not in seen and not any(set(ids) <= set(s) for s in seen):
                    seen.add(ids)
                    lookalikes.append(pair)

        return {
            "developer_groups": developer_groups,
            "misplaced": misplaced,
            "bad_bedrooms": [{"name": n, "slug": sl, "units": u, "max": mx} for n, sl, u, mx in bad_bedroom_rows],
            "bad_bedroom_units": sum(u for _, _, u, _ in bad_bedroom_rows),
            "no_area": no_area,
            "no_price": no_price,
            "lookalikes": lookalikes,
            "max_bedrooms": CLEANUP_MAX_BEDROOMS,
        }

    # ---------- Copy outside photos onto our own disk ----------
    # Most compound and unit photos were still being loaded straight from the
    # servers the data was collected from. If those addresses change, every
    # photo on the site breaks at once (three already had). This copies them
    # to the upload disk, a batch per request, and repoints the rows.

    IMAGE_SCOPES = {"gallery": (CompoundImage, "url"),
                    "covers": (Compound, "cover_image_url"),
                    "units": (Unit, "image_url")}

    def _external_image_urls(scope):
        """{url: number of rows using it} for outside photos in this scope.

        Only the address column is read. Loading whole rows here, once per
        photo, is part of what exhausted the worker's memory the first time.
        """
        model, attribute = IMAGE_SCOPES[scope]
        column = getattr(model, attribute)
        counts = {}
        for (url,) in db.session.query(column).filter(column.like("http%")).all():
            url = (url or "").strip()
            if is_importable_image_url(url):
                counts[url] = counts.get(url, 0) + 1
        return counts

    def _image_free_mb():
        import shutil
        folder = app.config["UPLOAD_FOLDER"]
        try:
            os.makedirs(folder, exist_ok=True)
            return shutil.disk_usage(folder).free // (1024 * 1024)
        except OSError:
            return None

    # Addresses that could not be fetched are remembered in a small file on
    # the upload disk, so they are skipped on later presses, by any worker and
    # after a restart. (The login cookie cannot hold a list this long.)
    def _image_failed_path():
        return os.path.join(app.config["UPLOAD_FOLDER"], ".image-copy-failed.json")

    def _image_failed_load():
        try:
            with open(_image_failed_path(), encoding="utf-8") as handle:
                data = json.load(handle)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _image_failed_save(failed):
        try:
            os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)
            with open(_image_failed_path(), "w", encoding="utf-8") as handle:
                json.dump(failed, handle)
        except OSError:
            pass

    def _image_too_large(raw):
        """True when the photo has more pixels than we are willing to decode.
        Image.open only reads the header, so this costs nothing."""
        try:
            with Image.open(io.BytesIO(raw)) as probe:
                return probe.width * probe.height > app.config["IMAGE_IMPORT_MAX_PIXELS"]
        except Exception:
            return False            # not an image at all: process_image says so

    def _image_status():
        failed = _image_failed_load()
        status = {"free_mb": _image_free_mb(), "failed": len(failed), "scopes": {}}
        for scope in IMAGE_SCOPES:
            urls = _external_image_urls(scope)
            waiting = [u for u in urls if u not in failed]
            status["scopes"][scope] = {"photos": len(urls), "rows": sum(urls.values()),
                                       "waiting": len(waiting)}
        return status

    def _host_of(url):
        from urllib.parse import urlsplit
        try:
            return (urlsplit(url).hostname or "").lower()
        except ValueError:
            return ""

    def _copy_image_batch(scope, limit, skip_hosts=()):
        """Copies up to `limit` outside photos of one scope onto our disk and
        repoints every row that used them. Shared by the button on
        /admin/images and by the background job, so both follow the same
        rules: allowed hosts only, a size and pixel limit, a stop when the
        disk is nearly full, and a remembered list of addresses that failed.
        """
        import gc
        model, attribute = IMAGE_SCOPES[scope]
        column = getattr(model, attribute)
        failed = _image_failed_load()
        pending = [url for url in sorted(_external_image_urls(scope))
                   if url not in failed and _host_of(url) not in skip_hosts]
        result = {"scope": scope, "copied": 0, "rows_updated": 0, "failed": [], "stopped": ""}

        for url in pending[:max(0, limit)]:
            free = _image_free_mb()
            if free is not None and free < app.config["IMAGE_IMPORT_MIN_FREE_MB"]:
                result["stopped"] = f"only {free} MB free on the upload disk"
                break
            # Written down as failed BEFORE the work starts and cleared after
            # it succeeds: if this photo is the one that kills the worker, the
            # next run skips it instead of dying on it again.
            failed[url] = "did not finish (the server stopped while copying it)"
            _image_failed_save(failed)

            raw, error = fetch_remote_image(url)
            name = None
            if not error and _image_too_large(raw):
                error = "too many pixels to process safely"
            if not error:
                name, error = process_image(raw, app.config["UPLOAD_FOLDER"])
            raw = None
            gc.collect()
            if error or not name:
                failed[url] = error or "unknown"
                _image_failed_save(failed)
                result["failed"].append({"url": url, "reason": failed[url]})
                continue
            # Every row that showed this photo now points at our copy, in one
            # statement and one commit per photo.
            updated = (model.query.filter(column == url)
                       .update({attribute: f"/uploads/{name}"}, synchronize_session=False))
            db.session.commit()
            del failed[url]
            _image_failed_save(failed)
            result["rows_updated"] += updated
            result["copied"] += 1
        return result

    # ---------- Map points the owner approved (map_seed.json) ----------

    def _seed_compound_points():
        """Give a compound the map point listed for it in map_seed.json, when
        it has none. Points there were found by name on Google Maps and approved
        by the owner; a point saved from the admin form is never replaced, and a
        point outside Egypt is refused like it is on the form."""
        path = app.config.get("MAP_SEED_PATH") or os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "map_seed.json")
        try:
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            return 0
        if not isinstance(data, dict):
            return 0
        done = 0
        for slug, entry in data.items():
            if not isinstance(entry, dict):
                continue
            try:
                lat, lng = float(entry["lat"]), float(entry["lng"])
            except (KeyError, TypeError, ValueError):
                continue
            if not (MAPS_LAT_RANGE[0] <= lat <= MAPS_LAT_RANGE[1]
                    and MAPS_LNG_RANGE[0] <= lng <= MAPS_LNG_RANGE[1]):
                continue
            compound = Compound.query.filter_by(slug=slug).first()
            if compound is None or compound.latitude is not None or compound.longitude is not None:
                continue
            compound.latitude, compound.longitude = lat, lng
            done += 1
        if done:
            db.session.commit()
        return done

    # ---------- Gallery seed and the automatic copy ----------

    def _gallery_seed():
        """gallery_seed.json as a dict of slug -> entry. {} if absent/broken:
        a bad seed file must never stop the site from starting."""
        path = app.config.get("GALLERY_SEED_PATH") or os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "gallery_seed.json")
        try:
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        return {slug: entry for slug, entry in data.items()
                if isinstance(entry, dict) and not slug.startswith("_")}

    def _seed_compound_galleries():
        """Adds each seed entry's photos to its compound's gallery, once per
        revision of the entry ("rev", 1 when absent).

        Several workers start together on a deploy, so "once" is decided by
        the database: the conditional UPDATE below moves gallery_seed_rev for
        exactly one of them, and only that one touches the rows. Photos an
        admin later removes are therefore never put back by a restart; they
        come back only if the entry's rev is raised on purpose.

        Raising the rev also clears out what an earlier revision left behind
        and could never show: gallery rows still on a host that refuses our
        server. Photos already on our disk, and anything added by hand, stay.
        Returns the number of photos added.
        """
        refused = set(app.config.get("IMAGE_COPY_REFUSED_HOSTS") or ())
        added = 0
        for slug, entry in _gallery_seed().items():
            photos = [u.strip() for u in entry.get("photos") or []
                      if isinstance(u, str) and u.strip()]
            if not photos:
                continue
            try:
                rev = max(1, int(entry.get("rev") or 1))
            except (TypeError, ValueError):
                rev = 1
            compound = Compound.query.filter_by(slug=slug).first()
            if compound is None:
                continue
            applied = max(compound.gallery_seed_rev or 0, 1 if compound.gallery_seeded else 0)
            if applied >= rev:
                continue
            won = (Compound.query
                   .filter(Compound.id == compound.id,
                           db.or_(Compound.gallery_seed_rev.is_(None),
                                  Compound.gallery_seed_rev < rev))
                   .update({"gallery_seeded": True, "gallery_seed_rev": rev},
                           synchronize_session=False))
            if won != 1:
                db.session.rollback()
                continue
            rows = CompoundImage.query.filter_by(compound_id=compound.id).all()
            if applied >= 1:
                for row in rows:
                    if _host_of(row.url) in refused:
                        db.session.delete(row)
                rows = [r for r in rows if _host_of(r.url) not in refused]
            existing = {r.url for r in rows}
            position = max([r.position for r in rows], default=-1) + 1
            for url in dict.fromkeys(photos):
                if url in existing:
                    continue
                db.session.add(CompoundImage(compound_id=compound.id, url=url, position=position))
                position += 1
                added += 1
            db.session.commit()
        return added

    def _apply_gallery_covers():
        """Gives a compound a real cover from its own gallery, in two narrow
        cases only: it has no cover at all, or its cover is the exact value a
        seed entry names as wrong (`replace_cover`, e.g. a developer logo that
        was uploaded as the cover). Any other cover -- including every photo
        uploaded by hand -- is left alone. Only a photo already on our own
        disk is used. Returns the slugs changed.
        """
        seed = _gallery_seed()
        wrong = {slug: (entry.get("replace_cover") or "").strip()
                 for slug, entry in seed.items() if entry.get("replace_cover")}
        candidates = (Compound.query
                      .filter(db.or_(Compound.cover_image_url.is_(None),
                                     Compound.cover_image_url == "",
                                     Compound.slug.in_(list(wrong) or [""])))
                      .all())
        failed_urls = _image_failed_load()
        refused_hosts = set(app.config.get("IMAGE_COPY_REFUSED_HOSTS") or ())
        changed = []
        for compound in candidates:
            cover = (compound.cover_image_url or "").strip()
            if cover and cover != wrong.get(compound.slug):
                continue
            # The gallery's FIRST photo is the one chosen as the cover, so a
            # cover is not set from a later photo just because that one
            # happened to be copied first: while an earlier photo is still on
            # its way, wait. One that failed or sits on a refusing host is
            # not on its way, and is passed over.
            local = None
            for image in compound.images:
                url = (image.url or "").strip()
                if url.startswith("/uploads/"):
                    local = url
                    break
                if (is_importable_image_url(url) and url not in failed_urls
                        and _host_of(url) not in refused_hosts):
                    break
            if not local:
                continue
            compound.cover_image_url = local
            changed.append(compound.slug)
        if changed:
            db.session.commit()
        return changed

    def _copy_outside_photos():
        """One round of the automatic copy, called by the background job.

        Gallery photos go first (they are few, and a seeded photo is invisible
        until it is copied), then covers, then unit photos, sharing one small
        budget per round. Returns a dict for the log line.
        """
        budget = app.config["IMAGE_AUTO_COPY_BATCH"]
        refused_hosts = set(app.config.get("IMAGE_COPY_REFUSED_HOSTS") or ())
        summary = {"copied": 0, "failed": 0, "stopped": "", "covers_set": [],
                   "failures": [], "remaining": 0, "refused": False}
        for scope in ("gallery", "covers", "units"):
            if budget <= 0 or summary["stopped"]:
                break
            result = _copy_image_batch(scope, budget, skip_hosts=refused_hosts)
            used = result["copied"] + len(result["failed"])
            budget -= used
            summary["copied"] += result["copied"]
            summary["failed"] += len(result["failed"])
            summary["failures"] += result["failed"]
            summary["stopped"] = result["stopped"]
        # A round in which the source refused every request (403 and the
        # like) and nothing was copied is not a list of dead photos: it is the
        # other server declining to serve ours. Those addresses are taken back
        # off the failed list, and the caller pauses the automatic copy rather
        # than asking again every five minutes.
        refusals = [f for f in summary["failures"]
                    if f["reason"] in ("HTTP 401", "HTTP 403", "HTTP 429")]
        summary["refused"] = bool(refusals) and not summary["copied"] \
            and len(refusals) == len(summary["failures"])
        if summary["refused"]:
            remembered = _image_failed_load()
            for failure in refusals:
                remembered.pop(failure["url"], None)
            _image_failed_save(remembered)
        summary["covers_set"] = _apply_gallery_covers()
        known_failed = _image_failed_load()
        summary["remaining"] = sum(
            len([u for u in _external_image_urls(scope)
                 if u not in known_failed and _host_of(u) not in refused_hosts])
            for scope in IMAGE_SCOPES)
        return summary

    app.copy_outside_photos = _copy_outside_photos
    app.seed_compound_galleries = _seed_compound_galleries
    app.seed_compound_points = _seed_compound_points

    @app.route("/admin/images", methods=["GET", "POST"])
    @login_required
    def admin_images():
        import gc
        wants_json = request.args.get("format") == "json"
        if request.method == "GET":
            status = _image_status()
            if wants_json:
                return jsonify(status)
            return render_template("admin/images.html", status=status,
                                   batch=app.config["IMAGE_IMPORT_BATCH"],
                                   auto_batch=app.config["IMAGE_AUTO_COPY_BATCH"],
                                   auto_status=job_runner.photo_status(),
                                   hosts=app.config["IMAGE_IMPORT_HOSTS"],
                                   failed=_image_failed_load())

        if request.form.get("action") == "retry_failed":
            _image_failed_save({})
            if wants_json:
                return jsonify({"cleared": True})
            flash("The failed list was cleared; those photos will be tried again.", "success")
            return redirect(url_for("admin_images"))

        scope = request.form.get("scope", "covers")
        if scope not in IMAGE_SCOPES:
            abort(400)
        result = _copy_image_batch(scope, app.config["IMAGE_IMPORT_BATCH"])
        failed = _image_failed_load()
        result["remaining"] = len([u for u in _external_image_urls(scope) if u not in failed])
        result["free_mb"] = _image_free_mb()
        if wants_json:
            return jsonify(result)
        message = (f"Copied {result['copied']} photo(s), updated {result['rows_updated']} row(s). "
                   f"{result['remaining']} left in {scope}.")
        if result["failed"]:
            message += f" {len(result['failed'])} could not be fetched (listed below)."
        if result["stopped"]:
            message += f" Stopped: {result['stopped']}."
        flash(message, "error" if result["stopped"] else "success")
        return redirect(url_for("admin_images"))

    @app.route("/admin/cleanup", methods=["GET", "POST"])
    @login_required
    def admin_cleanup():
        if request.method == "GET":
            return render_template("admin/cleanup.html", plan=_cleanup_plan())

        # The plan is rebuilt here from the database, never taken from the
        # form: the form only says WHICH of the current findings to apply.
        plan = _cleanup_plan()
        done = []

        chosen = set(request.form.getlist("developer_group"))
        renamed = 0
        for group in plan["developer_groups"]:
            if group["key"] not in chosen:
                continue
            keep = group["keep"]
            for variant in group["variants"][1:]:
                renamed += (Compound.query.filter_by(developer=variant["name"])
                            .update({"developer": keep}, synchronize_session=False))
                # The logo table is keyed by the same free-text name. Keep at
                # most one row per company: move the old row onto the kept
                # name if that has none, otherwise drop it.
                old_row = Developer.query.filter_by(name=variant["name"]).first()
                if old_row:
                    kept_row = Developer.query.filter_by(name=keep).first()
                    if kept_row:
                        if not (kept_row.logo_url or "").strip() and (old_row.logo_url or "").strip():
                            kept_row.logo_url = old_row.logo_url
                        db.session.delete(old_row)
                    else:
                        old_row.name = keep
                    db.session.flush()
        if chosen:
            done.append(f"{renamed} compound(s) moved to one developer spelling")

        if request.form.get("fix_location"):
            moved = (Compound.query
                     .filter(Compound.area == "6th Settlement", Compound.location != "New Cairo")
                     .update({"location": "New Cairo"}, synchronize_session=False))
            done.append(f"{moved} compound(s) in 6th Settlement moved to New Cairo")

        if request.form.get("fix_bedrooms"):
            cleared = (Unit.query.filter(Unit.bedrooms >= CLEANUP_MAX_BEDROOMS)
                       .update({"bedrooms": None}, synchronize_session=False))
            done.append(f"bedrooms cleared on {cleared} unit(s)")

        db.session.commit()
        if done:
            print("[cleanup] " + "; ".join(done))
            flash("Cleanup applied: " + "; ".join(done) + ".", "success")
        else:
            flash("Nothing was ticked, so nothing was changed.", "error")
        return redirect(url_for("admin_cleanup"))

    @app.route("/admin/import/undo", methods=["POST"])
    @login_required
    def admin_import_undo():
        """Deletes the ticked compounds from the "recently added" list, with
        their units. This is the undo for a compounds import that should not
        have happened -- typically one uploaded without "Update existing
        compounds", which leaves `<slug>-2` copies behind.

        It only ever deletes compounds created inside the window, whatever ids
        are posted: the list on the page is built from the same query, and an
        id from outside it is refused rather than trusted. So this route cannot
        be used to delete the established catalogue.

        What it does NOT undo: fields an import *updated* on an existing
        compound, and units an import replaced. Neither leaves anything behind
        to restore from."""
        try:
            wanted = {int(x) for x in request.form.getlist("compound_ids")}
        except ValueError:
            wanted = set()
        if not wanted:
            flash("Tick at least one compound to remove.", "error")
            return redirect(url_for("admin_import"))

        allowed = {c.id: c for c in _recent_compounds()}
        refused = len(wanted - set(allowed))
        removed, removed_units, detached = [], 0, 0
        for compound_id in sorted(wanted & set(allowed)):
            c = allowed[compound_id]
            # Same foreign-key trap as admin_compound_delete: leads point at
            # compounds with no cascade, so they are detached, never deleted.
            detached += (Lead.query
                         .filter_by(compound_id=c.id)
                         .update({"compound_id": None}, synchronize_session=False))
            removed_units += len(c.units)
            removed.append(c.slug)
            db.session.delete(c)
        db.session.commit()

        if removed:
            print(f"[import undo] removed {len(removed)} compound(s): {', '.join(removed)}")
        message = f"Removed {len(removed)} compound(s) and {removed_units} unit(s)."
        if detached:
            message += f" {detached} enquiry(ies) were kept and are no longer linked."
        if refused:
            message += (f" {refused} selection(s) were not removed because they are older "
                        f"than {IMPORT_UNDO_WINDOW_HOURS} hours.")
        flash(message, "success" if removed else "error")
        return redirect(url_for("admin_import"))

    # The scraper writes this literal into short_description/full_description so
    # nawy.com's own copy never lands on the site. It must never be published
    # either, so the import treats it as "no value".
    IMPORT_REWRITE_PLACEHOLDER = "[REWRITE NEEDED]"

    def _import_text(row, key):
        value = (row.get(key) or "").strip()
        return "" if value == IMPORT_REWRITE_PLACEHOLDER else value

    def _update_compound_from_row(c, row):
        """Refreshes an EXISTING compound from a CSV row without undoing work
        done by hand in the admin. Three groups of fields:

          refreshed  -- market data that goes stale: prices (+ their currency)
                        and delivery_year. Overwritten whenever the row has a
                        value; a blank cell never erases what is there.
          fill-only  -- developer, location, area, location_detail, both
                        descriptions, Meleven's view (English and Arabic),
                        land_area_acres, contact numbers. Written
                        only when the compound's own value is empty, so an
                        edited description or a corrected area survives.
          untouched  -- name, slug, is_featured, is_published.

        cover_image_url is replaced unless the current one is a photo uploaded
        through the admin (served from /uploads/). is_launch is only ever
        switched ON here -- a launch flagged by hand is never cleared.

        Returns the list of field names that actually changed."""
        changed = []

        def put(field, value):
            if getattr(c, field) != value:
                setattr(c, field, value)
                changed.append(field)

        def as_decimal(value):
            try:
                return Decimal(str(value).strip())
            except (InvalidOperation, ValueError):
                return None

        min_price = as_decimal(row.get("min_price") or "")
        max_price = as_decimal(row.get("max_price") or "")
        if min_price is not None:
            put("min_price", min_price)
        if max_price is not None:
            put("max_price", max_price)
        if min_price is not None or max_price is not None:
            currency = (row.get("currency") or "").strip().upper()
            if currency:
                put("currency", currency)

        delivery_year = (row.get("delivery_year") or "").strip()
        if delivery_year.isdigit():
            put("delivery_year", int(delivery_year))

        for field in ("developer", "location", "area", "location_detail",
                      "short_description", "full_description",
                      "expert_view", "expert_view_ar", "name_ar",
                      "contact_phone", "contact_whatsapp"):
            if not (getattr(c, field) or "").strip():
                value = _import_text(row, field)
                if value:
                    put(field, value)

        if c.land_area_acres is None:
            land = as_decimal(row.get("land_area_acres") or "")
            if land is not None:
                put("land_area_acres", land)

        cover = (row.get("cover_image_url") or "").strip()
        current_cover = (c.cover_image_url or "").strip()
        if cover and not current_cover.startswith("/uploads/"):
            put("cover_image_url", cover)

        if parse_bool(row.get("is_launch")) and not c.is_launch:
            put("is_launch", True)

        return changed

    @app.route("/admin/compounds/import", methods=["POST"])
    @login_required
    def admin_compounds_import():
        file = request.files.get("csv_file")
        if not file or file.filename == "":
            flash("Please choose a CSV file.", "error")
            return redirect(url_for("admin_import"))

        # Off by default: without it this route behaves exactly as it always
        # has (every row is a new compound, a taken slug gets a -2 suffix).
        update_existing = bool(request.form.get("update_existing"))

        stream = io.StringIO(file.stream.read().decode("utf-8-sig"))
        reader = csv.DictReader(stream)

        created, updated, unchanged, skipped = 0, 0, 0, 0
        for row in reader:
            name = (row.get("name") or "").strip()
            if not name:
                skipped += 1
                continue

            slug = (row.get("slug") or "").strip() or slugify(name)

            if update_existing:
                existing = Compound.query.filter_by(slug=slug).first()
                if existing:
                    changed = _update_compound_from_row(existing, row)
                    if changed:
                        updated += 1
                        print(f"[compounds import] updated '{existing.name}' "
                              f"(slug='{slug}'): {', '.join(changed)}")
                    else:
                        unchanged += 1
                    continue

            base_slug, n = slug, 1
            while Compound.query.filter_by(slug=slug).first():
                n += 1
                slug = f"{base_slug}-{n}"

            c = Compound(
                name=name,
                slug=slug,
                developer=(row.get("developer") or "").strip(),
                location=(row.get("location") or "").strip(),
                area=(row.get("area") or "").strip(),
                location_detail=(row.get("location_detail") or "").strip(),
                short_description=_import_text(row, "short_description"),
                full_description=_import_text(row, "full_description"),
                expert_view=_import_text(row, "expert_view"),
                expert_view_ar=_import_text(row, "expert_view_ar"),
                name_ar=_import_text(row, "name_ar"),
                min_price=row.get("min_price") or None,
                max_price=row.get("max_price") or None,
                currency=(row.get("currency") or "").strip().upper() or "EGP",
                land_area_acres=row.get("land_area_acres") or None,
                delivery_year=row.get("delivery_year") or None,
                cover_image_url=(row.get("cover_image_url") or "").strip(),
                contact_phone=(row.get("contact_phone") or "").strip(),
                contact_whatsapp=(row.get("contact_whatsapp") or "").strip(),
                is_featured=parse_bool(row.get("is_featured")),
                is_launch=parse_bool(row.get("is_launch")),
                is_published=parse_bool(row.get("is_published", "true")),
            )
            db.session.add(c)

            # Print the resolved slug back to the admin so bulk-imported
            # compounds are easy to match up with a units CSV afterwards.
            print(f"[compounds import] '{name}' -> slug='{slug}'")

            created += 1

        db.session.commit()
        if update_existing:
            flash(f"Updated {updated} existing compound(s), {unchanged} already up to date, "
                  f"created {created} new. Skipped {skipped} row(s) without a name.", "success")
        else:
            flash(f"Imported {created} compound(s). Skipped {skipped} row(s) without a name.", "success")
        return redirect(url_for("admin_dashboard"))

    @app.route("/admin/units/import", methods=["POST"])
    @login_required
    def admin_units_import():
        file = request.files.get("csv_file")
        if not file or file.filename == "":
            flash("Please choose a CSV file.", "error")
            return redirect(url_for("admin_import"))

        # Off by default: without it every row is appended, as before. With it,
        # each compound that has at least one row in this file gets its current
        # units deleted first, so the file becomes that compound's full unit
        # list. A compound that does not appear in the file is never touched --
        # which is what makes a partial refresh safe.
        replace_existing = bool(request.form.get("replace_existing"))

        stream = io.StringIO(file.stream.read().decode("utf-8-sig"))
        reader = csv.DictReader(stream)

        created, skipped, removed, unknown_slugs = 0, 0, 0, []
        compounds_by_slug, cleared_ids = {}, set()
        for row in reader:
            compound_slug = (row.get("compound_slug") or "").strip()
            if compound_slug not in compounds_by_slug:
                compounds_by_slug[compound_slug] = Compound.query.filter_by(slug=compound_slug).first()
            compound = compounds_by_slug[compound_slug]
            if not compound:
                skipped += 1
                if compound_slug not in unknown_slugs:
                    unknown_slugs.append(compound_slug)
                continue

            if replace_existing and compound.id not in cleared_ids:
                # Before this compound's first new row is added, so the delete
                # can never catch a unit that came from this same file.
                removed += Unit.query.filter_by(compound_id=compound.id).delete(
                    synchronize_session=False)
                cleared_ids.add(compound.id)

            u = Unit(
                compound_id=compound.id,
                unit_type=(row.get("unit_type") or "").strip(),
                phase=(row.get("phase") or "").strip(),
                delivery_year=row.get("delivery_year") or None,
                bedrooms=row.get("bedrooms") or None,
                bathrooms=row.get("bathrooms") or None,
                area_sqm=row.get("area_sqm") or None,
                price=row.get("price") or None,
                currency=(row.get("currency") or "").strip().upper() or "EGP",
                payment_plan=(row.get("payment_plan") or "").strip(),
                image_url=(row.get("image_url") or "").strip(),
                is_available=parse_bool(row.get("is_available", "true")),
                is_launch=parse_bool(row.get("is_launch")),
            )
            db.session.add(u)
            created += 1

        # One commit for the whole file: if any row fails, the deletes above
        # roll back with it and no compound is left with its units wiped.
        db.session.commit()

        if replace_existing:
            message = (f"Replaced the units of {len(cleared_ids)} compound(s): removed {removed} "
                       f"old unit(s), imported {created} new. "
                       f"Skipped {skipped} row(s) with unknown compound_slug.")
        else:
            message = f"Imported {created} unit(s). Skipped {skipped} row(s) with unknown compound_slug."
        if unknown_slugs:
            # Surface exactly which slugs didn't match, instead of failing silently.
            message += " Unknown slugs: " + ", ".join(unknown_slugs[:10])
            if len(unknown_slugs) > 10:
                message += f" (+{len(unknown_slugs) - 10} more)"
        flash(message, "success" if created else "error")
        return redirect(url_for("admin_dashboard"))

    # ---------- Admin: Resale/Rent listings ----------

    ALLOWED_LISTING_STATUS_FILTERS = {"pending", "approved", "rejected", "all"}

    @app.route("/admin/listings")
    @login_required
    def admin_listings():
        status_filter = request.args.get("status", "pending")
        if status_filter not in ALLOWED_LISTING_STATUS_FILTERS:
            status_filter = "pending"

        query = Listing.query
        if status_filter != "all":
            query = query.filter(Listing.status == status_filter)
        all_listings = query.order_by(Listing.submitted_at.desc()).all()

        pending_count = Listing.query.filter(Listing.status == "pending").count()
        approved_count = Listing.query.filter(Listing.status == "approved").count()
        rejected_count = Listing.query.filter(Listing.status == "rejected").count()

        return render_template(
            "admin/listings.html",
            listings=all_listings,
            status_filter=status_filter,
            pending_count=pending_count,
            approved_count=approved_count,
            rejected_count=rejected_count,
        )

    @app.route("/admin/listings/<int:listing_id>")
    @login_required
    def admin_listing_review(listing_id):
        listing = Listing.query.get_or_404(listing_id)
        return render_template("admin/listing_review.html", listing=listing)

    @app.route("/admin/listings/<int:listing_id>/approve", methods=["POST"])
    @login_required
    def admin_listing_approve(listing_id):
        listing = Listing.query.get_or_404(listing_id)
        listing.status = "approved"
        listing.reviewed_at = datetime.utcnow()
        listing.reviewed_by = request.form.get("reviewed_by", "").strip() or "Admin"
        db.session.commit()
        flash(f"'{listing.title}' approved and now live.", "success")
        return redirect(url_for("admin_listings"))

    @app.route("/admin/listings/<int:listing_id>/reject", methods=["POST"])
    @login_required
    def admin_listing_reject(listing_id):
        listing = Listing.query.get_or_404(listing_id)
        listing.status = "rejected"
        listing.reviewed_at = datetime.utcnow()
        listing.reviewed_by = request.form.get("reviewed_by", "").strip() or "Admin"
        db.session.commit()
        flash(f"'{listing.title}' rejected.", "success")
        return redirect(url_for("admin_listings"))

    @app.route("/admin/listings/<int:listing_id>/edit", methods=["GET", "POST"])
    @login_required
    def admin_listing_edit(listing_id):
        listing = Listing.query.get_or_404(listing_id)
        if request.method == "POST":
            updated, errors = _listing_from_form(request.form, request.files, listing)
            if errors:
                for message in errors:
                    flash(message, "error")
                return redirect(url_for("admin_listing_edit", listing_id=listing.id))

            _sync_gallery(listing, updated._gallery_urls)
            db.session.commit()
            # After the commit, never before: a rollback would otherwise leave
            # restored rows pointing at files that are gone.
            # Reported, not removed -- see unreferenced_uploads().
            loose = report_unreferenced(updated._sweep_urls,
                                        f"listing {listing.id} edited")
            msg = "Listing updated."
            if loose:
                msg += (f" {loose} image file(s) are now unused; they are kept "
                        f"on disk until you run the cleanup script.")
            flash(msg, "success")
            return redirect(url_for("admin_listing_review", listing_id=listing.id))

        compounds_for_link = Compound.query.filter_by(is_published=True).order_by(Compound.name.asc()).all()
        return render_template("admin/listing_form.html", listing=listing,
                               compounds_for_link=compounds_for_link,
                               max_images=app.config["LISTING_MAX_IMAGES_ADMIN"],
                               image_max_width=app.config["IMAGE_MAX_WIDTH"])

    # Fields the CSV import reads, in this order. Mirrors the Listing model and
    # the admin form; `title` is the only one that is required, exactly as on
    # /list-your-property. Deliberately the same shape as the compounds/units
    # importers above, including printing what it resolved back to the log.
    LISTING_CSV_FIELDS = [
        "title", "listing_type", "compound_slug", "area", "location",
        "unit_type", "bedrooms", "bathrooms", "area_sqm", "price",
        "rent_amount", "rent_cadence", "price_per_week",
        "high_season_multiplier", "currency", "furnishing", "condition",
        "legal_status", "seller_type", "negotiable", "owner_name",
        "owner_phone", "owner_email", "image_url", "images",
    ]

    def _listing_from_form(form, files, listing=None):
        """Builds or updates a Listing from the admin form.

        Returns (listing, errors). Shared by the create route below and
        nothing else yet -- kept separate so the create and edit paths cannot
        drift on validation, which is how owner_email ended up unwritable.
        """
        errors = []
        listing_type = (form.get("listing_type") or "").strip()
        if listing_type not in ALLOWED_LISTING_TYPES:
            errors.append("Please choose a valid listing type.")
        title = (form.get("title") or "").strip()
        if not title:
            errors.append("Title is required.")

        enums, enum_errors = validate_listing_enums(form)
        errors.extend(enum_errors)

        # New uploads, the optional external URL, and -- when editing -- the
        # existing rows with whatever positions, cover choice and deletions the
        # admin asked for. Resolved into one ordered list of URLs, with the
        # sweep list for files that stopped being referenced.
        existing = list(listing.images) if listing else []
        kept, removed_urls = [], []
        for row in existing:
            if form.get(f"delete_image_{row.id}"):
                removed_urls.append(row.url)
                continue
            raw_pos = (form.get(f"position_{row.id}") or "").strip()
            try:
                pos = int(raw_pos)
            except ValueError:
                pos = row.position
            kept.append((pos, row.url))

        names, upload_error = save_uploaded_images(
            files.getlist("image_files") + files.getlist("image_file"),
            app.config["UPLOAD_FOLDER"],
            app.config["LISTING_MAX_IMAGES_ADMIN"])
        if upload_error:
            errors.append(upload_error)

        # New ones land after everything kept, in the order they were chosen.
        start = max((p for p, _ in kept), default=-1) + 1
        for i, n in enumerate(names):
            kept.append((start + i, url_for("uploaded_file", filename=n)))
        external = (form.get("image_url") or "").strip()
        if external and external not in [u for _, u in kept]:
            kept.append((max((p for p, _ in kept), default=-1) + 1, external))

        # Stable sort, so equal positions keep the order they were listed in
        # rather than being shuffled -- the admin types these numbers by hand
        # and duplicates are expected.
        kept.sort(key=lambda pair: pair[0])
        ordered = [u for _, u in kept]

        cover_url = (form.get("cover_url") or "").strip()
        if cover_url and cover_url in ordered:
            ordered.remove(cover_url)
            ordered.insert(0, cover_url)

        total_cap = app.config["LISTING_MAX_IMAGES_ADMIN"]
        if len(ordered) > total_cap:
            errors.append(f"A listing can hold at most {total_cap} images "
                          f"({len(ordered)} would result).")

        if errors:
            # Nothing is committed, so the just-written files are orphans
            # already: remove them here rather than leaving them on the disk.
            for n in names:
                try:
                    os.remove(os.path.join(app.config["UPLOAD_FOLDER"], n))
                except OSError:
                    pass
            return None, errors

        target = listing or Listing()
        target.listing_type = listing_type
        target.title = title
        target.compound_id = form.get("compound_id") or None
        target.area = (form.get("area") or "").strip()
        target.location = (form.get("location") or "").strip()
        target.unit_type = (form.get("unit_type") or "").strip()
        target.bedrooms = form.get("bedrooms") or None
        target.bathrooms = form.get("bathrooms") or None
        target.area_sqm = form.get("area_sqm") or None
        target.price = form.get("price") or None
        target.rent_amount = form.get("rent_amount") or None
        target.rent_cadence = (form.get("rent_cadence") or "").strip()
        target.price_per_week = form.get("price_per_week") or None
        target.high_season_multiplier = form.get("high_season_multiplier") or None
        target.currency = (form.get("currency") or "").strip().upper() or "EGP"
        target.furnishing = enums["furnishing"]
        target.condition = enums["condition"]
        target.legal_status = enums["legal_status"]
        target.seller_type = enums["seller_type"]
        target.negotiable = bool(form.get("negotiable"))
        target.owner_name = (form.get("owner_name") or "").strip()
        target.owner_phone = (form.get("owner_phone") or "").strip()
        target.owner_email = (form.get("owner_email") or "").strip()
        # image_url stays the cover, so everything still reading it directly
        # keeps working. Nothing else in this function writes it.
        target.image_url = ordered[0] if ordered else ""
        target._gallery_urls = ordered
        target._sweep_urls = removed_urls
        return target, []

    def _sync_gallery(listing, urls):
        """Replaces a listing's image rows with `urls`, cover first.

        Rebuilt rather than diffed: the admin form submits the whole desired
        order every time, so reconciling row by row would be more code for the
        same result.
        """
        for row in list(listing.images):
            db.session.delete(row)
        db.session.flush()
        for i, u in enumerate(urls):
            db.session.add(ListingImage(listing_id=listing.id, url=u, position=i))

    @app.route("/admin/listings/new", methods=["GET", "POST"])
    @login_required
    def admin_listing_new():
        """Mahmoud's own resale units, published immediately.

        status="approved" and reviewed_at are set here rather than left to the
        pending queue: the review queue exists to check what strangers send in,
        and sending your own listing to yourself for approval is a step that
        can only ever say yes. source="admin" records which side it came from,
        permanently -- see the note on Listing.source.

        owner_name/owner_phone are required on the public form (they are how we
        reach a stranger) but optional here, because on Mahmoud's own unit the
        owner is Mahmoud and the fields are never shown publicly either way.
        """
        if request.method == "POST":
            listing, errors = _listing_from_form(request.form, request.files)
            if errors:
                for message in errors:
                    flash(message, "error")
                return redirect(url_for("admin_listing_new"))

            listing.status = "approved"
            listing.source = "admin"
            listing.reviewed_at = datetime.utcnow()
            listing.reviewed_by = (request.form.get("reviewed_by") or "").strip() or "Admin"
            db.session.add(listing)
            db.session.flush()
            _sync_gallery(listing, listing._gallery_urls)
            db.session.commit()
            flash(f"'{listing.title}' added and published with "
                  f"{len(listing._gallery_urls)} image(s).", "success")
            return redirect(url_for("admin_listing_review", listing_id=listing.id))

        compounds_for_link = Compound.query.filter_by(is_published=True).order_by(Compound.name.asc()).all()
        return render_template("admin/listing_form.html", listing=None,
                               compounds_for_link=compounds_for_link,
                               max_images=app.config["LISTING_MAX_IMAGES_ADMIN"],
                               image_max_width=app.config["IMAGE_MAX_WIDTH"])

    @app.route("/admin/listings/import", methods=["POST"])
    @login_required
    def admin_listings_import():
        """Bulk-adds resale/rent listings from a CSV, all published immediately.

        Same contract as /admin/compounds/import: a row without the one
        required field is skipped and counted rather than failing the file, and
        what was skipped is reported instead of swallowed.

        compound_slug (not compound_id) links a row to a compound, because a
        slug is the thing a human can read off the admin dashboard -- the same
        choice /admin/units/import already made. An unmatched slug does NOT
        skip the row: the listing is still worth having without the link, so it
        is imported unlinked and the slug is reported.
        """
        file = request.files.get("csv_file")
        if not file or file.filename == "":
            flash("Please choose a CSV file.", "error")
            return redirect(url_for("admin_listings"))

        stream = io.StringIO(file.stream.read().decode("utf-8-sig"))
        reader = csv.DictReader(stream)

        created, skipped, unknown_slugs, rejected = 0, 0, [], []
        for i, row in enumerate(reader, start=2):
            title = (row.get("title") or "").strip()
            if not title:
                skipped += 1
                continue

            listing_type = (row.get("listing_type") or "resale").strip() or "resale"
            if listing_type not in ALLOWED_LISTING_TYPES:
                rejected.append(f"row {i}: listing_type '{listing_type}'")
                continue

            enums, enum_errors = validate_listing_enums(row)
            if enum_errors:
                rejected.append(f"row {i}: " + "; ".join(enum_errors))
                continue

            compound_id = None
            slug = (row.get("compound_slug") or "").strip()
            if slug:
                compound = Compound.query.filter_by(slug=slug).first()
                if compound:
                    compound_id = compound.id
                elif slug not in unknown_slugs:
                    unknown_slugs.append(slug)

            listing = Listing(
                listing_type=listing_type,
                status="approved",
                source="admin",
                reviewed_at=datetime.utcnow(),
                reviewed_by="CSV import",
                compound_id=compound_id,
                title=title,
                area=(row.get("area") or "").strip(),
                location=(row.get("location") or "").strip(),
                unit_type=(row.get("unit_type") or "").strip(),
                bedrooms=row.get("bedrooms") or None,
                bathrooms=row.get("bathrooms") or None,
                area_sqm=row.get("area_sqm") or None,
                price=row.get("price") or None,
                rent_amount=row.get("rent_amount") or None,
                rent_cadence=(row.get("rent_cadence") or "").strip(),
                price_per_week=row.get("price_per_week") or None,
                high_season_multiplier=row.get("high_season_multiplier") or None,
                currency=(row.get("currency") or "").strip().upper() or "EGP",
                furnishing=enums["furnishing"],
                condition=enums["condition"],
                legal_status=enums["legal_status"],
                seller_type=enums["seller_type"],
                negotiable=parse_bool(row.get("negotiable")),
                owner_name=(row.get("owner_name") or "").strip(),
                owner_phone=(row.get("owner_phone") or "").strip(),
                owner_email=(row.get("owner_email") or "").strip(),
            )
            # `images` is pipe-separated and the first entry is the cover.
            # Values are used as given -- a URL or a filename this app already
            # wrote -- because a CSV cannot carry bytes to process. image_url
            # stays supported as the single-image spelling of the same thing.
            shots = [u.strip() for u in (row.get("images") or "").split("|")
                     if u.strip()]
            single = (row.get("image_url") or "").strip()
            if single and single not in shots:
                shots.append(single)
            listing.image_url = shots[0] if shots else ""
            db.session.add(listing)
            db.session.flush()
            for pos, u in enumerate(shots):
                db.session.add(ListingImage(listing_id=listing.id, url=u,
                                            position=pos))
            print(f"[listings import] '{title}' -> {listing_type}, "
                  f"compound_slug='{slug}' -> compound_id={compound_id}")
            created += 1

        db.session.commit()

        message = f"Imported {created} listing(s), published immediately."
        if skipped:
            message += f" Skipped {skipped} row(s) with no title."
        if unknown_slugs:
            message += (" Imported without a compound link (slug not found): "
                        + ", ".join(unknown_slugs[:10]))
        if rejected:
            message += " Rejected: " + "; ".join(rejected[:5])
            if len(rejected) > 5:
                message += f" (+{len(rejected) - 5} more)"
        flash(message, "success" if created else "error")
        return redirect(url_for("admin_listings", status="approved"))

    @app.route("/admin/listings/bulk-reject", methods=["POST"])
    @login_required
    def admin_listings_bulk_reject():
        """Rejects every ticked listing in one go.

        Rejects rather than deletes, like the single-row button: status
        'rejected' keeps the row, so a wrong call is one click back. A spam
        queue is also the worst place to delete from -- the one row you got
        wrong is the one a real seller sent.
        """
        ids = request.form.getlist("listing_ids")
        if not ids:
            flash("Nothing was selected.", "error")
            return redirect(url_for("admin_listings"))

        rows = Listing.query.filter(Listing.id.in_(ids)).all()
        reviewer = (request.form.get("reviewed_by") or "").strip() or "Admin"
        for listing in rows:
            listing.status = "rejected"
            listing.reviewed_at = datetime.utcnow()
            listing.reviewed_by = reviewer
        db.session.commit()
        flash(f"Rejected {len(rows)} listing(s).", "success")
        return redirect(url_for("admin_listings",
                                status=request.form.get("return_to") or "pending"))

    @app.route("/admin/listings/reject-under-minimum", methods=["POST"])
    @login_required
    def admin_listings_reject_under_minimum():
        """Rejects every pending listing priced below the floor for its type.

        Reads the same Config floors the public form enforces, so this clears
        exactly the backlog that arrived before the floor existed and nothing
        else. A pending row with no price at all is left alone: no price is
        not a low price, and some genuine submissions arrive without one.
        """
        cfg = current_app.config
        floors = {
            "resale": (Listing.price, cfg["LISTING_MIN_PRICE_EGP"]),
            "rent_annual": (Listing.rent_amount, cfg["LISTING_MIN_RENT_EGP"]),
            "rent_seasonal": (Listing.price_per_week, cfg["LISTING_MIN_WEEKLY_EGP"]),
        }
        reviewer = (request.form.get("reviewed_by") or "").strip() or "Admin"
        total, per_type = 0, []
        for listing_type, (column, floor) in floors.items():
            rows = Listing.query.filter(
                Listing.status == "pending",
                Listing.listing_type == listing_type,
                column.isnot(None),
                column < floor,
            ).all()
            for listing in rows:
                listing.status = "rejected"
                listing.reviewed_at = datetime.utcnow()
                listing.reviewed_by = reviewer
            if rows:
                per_type.append(f"{len(rows)} {listing_type} under {floor:,}")
            total += len(rows)
        db.session.commit()

        if total:
            flash(f"Rejected {total} pending listing(s): " + "; ".join(per_type)
                  + ". Nothing without a price was touched.", "success")
        else:
            flash("No pending listing is priced below the minimums.", "success")
        return redirect(url_for("admin_listings", status="pending"))

    @app.route("/admin/listings/<int:listing_id>/delete", methods=["POST"])
    @login_required
    def admin_listing_delete(listing_id):
        listing = Listing.query.get_or_404(listing_id)
        # Collected before the delete, reported after the commit. The rows have
        # to be gone before unreferenced_uploads() can see them as unused.
        owned = listing.gallery() + ([listing.image_url] if listing.image_url else [])

        # Detach any enquiries first, or this whole route 500s on Postgres.
        #
        # leads.listing_id is a foreign key, and Lead.listing is a relationship
        # with no backref -- so deleting a Listing left SQLAlchemy unaware that
        # any Lead pointed at it, and Postgres refused the delete with a
        # foreign key violation. It looked like a problem with galleries,
        # because a listing with photos is one somebody actually enquired
        # about, so those are the ones that had a Lead. listing_images was
        # never involved: its cascade already worked.
        #
        # NULLED, NOT DELETED. A Lead is a person who asked about a property;
        # the property being removed is no reason to erase the fact that they
        # asked. listing_id is nullable, and source_page keeps its
        # "listing:<id>" value, so the trail survives the link.
        #
        # None of this reached the test suites because they run on SQLite,
        # which does not enforce foreign keys unless asked. With
        # PRAGMA foreign_keys=ON it fails locally too.
        detached = (Lead.query
                    .filter_by(listing_id=listing.id)
                    .update({"listing_id": None}, synchronize_session=False))

        # listing_images needs nothing here: cascade="all, delete-orphan" on
        # Listing.images removes those rows, and NO FILE IS TOUCHED on disk --
        # see unreferenced_uploads() for why that is deliberate.
        db.session.delete(listing)
        db.session.commit()
        if detached:
            print(f"[listings] listing {listing_id} deleted; "
                  f"{detached} lead(s) kept and detached")
        loose = report_unreferenced(owned, f"listing {listing_id} deleted")
        parts = ["Listing deleted."]
        if detached:
            parts.append(f"{detached} enquiry(ies) were kept and are no longer "
                         f"linked to it.")
        if loose:
            parts.append(f"{loose} image file(s) are now unused and were kept "
                         f"on disk.")
        flash(" ".join(parts), "success")
        return redirect(url_for("admin_listings"))

    @app.before_request
    def _start_background_sync():
        # Idempotent and cheap: a flag check after the first call. This is
        # what starts the thread under gunicorn --preload, where the
        # create_app() call below runs in the master and the fork leaves the
        # workers without it.
        job_runner.start(app)

    # Gallery photos listed in gallery_seed.json, applied once per compound.
    # Never allowed to stop the site from starting: a failure here costs some
    # photos, a crash here costs the whole site.
    try:
        with app.app_context():
            seeded = _seed_compound_galleries()
            if seeded:
                app.logger.info("gallery seed: %d photo(s) queued for copying", seeded)
    except Exception:                                   # noqa: BLE001
        app.logger.exception("gallery seed: failed, continuing without it")
        try:
            with app.app_context():
                db.session.rollback()
        except Exception:                               # noqa: BLE001
            pass

    try:
        with app.app_context():
            pinned = _seed_compound_points()
            if pinned:
                app.logger.info("map seed: %d compound point(s) set", pinned)
    except Exception:                                   # noqa: BLE001
        app.logger.exception("map seed: failed, continuing without it")
        try:
            with app.app_context():
                db.session.rollback()
        except Exception:                               # noqa: BLE001
            pass

    # Under gunicorn --preload this function runs in the master, and every
    # worker is a fork of it. A database connection opened above would then be
    # shared by all of them, and the first requests after each deploy failed
    # with "SSL error: decryption failed or bad record mac" (a visitor saw a
    # 500). Each forked process drops the inherited pool and opens its own.
    try:
        with app.app_context():
            engine = db.engine
        if engine.dialect.name != "sqlite":
            engine.dispose()
            if hasattr(os, "register_at_fork"):
                os.register_at_fork(after_in_child=lambda: engine.dispose(close=False))
    except Exception:                                   # noqa: BLE001
        app.logger.warning("could not reset the connection pool after startup", exc_info=True)

    job_runner.start(app)
    return app


app = create_app()

if __name__ == "__main__":
    app.run(debug=True)
