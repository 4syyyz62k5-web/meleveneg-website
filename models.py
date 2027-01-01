from flask_sqlalchemy import SQLAlchemy
from datetime import datetime
db = SQLAlchemy()
class Compound(db.Model):
    __tablename__ = "compounds"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(150), nullable=False)
    slug = db.Column(db.String(150), unique=True, nullable=False)  # used in the URL, e.g. /compound/silversands
    developer = db.Column(db.String(150))
    location = db.Column(db.String(150))  # top-level region, e.g. "New Cairo", "North Coast"
    area = db.Column(db.String(150))  # sub-area within the location, e.g. "Mostakbal City", "Sidi Heneish"
    location_detail = db.Column(db.String(255))  # e.g. "Kilo 247, International Coastal Road"
    short_description = db.Column(db.String(500))
    full_description = db.Column(db.Text)
    # "Meleven's view": the consultancy's own read on who the project suits and
    # what to watch for -- the part of the page no portal has. Kept apart from
    # full_description (which describes the project) and held in both languages,
    # because most buyers search in Arabic and the rest of the page is English.
    expert_view = db.Column(db.Text)
    expert_view_ar = db.Column(db.Text)
    # The project's name as a buyer would type it in Arabic ("بادية"). Used by
    # the Arabic pages under /ar/; when empty, ar_content.COMPOUND_AR is tried
    # and then the English name.
    name_ar = db.Column(db.String(200))
    min_price = db.Column(db.Numeric(14, 2))
    max_price = db.Column(db.Numeric(14, 2))
    currency = db.Column(db.String(10), default="EGP")
    land_area_acres = db.Column(db.Numeric(10, 2))
    delivery_year = db.Column(db.Integer)
    cover_image_url = db.Column(db.String(500))
    contact_phone = db.Column(db.String(50))       # for the "Call" button
    contact_whatsapp = db.Column(db.String(50))     # for the "WhatsApp" button (digits only, e.g. 201234567890)
    is_featured = db.Column(db.Boolean, default=False)
    is_launch = db.Column(db.Boolean, default=False)  # marks the WHOLE compound as a launch, as a shortcut to flagging every unit individually
    is_published = db.Column(db.Boolean, default=True)
    # True once gallery_seed.json has been applied to this compound. The seed
    # is applied exactly once, so photos an admin later removes stay removed.
    gallery_seeded = db.Column(db.Boolean, default=False)
    # Which revision of the compound's gallery_seed.json entry has been
    # applied. An entry is re-applied only when its "rev" is raised, which is
    # how a compound first seeded with photos that could never be fetched gets
    # the developer's own photos later.
    gallery_seed_rev = db.Column(db.Integer, default=0)
    # Where the project is, taken from a Google Maps link pasted in the admin.
    # Empty for most compounds: a pin is only ever shown from a real link.
    latitude = db.Column(db.Float)
    longitude = db.Column(db.Float)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    units = db.relationship("Unit", backref="compound", lazy=True, cascade="all, delete-orphan")
    # The compound's own photo gallery (see CompoundImage). cascade matters:
    # Postgres refuses to delete a compound that still has rows pointing at it.
    images = db.relationship("CompoundImage", backref="compound", lazy=True,
                             cascade="all, delete-orphan",
                             order_by="CompoundImage.position, CompoundImage.id")
    def price_range_display(self):
        if self.min_price and self.max_price:
            return f"{int(self.min_price):,} - {int(self.max_price):,} {self.currency}"
        elif self.min_price:
            return f"Starting {int(self.min_price):,} {self.currency}"
        return "Price on request"
    def bedrooms_range(self):
        """Returns e.g. '2 - 5 Beds' based on available units, or None if no unit data."""
        beds = [u.bedrooms for u in self.units if u.bedrooms]
        if not beds:
            return None
        lo, hi = min(beds), max(beds)
        return f"{lo} Bed" if lo == hi else f"{lo} - {hi} Beds"
    def bathrooms_range(self):
        baths = [u.bathrooms for u in self.units if u.bathrooms]
        if not baths:
            return None
        lo, hi = min(baths), max(baths)
        return f"{lo} Bath" if lo == hi else f"{lo} - {hi} Baths"
