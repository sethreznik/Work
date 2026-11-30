#!/usr/bin/env python3
"""Sync bird photos from Flickr and build the site's data file.

    # pull fresh metadata from Flickr, then build site/photos.json
    FLICKR_API_KEY=... python bird-gallery/scripts/sync.py --fetch

    # rebuild site/photos.json from the cached data only (no network)
    python bird-gallery/scripts/sync.py

Inputs (all in bird-gallery/data/):
    raw_photos.json  cached Flickr metadata (written by --fetch)
    species.json     bird details + name aliases (hand-edited)
    places.json      named birding spots matched by GPS (hand-edited)
    species_skipped.json  titles Claude couldn't map to one species (not retried)

New species: when a title resolves to a species missing from species.json,
species_writer.py asks Claude to write its entry (needs ANTHROPIC_API_KEY),
which is added to species.json marked "auto" for review. --no-write skips it.

Output: bird-gallery/site/photos.json
Standard library only.
"""
import argparse
import html
import json
import math
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
SITE = ROOT / "site"

DEFAULT_USER_ID = "65463556@N00"          # flickr.com/photos/sethreznik
DEFAULT_ALBUM_ID = "72177720327508687"    # "Birds!" album
DEFAULT_NOTBIRDS_ALBUM_ID = "72177720337069318"  # "Not Birds" album (shown under the header switch)
API = "https://api.flickr.com/services/rest/"
UA = "bird-gallery-sync/1.0"

NYC_BOROUGHS = {"Kings": "Brooklyn", "New York": "Manhattan", "Queens": "Queens",
                "Bronx": "Bronx", "Richmond": "Staten Island"}
UNIDENTIFIED = "Unidentified"


# ---------------------------------------------------------------- helpers

def load_json(path, default):
    try:
        return json.loads(Path(path).read_text())
    except FileNotFoundError:
        return default


def write_json(path, obj, indent=1):
    Path(path).write_text(json.dumps(obj, indent=indent, ensure_ascii=False) + "\n")


def http_json(url, params=None, retries=4):
    if params:
        url += "?" + urllib.parse.urlencode(params)
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:  # network hiccup: back off and retry
            if attempt == retries - 1:
                raise
            time.sleep(2 ** attempt)


def flickr(method, key, **params):
    data = http_json(API, {"method": method, "api_key": key, "format": "json",
                           "nojsoncallback": 1, **params})
    if data.get("stat") != "ok":
        raise RuntimeError(f"{method}: {data.get('code')} {data.get('message')}")
    return data


