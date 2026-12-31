"""English wording built from the rows themselves.

Most compound descriptions are one imported sentence, and a page that says
one sentence gives a buyer and a search engine nothing to read. Everything
here is assembled from what the database already states about a compound,
its units and its neighbours: nothing is estimated, and a fact that is not
in the rows is left out rather than worded around.
"""

import re

from ar_content import plan_parts, years_ar

BRAND = "Meleven Consultancy"

# A unit's delivery year outside this range is a data error (one row says 8).
DELIVERY_YEAR_MIN, DELIVERY_YEAR_MAX = 2020, 2045

# Below this many characters a stored description is a stub, and the page
# says more by listing the facts.
THIN_DESCRIPTION = 200

_PLURALS = {"duplex": "duplexes", "penthouse": "penthouses", "studio": "studios",
            "office": "offices", "clinic": "clinics", "retail": "retail units",
            "pharmacy": "pharmacies", "family house": "family houses"}


def money(value, currency="EGP"):
    """12500000 -> '12.5M EGP'; under a million is written in full."""
    if value is None:
        return ""
    number = float(value)
    currency = (currency or "EGP").upper()
    if number >= 1_000_000:
        return f"{number / 1_000_000:.2f}".rstrip("0").rstrip(".") + f"M {currency}"
    return f"{number:,.0f} {currency}"


def full_money(value, currency="EGP"):
    if value is None:
        return ""
    return f"{float(value):,.0f} {(currency or 'EGP').upper()}"


def plural(unit_type):
    word = (unit_type or "").strip()
    low = word.lower()
    if low in _PLURALS:
        return _PLURALS[low]
    if low.endswith("s"):
        return low
    return low + "s"


def _join(words):
    words = list(words)
    if len(words) <= 1:
        return "".join(words)
    return ", ".join(words[:-1]) + " and " + words[-1]


def _distinct(values):
    seen = []
    for value in values:
        value = (value or "").strip()
        if value and value not in seen:
            seen.append(value)
    return seen


def unit_types(compound):
    return _distinct(u.unit_type for u in compound.units)


def place(compound):
    """'Mostakbal City, New Cairo', never 'New Cairo, New Cairo'."""
    area = (compound.area or "").strip()
    region = (compound.location or "").strip()
    if area and region and area.lower() != region.lower():
        return f"{area}, {region}"
    return area or region


def tidy(text):
    """The imported one-liners say 'in New Cairo, New Cairo'. Say it once."""
    return re.sub(r"\b([A-Z][\w .'-]{2,40}), \1\b", r"\1", text or "")


def plan_summary(compound):
    """'from 5% down payment, instalments over up to 10 years', or ''."""
    downs, years = [], []
    for unit in compound.units:
        parts = plan_parts(unit.payment_plan)
        if parts["down"] is not None:
            downs.append(parts["down"])
        if parts["years"] is not None:
            years.append(parts["years"])
    bits = []
    if downs:
        bits.append(f"a down payment from {min(downs):g}%")
    if years:
        bits.append(f"instalments over up to {max(years):g} years")
    return " and ".join(bits)


def delivery_years(compound):
    years = sorted({u.delivery_year for u in compound.units
                    if u.delivery_year and DELIVERY_YEAR_MIN <= u.delivery_year <= DELIVERY_YEAR_MAX})
    if not years and compound.delivery_year:
        years = [compound.delivery_year]
    return years


def _span(values, unit=""):
    values = [v for v in values if v]
    if not values:
        return ""
    lo, hi = min(values), max(values)
    text = f"{lo:g}" if lo == hi else f"{lo:g} to {hi:g}"
    return text + unit


def is_thin(compound):
    return len((compound.full_description or "").strip()) < THIN_DESCRIPTION


def restates(compound):
    """True when the long description is only the short one said again
    ('X is a residential development…' under 'A residential development…'),
    which is how the imported rows read. Anything else was written by a
    person and is never hidden."""
    norm = lambda t: re.sub(r"\W+", " ", (t or "").lower()).strip()
    short, full = norm(compound.short_description), norm(compound.full_description)
    if not full:
        return True
    if not short:
        return False
    tail = short.split(" ", 1)[-1]          # without the leading 'A'
    extra = len(full) - len(short)
    return full.endswith(tail) and extra <= len(norm(compound.name)) + 12