class Unit(db.Model):
    __tablename__ = "units"
    id = db.Column(db.Integer, primary_key=True)
    compound_id = db.Column(db.Integer, db.ForeignKey("compounds.id"), nullable=False)
    unit_type = db.Column(db.String(100))  # Chalet, Villa, Townhouse, Apartment...
    phase = db.Column(db.String(150))  # e.g. "Shore Residence", "Town Island", "Lagoon Town"
    delivery_year = db.Column(db.Integer)
    bedrooms = db.Column(db.Integer)
    bathrooms = db.Column(db.Integer)
    area_sqm = db.Column(db.Numeric(10, 2))
    price = db.Column(db.Numeric(14, 2))
    currency = db.Column(db.String(10), default="EGP")
    payment_plan = db.Column(db.String(255))  # e.g. "10% DP, 8 years installments"
    image_url = db.Column(db.String(500))  # falls back to the compound's cover image if empty
    is_available = db.Column(db.Boolean, default=True)
    is_launch = db.Column(db.Boolean, default=False)  # shows a "Launch" badge on nawy.com-style listings; drives the homepage "New Launches" section
class Lead(db.Model):
    """Captures inquiries from the Contact / 'Interested' forms.
    Later, this is the table that feeds referrals into Circles."""
    __tablename__ = "leads"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(150), nullable=False)
    phone = db.Column(db.String(50), nullable=False)
    email = db.Column(db.String(150))
    message = db.Column(db.Text)
    compound_id = db.Column(db.Integer, db.ForeignKey("compounds.id"), nullable=True)
    # The FK existed without a relationship, and admin/leads.html has always
    # rendered `l.compound.name if l.compound else '-'`. Jinja resolves a
    # missing attribute to Undefined rather than raising, so that column
    # printed "-" for every lead ever -- including the ones that came from a
    # compound page and had compound_id set the whole time. No backref: nothing
    # needs Compound.leads, and adding one risks colliding with a future name.
    compound = db.relationship("Compound")
    listing_id = db.Column(db.Integer, db.ForeignKey("listings.id"), nullable=True)
    listing = db.relationship("Listing")
    source_page = db.Column(db.String(255))  # which page the lead came from

    # A link in `message` is allowed -- a real enquiry can reasonably paste a
    # listing or a Facebook page -- so it is marked for a human to glance at
    # rather than refused. Everywhere else a link is refused outright; this
    # column exists only because `message` is the one field where refusing
    # would cost more than it saves.
    flagged = db.Column(db.Boolean, default=False)
    flag_reason = db.Column(db.String(255))
    # Once Circles integration is built, this flags whether the lead has been pushed there
    synced_to_circles = db.Column(db.Boolean, default=False)
    # --- the unlisted /latest page (see LatestProject at the end of this file) ---
    # Which card the visitor pressed "I'm interested" on.
    latest_project_id = db.Column(db.Integer, db.ForeignKey("latest_projects.id"), nullable=True)
    latest_project = db.relationship("LatestProject")
    # The referral code the visit carried, copied off the cookie at submit
    # time. Free text and NOT a foreign key: the code belongs to Circles, the
    # website cannot validate it, and an unknown code must still save the lead
    # rather than lose it (requirement 9).
    ref_code = db.Column(db.String(64))
    # What the visitor said they could spend, in their own words. Stays on
    # this side: it is never part of what Circles is sent.
    budget = db.Column(db.String(120))
    # new -> contacted -> meeting -> closed. Set in the admin; each change is
    # queued to Circles so the member sees the stage without seeing the person.
    latest_status = db.Column(db.String(20), default="new")
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class Developer(db.Model):
    """A developer's display logo, looked up by matching Compound.developer (free text)
    against this table's `name`. Kept as its own small table rather than a foreign key
    on Compound, so nothing about existing compound data has to change to use it."""
    __tablename__ = "developers"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(150), unique=True, nullable=False)
    logo_url = db.Column(db.String(500))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


LISTING_TYPE_LABELS = {
    "resale": "Resale",
    "rent_annual": "For Rent — Annual",
    "rent_seasonal": "For Rent — Seasonal",
}

LEGAL_STATUS_LABELS = {
    "registered_title": "Registered Title",
    "court_validated": "Court Validated",
    "preliminary_contract": "Preliminary Contract",
    "unknown": "Unknown",
}


