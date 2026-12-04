#!/usr/bin/env python3
"""
Glass Adventures nightly sync: rebuilds the "Available now" page (collection.html)
and the home page preview (index.html, between COLLECTION:START/END markers)
from the Glass Adventures Inventory app's `pieces` collection, and updates the
Gallery (gallery.html) items that are linked to an inventory piece with
data-piece="<inventory id>": name, story, Sold status and reel button.
Which pieces are in the Gallery, their category and their photos stay as set by hand.

Usage
  python3 build_collection.py missing --site SITE --pieces pieces.json
      Prints the asset ids (one per line) that the site still needs, as
      "photo <id>" or "reel <id>". Fetch each into an assets folder named <id>.<ext>.

  python3 build_collection.py build --site SITE --pieces pieces.json --assets ASSETS [--date "5 December 2026"]
      Processes the fetched assets, rewrites the pages, removes photos/reels that
      no page uses any more, and prints a change summary. Exit code 0 = changes made,
      3 = nothing changed, 2 = missing assets / page markers (nothing written).

pieces.json is a list of {"id": ..., "data": {...}} objects (the db_list output rows),
or a {"documents": [...]} wrapper around that list.
"""
import argparse
import datetime
import glob
import html
import json
import os
import re
import subprocess
import sys
import unicodedata

FULL_MAX = 1280
THUMB_MAX = 640
HOME_PREVIEW = 4
NZ_TZ = "Pacific/Auckland"


# ---------------------------------------------------------------- data

def load_pieces(path):
    with open(path, encoding="utf-8") as f:
        raw = json.load(f)
    if isinstance(raw, dict):
        raw = raw.get("documents") or raw.get("pieces") or []
    out = []
    for row in raw:
        if "data" in row:
            d = dict(row["data"])
            d["_id"] = row.get("id")
        else:
            d = dict(row)
            d["_id"] = row.get("id")
        out.append(d)
    return out


def num(v, default=0):
    try:
        n = float(v)
        return int(n) if n.is_integer() else n
    except (TypeError, ValueError):
        return default


def slugify(text):
    t = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    t = re.sub(r"[^a-zA-Z0-9]+", "-", t).strip("-").lower()
    return t or "piece"


def display_name(p):
    # Website names come from the inventory name; fall back to the price-sheet name.
    return (p.get("name") or p.get("sheetName") or "Untitled piece").strip()


def build_model(raw):
    pieces = []
    used = set()
    for p in raw:
        name = display_name(p)
        photos = []
        for ph in p.get("images") or []:
            if ph and ph.get("id"):
                photos.append({"id": ph["id"], "caption": (ph.get("caption") or "").strip()})
        if not photos and p.get("image"):
            photos = [{"id": p["image"], "caption": ""}]
        if not photos:
            continue  # nothing to show on the website yet
        cover = p.get("image") if p.get("image") in {x["id"] for x in photos} else photos[0]["id"]
        reels = [{"id": r["id"], "title": r.get("title") or "How this piece was made"}
                 for r in (p.get("reels") or []) if r and r.get("id")]
        slug = base = slugify(name)
        n = 2
        while slug in used:
            slug = f"{base}-{n}"
            n += 1
        used.add(slug)
        pieces.append({
            "slug": slug,
            "name": name,
            "story": p.get("notes") or "",
            "firings": max(1, min(5, int(num(p.get("firings"), 1)))),
            "status": "available" if num(p.get("qty")) > 0 else "sold",
            "cover": cover,
            "photos": photos,
            "reels": reels,
            "_created": num(p.get("createdAt")),
        })
    # Available first, newest first within each group (same order the site already uses).
    pieces.sort(key=lambda x: (x["status"] != "available", -x["_created"]))
    return pieces


# ---------------------------------------------------------------- assets

def photo_paths(site, aid):
    return (os.path.join(site, "images", "collection", aid + ".jpg"),
            os.path.join(site, "images", "collection", "thumbs", aid + ".jpg"))


def reel_paths(site, rid):
    return os.path.join(site, "reels", rid + ".mp4"), os.path.join(site, "reels", rid + ".jpg")