def overview(compound):
    """Paragraphs of plain facts for a compound whose own description is a
    stub. [] when the rows hold nothing worth a sentence."""
    name = (compound.name or "").strip()
    developer = (compound.developer or "").strip()
    where = place(compound)
    types = unit_types(compound)
    currency = compound.currency or "EGP"

    first = name
    if developer:
        first += f" is a project by {developer}"
    if where:
        first += (" in " if developer else " is in ") + where
    first += "."
    if not developer and not where:
        first = ""
    opening = [first] if first else []
    if compound.land_area_acres:
        opening.append(f"It covers about {float(compound.land_area_acres):g} acres.")

    homes = []
    if types:
        sentence = f"{name} offers {_join(plural(t) for t in types[:6])}"
        beds = _span([u.bedrooms for u in compound.units])
        areas = _span([float(u.area_sqm) for u in compound.units if u.area_sqm])
        details = []
        if beds:
            details.append(f"{beds} bedrooms")
        if areas:
            details.append(f"{areas} m²")
        if details:
            sentence += ", with " + " and ".join(details)
        homes.append(sentence + ".")

    money_lines = []
    if compound.min_price is not None:
        sentence = f"Prices start from {money(compound.min_price, currency)}"
        if compound.max_price is not None and compound.max_price != compound.min_price:
            sentence += f" and reach {money(compound.max_price, currency)}"
        money_lines.append(sentence + ".")
    plan = plan_summary(compound)
    if plan:
        money_lines.append(f"Payment plans include {plan}.")
    years = delivery_years(compound)
    if years:
        money_lines.append(f"Delivery is from {years[0]}." if len(years) == 1
                           else f"Delivery runs from {years[0]} to {years[-1]}, depending on the unit.")

    paragraphs = [" ".join(p) for p in (opening, homes + money_lines) if p]
    # One bare sentence is no better than the stub it would replace.
    return paragraphs if (homes or money_lines) else []


def faq(compound):
    """Questions a buyer types, answered from the rows. A question whose
    answer is not in the data is not asked."""
    name = (compound.name or "").strip()
    developer = (compound.developer or "").strip()
    where = place(compound)
    currency = compound.currency or "EGP"
    items = []
    if compound.min_price is not None:
        answer = f"Prices in {name} start from {full_money(compound.min_price, currency)}"
        if compound.max_price is not None and compound.max_price != compound.min_price:
            answer += f" and reach {full_money(compound.max_price, currency)}"
        items.append((f"What are the prices in {name}?",
                      answer + ", depending on the unit type and size."))
    if where:
        items.append((f"Where is {name}?", f"{name} is in {where}."))
    if developer:
        items.append((f"Who is the developer of {name}?", f"{name} is developed by {developer}."))
    plan = plan_summary(compound)
    if plan:
        items.append((f"What are the payment plans in {name}?",
                      f"Payment plans in {name} include {plan}. Plans change with the developer, "
                      f"so confirm the current one with {BRAND}."))
    types = unit_types(compound)
    if types:
        items.append((f"What unit types are available in {name}?",
                      f"{name} offers {_join(plural(t) for t in types[:8])}."))
    years = delivery_years(compound)
    if years:
        items.append((f"When is {name} delivered?",
                      f"Delivery in {name} is from {years[0]}." if len(years) == 1 else
                      f"Delivery in {name} runs from {years[0]} to {years[-1]}, depending on the unit."))
    return items


def faq_markup(items):
    return {
        "@context": "https://schema.org",
        "@type": "FAQPage",
        "mainEntity": [{"@type": "Question", "name": question,
                        "acceptedAnswer": {"@type": "Answer", "text": answer}}
                       for question, answer in items],
    }


def _cheapest(compounds):
    priced = [c for c in compounds if c.min_price is not None and (c.currency or "EGP") == "EGP"]
    return min(priced, key=lambda c: c.min_price) if priced else None


def _count(compounds):
    n = len(compounds)
    return f"{n} project{'s' if n != 1 else ''}"


def group_types(compounds):
    return _distinct(u.unit_type for c in compounds for u in c.units)


