"""Builds static/css/dark.css from the site's own styles.

The site's colours are not semantic (--color-white is both a page background
and the text on navy), so dark mode cannot be a swap of variables. This reads
every public rule and writes a dark twin for the ones that paint a light
surface, dark text or a light border. Run it again after changing colours:

    python3 scripts/build_dark_css.py

Hand-written corrections live at the bottom of this file (EXTRA), not in the
generated sheet, so a rebuild never loses them.
"""
import colorsys
import glob
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VARS = {"--color-navy": "#104480", "--color-navy-dark": "#0a2144", "--color-gold": "#c69d7a",
        "--color-cream": "#f6f1ea", "--color-white": "#ffffff", "--color-text": "#24303f",
        "--color-text-muted": "#6b7686"}
NAMED = {"white": "#ffffff", "black": "#000000"}

PAGE, SURFACE, RAISED, LINE = "#0b1524", "#121f33", "#18283f", "#27395a"
TEXT, HEAD, MUTED, LINK = "#e4e9f0", "#f4f6f9", "#a7b2c3", "#9cc3f5"


def rgb(value):
    v = value.strip().lower().replace("!important", "").strip()
    m = re.fullmatch(r"var\((--[a-z-]+)(?:\s*,[^)]*)?\)", v)
    if m:
        v = VARS.get(m.group(1), "")
    v = NAMED.get(v, v)
    m = re.fullmatch(r"#([0-9a-f]{3}|[0-9a-f]{6})", v)
    if m:
        h = m.group(1)
        if len(h) == 3:
            h = "".join(c * 2 for c in h)
        return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4)) + (1.0,)
    m = re.fullmatch(r"rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*(?:,\s*([\d.]+))?\s*\)", v)
    if m:
        return (int(m.group(1)), int(m.group(2)), int(m.group(3)), float(m.group(4) or 1))
    return None


def light(c):
    return (0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]) / 255


def sat(c):
    return colorsys.rgb_to_hls(c[0] / 255, c[1] / 255, c[2] / 255)[2]


def rules(css):
    """Yields (media, selector, body) for plain rules, one level of @media deep."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    i, n, media = 0, len(css), ""
    depth_media = False
    while i < n:
        j = css.find("{", i)
        if j < 0:
            break
        head = css[i:j].strip()
        if "}" in head:                       # closes an @media block first
            head = head.split("}")[-1].strip()
            depth_media, media = False, ""
        if head.startswith("@media") or head.startswith("@supports"):
            media, depth_media, i = head, True, j + 1
            continue
        if head.startswith("@"):              # @keyframes, @font-face: skip whole block
            depth, k = 1, j + 1
            while k < n and depth:
                depth += {"{": 1, "}": -1}.get(css[k], 0)
                k += 1
            i = k
            continue
        k = css.find("}", j)
        if k < 0:
            break
        yield (media if depth_media else ""), head, css[j + 1:k]
        i = k + 1
        if depth_media and css[i:i + 40].lstrip().startswith("}"):
            i = css.find("}", i) + 1
            depth_media, media = False, ""


def twin(selector, body):
    decl = {}
    for part in body.split(";"):
        if ":" in part:
            k, v = part.split(":", 1)
            decl[k.strip().lower()] = v.strip()
    out = []
    bg = decl.get("background-color") or decl.get("background") or ""
    bgc = rgb(bg) if "gradient" not in bg and "url(" not in bg else None
    light_bg = bgc is not None and bgc[3] > 0.5 and light(bgc) > 0.8
    strong_bg = bgc is not None and bgc[3] > 0.5 and not light_bg   # navy, gold: keep, and keep its text
    imp = " !important" if "!important" in bg else ""
    if light_bg:
        tone = PAGE if selector.strip() in ("body", "html") else (RAISED if light(bgc) < 0.97 and sat(bgc) > 0.2 else SURFACE)
        key = "background-color" if "background-color" in decl else "background"
        out.append(f"{key}: {tone}{imp}")
    col = rgb(decl.get("color", ""))
    if col is not None and not strong_bg and light(col) < 0.5 and sat(col) < 0.95:
        warm = col[0] > col[2] + 25                       # gold-ish text stays gold
        if not warm:
            is_muted = 0.3 < light(col) < 0.5
            heading = re.search(r"(^|[\s,>])h[1-4]\b|title|__name|heading", selector) is not None
            imp2 = " !important" if "!important" in decl["color"] else ""
            out.append(f"color: {MUTED if is_muted else (HEAD if heading else TEXT)}{imp2}")
    for k in ("border", "border-color", "border-top", "border-bottom", "border-left", "border-right"):
        v = decl.get(k)
        if not v:
            continue
        m = re.search(r"(#[0-9a-fA-F]{3,6}|rgba?\([^)]*\)|var\(--color-[a-z-]+\))", v)
        c = rgb(m.group(1)) if m else None
        if c is not None and c[3] > 0.5 and light(c) > 0.72 and sat(c) < 0.6:
            out.append(f"{k}: {v.replace(m.group(1), LINE)}")
    return out


def prefixed(selector):
    parts = []
    for s in selector.split(","):
        s = s.strip()
        if not s or s.startswith(":root") or s.startswith("html") or "%" in s or s in ("from", "to"):
            continue
        parts.append('html[data-theme="dark"] body' if s == "body" else f'html[data-theme="dark"] {s}')
    return ",\n".join(parts)


EXTRA = """
/* ---- hand-written: things the reader above cannot see ---- */
html[data-theme="dark"] { color-scheme: dark; }
html[data-theme="dark"] body { background: %(PAGE)s; color: %(TEXT)s; }
html[data-theme="dark"] main p a:not([class]), html[data-theme="dark"] main li a:not([class]) { color: %(LINK)s; }
html[data-theme="dark"] .mv-promo-card::before { background: linear-gradient(90deg, rgba(11,21,36,.97) 0%%, rgba(11,21,36,.93) 45%%, rgba(11,21,36,.25) 75%%, rgba(11,21,36,0) 100%%); }
html[data-theme="dark"] input, html[data-theme="dark"] select, html[data-theme="dark"] textarea {
  background-color: %(RAISED)s; color: %(TEXT)s; border-color: %(LINE)s; }
