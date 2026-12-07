"""OpenStreetMap schools and hospitals via the Overpass API (no key)."""

from __future__ import annotations

import logging
import math
import re
import time

import httpx

from . import http

log = logging.getLogger("dusttrace")

# The main server refuses clients that don't say who they are (406 for httpx's default, Dec 2026).
USER_AGENT = "DustTrace/1.0 (Mumbai ward air-quality pilot; +https://github.com/Ansh-Sonkusare/dusttrace)"

# The main server resets connections under load; the mirrors serve the same data.
OVERPASS_URLS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
]
OVERPASS_URL = OVERPASS_URLS[0]

# Rough headcounts for exposure weighting until real enrolment / bed data is joined in.
DEFAULT_POP = {"school": 800, "hospital": 400}
KIND = {"school": "school", "kindergarten": "school", "hospital": "hospital"}

# In Mumbai, amenity=hospital is also used for clinics and doctors' practices. Keep places that
# admit patients; drop outpatient-only ones, and unnamed ones we can't check.
INPATIENT = re.compile(r"hospital|nursing home|maternity|nicu|\bicu\b|medical college", re.I)
OUTPATIENT = re.compile(r"dental|clinic|sonography|mammography|diagnostic|physiotherapy|^dr\.? ", re.I)
SAME_PLACE_M = 150


def query(bbox: list[float]) -> str:
    min_lon, min_lat, max_lon, max_lat = bbox
    b = f"{min_lat},{min_lon},{max_lat},{max_lon}"
    return f"""
[out:json][timeout:60];
(
  nwr["amenity"="school"]({b});
  nwr["amenity"="kindergarten"]({b});
  nwr["amenity"="hospital"]({b});
);
out center tags;
"""


def _metres(a: dict, b: dict) -> float:
    dy = (a["lat"] - b["lat"]) * 111_320
    dx = (a["lon"] - b["lon"]) * 111_320 * math.cos(math.radians(a["lat"]))
    return math.hypot(dx, dy)


def parse(payload: dict) -> list[dict]:
    out: list[dict] = []
    for el in payload.get("elements") or []:
        tags = el.get("tags") or {}
        kind = KIND.get(tags.get("amenity", ""))
        if not kind:
            continue
        name = (tags.get("name") or "").strip()
        if kind == "hospital" and (not name or not INPATIENT.search(name) or OUTPATIENT.search(name)):
            continue
        lat = el.get("lat") or (el.get("center") or {}).get("lat")
        lon = el.get("lon") or (el.get("center") or {}).get("lon")
        if lat is None or lon is None:
            continue
        rec = {
            "id": f"osm-{el['type']}-{el['id']}",
            "name": name or f"Unnamed {kind}",
            "kind": kind,
            "lat": float(lat),
            "lon": float(lon),
            "population": DEFAULT_POP[kind],
            "source": "osm",
        }
        # The same school is often mapped as both its grounds (way) and a point (node).
        if any(o["name"].casefold() == rec["name"].casefold() and o["kind"] == kind
               and _metres(o, rec) < SAME_PLACE_M for o in out):
            continue
        out.append(rec)
    return out


class Unavailable(RuntimeError):
    """Every mirror failed; the message names each one and why."""


def client(**kw) -> httpx.Client:
    return httpx.Client(timeout=kw.pop("timeout", 120), headers={"User-Agent": USER_AGENT}, **kw)


def server_error(text: str) -> str:
    """The reason in an Overpass error page (a 200 with HTML, such as a mirror whose database is missing)."""
    plain = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text)).strip()
    m = re.search(r"Error\s*:\s*(.+)", plain)
    return (m.group(1) if m else plain or "an empty answer")[:160].strip()


def _reason(e: Exception) -> str:
    if isinstance(e, httpx.HTTPStatusError):
        return f"HTTP {e.response.status_code}"
    return f"{type(e).__name__} {e}"[:160]


def ask(q: str, parse_fn, c: httpx.Client | None = None, sleep=time.sleep):
    """Each mirror in turn until one answers with something usable; logs why each one before it failed.
    A query that times out or runs out of memory still comes back 200, as a remark with no elements, and a
    mirror under load can answer with nothing at all: both count as that mirror failing (issue #86)."""
    c = c or client()
    reasons = []
    for url in OVERPASS_URLS:
        host = httpx.URL(url).host
        try:
            r = http.post(c, url, data={"data": q}, tries=2, sleep=sleep)
            payload = r.json()
        except httpx.HTTPError as e:
            reasons.append(f"{host}: {_reason(e)}")
        except ValueError:
            reasons.append(f"{host}: {server_error(r.text)}")
        else:
            got = parse_fn(payload)
            if got:
                return got
            remark, n = str(payload.get("remark") or ""), len(payload.get("elements") or [])
            reasons.append(f"{host}: " + (remark[:160] if "error" in remark.lower()
                                          else f"{n} elements, none usable" if n else "answered with nothing"))
        log.warning("Overpass %s", reasons[-1])
    raise Unavailable("every Overpass mirror failed (" + "; ".join(reasons) + ")")


def fetch(bbox: list[float], client: httpx.Client | None = None, sleep=time.sleep) -> list[dict]:
    return ask(query(bbox), parse, client, sleep)


# ---------- construction sites (issue #30) ----------

SITE_AREA = (1_000, 300_000)  # m2: smaller is noise, larger is a mapped zone, not a site


def sites_query(bbox: list[float]) -> str:
    min_lon, min_lat, max_lon, max_lat = bbox
    b = f"{min_lat},{min_lon},{max_lat},{max_lon}"
    # One geometry per `out`: Overpass keeps the last of geom, bb and center, so ask for the bounds alone.
    return f"""
[out:json][timeout:60];
(
  way["landuse"="construction"]({b});
  relation["landuse"="construction"]({b});
  way["building"="construction"]({b});
);
out tags bb;
"""


def _activity(tags: dict) -> str:
    kind = " ".join(str(tags.get(k, "")) for k in ("construction", "railway", "highway", "name")).lower()
    if "demolition" in kind:
        return "demolition"
    if any(w in kind for w in ("subway", "metro", "railway", "rail", "tunnel", "highway", "road", "flyover", "bridge")):
        return "excavation"
    return "structure"


def parse_sites(payload: dict) -> list[dict]:
    out = []
    for el in payload.get("elements") or []:
        tags, b = el.get("tags") or {}, el.get("bounds") or {}
        if not b:
            continue
        # the middle of the bounds, as Overpass computes `center`
        c = el.get("center") or {"lat": (b["minlat"] + b["maxlat"]) / 2, "lon": (b["minlon"] + b["maxlon"]) / 2}
        h = (b["maxlat"] - b["minlat"]) * 111_320
        w = (b["maxlon"] - b["minlon"]) * 111_320 * math.cos(math.radians(c["lat"]))
        area = 0.7 * h * w  # mapped outlines fill about 70% of their bounding box
        if not SITE_AREA[0] <= area <= SITE_AREA[1]:
            continue
        name = (tags.get("name") or "").strip()
        out.append({
            "id": f"osm-{el['type']}-{el['id']}",
            "name": name or f"Construction site (OSM {el['type']} {el['id']})",
            "activity": _activity(tags),
            "developer": tags.get("operator") or tags.get("developer"),
            "lat": float(c["lat"]), "lon": float(c["lon"]),
            "area_m2": round(area),
            "source": "osm", "demo": False,
        })
    return out


def fetch_sites(bbox: list[float], client: httpx.Client | None = None, sleep=time.sleep) -> list[dict]:
    return ask(sites_query(bbox), parse_sites, client, sleep)