def needed(site, pieces):
    need = []
    for p in pieces:
        for ph in p["photos"]:
            if not all(os.path.exists(x) for x in photo_paths(site, ph["id"])):
                need.append(("photo", ph["id"]))
        for r in p["reels"]:
            if not all(os.path.exists(x) for x in reel_paths(site, r["id"])):
                need.append(("reel", r["id"]))
    seen, out = set(), []
    for k in need:
        if k not in seen:
            seen.add(k)
            out.append(k)
    return out


def find_asset(assets_dir, aid):
    hits = [h for h in glob.glob(os.path.join(assets_dir, aid + "*")) if os.path.isfile(h)]
    return hits[0] if hits else None


def make_photo(src, site, aid):
    from PIL import Image, ImageOps
    full, thumb = photo_paths(site, aid)
    os.makedirs(os.path.dirname(thumb), exist_ok=True)
    with Image.open(src) as im:
        im = ImageOps.exif_transpose(im)
        if im.mode != "RGB":
            bg = Image.new("RGB", im.size, (255, 255, 255))
            if im.mode in ("RGBA", "LA", "P"):
                im = im.convert("RGBA")
                bg.paste(im, mask=im.split()[-1])
            else:
                bg.paste(im.convert("RGB"))
            im = bg
        a = im.copy()
        a.thumbnail((FULL_MAX, FULL_MAX), Image.LANCZOS)
        a.save(full, "JPEG", quality=82, optimize=True, progressive=True)
        b = im.copy()
        b.thumbnail((THUMB_MAX, THUMB_MAX), Image.LANCZOS)
        b.save(thumb, "JPEG", quality=80, optimize=True, progressive=True)


def make_reel(src, site, rid):
    mp4, poster = reel_paths(site, rid)
    os.makedirs(os.path.dirname(mp4), exist_ok=True)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", src,
                    "-vf", "scale='min(720,iw)':-2", "-c:v", "libx264", "-preset", "veryfast",
                    "-crf", "26", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
                    "-movflags", "+faststart", mp4], check=True)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", "1", "-i", mp4,
                    "-frames:v", "1", "-vf", "scale=540:-2", "-q:v", "4", poster], check=True)


# ---------------------------------------------------------------- html

def pips(n):
    dots = "".join('<i class="on"></i>' if k < n else "<i></i>" for k in range(5))
    word = "firing" if n == 1 else "firings"
    return f'<span class="pips" aria-label="{n} {word}">{dots}<b>{n} {word}</b></span>'


def card(p, href_prefix=""):
    e = html.escape
    status = p["status"]
    pill = '<span class="pill avail">Available</span>' if status == "available" else '<span class="pill sold">Sold</span>'
    n = len(p["photos"])
    meta = f'{n} image{"" if n == 1 else "s"}'
    reel_btn = ""
    if p["reels"]:
        label = f'Watch the reel of {e(p["name"])}'
        if href_prefix:  # home page: jump to the collection page with the reel open
            reel_btn = f'<a class="reel-btn" href="{href_prefix}#reel-{p["slug"]}" aria-label="{label}">▶ Watch the reel</a>'
        else:
            reel_btn = f'<button class="reel-btn" type="button" data-slug="{p["slug"]}" aria-label="{label}">▶ Watch the reel</button>'
    return (f'        <li class="pc" data-status="{status}"><a href="{href_prefix}#{p["slug"]}" data-slug="{p["slug"]}">'
            f'<span class="pc-img"><img src="images/collection/thumbs/{p["cover"]}.jpg" alt="{e(p["name"])}" loading="lazy">'
            f'{pill}</span><span class="pc-body"><span class="pc-name">{e(p["name"])}</span>'
            f'{pips(p["firings"])}<span class="pc-meta">{meta}</span></span></a>{reel_btn}</li>')


def public_json(pieces):
    rows = [{k: v for k, v in p.items() if not k.startswith("_")} for p in pieces]
    s = json.dumps(rows, ensure_ascii=False)
    return s.replace("</", "<\\/")  # never let data close the <script> tag