class Listing(db.Model):
    """A visitor-submitted Resale/Rent property, entirely separate from the
    Compound/Unit inventory (those are developer-sale projects; this is
    individually-owned units offered by their owner or an agent). New
    submissions land as status='pending' and are never shown publicly until
    an admin approves them via /admin/listings."""
    __tablename__ = "listings"
    id = db.Column(db.Integer, primary_key=True)

    listing_type = db.Column(db.String(20), nullable=False)  # resale / rent_annual / rent_seasonal
    status = db.Column(db.String(20), nullable=False, default="pending")  # pending / approved / rejected

    # Who put this row here: "admin" for one entered through
    # /admin/listings/new or the CSV import, "visitor" for a
    # /list-your-property submission.
    #
    # This is NOT a second spelling of `status`. An admin row is created
    # already approved, but a visitor row that an admin later approves stays
    # source="visitor" for good -- the question this column answers is "whose
    # listing is this", and the answer never changes. Mixing the two would
    # make "how many of these did the public send us" unanswerable the moment
    # the first one was approved.
    #
    # Defaults to "visitor" rather than "admin" deliberately: rows that
    # existed before this column did came in through the public form, and an
    # unknown origin should never be upgraded to "ours" by a default.
    source = db.Column(db.String(20), nullable=False, default="visitor")

    # Optional link to an existing Compound, for when the owner's unit sits
    # inside a development we already track (e.g. "Resale in Mountain View
    # Hyde Park"). Left null for anything else — most submissions won't have
    # a matching compound in the system, and that's expected, not an error.
    compound_id = db.Column(db.Integer, db.ForeignKey("compounds.id"), nullable=True)
    compound = db.relationship("Compound", backref="listings")

    title = db.Column(db.String(200), nullable=False)
    area = db.Column(db.String(150))
    location = db.Column(db.String(150))
    unit_type = db.Column(db.String(100))
    developer = db.Column(db.String(150))
    delivery_year = db.Column(db.Integer)
    bedrooms = db.Column(db.Integer)
    bathrooms = db.Column(db.Integer)
    area_sqm = db.Column(db.Numeric(10, 2))

    price = db.Column(db.Numeric(14, 2))  # resale only
    rent_amount = db.Column(db.Numeric(14, 2))  # rent_annual / rent_seasonal
    rent_cadence = db.Column(db.String(20))  # free text, e.g. "Monthly", "Per Week"
    price_per_week = db.Column(db.Numeric(14, 2))  # rent_seasonal only
    high_season_multiplier = db.Column(db.Numeric(4, 2))  # rent_seasonal only
    currency = db.Column(db.String(10), default="EGP")

    furnishing = db.Column(db.String(20))  # unfurnished / semi / furnished
    condition = db.Column(db.String(50))
    legal_status = db.Column(db.String(30))  # registered_title / court_validated / preliminary_contract / unknown
    seller_type = db.Column(db.String(20))  # owner / agent
    negotiable = db.Column(db.Boolean, default=False)

    # Admin-only — never rendered on any public template.
    owner_name = db.Column(db.String(150), nullable=False)
    owner_phone = db.Column(db.String(50), nullable=False)
    owner_email = db.Column(db.String(150))  # optional — carried over from the /sell step-1 form

    submitted_at = db.Column(db.DateTime, default=datetime.utcnow)
    reviewed_at = db.Column(db.DateTime)
    reviewed_by = db.Column(db.String(150))  # free text — there's no per-admin-user login, just a shared password

    # The cover, and the whole of the backward compatibility story. Every
    # listing that existed before galleries has exactly this and no rows in
    # listing_images; gallery() falls back to it, so none of them needed a
    # data migration. When images DO exist it is kept in sync with the first
    # of them, so anything still reading image_url directly -- the cards, the
    # CSV export, the sitemap -- keeps working untouched.
    image_url = db.Column(db.String(500))

    images = db.relationship(
        "ListingImage", backref="listing", lazy=True,
        cascade="all, delete-orphan", order_by="ListingImage.position")

    def gallery(self):
        """Every image for this listing, cover first.

        Falls back to the single image_url for rows that predate the gallery.
        Returns URLs, not records, because that is all any template needs.
        """
        if self.images:
            return [i.url for i in self.images]
        return [self.image_url] if self.image_url else []

    def cover(self):
        """The one image to show in a card or a hero, or None.

        Falls through to the linked compound's cover, which is what the
        templates already did inline before there was anywhere to put it.
        """
        shots = self.gallery()
        if shots:
            return shots[0]
        if self.compound and self.compound.cover_image_url:
            return self.compound.cover_image_url
        return None

    def image_count(self):
        return len(self.gallery())

    def listing_type_label(self):
        return LISTING_TYPE_LABELS.get(self.listing_type, self.listing_type or "—")

    def legal_status_label(self):
        return LEGAL_STATUS_LABELS.get(self.legal_status, self.legal_status or "—")

    def price_display(self):
        if self.listing_type == "resale":
            if self.price:
                return f"{int(self.price):,} {self.currency}"
            return "Price on request"
        if self.listing_type == "rent_seasonal" and self.price_per_week:
            return f"{int(self.price_per_week):,} {self.currency} / week"
        if self.rent_amount:
            suffix = f" / {self.rent_cadence}" if self.rent_cadence else ""
            return f"{int(self.rent_amount):,} {self.currency}{suffix}"
        return "Price on request"