def place_intro(name, compounds, parent=""):
    sentences = [f"{BRAND} lists {_count(compounds)} in {name}"
                 + (f", {parent}" if parent and parent != name else "") + ", direct from the developers."]
    cheapest = _cheapest(compounds)
    if cheapest is not None:
        sentences.append(f"Prices start from {money(cheapest.min_price)} in {cheapest.name}.")
    developers = _distinct(c.developer for c in compounds)
    if developers:
        sentences.append("Developers here include " + _join(developers[:5]) + ".")
    types = group_types(compounds)
    if types:
        sentences.append("You will find " + _join(plural(t) for t in types[:6]) + ".")
    return " ".join(sentences)


def place_faq(name, compounds):
    items = []
    cheapest = _cheapest(compounds)
    if cheapest is not None:
        items.append((f"What are property prices in {name}?",
                      f"Prices in {name} start from {full_money(cheapest.min_price)} in "
                      f"{cheapest.name}, and vary with the project, unit type and size."))
    names = [c.name for c in compounds]
    if names:
        items.append((f"Which compounds are in {name}?",
                      "Projects available include " + ", ".join(names[:8])
                      + (" and more." if len(names) > 8 else ".")))
    developers = _distinct(c.developer for c in compounds)
    if developers:
        items.append((f"Which developers build in {name}?",
                      ", ".join(developers[:8]) + (" and others." if len(developers) > 8 else ".")))
    downs, years = [], []
    for c in compounds:
        for u in c.units:
            parts = plan_parts(u.payment_plan)
            if parts["down"] is not None:
                downs.append(parts["down"])
            if parts["years"] is not None:
                years.append(parts["years"])
    if downs or years:
        bits = []
        if downs:
            bits.append(f"a down payment from {min(downs):g}%")
        if years:
            bits.append(f"instalments over up to {max(years):g} years")
        items.append((f"What payment plans are offered in {name}?",
                      f"Plans in {name} include " + " and ".join(bits)
                      + ". Each project has its own plan."))
    return items


def developer_intro(name, compounds):
    sentences = [f"{BRAND} lists {_count(compounds)} by {name}."]
    areas = _distinct((c.area or c.location) for c in compounds)
    if areas:
        sentences.append("They are in " + _join(areas[:5]) + ".")
    cheapest = _cheapest(compounds)
    if cheapest is not None:
        sentences.append(f"Prices start from {money(cheapest.min_price)} in {cheapest.name}.")
    types = group_types(compounds)
    if types:
        sentences.append("Unit types include " + _join(plural(t) for t in types[:6]) + ".")
    return " ".join(sentences)


def price_from(compound):
    """'18.5M EGP' for a card or the bar, '' when there is no price."""
    if compound.min_price is None:
        return ""
    return money(compound.min_price, compound.currency or "EGP")


def stats(compound, lang="en"):
    """Up to three headline figures for the strip under a compound's name:
    (label, value, small print). Only what the rows state."""
    arabic = lang == "ar"
    out = []
    if compound.min_price is not None:
        number = float(compound.min_price)
        currency = (compound.currency or "EGP").upper()
        if number >= 1_000_000:
            short = f"{number / 1_000_000:.2f}".rstrip("0").rstrip(".")
            if arabic:
                unit = {"EGP": "جنيه", "USD": "دولار", "EUR": "يورو"}.get(currency, currency)
                out.append(("تبدأ من", short, f"مليون {unit}"))
            else:
                out.append(("From", short + "M", currency))
        else:
            out.append(("تبدأ من" if arabic else "From", f"{number:,.0f}",
                        ({"EGP": "جنيه"}.get(currency, currency) if arabic else currency)))
    downs, years = [], []
    for unit in compound.units:
        parts = plan_parts(unit.payment_plan)
        if parts["down"] is not None:
            downs.append(parts["down"])
        if parts["years"] is not None:
            years.append(parts["years"])
    if years:
        longest = max(years)
        small = ""
        if downs:
            small = (f"مقدم من {min(downs):g}%" if arabic else f"from {min(downs):g}% down")
        out.append(("التقسيط حتى" if arabic else "Instalments",
                    years_ar(longest) if arabic else f"{longest:g} years", small))
    beds = [u.bedrooms for u in compound.units if u.bedrooms]
    if beds:
        lo, hi = min(beds), max(beds)
        value = f"{lo}" if lo == hi else (f"{lo} - {hi}" if arabic else f"{lo} to {hi}")
        out.append(("غرف النوم" if arabic else "Bedrooms", value, ""))
    if len(out) < 3 and compound.delivery_year:
        out.append(("الاستلام" if arabic else "Delivery", str(compound.delivery_year), ""))
    return out[:3]