def sub_once(pattern, repl, text, label, flags=re.S):
    new, n = re.subn(pattern, lambda m: repl(m), text, count=1, flags=flags)
    if n != 1:
        raise ValueError(f"page marker not found: {label}")
    return new


def render_collection(text, pieces, date_str):
    avail = sum(1 for p in pieces if p["status"] == "available")
    sold = len(pieces) - avail
    cards = "\n".join(card(p) for p in pieces)
    text = sub_once(r'(<ul class="shelf" id="shelf">\n).*?(\n    </ul>)', lambda m: m.group(1) + cards + m.group(2), text, "shelf")
    text = sub_once(r'(<script type="application/json" id="pieces-data">).*?(</script>)',
                    lambda m: m.group(1) + public_json(pieces) + m.group(2), text, "pieces-data")
    text = sub_once(r'(<p class="count"><strong>)\d+(</strong>)', lambda m: f"{m.group(1)}{avail}{m.group(2)}", text, "count")
    text = sub_once(r'(data-filter="all"[^>]*>All <span>)\d+(</span>)', lambda m: f"{m.group(1)}{len(pieces)}{m.group(2)}", text, "chip all")
    text = sub_once(r'(data-filter="available"[^>]*>Available <span>)\d+(</span>)', lambda m: f"{m.group(1)}{avail}{m.group(2)}", text, "chip available")
    text = sub_once(r'(data-filter="sold"[^>]*>Sold <span>)\d+(</span>)', lambda m: f"{m.group(1)}{sold}{m.group(2)}", text, "chip sold")
    text = sub_once(r'(<p class="updated">Updated )[^<]*(</p>)', lambda m: f"{m.group(1)}{date_str}{m.group(2)}", text, "updated date")
    return text


def render_index(text, pieces):
    avail = [p for p in pieces if p["status"] == "available"][:HOME_PREVIEW]
    total = sum(1 for p in pieces if p["status"] == "available")
    cards = "\n".join(card(p, "collection.html") for p in avail)
    text = sub_once(r"(<!-- COLLECTION:START -->\n).*?(\n      <!-- COLLECTION:END -->)",
                    lambda m: m.group(1) + cards + m.group(2), text, "home COLLECTION markers")
    text = sub_once(r'(href="collection.html">See all )\d+( available piece)s?(</a>)',
                    lambda m: f'{m.group(1)}{total}{m.group(2)}{"" if total == 1 else "s"}{m.group(3)}', text, "home see-all count")
    return text


def nz_today():
    try:
        from zoneinfo import ZoneInfo
        d = datetime.datetime.now(ZoneInfo(NZ_TZ)).date()
    except Exception:
        d = (datetime.datetime.utcnow() + datetime.timedelta(hours=13)).date()
    return f"{d.day} {d.strftime('%B %Y')}"


# ---------------------------------------------------------------- cleanup

def referenced_ids(site):
    ids = set()
    for page in glob.glob(os.path.join(site, "*.html")):
        with open(page, encoding="utf-8") as f:
            t = f.read()
        ids.update(re.findall(r"images/collection/(?:thumbs/)?([0-9a-f]{32})\.jpg", t))
        ids.update(re.findall(r"reels/([0-9a-f]{32})\.(?:mp4|jpg)", t))
        ids.update(re.findall(r'"id":\s*"([0-9a-f]{32})"', t))
    return ids


def remove_orphans(site):
    keep = referenced_ids(site)
    removed = []
    pats = [os.path.join(site, "images", "collection", "*.jpg"),
            os.path.join(site, "images", "collection", "thumbs", "*.jpg"),
            os.path.join(site, "reels", "*.mp4"), os.path.join(site, "reels", "*.jpg")]
    for pat in pats:
        for f in glob.glob(pat):
            stem = os.path.splitext(os.path.basename(f))[0]
            if re.fullmatch(r"[0-9a-f]{32}", stem) and stem not in keep:
                os.remove(f)
                removed.append(os.path.relpath(f, site))
    return removed


# ---------------------------------------------------------------- gallery

ATTR_RE = re.compile(r'([a-z][a-z-]*)="([^"]*)"')