class ListingImage(db.Model):
    """One photo on a Listing, ordered by `position` with 0 as the cover.

    `url` holds EITHER a local upload path ("/uploads/<uuid>.jpg") or an
    external address ("https://..."), exactly as Listing.image_url always
    has. Calling it `filename` and storing only filenames would have made the
    admin form's "Or Photo URL" field and the CSV import's `images` column
    impossible to represent -- both of which carry real URLs.

    That dual meaning is also why deletion has to check the prefix: see
    delete_upload_if_orphaned() in app.py, which refuses to touch anything
    that is not under /uploads/.
    """
    __tablename__ = "listing_images"
    id = db.Column(db.Integer, primary_key=True)
    listing_id = db.Column(db.Integer, db.ForeignKey("listings.id"), nullable=False)
    url = db.Column(db.String(500), nullable=False)
    # Gaps and duplicates are tolerated rather than enforced: the admin form
    # lets a human type the numbers, and renumbering their input behind their
    # back is worse than a stable sort over whatever they chose.
    position = db.Column(db.Integer, nullable=False, default=0)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class CompoundImage(db.Model):
    """One photo in a compound's gallery, ordered by `position`.

    `url` holds either a local upload path ("/uploads/<uuid>.jpg") or an
    outside address, exactly like ListingImage.url. A photo that still sits on
    one of the IMAGE_IMPORT_HOSTS is not shown on the public page until the
    background copy has brought it onto our own disk: the gallery never adds a
    new dependency on somebody else's image server.
    """
    __tablename__ = "compound_images"
    id = db.Column(db.Integer, primary_key=True)
    compound_id = db.Column(db.Integer, db.ForeignKey("compounds.id"), nullable=False, index=True)
    url = db.Column(db.String(500), nullable=False)
    position = db.Column(db.Integer, nullable=False, default=0)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


# ---------------------------------------------------------------------------
# The unlisted /latest page and its link back to Circles.
#
# This page is shared by Circles members as a private link. Nothing on it
# names Circles, a referral or a commission: to the visitor it is simply a
# page of projects on meleveneg.com, and the referral code rides along in the
# query string and a cookie.
# ---------------------------------------------------------------------------


