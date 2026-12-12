#!/usr/bin/env python3
"""Build an EPUB of the recipe site.

Reads every recipe in _recipes/*.md (front matter only, as the site does) and
writes one EPUB that mirrors the site: an index, then one chapter per recipe
with its time/yield line, the tabular recipe card, numbered footnotes and
extra notes. Source credits are not included.

The recipe card is the same grid the site draws in _includes/recipe-grid.html,
ported to Python so it ends up as a real <table> in the book.

Usage:
    python3 _epub/build.py [--repo .] [--out _out/Recipes.epub]

Needs: PyYAML. Pillow is optional (used to draw the cover image).
"""
import argparse
import datetime as dt
import html
import io
import os
import re
import sys
import uuid
import zipfile
from pathlib import Path

import yaml


# --------------------------------------------------------------------------
# Reading the site
# --------------------------------------------------------------------------

FRONT_MATTER = re.compile(r"\A---\s*\n(.*?)\n---\s*(?:\n|\Z)", re.S)


def read_front_matter(path):
    text = path.read_text(encoding="utf-8")
    m = FRONT_MATTER.match(text)
    if not m:
        return {}, text
    return (yaml.safe_load(m.group(1)) or {}), text[m.end():]


def load_site(repo):
    cfg_path = repo / "_config.yml"
    cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) if cfg_path.exists() else {}
    recipes = []
    for p in sorted((repo / "_recipes").glob("*.md")):
        fm, _body = read_front_matter(p)
        if fm.get("published") is False:
            continue
        fm["_slug"] = p.stem
        fm.setdefault("title", p.stem.replace("-", " ").title())
        recipes.append(fm)
    # Same order as the site's index: sort by title.
    recipes.sort(key=lambda r: str(r.get("title", "")))
    return cfg or {}, recipes


# --------------------------------------------------------------------------
# Recipe card grid (port of _includes/recipe-grid.html)
# --------------------------------------------------------------------------

def esc(s):
    return html.escape(str(s), quote=True)


def is_leaf(n):
    return isinstance(n, str)


def col(n):
    if is_leaf(n):
        return 0
    return 1 + max(col(k) for k in n[2:])


def render_card(setup, tree):
    """Return (table_html, notes) for one recipe card."""
    cells = {}   # row -> list of (col, html)
    ops = []
    state = {"r": 0}

    def put(row, c, h):
        cells.setdefault(row, []).append((c, h))

    def walk(n):
        start = state["r"]
        c = col(n)
        if is_leaf(n):
            q, _, t = n.partition("|")
            put(state["r"], 0,
                f'<td class="ing"><span class="q">{esc(q)}</span> {esc(t)}</td>')
            state["r"] += 1
            return start, state["r"], c
        kids = [walk(k) for k in n[2:]]
        for (ks, ke, kc) in kids:
            for w in range(kc + 1, c):
                put(ks, w, f'<td class="wait" rowspan="{ke - ks}"></td>')
        if n[0] is not None:
            ops.append({"n": n, "row": start, "c": c, "span": state["r"] - start})
        return start, state["r"], c

    total = col(tree) + (1 if tree[0] is not None else 0)
    walk(tree)
    ops.sort(key=lambda o: (o["c"], o["row"]))

    notes = [setup[1]] if setup and len(setup) > 1 and setup[1] else []
    for o in ops:
        n = o["n"]
        k = 0
        if len(n) > 1 and n[1]:
            notes.append(n[1])
            k = len(notes)
        cls = "fin" if n is tree else "op"
        sup = f'<sup><a href="#{{rid}}-n{k}" id="{{rid}}-r{k}">{k}</a></sup>' if k else ""
        put(o["row"], o["c"],
            f'<td class="{cls}" rowspan="{o["span"]}">{esc(n[0])}{sup}</td>')

    rows = []
    if setup:
        sup = ""
        if len(setup) > 1 and setup[1]:
            sup = '<sup><a href="#{rid}-n1" id="{rid}-r1">1</a></sup>'
        rows.append(f'<tr><td class="setup" colspan="{total}">{esc(setup[0])}{sup}</td></tr>')
    for r in sorted(cells):
        rows.append("<tr>" + "".join(h for _, h in sorted(cells[r], key=lambda x: x[0])) + "</tr>")

    table = '<table class="rc"><tbody>\n' + "\n".join(rows) + "\n</tbody></table>"
    return table, notes