def norm_key(s):
    """Loose match key: case, hyphens, apostrophes and spacing don't matter."""
    s = s.lower().replace("’", "'").replace("'", "")
    s = re.sub(r"[-_]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def haversine_km(lat1, lon1, lat2, lon2):
    p = math.pi / 180
    a = (math.sin((lat2 - lat1) * p / 2) ** 2 +
         math.cos(lat1 * p) * math.cos(lat2 * p) * math.sin((lon2 - lon1) * p / 2) ** 2)
    return 12742 * math.asin(math.sqrt(a))


# ---------------------------------------------------------------- fetch

def fetch(key, user_id, album_id, cache, with_places=True, with_exif=False):
    """Return raw photo records for every photo in the album.

    Geo place names need one extra call per photo, so they are reused from
    the cache whenever the photo's coordinates haven't changed. with_places=False
    skips them entirely (the Not Birds set doesn't show locations).
    """
    cached = {p["id"]: p for p in cache}
    out, page, pages = [], 1, 1
    while page <= pages:
        res = flickr("flickr.photosets.getPhotos", key, photoset_id=album_id,
                     user_id=user_id, per_page=500, page=page,
                     extras="date_taken,date_upload,last_update,geo,description,tags,url_l,url_c,url_z,url_h,url_k")
        ps = res["photoset"]
        pages = int(ps.get("pages", 1))
        for p in ps["photo"]:
            lat = float(p.get("latitude") or 0) or None
            lon = float(p.get("longitude") or 0) or None
            w = int(p.get("width_l") or p.get("width_c") or p.get("width_z") or 1024)
            h = int(p.get("height_l") or p.get("height_c") or p.get("height_z") or 683)
            rec = {
                "id": p["id"],
                "title": p.get("title", "").strip(),
                "description": (p.get("description") or {}).get("_content", "").strip(),
                "tags": p.get("tags", ""),
                "date_taken": p.get("datetaken"),
                "latitude": lat, "longitude": lon,
                "server": p["server"], "secret": p["secret"],
                "width": w, "height": h,
                "date_upload": int(p.get("dateupload") or 0) or None,
                "last_update": int(p.get("lastupdate") or 0) or None,
                # Larger renditions have their own secrets, so keep the URLs.
                "url_h": p.get("url_h"), "url_k": p.get("url_k"),
            }
            old = cached.get(p["id"])
            # Reuse cached place names unless the photo moved or an earlier lookup failed.
            if not with_places:
                pass
            elif old and old.get("latitude") == lat and old.get("longitude") == lon \
                    and (lat is None or old.get("country")):
                for k in ("neighbourhood", "locality", "county", "region", "country"):
                    rec[k] = old.get(k)
            elif lat is not None:
                rec.update(fetch_place_names(key, p["id"]))
            # Camera data (one call per photo), reused unless the image was replaced.
            if with_exif:
                if old and old.get("secret") == rec["secret"] and "exif" in old:
                    rec["exif"] = old["exif"]
                else:
                    rec["exif"] = fetch_exif(key, p["id"])
            out.append(rec)
        print(f"  album page {page}/{pages}: {len(out)} photos", file=sys.stderr)
        page += 1
    return out


TRACKED = {
    "title": "title", "description": "caption", "tags": "tags", "date_taken": "date taken",
    "latitude": "location", "longitude": "location", "secret": "image",
}


def diff(old, new):
    """Compare two raw snapshots -> {"added": [...], "removed": [...], "changed": [(rec, fields)]}."""
    before = {r["id"]: r for r in old}
    after = {r["id"]: r for r in new}
    changed = []
    for pid, r in after.items():
        o = before.get(pid)
        if o:
            fields = sorted({label for k, label in TRACKED.items() if o.get(k) != r.get(k)})
            if fields:
                changed.append((o, r, fields))
    return {
        "added": [r for pid, r in after.items() if pid not in before],
        "removed": [r for pid, r in before.items() if pid not in after],
        "changed": changed,
    }


def report(d):
    """Human-readable change report; returns (one_line_summary, markdown_lines)."""
    parts = [f"{len(d[k])} {k}" for k in ("added", "changed", "removed") if d[k]]
    summary = ", ".join(parts) if parts else "no changes"
    lines = []
    label = lambda r: f"{r.get('title') or '(untitled)'} ({r['id']})"
    for r in d["added"]:
        lines.append(f"- **added** {label(r)}")
    for o, r, fields in d["changed"]:
        extra = f": “{o.get('title')}” → “{r.get('title')}”" if "title" in fields else ""
        lines.append(f"- **edited** {label(r)} [{', '.join(fields)}]{extra}")
    for r in d["removed"]:
        lines.append(f"- **removed** {label(r)}")
    return summary, lines


EXIF_TAGS = ("Make", "Model", "LensModel", "Lens", "FocalLength", "ExposureTime", "FNumber", "ISO")


def fetch_exif(key, photo_id):
    """Selected EXIF fields (Flickr's 'clean' form where available), or {}."""
    try:
        ph = flickr("flickr.photos.getExif", key, photo_id=photo_id)["photo"]
    except Exception as e:
        print(f"  exif lookup failed for {photo_id}: {e}", file=sys.stderr)
        return None  # retried next sync
    out = {"camera": ph.get("camera") or None}
    for e in ph.get("exif", []):
        if e.get("tag") in EXIF_TAGS and e["tag"] not in out:
            out[e["tag"]] = ((e.get("clean") or {}).get("_content") or (e.get("raw") or {}).get("_content") or "").strip() or None
    return out


def fetch_place_names(key, photo_id):
    names = dict.fromkeys(("neighbourhood", "locality", "county", "region", "country"))
    try:
        loc = flickr("flickr.photos.geo.getLocation", key, photo_id=photo_id)["photo"]["location"]
        for k in names:
            names[k] = (loc.get(k) or {}).get("_content") or None
    except Exception as e:
        print(f"  geo lookup failed for {photo_id}: {e}", file=sys.stderr)
    return names


# ---------------------------------------------------------------- new species

def write_species_file(doc):
    """species.json, one entry per line, grouped by family."""
    entries = sorted(doc["species"], key=lambda e: (e.get("family", ""), e["name"]))
    body = ",\n".join("    " + json.dumps(e, ensure_ascii=False) for e in entries)
    (DATA / "species.json").write_text(
        "{\n  \"_comment\": " + json.dumps(doc.get("_comment", ""), ensure_ascii=False) +
        ",\n  \"species\": [\n" + body + "\n  ]\n}\n")


def add_new_species(raw, species_doc, species_index):
    """Have Claude write entries for species missing from species.json.

    Returns (species_index, report_lines). Titles Claude can't pin to one
    species are remembered in species_skipped.json so they aren't re-sent on
    every run; API failures are retried next sync.
    """
    skipped = load_json(DATA / "species_skipped.json", {})
    groups = {}
    for r in raw:
        name, _ = species_index.resolve(r["title"])
        if name == UNIDENTIFIED or name in species_index.entries:
            continue
        title = re.sub(r"\s*\(.*?\)\s*$", "", r["title"]).strip()
        if norm_key(title) in skipped:
            continue
        g = groups.setdefault(name, {"title": title, "places": [], "caption": None})
        where = ", ".join(dict.fromkeys(x for x in (r.get("locality"), r.get("county"), r.get("region"), r.get("country")) if x))
        if where and where not in g["places"]:
            g["places"].append(where)
        g["caption"] = g["caption"] or r.get("description") or None
    if not groups:
        return species_index, []

    from species_writer import write_entries
    examples = [species_index.entries[n] for n in
                ("American Kestrel", "Rufous Hornero", "Magnolia Warbler", "Black-crowned Night-Heron", "Monk Parakeet")
                if n in species_index.entries]
    examples = [{k: v for k, v in e.items() if k in ("name", "scientific", "family", "about")} for e in examples]
    families = sorted({e["family"] for e in species_doc["species"] if e.get("family")})
    print(f"New species to write: {', '.join(groups)}", file=sys.stderr)

    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    lines = []
    for req, res, err in write_entries(list(groups.values()), examples, families):
        title = req["title"]
        if err:
            lines.append(f"- **not written yet** “{title}”: {err} (will retry next sync)")
            continue
        if not res["is_species"]:
            skipped[norm_key(title)] = {"title": title, "reason": res["reason"], "date": today}
            lines.append(f"- **needs a clearer title** “{title}”: {res['reason']}. Retitle it on Flickr.")
            continue
        existing = species_index.lookup.get(norm_key(res["name"]))
        if existing:  # just a new spelling of a species we already have
            entry = next(e for e in species_doc["species"] if e["name"] == existing)
            entry.setdefault("aliases", [])
            if title not in entry["aliases"]:
                entry["aliases"].append(title)
            lines.append(f"- **matched** “{title}” → {existing} (added as an alternate name)")
        else:
            entry = {"name": res["name"], "scientific": res["scientific"], "family": res["family"],
                     "about": res["about"], "auto": today}
            if norm_key(title) != norm_key(res["name"]):
                entry["aliases"] = [title]
            species_doc["species"].append(entry)
            lines.append(f"- **new species** {res['name']} (*{res['scientific']}*, {res['family']}): {res['about']}")
        species_index = SpeciesIndex(species_doc["species"])

    write_species_file(species_doc)
    write_json(DATA / "species_skipped.json", skipped)
    return species_index, lines


# ---------------------------------------------------------------- build

class SpeciesIndex:
    def __init__(self, entries):
        self.entries = {e["name"]: e for e in entries}
        self.lookup = {}
        for e in entries:
            for alias in [e["name"], e.get("scientific", "")] + e.get("aliases", []):
                if alias:
                    self.lookup[norm_key(alias)] = e["name"]

    def resolve(self, title):
        """Map a Flickr title to (species, note).

        "Osprey (juvenile)" -> ("Osprey", "juvenile")
        "Osprey - Prospect Park" -> ("Osprey", "Prospect Park")
        "DSC05503-DxO.jpg" -> ("Unidentified", None)
        """
        t = (title or "").strip()
        if not t or re.search(r"\.(jpe?g|png|tiff?|heic|dng|arw|nef|cr\d)$", t, re.I) \
                or re.match(r"^(DSC|IMG|_?MG|P\d{6}|PXL)[_\-]?\d", t, re.I):
            return UNIDENTIFIED, None
        notes = []
        if re.search(r"\(\s*\?\s*\)|\?$", t):          # "American robin(?)"
            notes.append("tentative ID")
            t = re.sub(r"\(\s*\?\s*\)|\?$", "", t).strip()
        m = re.match(r"^(.*?)\s*\((.+)\)\s*$", t)          # "Saffron Finch (female)"
        if m:
            t = m.group(1)
            notes.insert(0, m.group(2))
        m = re.match(r"^(.*?)\s+[-\u2013\u2014|:]\s+(.+)$", t)  # "Osprey - Prospect Park"
        if m:
            t = m.group(1)
            notes.insert(0, m.group(2))
        m = QUALIFIER.match(t)                            # "Juvenile and male American Goldfinch"
        if m:
            t = t[m.end():]
            notes.insert(0, m.group(0).strip())
        t = re.sub(r"\s*#?\d+$", "", t).strip()          # "Osprey 2"
        note = ", ".join(n[:1].upper() + n[1:] for n in notes) or None
        k = norm_key(t)
        for cand in (k, re.sub(r" duck$", "", k), re.sub(r"s$", "", k)):  # "Mallard duck", "Pigeons"
            if cand in self.lookup:
                return self.lookup[cand], note
        # Unknown species: tidy capitalisation ("ruby throated hummingbird")
        return " ".join(w[:1].upper() + w[1:] for w in t.split()), note


QUALIFIER = re.compile(r"^(?:(?:female|male|juvenile|immature|adult|young|baby|first[- ]year)\s+(?:and\s+|&\s+)?)+", re.I)


def match_place(lat, lon, places):
    if lat is None or lon is None:
        return None
    for pl in places:
        if haversine_km(lat, lon, pl["lat"], pl["lon"]) <= pl["radius_km"]:
            return pl
    return None


def place_for(rec, places, region_names, county_names=None, locality_names=None):
    """(place, area, region, country) for a photo, or Nones if it has no location.

    county_names ("County|Region" -> name) and locality_names (Flickr locality ->
    name) come from places.json and fix fallback names, e.g. Cook County ->
    Chicago, "Congressional District 12" -> Manhattan."""
    county_names, locality_names = county_names or {}, locality_names or {}
    pl = match_place(rec.get("latitude"), rec.get("longitude"), places)
    if pl:
        return pl["name"], pl.get("area"), pl.get("region"), pl.get("country")
    county, region, country = rec.get("county"), rec.get("region"), rec.get("country")
    shown_region = region_names.get(region, region)
    if country == "United States":
        # Flickr localities in the US are often subdivision names; counties read better.
        if region == "New York" and county in NYC_BOROUGHS:
            return NYC_BOROUGHS[county], None, shown_region, country
        if county and f"{county}|{region}" in county_names:
            return county_names[f"{county}|{region}"], None, shown_region, country
        if county:
            name = county if county.endswith(("County", "Parish")) else f"{county} County"
            return name, None, shown_region, country
    loc = rec.get("locality")
    name = locality_names.get(loc, loc) or county
    if not name:
        return None, None, None, None
    return name, None, shown_region, country


def infer_missing_places(photos, max_hours=4):
    """Borrow the place of the nearest-in-time geotagged photo from the same day."""
    located = [p for p in photos if p["place"] and not p.get("place_inferred")]
    for p in photos:
        if p["place"] or not p["taken"]:
            continue
        t = datetime.fromisoformat(p["taken"])
        best, best_dt = None, None
        for q in located:
            if not q["taken"] or q["taken"][:10] != p["taken"][:10]:
                continue
            dt = abs((datetime.fromisoformat(q["taken"]) - t).total_seconds()) / 3600
            if dt <= max_hours and (best_dt is None or dt < best_dt):
                best, best_dt = q, dt
        if best:
            for k in ("place", "area", "region", "country"):
                p[k] = best[k]
            p["place_inferred"] = True


def last_change(raw):
    """Time of the newest Flickr upload/edit, so unchanged data rebuilds byte-for-byte."""
    ts = max((r.get("last_update") or r.get("date_upload") or 0 for r in raw), default=0)
    when = datetime.fromtimestamp(ts, timezone.utc) if ts else datetime.now(timezone.utc)
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


# Flickr tags that put a photo in the featured rotator (Flickr drops the "_"
# from "bird_favorite" / "build_favorite"). Either one counts in either set.
FEATURED_TAGS = {"birdfavorite", "buildfavorite"}


def featured_order(raw):
    """photo id -> position among the album's tagged favorites (album order)."""
    fav = [r["id"] for r in raw if FEATURED_TAGS & set((r.get("tags") or "").split())]
    return {pid: k for k, pid in enumerate(fav)}


def build(raw, species_index, places_cfg, manual_places=None):
    places = places_cfg.get("places", [])
    region_names = places_cfg.get("region_names", {})
    by_name = {pl["name"]: pl for pl in places}
    fav = featured_order(raw)
    photos, used = [], {}
    for r in raw:
        species, note = species_index.resolve(r["title"])
        place, area, region, country = place_for(r, places, region_names,
                                                 places_cfg.get("county_names"), places_cfg.get("locality_names"))
        # Manual location (data/photo_places.json): photo id -> named place
        manual = by_name.get((manual_places or {}).get(r["id"]))
        if manual:
            place, area, region, country = manual["name"], manual.get("area"), manual.get("region"), manual.get("country")
        photos.append({
            "id": r["id"],
            "featured": fav.get(r["id"]),
            "species": species,
            "note": note,
            "description": r.get("description") or None,
            "taken": r.get("date_taken"),
            "place": place,
            "area": area,
            "region": region,
            "country": country,
            "lat": r.get("latitude"),
            "lon": r.get("longitude"),
            "src": f"https://live.staticflickr.com/{r['server']}/{r['id']}_{r['secret']}",
            "w": r["width"], "h": r["height"],
            # 1600px / 2048px versions for the photo view, when Flickr has them
            "big": {k: r[f"url_{k}"] for k in ("h", "k") if r.get(f"url_{k}")} or None,
        })
        used[species] = True
    infer_missing_places(photos)

    species_out = {}
    for name in sorted(used):
        if name == UNIDENTIFIED:
            continue
        e = dict(species_index.entries.get(name) or {})
        e.pop("aliases", None)
        e.pop("name", None)
        e.pop("auto", None)
        species_out[name] = e

    photos.sort(key=lambda p: p["taken"] or "", reverse=True)
    return {
        "generated": last_change(raw),
        "flickr_user": os.environ.get("FLICKR_USER_ID", DEFAULT_USER_ID),
        "photos": photos,
        "species": species_out,
    }


# ---------------------------------------------------------------- not birds

FILENAME_TITLE = re.compile(r"(\.(jpe?g|png|tiff?|heic|dng|arw|nef|cr\d)$)|^(DSC|IMG|_?MG|P\d{6}|PXL)[_\-]?\d", re.I)


def camera_info(exif, names):
    """Readable camera settings from raw EXIF: camera, lens, focal length,
    shutter speed (+ seconds, for sorting), aperture and ISO."""
    if not exif:
        return {}
    model = exif.get("Model")
    camera = names.get("cameras", {}).get(model) or exif.get("camera") or model
    lens_raw = exif.get("LensModel") or exif.get("Lens")
    lens = names.get("lenses", {}).get(lens_raw) or lens_raw or names.get("fixed_lens", {}).get(model)
    shutter = secs = None
    t = exif.get("ExposureTime") or ""
    m = re.search(r"\((\d+/\d+)\)", t) or re.match(r"^\s*(\d+/\d+)", t) or re.match(r"^\s*([\d.]+)", t)
    if m:
        v = m.group(1)
        secs = (lambda a, b: a / b)(*map(float, v.split("/"))) if "/" in v else float(v)
        shutter = f"{v} s" if "/" in v else f"{float(v):g} s"
    ap = None
    m = re.search(r"([\d.]+)", exif.get("FNumber") or "")
    if m:
        ap = f"f/{float(m.group(1)):g}"
    iso = f"ISO {exif['ISO']}" if exif.get("ISO") else None
    fl = None
    m = re.search(r"([\d.]+)", exif.get("FocalLength") or "")
    if m:
        fl = f"{float(m.group(1)):g} mm"
    return {k: v for k, v in {"camera": camera, "lens": lens, "focal": fl, "shutter": shutter,
                              "shutter_s": secs, "aperture": ap, "iso": iso}.items() if v is not None}


def photo_albums(key, photo_id):
    """Titles of the other Flickr albums a photo is in (for context)."""
    try:
        sets = flickr("flickr.photos.getAllContexts", key, photo_id=photo_id).get("set", [])
        return [s["title"] for s in sets if s.get("title") not in ("Not Birds", "Birds!")]
    except Exception:
        return []


def add_new_notbirds_notes(raw_nb, notes_doc, places_cfg, key):
    """Ask Claude to name landmarks (and, without GPS, places) for Not Birds
    photos that have no entry in notbirds_notes.json yet. Every reviewed photo
    gets an entry (empty if nothing found) so it's never re-sent; API failures
    retry next sync. Returns report lines."""
    notes = notes_doc.setdefault("photos", {})
    todo = [r for r in raw_nb if r["id"] not in notes]
    if not todo:
        return []
    from landmark_writer import identify
    places = places_cfg.get("places", [])
    region_names = places_cfg.get("region_names", {})
    reqs = []
    for r in todo:
        place, area, region, _ = place_for(r, places, region_names,
                                           places_cfg.get("county_names"), places_cfg.get("locality_names"))
        gps = ", ".join(x for x in (place, area, region) if x) if r.get("latitude") is not None else None
        reqs.append({"id": r["id"], "taken": r.get("date_taken"), "gps_place": gps,
                     "albums": photo_albums(key, r["id"]) if key else [],
                     "image": f"https://live.staticflickr.com/{r['server']}/{r['id']}_{r['secret']}_b.jpg",
                     "has_gps": r.get("latitude") is not None})
    print(f"New Not Birds photos to review: {len(reqs)}", file=sys.stderr)
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    lines = []
    for req, res, err in identify(reqs):
        if err:
            lines.append(f"- **not reviewed yet** photo {req['id']}: {err} (will retry next sync)")
            continue
        entry = {}
        if res.get("landmark", "").strip():
            entry["landmark"] = res["landmark"].strip()
        if not req["has_gps"] and res.get("place", "").strip():
            entry.update({"place": res["place"].strip(), "area": res.get("area") or None,
                          "region": res.get("region") or None, "country": res.get("country") or None,
                          "source": "visual"})
        if entry:
            entry["auto"] = today
        notes[req["id"]] = entry
        found = ", ".join(x for x in (entry.get("landmark"), entry.get("place")) if x) or "nothing specific"
        lines.append(f"- **reviewed** photo {req['id']}: {found}")
    write_notes_file(notes_doc)
    return lines


def write_notes_file(doc):
    """notbirds_notes.json, one photo per line."""
    body = ",\n".join(f'    "{k}": ' + json.dumps(v, ensure_ascii=False) for k, v in sorted(doc["photos"].items()))
    (DATA / "notbirds_notes.json").write_text(
        "{\n  \"_comment\": " + json.dumps(doc.get("_comment", ""), ensure_ascii=False) +
        ",\n  \"photos\": {\n" + body + "\n  }\n}\n")


def build_notbirds(raw, places_cfg, camera_names=None, notes=None):
    """Photo list for the Not Birds set: no species or filters, but place names
    and coordinates for geotagged photos (named the same way as the birds).
    Filename-style titles ("DSC04765-DxO...jpg") are dropped."""
    places = places_cfg.get("places", [])
    region_names = places_cfg.get("region_names", {})
    fav = featured_order(raw)
    photos = []
    for r in raw:
        place, area, region, country = place_for(r, places, region_names,
                                                 places_cfg.get("county_names"), places_cfg.get("locality_names"))
        # Hand-written landmarks / locations (data/notbirds_notes.json)
        note = (notes or {}).get(r["id"], {})
        place_source = None
        if note.get("place"):
            if place is None and note.get("source"):      # no GPS: use the inferred location
                place, area, region, country = note["place"], note.get("area"), note.get("region"), note.get("country")
                place_source = note["source"]
            elif place is not None:                       # GPS: just a better place name
                place, area = note["place"], note.get("area") or area
        photos.append({
            "id": r["id"],
            "title": r["title"] if r.get("title") and not FILENAME_TITLE.search(r["title"]) else None,
            "landmark": note.get("landmark"),
            "description": (r.get("description") or "").strip() or None,
            "featured": fav.get(r["id"]),
            "place_source": place_source,
            "taken": r.get("date_taken"),
            "src": f"https://live.staticflickr.com/{r['server']}/{r['id']}_{r['secret']}",
            "w": r["width"], "h": r["height"],
            "big": {k: r[f"url_{k}"] for k in ("h", "k") if r.get(f"url_{k}")} or None,
            "place": place, "area": area, "region": region, "country": country,
            "lat": r.get("latitude"), "lon": r.get("longitude"),
            **camera_info(r.get("exif"), camera_names or {}),
        })
    photos.sort(key=lambda p: p["taken"] or "", reverse=True)
    return {"generated": last_change(raw), "photos": photos}


# ---------------------------------------------------------------- share pages

PHOTO_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<meta name="description" content="{desc}">
<meta property="og:type" content="article">
<meta property="og:site_name" content="Seth Reznik · Birds">
<meta property="og:title" content="{title}">
<meta property="og:description" content="{desc}">
<meta property="og:url" content="__SITE_URL__/p/{id}/">
<meta property="og:image" content="{image}">
<meta property="og:image:width" content="{w}">
<meta property="og:image:height" content="{h}">
<meta property="og:image:alt" content="{alt}">
<meta name="twitter:card" content="summary_large_image">
<link rel="canonical" href="__SITE_URL__/p/{id}/">
<link rel="icon" href="../../{icon}" type="image/svg+xml">
<meta http-equiv="refresh" content="0; url=../../#{hashpre}photo={id}">
<script>var h=location.hash.slice(1);location.replace("../../#{hashpre}photo={id}"+(h?"&"+h:""));</script>
<style>body{{margin:0;font:16px/1.5 system-ui,sans-serif;background:#f3eee2;color:#24261f;display:grid;place-items:center;min-height:100vh;text-align:center}}img{{max-width:min(90vw,640px);height:auto;border-radius:6px}}a{{color:#3d6b47}}</style>
</head>
<body>
<p><img src="{thumb}" alt="{alt}" width="{tw}" height="{th}"><br>
<a href="../../#{hashpre}photo={id}">{species}: {linktext}</a></p>
</body>
</html>
"""


def fmt_day(taken):
    if not taken:
        return None
    d = datetime.strptime(taken[:10], "%Y-%m-%d")
    return f"{d.strftime('%B')} {d.day}, {d.year}"


def write_photo_pages(out, notbirds=None):
    """site/p/<id>/index.html for each photo: per-photo link-preview tags,
    then an instant redirect to the photo in the gallery. Regenerated from
    scratch on every build, so removed photos lose their page."""
    root = SITE / "p"
    shutil.rmtree(root, ignore_errors=True)
    e = lambda v: html.escape(str(v), quote=True)
    for p in (notbirds or {}).get("photos", []):
        day = fmt_day(p["taken"])
        scale = 1024 / max(p["w"], p["h"])
        label = p.get("landmark") or p["title"] or p.get("place") or "Not Birds"
        where = ", ".join(x for x in (p.get("place"), p.get("area") or p.get("region")) if x)
        bits = " ".join(x for x in (f"at {where}" if where else None, f"on {day}" if day else None) if x)
        page = PHOTO_PAGE.format(
            id=e(p["id"]), hashpre="set=notbirds&", linktext="view in Not Birds", icon="notbirds.svg",
            title=e(f"{label} · Seth Reznik"),
            desc=e(f"Photographed {bits}." if bits else "Photograph by Seth Reznik."),
            species=e(label), alt=e(p["title"] or "Photograph by Seth Reznik"),
            image=e(p["src"] + "_b.jpg"), w=round(p["w"] * scale), h=round(p["h"] * scale),
            thumb=e(p["src"] + "_z.jpg"), tw=round(p["w"] * scale * .625), th=round(p["h"] * scale * .625))
        d = root / p["id"]
        d.mkdir(parents=True, exist_ok=True)
        (d / "index.html").write_text(page)
    for p in out["photos"]:
        where = ", ".join(x for x in (p["place"], p["area"] or p["region"]) if x)
        day = fmt_day(p["taken"])
        desc = "Photographed " + " ".join(x for x in (
            f"at {where}" if where else None, f"on {day}" if day else None) if x) + "."
        if desc == "Photographed .":
            desc = "Bird photography by Seth Reznik."
        species = p["species"] if p["species"] != "Unidentified" else "Unidentified bird"
        scale = 1024 / max(p["w"], p["h"])
        tw, th = round(p["w"] * scale * 640 / 1024), round(p["h"] * scale * 640 / 1024)
        page = PHOTO_PAGE.format(
            id=e(p["id"]), hashpre="", linktext="view in the gallery", icon="kestrel.svg", title=e(f"{species} · Seth Reznik Birds"), desc=e(desc),
            species=e(species), alt=e(f"{species}{', ' + where if where else ''}"),
            image=e(p["src"] + "_b.jpg"), w=round(p["w"] * scale), h=round(p["h"] * scale),
            thumb=e(p["src"] + "_z.jpg"), tw=tw, th=th)
        d = root / p["id"]
        d.mkdir(parents=True, exist_ok=True)
        (d / "index.html").write_text(page)
    return len(out["photos"]) + len((notbirds or {}).get("photos", []))


# ---------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--fetch", action="store_true", help="pull fresh metadata from Flickr (needs FLICKR_API_KEY)")
    ap.add_argument("--no-write", action="store_true", help="don't ask Claude to write species entries or review new Not Birds photos")
    ap.add_argument("--user-id", default=os.environ.get("FLICKR_USER_ID", DEFAULT_USER_ID))
    ap.add_argument("--album-id", default=os.environ.get("FLICKR_ALBUM_ID", DEFAULT_ALBUM_ID))
    ap.add_argument("--notbirds-album-id", default=os.environ.get("FLICKR_NOTBIRDS_ALBUM_ID", DEFAULT_NOTBIRDS_ALBUM_ID))
    args = ap.parse_args()

    raw = load_json(DATA / "raw_photos.json", [])
    raw_nb = load_json(DATA / "raw_notbirds.json", [])
    species_doc = load_json(DATA / "species.json", {"species": []})
    species_index = SpeciesIndex(species_doc["species"])
    places = load_json(DATA / "places.json", {"places": []})

    if args.fetch:
        key = os.environ.get("FLICKR_API_KEY")
        if not key:
            sys.exit("FLICKR_API_KEY is not set")
        print(f"Fetching album {args.album_id} ...", file=sys.stderr)
        old_raw = raw
        raw = fetch(key, args.user_id, args.album_id, raw)
        write_json(DATA / "raw_photos.json", raw)

        summary, lines = report(diff(old_raw, raw))
        print(f"Flickr changes: {summary}", file=sys.stderr)
        for line in lines:
            print("  " + line.replace("**", ""), file=sys.stderr)

        print(f"Fetching Not Birds album {args.notbirds_album_id} ...", file=sys.stderr)
        old_nb = raw_nb
        raw_nb = fetch(key, args.user_id, args.notbirds_album_id, raw_nb, with_exif=True)
        write_json(DATA / "raw_notbirds.json", raw_nb)
        nb_summary, nb_lines = report(diff(old_nb, raw_nb))
        print(f"Not Birds changes: {nb_summary}", file=sys.stderr)

        # Surface the report in GitHub Actions (run summary + commit message).
        if os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
                f.write(f"### Flickr sync: {summary}\n\n" + "\n".join(lines) + "\n")
                f.write(f"\n### Not Birds: {nb_summary}\n\n" + "\n".join(nb_lines) + "\n")
        if os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a") as f:
                f.write(f"summary={summary}; not birds: {nb_summary}\n")


    if not args.no_write:
        species_index, lines = add_new_species(raw, species_doc, species_index)
        for line in lines:
            print("  " + line.replace("**", "").replace("*", ""), file=sys.stderr)
        if lines and os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
                f.write("\n### Species entries\n\n" + "\n".join(lines) + "\n")
        nb_notes_doc = load_json(DATA / "notbirds_notes.json", {"photos": {}})
        nb_lines = add_new_notbirds_notes(raw_nb, nb_notes_doc, places, os.environ.get("FLICKR_API_KEY"))
        for line in nb_lines:
            print("  " + line.replace("**", ""), file=sys.stderr)
        if nb_lines and os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
                f.write("\n### Not Birds landmarks\n\n" + "\n".join(nb_lines) + "\n")

    out = build(raw, species_index, places, load_json(DATA / "photo_places.json", {}).get("photos", {}))
    write_json(SITE / "photos.json", out, indent=None)
    nb = build_notbirds(raw_nb, places, load_json(DATA / "cameras.json", {}),
                        load_json(DATA / "notbirds_notes.json", {}).get("photos", {}))
    write_json(SITE / "notbirds.json", nb, indent=None)
    n_pages = write_photo_pages(out, nb)
    n_sp = len(out["species"])
    n_pl = len({p["place"] for p in out["photos"] if p["place"]})
    print(f"Wrote site/photos.json: {len(out['photos'])} photos, {n_sp} species, {n_pl} places; "
          f"site/notbirds.json: {len(nb['photos'])} photos; {n_pages} share pages in site/p/", file=sys.stderr)
    missing = sorted(s for s in out["species"] if not out["species"][s].get("about"))
    if missing:
        print("Species without details (add them to data/species.json, or set ANTHROPIC_API_KEY): " + ", ".join(missing), file=sys.stderr)


if __name__ == "__main__":
    main()