class LatestProject(db.Model):
    """One card on /latest, ordered by `sort_order`.

    Two ways to make one, which is why nearly every column is nullable:
    pick an existing Compound (compound_id set, blank fields fall back to it)
    or type a project that has no Compound row at all. A field filled in here
    always wins over the compound's -- see resolved() -- so picking a compound
    is a starting point rather than a binding, and a price can be corrected
    for this page without editing the compound everyone else sees.
    """
    __tablename__ = "latest_projects"
    id = db.Column(db.Integer, primary_key=True)
    compound_id = db.Column(db.Integer, db.ForeignKey("compounds.id"), nullable=True)
    compound = db.relationship("Compound")
    name = db.Column(db.String(150))
    area = db.Column(db.String(150))
    developer = db.Column(db.String(150))
    # TEXT, not Numeric: "Starting 4,500,000 EGP" and "Price on request" are
    # both things this line has to be able to say, and a number column can
    # only say one of them.
    start_price = db.Column(db.String(120))
    payment_plan = db.Column(db.String(200))
    photo_url = db.Column(db.String(500))
    short_description = db.Column(db.String(500))
    # Gaps and duplicates tolerated, matching ListingImage.position: the admin
    # types these and renumbering behind them is worse than a stable sort.
    sort_order = db.Column(db.Integer, nullable=False, default=0)
    # Hidden, not deleted -- a project pulled from the page keeps the leads
    # already attached to it.
    is_visible = db.Column(db.Boolean, default=True, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    # --- new launches, pulled in automatically -------------------------------
    # "auto" means this row was created from _launches_query() rather than
    # typed by hand. The distinction matters because the two are owned by
    # different things, and the whole correctness of this feature rests on
    # that split:
    #
    #   THE ADMIN OWNS   is_visible, is_dismissed, sort_order and every
    #                    content column (name, start_price, payment_plan,
    #                    photo_url, short_description, area, developer).
    #   THE SYNC OWNS    launch_active and auto_payment_plan, and nothing else.
    #
    # _reconcile_latest_launches() therefore has no statement that writes an
    # admin-owned column on a row that already exists. A choice made here
    # cannot be undone by a later sync because nothing in the sync can reach
    # it -- not because the sync is careful.
    source = db.Column(db.String(10), nullable=False, default="manual")
    # The admin removed an auto project. The row is KEPT as a tombstone: it is
    # what stops the next sync adding the same launch straight back.
    is_dismissed = db.Column(db.Boolean, default=False, nullable=False)
    # Is this compound still a launch? Set False when it stops being one,
    # which takes it off the page WITHOUT discarding anything typed here --
    # so re-flagging it later brings the row back exactly as it was left.
    launch_active = db.Column(db.Boolean, default=True, nullable=False)
    # A payment plan derived from the compound's own launch units, and only
    # when every one of them says the same thing (see
    # _unanimous_launch_plans()). Cached on the row rather than worked out at
    # render time, which would be one extra query per card. Separate from
    # payment_plan so that typing an override never destroys the derived
    # value, and refreshing the derived value never destroys an override.
    auto_payment_plan = db.Column(db.String(200))

    def on_page(self):
        """Should this card be rendered?

        Three independent reasons not to be, two of them the admin's and one
        the sync's -- kept as separate columns so neither can silently undo
        the other.
        """
        return bool(self.is_visible) and not self.is_dismissed and bool(self.launch_active)

    def resolved(self):
        """What this card actually shows, after falling back to the compound.

        Every read path goes through here rather than reading the columns
        directly, so a card built from a compound and one typed by hand are
        the same shape to the template, the OG tags and the lead.
        """
        c = self.compound
        price = self.start_price
        if not price and c is not None and c.min_price is not None:
            price = f"{int(c.min_price):,} {c.currency or 'EGP'}"
        # Typed override first, then the plan derived from the compound's own
        # launch units, then nothing. Never a guess: auto_payment_plan is only
        # set when every launch unit agreed, so an empty one here means the
        # compound genuinely does not state a single plan, and the card leaves
        # the row out rather than inventing one.
        plan = self.payment_plan or self.auto_payment_plan or ""
        return {
            "id": self.id,
            "name": (self.name or (c.name if c else "") or "").strip(),
            "area": (self.area or (c.area if c else "") or "").strip(),
            "developer": (self.developer or (c.developer if c else "") or "").strip(),
            "start_price": (price or "").strip(),
            "payment_plan": plan.strip(),
            "photo_url": (self.photo_url or (c.cover_image_url if c else "") or "").strip(),
            "short_description": (self.short_description
                                  or (c.short_description if c else "") or "").strip(),
            "slug": c.slug if c else None,
        }


class LatestVisit(db.Model):
    """One row per visit to /latest carrying a referral code.

    Rolled up per code/project/day before anything is sent to Circles, so the
    member sees a visit count without Circles ever holding a row per visitor.
    `code` is stored as given rather than as a member id: this table is
    written on a public request and must not need a lookup to succeed.
    """
    __tablename__ = "latest_visits"
    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(64), nullable=False, index=True)
    latest_project_id = db.Column(db.Integer, db.ForeignKey("latest_projects.id"), nullable=True)
    # Date only. The member is shown a count, and an exact arrival time is one
    # more thing about a visitor than the count needs.
    day = db.Column(db.String(10), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    # Set once the day's rollup for this code has been accepted by Circles.
    reported_at = db.Column(db.DateTime, nullable=True)


class CirclesOutbox(db.Model):
    """Everything bound for Circles, written in the same transaction as the
    thing it describes.

    The point is requirement 7: a lead is never lost because Circles was down.
    The send is not attempted inline with the visitor's request -- the row is
    committed first, and delivery is a separate step that retries with
    backoff. A visitor's form therefore cannot fail, or hang, because another
    service is unreachable.

    `payload` is the exact JSON body that will be signed and posted, built at
    write time: if the lead is edited afterwards, what was queued is still
    what gets delivered, and a retry cannot send something different from the
    first attempt.
    """
    __tablename__ = "circles_outbox"
    id = db.Column(db.Integer, primary_key=True)
    event_type = db.Column(db.String(40), nullable=False)   # "lead" | "lead_status" | "visits"
    payload = db.Column(db.Text, nullable=False)
    attempts = db.Column(db.Integer, nullable=False, default=0)
    last_error = db.Column(db.String(500))
    # NULL once delivered. A row is only ever marked delivered on a 2xx.
    delivered_at = db.Column(db.DateTime, nullable=True)
    next_attempt_at = db.Column(db.DateTime, default=datetime.utcnow)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class JobLock(db.Model):
    """One row per recurring job: its lease, its schedule, and how it last went.

    THE PROBLEM THIS SOLVES: the sync runs inside the web service, and the web
    service is several gunicorn workers, each with its own scheduler thread.
    Without a shared lock every worker would reconcile and flush at the same
    moment -- and the outbox would be read by several of them at once, which
    is how one lead gets delivered N times. During a redeploy old and new
    workers overlap, so the window is not even rare.

    WHY A TABLE AND NOT pg_try_advisory_lock: the database is Postgres in
    production and SQLite in the tests, and a lock that cannot be exercised by
    the suite is a lock nobody has checked. This is one conditional UPDATE and
    works identically on both.

    locked_until is a LEASE, not a flag. A worker killed mid-run (a redeploy
    does exactly that) can never release the lock, so a boolean would wedge
    the job forever. The lease simply expires and the next worker picks it up.

    next_run_at is what makes the interval global rather than per worker.
    Without it, five workers ticking every five minutes would run the job five
    times per interval; with it, whoever gets there first sets the next due
    time and the rest find nothing to do.
    """
    __tablename__ = "job_locks"
    name = db.Column(db.String(64), primary_key=True)
    # NULL or in the past = free. Set to now + lease when a worker takes it.
    locked_until = db.Column(db.DateTime)
    # Who holds it, for reading the logs when something looks stuck. Never
    # used to decide anything -- the expiry does that.
    owner = db.Column(db.String(120))
    # When the job is next due. The lock is only taken if this has passed.
    next_run_at = db.Column(db.DateTime)
    # The last run that finished without raising. This is what /admin/latest
    # shows, because "it is scheduled" and "it is working" are different
    # claims and only the second one is worth displaying.
    last_success_at = db.Column(db.DateTime)
    last_error = db.Column(db.String(500))
    last_error_at = db.Column(db.DateTime)
    runs = db.Column(db.Integer, nullable=False, default=0)


class PriceAlert(db.Model):
    """A visitor who asked to be told when something changes ("Notify me").

    compound_id set: tell them when that project's starting price changes.
    compound_id empty: tell them when a new launch is added. Nothing here is
    sent by the site: /admin/alerts lists who is due a message and opens
    WhatsApp with it written, and a person presses send.
    """
    __tablename__ = "price_alerts"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(150), nullable=False)
    phone = db.Column(db.String(50), nullable=False)
    compound_id = db.Column(db.Integer, db.ForeignKey("compounds.id", ondelete="CASCADE"), nullable=True)
    compound = db.relationship("Compound")
    # What they last knew: the starting price when they asked (or were last
    # told), and the newest launch that existed then.
    last_price = db.Column(db.Numeric(14, 2))
    last_launch_id = db.Column(db.Integer, default=0)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    notified_at = db.Column(db.DateTime)