# --------------------------------------------------------------------------
# XHTML pages
# --------------------------------------------------------------------------

def page(title, body, lang):
    return f"""<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" lang="{lang}" xml:lang="{lang}">
<head>
<meta charset="utf-8"/>
<title>{esc(title)}</title>
<link rel="stylesheet" type="text/css" href="style.css"/>
</head>
<body>
{body}
</body>
</html>
"""


def recipe_page(r, lang):
    rid = r["_slug"]
    parts = [f'<section class="art" epub:type="chapter" id="{rid}">']
    parts.append(f"<h1>{esc(r['title'])}</h1>")

    meta = []
    if r.get("time"):
        meta.append(f"Time <b>{esc(r['time'])}</b>")
    if r.get("serves"):
        meta.append(f"Yield <b>{esc(r['serves'])}</b>")
    if meta:
        parts.append(f'<p class="m">{" · ".join(meta)}</p>')

    if r.get("tree"):
        table, notes = render_card(r.get("setup"), r["tree"])
        parts.append('<div class="rcwrap">' + table.replace("{rid}", rid) + "</div>")
        if notes:
            items = "".join(
                f'<li id="{rid}-n{i}">{esc(t)}</li>' for i, t in enumerate(notes, 1))
            parts.append(f'<ol class="notes">{items}</ol>')

    if r.get("more"):
        items = "".join(f"<li>{esc(t)}</li>" for t in r["more"])
        parts.append(f'<ul class="more">{items}</ul>')

    # Sources (source_name / source_url) are left out of the book on purpose.

    parts.append('<p class="back"><a href="index.xhtml">← All recipes</a></p>')
    parts.append("</section>")
    return page(r["title"], "\n".join(parts), lang)


def index_page(title, recipes, updated, lang):
    items = []
    for r in recipes:
        t = f'<span class="m">{esc(r["time"])}</span>' if r.get("time") else ""
        items.append(
            f'<li><a href="{r["_slug"]}.xhtml"><span class="t">{esc(r["title"])}</span></a>{t}</li>')
    body = (f'<h1 class="title">{esc(title)}</h1>\n'
            f'<p class="updated">Updated {esc(updated)} · {len(recipes)} recipes</p>\n'
            f'<ul class="list">\n' + "\n".join(items) + "\n</ul>")
    return page(title, body, lang)


def nav_page(title, recipes, lang):
    items = "\n".join(
        f'<li><a href="{r["_slug"]}.xhtml">{esc(r["title"])}</a></li>' for r in recipes)
    body = f"""<nav epub:type="toc" id="toc">
<h1>Contents</h1>
<ol>
<li><a href="index.xhtml">{esc(title)}</a></li>
{items}
</ol>
</nav>
<nav epub:type="landmarks" hidden="">
<ol>
<li><a epub:type="toc" href="index.xhtml">Recipes</a></li>
<li><a epub:type="bodymatter" href="index.xhtml">Start</a></li>
</ol>
</nav>"""
    return page("Contents", body, lang)


def ncx(book_id, title, recipes):
    points = [("index", title, "index.xhtml")] + [
        (r["_slug"], r["title"], f'{r["_slug"]}.xhtml') for r in recipes]
    nav = "\n".join(
        f'<navPoint id="np-{i}" playOrder="{i}"><navLabel><text>{esc(t)}</text></navLabel>'
        f'<content src="{src}"/></navPoint>'
        for i, (_id, t, src) in enumerate(points, 1))
    return f"""<?xml version="1.0" encoding="utf-8"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
<head><meta name="dtb:uid" content="{book_id}"/></head>
<docTitle><text>{esc(title)}</text></docTitle>
<navMap>
{nav}
</navMap>
</ncx>
"""