def parse_attrs(text):
    return [[k, v] for k, v in ATTR_RE.findall(text)]


def set_attr(attrs, key, value):
    """Set (value is a str) or remove (value is None) an attribute, keeping the order."""
    for pair in attrs:
        if pair[0] == key:
            if value is None:
                attrs.remove(pair)
            else:
                pair[1] = value
            return
    if value is not None:
        attrs.append([key, value])


def join_attrs(attrs):
    return " ".join(f'{k}="{v}"' for k, v in attrs)


def esc_attr(text):
    return html.escape(text, quote=True).replace("\r\n", "\n").replace("\n", "&#10;")


GALLERY_LI_RE = re.compile(r'<li ([^>]*\bdata-piece="([^"]+)"[^>]*)>(.*?)</li>', re.S)


def render_gallery(text, raw_by_id, reel_ok):
    """Update every Gallery item linked to an inventory piece. Returns (new_text, changes)."""
    changes = []

    def one(m):
        li_attrs_txt, pid, inner = m.group(1), m.group(2), m.group(3)
        p = raw_by_id.get(pid)
        if p is None:
            return m.group(0)  # piece no longer in the inventory: leave the item as it is
        a_m = re.match(r'<a ([^>]*)>', inner)
        img_m = re.search(r'<img [^>]*>', inner)
        k_m = re.search(r'<span class="k">([^<]*)</span>', inner)
        if not (a_m and img_m and k_m and inner.rstrip().endswith(("</a>", "</button>"))):
            return m.group(0)  # unexpected markup: don't touch it
        name = display_name(p)
        sold = num(p.get("qty")) <= 0
        story = (p.get("notes") or "").strip()
        reel = next((r["id"] for r in (p.get("reels") or []) if r and r.get("id") in reel_ok), None)

        li_attrs = parse_attrs(li_attrs_txt)
        set_attr(li_attrs, "data-sold", "1" if sold else None)
        a_attrs = parse_attrs(a_m.group(1))
        set_attr(a_attrs, "data-title", esc_attr(name))
        set_attr(a_attrs, "data-reel", reel)
        set_attr(a_attrs, "data-story", esc_attr(story) if story else None)

        other_pills = re.findall(r'<span class="pill (?!sold")[^"]*">[^<]*</span>', inner)
        pills = (['<span class="pill sold">Sold</span>'] if sold else []) + other_pills
        img = img_m.group(0)
        pic = f'<span class="ph">{img}{"".join(pills)}</span>' if pills else img
        cap = f'<span class="cap"><span class="t">{html.escape(name, quote=True)}</span><span class="k">{k_m.group(1)}</span></span>'
        btn = '<button class="reel-btn" type="button">▶ Watch the reel</button>' if reel else ""
        out = f'<li {join_attrs(li_attrs)}><a {join_attrs(a_attrs)}>{pic}{cap}</a>{btn}</li>'
        if out != m.group(0):
            old_t = re.search(r'<span class="t">([^<]*)</span>', inner)
            old_name = html.unescape(old_t.group(1)) if old_t else ""
            what = []
            if old_name != name:
                what.append(f'renamed from "{old_name}"')
            if ('data-sold="1"' in li_attrs_txt) != sold:
                what.append("now Sold" if sold else "now not Sold")
            old_story = re.search(r'data-story="([^"]*)"', a_m.group(1))
            if (html.unescape(old_story.group(1)) if old_story else "") != story:
                what.append("story updated")
            old_reel = re.search(r'data-reel="([^"]*)"', a_m.group(1))
            if (old_reel.group(1) if old_reel else None) != reel:
                what.append("reel updated" if reel else "reel removed")
            changes.append(f"{name}: " + (", ".join(what) or "details updated"))
        return out

    return GALLERY_LI_RE.sub(one, text), changes


# ---------------------------------------------------------------- main