html[data-theme="dark"] input::placeholder, html[data-theme="dark"] textarea::placeholder { color: %(MUTED)s; }
html[data-theme="dark"] [style*="background:var(--color-white)"], html[data-theme="dark"] [style*="background: var(--color-white)"],
html[data-theme="dark"] [style*="background:#fff"], html[data-theme="dark"] [style*="background: #fff"] { background: %(PAGE)s !important; }
html[data-theme="dark"] [style*="background:var(--color-cream)"], html[data-theme="dark"] [style*="background: var(--color-cream)"] { background: %(SURFACE)s !important; }
html[data-theme="dark"] img, html[data-theme="dark"] video { filter: brightness(.92); }
html[data-theme="dark"] .leaflet-tile-pane { filter: brightness(.72) contrast(1.05) saturate(.8); }
.theme-toggle { display: inline-flex; align-items: center; justify-content: center; width: 30px; height: 30px; margin-inline: 6px;
  border-radius: 50%%; border: 1px solid rgba(255,255,255,.45); background: transparent; color: #fff; cursor: pointer; padding: 0; flex: none; }
.theme-toggle svg { width: 15px; height: 15px; }
""" % globals()


def main():
    sources = [os.path.join(ROOT, "static/css/style.css")]
    sources += sorted(p for p in glob.glob(os.path.join(ROOT, "templates/*.html"))
                      if not os.path.basename(p).endswith("_v2.html"))
    blocks, seen = [], set()
    for path in sources:
        text = open(path, encoding="utf-8").read()
        if path.endswith(".html"):
            text = re.sub(r"\{#.*?#\}|\{%.*?%\}|\{\{.*?\}\}", "", text, flags=re.S)
            text = "\n".join(re.findall(r"<style[^>]*>(.*?)</style>", text, flags=re.S))
        for media, selector, body in rules(text):
            decls = twin(selector, body)
            sel = prefixed(selector)
            if not decls or not sel:
                continue
            rule = f"{sel} {{ {'; '.join(decls)}; }}"
            if media:
                rule = f"{media} {{\n{rule}\n}}"
            if rule not in seen:
                seen.add(rule)
                blocks.append(rule)
    out = ("/* Generated by scripts/build_dark_css.py - do not edit by hand. */\n"
           + "\n".join(blocks) + "\n" + EXTRA)
    with open(os.path.join(ROOT, "static/css/dark.css"), "w", encoding="utf-8") as fh:
        fh.write(out)
    print(len(blocks), "rules,", len(out), "bytes")


if __name__ == "__main__":
    main()