CSS = """
body{font-family:serif;line-height:1.45;margin:0;padding:0}
h1{font-weight:bold;line-height:1.15;margin:0 0 0.4em;page-break-after:avoid}
a{color:inherit}
.title{font-size:2em;padding-bottom:0.3em;border-bottom:3px double #000}
.updated{font-size:0.85em;color:#555;margin:0.4em 0 1em}
.list{list-style:none;margin:0;padding:0}
.list li{border-bottom:1px solid #999;padding:0.6em 0}
.list .t{font-weight:bold;font-size:1.15em}
.list .m{display:block;font-size:0.8em;color:#555}
.list a{text-decoration:none}
.art h1{font-size:1.8em;margin-top:0.2em}
.art .m{font-size:0.85em;color:#444;padding-bottom:0.8em;margin:0 0 1em;border-bottom:1px solid #999}
.rcwrap{margin:0 0 0.5em}
.rc{width:100%;border-collapse:collapse;font-size:0.8em;line-height:1.25}
.rc td{border:1px solid #000;padding:0.3em 0.4em;vertical-align:middle}
.rc .setup{text-align:center;background:#eee}
.rc .ing .q{color:#555;white-space:nowrap}
.rc .op{text-align:center}
.rc .fin{text-align:center;font-weight:bold;background:#eee}
.rc sup{font-size:0.7em;font-weight:bold}
.rc sup a{text-decoration:none}
.notes{margin:1em 0 0;padding:0.8em 0 0 1.6em;border-top:1px solid #000;font-size:0.9em}
.notes li{margin:0 0 0.4em}
.more{margin:1em 0 0;padding:0.6em 0 0 1.2em;border-top:1px solid #999;font-size:0.9em;color:#444}
.src{margin:1em 0 0;font-size:0.85em;color:#444;font-style:italic}
.back{margin:1.5em 0 0;font-size:0.85em}
.back a{text-decoration:none;color:#555}
.cover{margin:0;padding:0;text-align:center}
.cover img{max-width:100%;max-height:100%}
"""


# --------------------------------------------------------------------------
# Cover
# --------------------------------------------------------------------------

def make_cover(title, updated, count):
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        return None
    W, H = 1200, 1800
    img = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(img)

    def font(size, bold=False):
        names = (["DejaVuSerif-Bold.ttf", "LiberationSerif-Bold.ttf"] if bold
                 else ["DejaVuSerif.ttf", "LiberationSerif-Regular.ttf"])
        for base in ["/usr/share/fonts/truetype/dejavu", "/usr/share/fonts/truetype/liberation", ""]:
            for n in names:
                try:
                    return ImageFont.truetype(os.path.join(base, n) if base else n, size)
                except OSError:
                    pass
        return ImageFont.load_default(size=size)

    def centered(y, text, f, fill="#121212"):
        w = d.textlength(text, font=f)
        d.text(((W - w) / 2, y), text, font=f, fill=fill)

    m = 90
    d.rectangle([m, m, W - m, H - m], outline="#121212", width=6)
    d.rectangle([m + 18, m + 18, W - m - 18, H - m - 18], outline="#121212", width=2)
    centered(620, title, font(150, bold=True))
    d.line([(W / 2 - 160, 820), (W / 2 + 160, 820)], fill="#8a1c2b", width=6)
    centered(880, f"{count} recipes", font(56))
    centered(H - 330, f"Updated {updated}", font(48), fill="#555555")

    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=88)
    return buf.getvalue()


# --------------------------------------------------------------------------
# Packaging
# --------------------------------------------------------------------------