def strip_date(t):
    return re.sub(r'<p class="updated">Updated [^<]*</p>', "", t)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["missing", "build"])
    ap.add_argument("--site", required=True)
    ap.add_argument("--pieces", required=True)
    ap.add_argument("--assets")
    ap.add_argument("--date")
    a = ap.parse_args()

    raw = load_pieces(a.pieces)
    pieces = build_model(raw)
    if not pieces:
        print("ERROR: the inventory returned no pieces with photos; refusing to empty the website.")
        return 2

    if a.cmd == "missing":
        for kind, aid in needed(a.site, pieces):
            print(kind, aid)
        return 0

    need = needed(a.site, pieces)
    missing = [(k, i) for k, i in need if not (a.assets and find_asset(a.assets, i))]
    if missing:
        print("ERROR: these assets were not fetched:")
        for k, i in missing:
            print(" ", k, i)
        return 2

    coll_path = os.path.join(a.site, "collection.html")
    idx_path = os.path.join(a.site, "index.html")
    with open(coll_path, encoding="utf-8") as f:
        coll_old = f.read()
    with open(idx_path, encoding="utf-8") as f:
        idx_old = f.read()
    old_date = (re.search(r'<p class="updated">Updated ([^<]*)</p>', coll_old) or [None, ""])[1]

    try:
        coll_same_date = render_collection(coll_old, pieces, old_date)
        idx_new = render_index(idx_old, pieces)
    except ValueError as e:
        print("ERROR:", e)
        return 2

    gal_path = os.path.join(a.site, "gallery.html")
    gal_old = gal_new = None
    gal_changes = []
    if os.path.exists(gal_path):
        with open(gal_path, encoding="utf-8") as f:
            gal_old = f.read()
        reel_ok = {os.path.splitext(os.path.basename(x))[0] for x in glob.glob(os.path.join(a.site, "reels", "*.mp4"))}
        reel_ok |= {i for k, i in need if k == "reel"}
        gal_new, gal_changes = render_gallery(gal_old, {p["_id"]: p for p in raw if p.get("_id")}, reel_ok)

    if not need and strip_date(coll_same_date) == strip_date(coll_old) and idx_new == idx_old and gal_new == gal_old:
        print("No changes: the website already matches the inventory.")
        return 3

    for kind, aid in need:
        src = find_asset(a.assets, aid)
        (make_photo if kind == "photo" else make_reel)(src, a.site, aid)

    coll_new = render_collection(coll_old, pieces, a.date or nz_today())
    with open(coll_path, "w", encoding="utf-8") as f:
        f.write(coll_new)
    with open(idx_path, "w", encoding="utf-8") as f:
        f.write(idx_new)
    if gal_new is not None and gal_new != gal_old:
        with open(gal_path, "w", encoding="utf-8") as f:
            f.write(gal_new)
    removed = remove_orphans(a.site)

    # summary
    old_rows = {}
    m = re.search(r'<script type="application/json" id="pieces-data">(.*?)</script>', coll_old, re.S)
    if m:
        try:
            for r in json.loads(m.group(1)):
                old_rows[r["cover"]] = r
        except Exception:
            pass
    old_by_slug = {r["slug"]: r for r in old_rows.values()}
    new_by_slug = {p["slug"]: p for p in pieces}
    print("SUMMARY")
    for s in new_by_slug:
        if s not in old_by_slug:
            print("  added/renamed:", new_by_slug[s]["name"])
    for s in old_by_slug:
        if s not in new_by_slug:
            print("  removed/renamed:", old_by_slug[s]["name"])
    for s in set(new_by_slug) & set(old_by_slug):
        o, n = old_by_slug[s], new_by_slug[s]
        if o.get("status") != n["status"]:
            print(f"  {n['name']}: now {n['status']}")
        elif o != {k: v for k, v in n.items() if not k.startswith('_')}:
            print(f"  {n['name']}: photos/story/details updated")
    for c in gal_changes:
        print("  gallery:", c)
    print(f"  new photos: {sum(1 for k, _ in need if k == 'photo')}, new reels: {sum(1 for k, _ in need if k == 'reel')}, files removed: {len(removed)}")
    print(f"  available: {sum(1 for p in pieces if p['status'] == 'available')}, sold: {sum(1 for p in pieces if p['status'] == 'sold')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