def build(repo, out):
    cfg, recipes = load_site(repo)
    if not recipes:
        sys.exit("No recipes found in _recipes/")

    title = str(cfg.get("title") or "Recipes")
    lang = str(cfg.get("lang") or "en")
    author = str(cfg.get("author") or "")
    site_url = (str(cfg.get("url") or "") + str(cfg.get("baseurl") or "")) or title
    # A stable id, so the book is the same "book" every time it's rebuilt.
    book_id = "urn:uuid:" + str(uuid.uuid5(uuid.NAMESPACE_URL, site_url + "#epub"))

    now = dt.datetime.now(dt.timezone.utc)
    if os.environ.get("SOURCE_DATE_EPOCH"):
        now = dt.datetime.fromtimestamp(int(os.environ["SOURCE_DATE_EPOCH"]), dt.timezone.utc)
    updated = f"{now.day} {now.strftime('%B %Y')}"
    modified = now.strftime("%Y-%m-%dT%H:%M:%SZ")

    files = {}  # path in OEBPS -> (bytes, media type, id, properties)
    files["style.css"] = (CSS.encode(), "text/css", "css", None)
    files["nav.xhtml"] = (nav_page(title, recipes, lang).encode(), "application/xhtml+xml", "nav", "nav")
    files["toc.ncx"] = (ncx(book_id, title, recipes).encode(), "application/x-dtbncx+xml", "ncx", None)

    spine = []
    cover = make_cover(title, updated, len(recipes))
    if cover:
        files["cover.jpg"] = (cover, "image/jpeg", "cover-image", "cover-image")
        cover_body = f'<div class="cover"><img src="cover.jpg" alt="{esc(title)}"/></div>'
        files["cover.xhtml"] = (page(title, cover_body, lang).encode(),
                                "application/xhtml+xml", "cover", None)
        spine.append("cover")

    files["index.xhtml"] = (index_page(title, recipes, updated, lang).encode(),
                            "application/xhtml+xml", "index", None)
    spine.append("index")
    for r in recipes:
        rid = "r-" + r["_slug"]
        files[f'{r["_slug"]}.xhtml'] = (recipe_page(r, lang).encode(),
                                        "application/xhtml+xml", rid, None)
        spine.append(rid)

    manifest = "\n".join(
        f'<item id="{fid}" href="{path}" media-type="{mt}"'
        + (f' properties="{props}"' if props else "") + "/>"
        for path, (_b, mt, fid, props) in files.items())
    spine_xml = "\n".join(
        f'<itemref idref="{i}"' + (' linear="yes"' if i != "cover" else "") + "/>" for i in spine)
    creator = f"<dc:creator>{esc(author)}</dc:creator>" if author else ""
    cover_meta = '<meta name="cover" content="cover-image"/>' if cover else ""

    opf = f"""<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="bookid" xml:lang="{lang}">
<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
<dc:identifier id="bookid">{book_id}</dc:identifier>
<dc:title>{esc(title)}</dc:title>
<dc:language>{lang}</dc:language>
{creator}
<dc:date>{now.strftime('%Y-%m-%d')}</dc:date>
<dc:description>Updated {esc(updated)}. {len(recipes)} recipes from {esc(site_url)}.</dc:description>
<meta property="dcterms:modified">{modified}</meta>
{cover_meta}
</metadata>
<manifest>
{manifest}
</manifest>
<spine toc="ncx">
{spine_xml}
</spine>
</package>
"""

    container = """<?xml version="1.0" encoding="utf-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>
"""

    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w") as z:
        # mimetype must be first and stored uncompressed.
        z.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip",
                   compress_type=zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml", container, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/content.opf", opf, compress_type=zipfile.ZIP_DEFLATED)
        for path, (data, _mt, _id, _p) in files.items():
            z.writestr("OEBPS/" + path, data, compress_type=zipfile.ZIP_DEFLATED)

    print(f"Wrote {out} ({len(recipes)} recipes, {out.stat().st_size // 1024} KB)")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", default=".", help="path to the recipes site (default: .)")
    ap.add_argument("--out", default="_out/Recipes.epub", help="output file (default: _out/Recipes.epub)")
    a = ap.parse_args()
    build(Path(a.repo).resolve(), Path(a.out).resolve())


if __name__ == "__main__":
    main()
