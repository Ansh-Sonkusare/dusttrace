"""The offline demo kit (PRD Round 2: "demoable live in 10 minutes without internet").

While online: `snapshot` dumps the database into one compressed file (no hashed client addresses, no node
key hashes), and `fetch_basemap` saves the map
tiles, fonts and style for the pilot wards into the console's public/ folder. At the venue: `restore` loads a
snapshot into a fresh database on the laptop. scripts/offline-demo.sh wires them to the console;
docs/demo.md is the runbook.
"""

from __future__ import annotations

import gzip
import json
import logging
import math
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import httpx
import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from . import db
from .config import WARDS, load_seed
from .sources import http

log = logging.getLogger("dusttrace")

MARK = "DustTrace offline demo"  # the comment on every database restore makes; it replaces only those
# What a snapshot leaves out: every hashed client address and node key hash. The public API's request log (a
# hashed address per row) keeps no rows. In the tables the demo shows, the column is blanked: null, or where
# it can't be null, a value no key matches, so a restored node can't post readings.
SKIP_DATA = ("api_requests",)
BLANK = {"citizen_reports": {"ip_hash": None}, "nodes": {"key_hash": "left out of the offline snapshot"}}
OPENFREEMAP = "https://tiles.openfreemap.org"
OFFLINE_PATH = "/offline/basemap"  # where the console serves the extract (apps/web/public/offline/basemap)
# Below this zoom a tile spans countries, with labels in every script; the extract starts here, so the
# basemap is blank further out while the ward, sites, plumes and stations still draw.
MINZOOM = 8
MAP_FONTS = ("Noto Sans Regular", "Noto Sans Bold")  # what DustMap's own labels use
# Glyph ranges (256 code points each) always saved: Latin-1, then the punctuation and arrows (U+2000-21FF)
# that our labels may use beyond what the tiles hold.
ALWAYS = {0, 32, 33}

_ENV = {"host": "PGHOST", "hostaddr": "PGHOSTADDR", "port": "PGPORT", "user": "PGUSER", "password": "PGPASSWORD",
        "dbname": "PGDATABASE", "sslmode": "PGSSLMODE", "sslrootcert": "PGSSLROOTCERT",
        "connect_timeout": "PGCONNECT_TIMEOUT", "options": "PGOPTIONS", "application_name": "PGAPPNAME"}


# --- snapshot and restore ---------------------------------------------------------------------------------

def is_local(url: str) -> bool:
    """True when the URL itself names this machine: localhost, a loopback address or a socket directory. A URL
    with no host is not: libpq would take the server from PGHOST or a service file."""
    info = conninfo_to_dict(url)
    hosts = (info.get("hostaddr") or info.get("host") or "").split(",")
    return all(h in ("localhost", "127.0.0.1", "::1") or h.startswith("/") for h in hosts)


@contextmanager
def _url_only():
    """Hide libpq's environment (PGHOST, PGHOSTADDR, PGSERVICE, PGSERVICEFILE, PGPASSWORD ...) while the kit
    connects, so its connections and the Postgres tools it runs go where the URL says and nowhere else. libpq
    reads a service file only for a service name, which can then come from neither."""
    saved = {k: os.environ.pop(k) for k in [k for k in os.environ if k.startswith("PG")]}
    try:
        yield
    finally:
        os.environ.update(saved)


def pg_env(url: str) -> dict[str, str]:
    """libpq's environment variables for `url`, so pg_dump and pg_restore never carry the password in their
    command line (which any process list shows)."""
    info = conninfo_to_dict(url)
    unknown = sorted(set(info) - set(_ENV))
    if unknown:
        raise ValueError(f"can't hand {', '.join(unknown)} to pg_dump or pg_restore; drop it from the URL")
    return {_ENV[k]: str(v) for k, v in info.items() if v not in (None, "")}


def _pg(args: list[str], url: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if not k.startswith("PG")} | pg_env(url)
    r = subprocess.run(args, env=env, capture_output=True, text=True)
    if r.returncode:
        hint = ""
        if "version mismatch" in r.stderr or "unsupported version" in r.stderr:
            hint = (" (the Postgres tools here are older than the database or the snapshot: install the client of "
                    "the same major version, see docs/demo.md)")
        raise RuntimeError(f"{args[0]} failed{hint}: {r.stderr.strip()}")
    return r


def _latest_runs(conn) -> dict[str, str]:
    rows = conn.execute("select ward_id, max(issued_at) from runs group by ward_id order by ward_id").fetchall()
    return {w: t.isoformat() for w, t in rows}


# What the demo script shows from the database, by ward, and the command that makes it when missing (docs/demo.md).
_EVIDENCE = [
    ("back-test with a spike day to replay (Forecast, step 2)", "backtest --days 60",
     """select coalesce(jsonb_array_length(replays->'days'), 0) from backtests
         where ward_id=%s and kind='standard' order by created_at desc limit 1"""),
    ("back-trajectory lines in the latest run (overview map, step 3)", "run",
     "select count(*) from back_trajectories where run_id=(select max(id) from runs where ward_id=%s)"),
    ("satellite candidate off the site list (Inspect today, step 5)", "discover",
     "select count(*) from site_candidates where ward_id=%s and site_id is null and status <> 'rejected'"),
]


def missing_evidence(conn) -> list[str]:
    """What the demo script would show empty, one line per ward and step, with the command that fills it."""
    out = []
    for ward in WARDS:
        for what, cmd, query in _EVIDENCE:
            try:
                row = conn.execute(query, (ward,)).fetchone()
            except (psycopg.errors.UndefinedTable, psycopg.errors.UndefinedColumn):  # a database before #71
                conn.rollback()
                row = None
            if not row or not row[0]:
                out.append(f"{ward}: no {what}; python -m dusttrace --ward {ward} {cmd}")
    return out


def snapshot(url: str, out: Path) -> dict:
    """Dump the database's public schema to `out`: pg_dump's directory format (each table's data compressed),
    packed into one tar file. Hashed client addresses and node key hashes stay behind (SKIP_DATA, BLANK)."""
    pg_env(url)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    part = out.with_name(out.name + ".part")
    with _url_only(), tempfile.TemporaryDirectory(prefix=".snapshot-", dir=out.parent) as tmp:
        d = Path(tmp) / "dump"
        _pg(["pg_dump", "--format=directory", "--compress=9", "--schema=public", "--no-owner", "--no-privileges",
             *[f"--exclude-table-data=public.{t}" for t in SKIP_DATA], f"--file={d}"], url)
        blanked = _blank(d, url)
        part.unlink(missing_ok=True)
        part.touch(mode=0o600)  # residents' reports and photos: readable by this user only
        with tarfile.open(part, "w") as tar:
            for f in sorted(d.iterdir()):
                tar.add(f, arcname=f.name)
        part.replace(out)
        with psycopg.connect(url) as c:
            version = c.execute("show server_version").fetchone()[0]
            runs = _latest_runs(c)
            missing = missing_evidence(c)
    return {"file": str(out), "bytes": out.stat().st_size, "server_version": version, "latest_runs": runs,
            "rows_blanked": blanked, "missing": missing}


def _blank(d: Path, url: str) -> dict[str, int]:
    """Overwrite BLANK's columns in the data files of the directory dump `d`. Returns the rows per table."""
    entries = {}
    for line in _pg(["pg_restore", "--list", str(d)], url).stdout.splitlines():
        m = re.match(r"^(\d+); \d+ \d+ TABLE DATA public (\S+) ", line)
        if m and m.group(2) in BLANK:
            entries[m.group(2)] = (m.group(1), line)
    if not entries:
        return {}
    listing = d.parent / "blank.list"
    listing.write_text("\n".join(line for _, line in entries.values()) + "\n")
    script = _pg(["pg_restore", "--data-only", f"--use-list={listing}", "--file=-", str(d)], url).stdout
    columns = {t: [c.strip().strip('"') for c in cols.split(",")]
               for t, cols in re.findall(r"^COPY public\.(\S+) \((.*)\) FROM stdin;$", script, re.M)}
    blanked = {}
    for table, (dump_id, _) in entries.items():
        cols = columns[table]
        put = {cols.index(c): b"\\N" if v is None else v.encode() for c, v in BLANK[table].items() if c in cols}
        path = next(p for p in (d / f"{dump_id}.dat.gz", d / f"{dump_id}.dat") if p.exists())
        opener = gzip.open if path.suffix == ".gz" else open
        with opener(path, "rb") as f:
            rows = f.read().split(b"\n")
        n = 0
        for i, row in enumerate(rows):
            if row in (b"", b"\\."):  # pg_dump ends the data with a \. line
                continue
            fields = row.split(b"\t")  # COPY's text format escapes tabs and newlines inside values
            if len(fields) != len(cols):
                raise RuntimeError(f"can't read {table}'s rows in the dump; the snapshot is not written")
            for j, v in put.items():
                fields[j] = v
            rows[i], n = b"\t".join(fields), n + 1
        with opener(path, "wb") as f:
            f.write(b"\n".join(rows))
        blanked[table] = n
    return blanked


def _unpack(dump: Path, into: Path) -> Path:
    """The pg_dump archive inside a snapshot: the directory packed in it, or the file itself if it's one of
    the kit's first snapshots (custom format)."""
    if not tarfile.is_tarfile(dump):
        return dump
    with tarfile.open(dump) as tar:
        for m in tar.getmembers():
            if not (m.isfile() and re.fullmatch(r"\w+(\.\w+)*", m.name)):
                raise ValueError(f"{dump} is not a DustTrace snapshot")
        tar.extractall(into, **({"filter": "data"} if hasattr(tarfile, "data_filter") else {}))
    return into


def for_server(lines, known: set[str]):
    """The restore script's lines, less any SET for a setting this server doesn't have: a pg_restore newer than
    the server writes them (17+ sets transaction_timeout, which Postgres 16 refuses). Data rows pass untouched."""
    in_copy = False
    for line in lines:
        if in_copy:
            in_copy = line != "\\."
        elif line.startswith("COPY ") and line.endswith(" FROM stdin;"):
            in_copy = True
        elif (m := re.match(r"^SET (\w+) = .*;$", line)) and m.group(1) not in known:
            continue
        yield line


def _postgis_schema(schema_sql: str) -> str:
    m = re.search(r"\b([a-z_][a-z0-9_]*)\.(?:geometry|geography)\b", schema_sql)
    return m.group(1) if m else "public"


def restore(dump: Path, url: str) -> dict:
    """Load a snapshot into a fresh database at `url`, which must be on this machine. A database of that
    name is replaced only if an earlier restore made it; anything else stays untouched. Migrations newer
    than the snapshot are applied after, so the console and engine of this checkout find their tables."""
    pg_env(url)  # refuses what it can't pass on, a service name among them, before connecting anywhere
    if not is_local(url):
        raise ValueError("restore only writes to a database on this machine (name localhost or a socket directory "
                         "in the URL), never to the database a snapshot came from")
    dump = Path(dump)
    name = conninfo_to_dict(url).get("dbname")
    if not name:
        raise ValueError("name the database to restore into, e.g. postgresql://postgres@localhost:5432/dusttrace_demo")
    with _url_only(), tempfile.TemporaryDirectory(prefix="dusttrace-restore-") as tmp:
        return _restore(dump, url, name, Path(tmp))


def _restore(dump: Path, url: str, name: str, tmp: Path) -> dict:
    admin = make_conninfo(url, dbname="postgres")
    with psycopg.connect(admin, autocommit=True) as c:
        row = c.execute("select shobj_description(oid, 'pg_database') from pg_database where datname=%s", (name,)).fetchone()
    if row is not None and not (row[0] or "").startswith(MARK):
        raise RuntimeError(f"database {name} exists and was not made by the demo kit; restore into another name")

    src = str(_unpack(dump, tmp / "dump"))
    schema = _postgis_schema(_pg(["pg_restore", "--schema-only", "--file=-", src], url).stdout)
    listing = [line for line in _pg(["pg_restore", "--list", src], url).stdout.splitlines()
               if not re.match(r"^\d+; \d+ \d+ (SCHEMA - public|COMMENT - SCHEMA public) ", line)]
    ident = sql.Identifier(name)
    with psycopg.connect(admin, autocommit=True) as c:
        if row is not None:
            c.execute(sql.SQL("drop database {} with (force)").format(ident))
        c.execute(sql.SQL("create database {}").format(ident))
        when = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        c.execute(sql.SQL("comment on database {} is {}").format(ident, sql.Literal(f"{MARK}: {dump.name}, restored {when}")))
    with psycopg.connect(url, autocommit=True) as c:
        c.execute(sql.SQL("create schema if not exists {}").format(sql.Identifier(schema)))
        c.execute(sql.SQL("create extension if not exists postgis schema {}").format(sql.Identifier(schema)))
        if schema != "public":  # as on Supabase, unqualified PostGIS calls find the extension
            c.execute(sql.SQL('alter database {} set search_path = "$user", public, {}').format(ident, sql.Identifier(schema)))
    (tmp / "restore.list").write_text("\n".join(listing) + "\n")
    script, ready = tmp / "restore.sql", tmp / "restore-for-server.sql"
    _pg(["pg_restore", "--no-owner", "--no-privileges", f"--use-list={tmp / 'restore.list'}", f"--file={script}", src], url)
    with psycopg.connect(url) as c:
        known = {r[0] for r in c.execute("select name from pg_settings")}
    with open(script, encoding="utf-8", newline="\n") as f, open(ready, "w", encoding="utf-8", newline="\n") as out:
        out.writelines(f"{line}\n" for line in for_server((l.rstrip("\n") for l in f), known))
    _pg(["psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", "--single-transaction", f"--dbname={name}", f"--file={ready}"], url)
    with db.connect(url) as c:
        applied = db.migrate(c)
        c.execute("analyze")
        tables = c.execute("""select count(*) from pg_tables where schemaname='public'
                              and tablename <> 'spatial_ref_sys'""").fetchone()[0]
        runs = _latest_runs(c)
        c.commit()
    return {"database": name, "tables": int(tables), "postgis_schema": schema, "migrations_applied": applied,
            "latest_runs": runs}


# --- basemap ----------------------------------------------------------------------------------------------

def wards_box(margin: float = 0.02) -> list[float]:
    """The pilot wards' bounding box, widened by `margin` degrees (0.02 is about 2 km)."""
    boxes = [load_seed(w)["ward"]["bbox"] for w in WARDS]
    return [round(min(b[0] for b in boxes) - margin, 4), round(min(b[1] for b in boxes) - margin, 4),
            round(max(b[2] for b in boxes) + margin, 4), round(max(b[3] for b in boxes) + margin, 4)]


def tiles_for(bbox: list[float], z: int) -> list[tuple[int, int, int]]:
    """Web Mercator tiles (z, x, y) at zoom `z` that touch `bbox` = [west, south, east, north]."""
    n = 2 ** z
    col = lambda lon: min(n - 1, int((lon + 180) / 360 * n))  # noqa: E731
    row = lambda lat: min(n - 1, int((1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n))  # noqa: E731
    return [(z, x, y) for x in range(col(bbox[0]), col(bbox[2]) + 1) for y in range(row(bbox[3]), row(bbox[1]) + 1)]


def _varint(b: bytes, i: int) -> tuple[int, int]:
    shift = val = 0
    while True:
        byte = b[i]
        i += 1
        val |= (byte & 0x7F) << shift
        if byte < 0x80:
            return val, i
        shift += 7


def _fields(b: bytes):
    i = 0
    while i < len(b):
        key, i = _varint(b, i)
        num, wire = key >> 3, key & 7
        if wire == 0:
            v, i = _varint(b, i)
        elif wire == 1:
            v, i = b[i:i + 8], i + 8
        elif wire == 2:
            size, i = _varint(b, i)
            v, i = b[i:i + size], i + size
        elif wire == 5:
            v, i = b[i:i + 4], i + 4
        else:
            raise ValueError(f"not a vector tile (protobuf wire type {wire})")
        yield num, v


def _packed(b: bytes) -> list[int]:
    out, i = [], 0
    while i < len(b):
        v, i = _varint(b, i)
        out.append(v)
    return out


def tile_strings(tile: bytes, keys: set[str]) -> list[str]:
    """The text a vector tile holds under `keys`, the fields the style labels with. (Mapbox Vector Tile:
    Tile.layers = 3; Layer.features = 2, keys = 3, values = 4; Feature.tags = 2, as key and value indexes;
    Value.string_value = 1.) Tiles also carry names in dozens of other languages, which no label shows."""
    out = []
    for num, layer in _fields(tile):
        if num != 3:
            continue
        parts = list(_fields(layer))
        names = [v.decode() for f, v in parts if f == 3]
        values = [next((s.decode("utf-8", "replace") for k, s in _fields(v) if k == 1), None) for f, v in parts if f == 4]
        wanted = {i for i, k in enumerate(names) if k in keys}
        used = {tags[i + 1] for f, feat in parts if f == 2 for t, packed in _fields(feat) if t == 2
                for tags in [_packed(packed)] for i in range(0, len(tags) - 1, 2) if tags[i] in wanted}
        out += [values[i] for i in sorted(used) if i < len(values) and values[i] is not None]
    return out


def label_keys(style: dict) -> set[str]:
    """Feature fields the style's labels read (every ["get", field] inside a text-field)."""
    keys: set[str] = set()

    def walk(e):
        if isinstance(e, list):
            if len(e) == 2 and e[0] == "get" and isinstance(e[1], str):
                keys.add(e[1])
            for x in e:
                walk(x)

    for layer in style["layers"]:
        walk(layer.get("layout", {}).get("text-field"))
    return keys


def glyph_ranges(texts) -> set[int]:
    """The 256-code-point glyph ranges (as range start // 256) the labels need."""
    return {ord(ch) >> 8 for t in texts for ch in t} | ALWAYS


def fontstacks(style: dict) -> list[str]:
    """Font stacks the style's labels and DustMap's own labels ask for."""
    used = set(MAP_FONTS)
    for layer in style["layers"]:
        font = layer.get("layout", {}).get("text-font")
        if isinstance(font, list) and all(isinstance(x, str) for x in font):
            used.add(",".join(font))
    return sorted(used)


def offline_style(style: dict, tilejson: dict, base: str, bounds: list[float], minzoom: int) -> dict:
    """OpenFreeMap's style pointed at files the console serves under `base`. Tiles are only asked for inside
    `bounds`, from `minzoom` up (MapLibre over-zooms past the last level). MapLibre needs an absolute sprite
    URL, which a static file can't know, so icons are dropped and labels kept."""
    out = {k: v for k, v in style.items() if k not in ("sources", "sprite", "glyphs", "layers")}
    out["sources"] = {"openmaptiles": {"type": "vector", "tiles": [f"{base}/tiles/{{z}}/{{x}}/{{y}}.pbf"],
                                       "minzoom": minzoom, "maxzoom": tilejson["maxzoom"], "bounds": bounds,
                                       "attribution": tilejson["attribution"]}}
    out["glyphs"] = f"{base}/fonts/{{fontstack}}/{{range}}.pbf"
    layers = []
    for layer in style["layers"]:
        if layer.get("source", "openmaptiles") != "openmaptiles":
            continue
        layout = dict(layer.get("layout", {}))
        if "icon-image" in layout:
            if "text-field" not in layout:
                continue
            del layout["icon-image"]
            layer = {**layer, "layout": layout}
        layers.append(layer)
    out["layers"] = layers
    return out


def _get(client: httpx.Client, url: str) -> bytes:
    """A tile or glyph range; one the server doesn't have is saved empty (MapLibre reads it as empty)."""
    try:
        return http.get(client, url).content
    except httpx.HTTPStatusError as e:
        if e.response.status_code in (204, 404):
            return b""
        raise


def fetch_basemap(out: Path, base: str = OPENFREEMAP, client: httpx.Client | None = None,
                  minzoom: int = MINZOOM, margin: float = 0.02) -> dict:
    """Save OpenFreeMap's dark basemap for the pilot wards into `out`: vector tiles from `minzoom` to the
    last level, the glyph ranges their labels need, and style.json naming only those files. Needs the
    network; written to a side folder first, so a failed fetch leaves the previous basemap in place."""
    out = Path(out)
    part = out.with_name(out.name + ".part")
    shutil.rmtree(part, ignore_errors=True)
    own = client is None
    client = client or httpx.Client(timeout=60, follow_redirects=True)
    try:
        tilejson = http.get(client, f"{base}/planet").json()
        style = http.get(client, f"{base}/styles/dark").json()
        box = wards_box(margin)
        tiles = [t for z in range(minzoom, int(tilejson["maxzoom"]) + 1) for t in tiles_for(box, z)]
        template = tilejson["tiles"][0]
        keys = label_keys(style)
        texts: list[str] = []
        size = 0
        with ThreadPoolExecutor(max_workers=6) as pool:
            got = pool.map(lambda t: _get(client, template.replace("{z}", str(t[0])).replace("{x}", str(t[1]))
                                          .replace("{y}", str(t[2]))), tiles)
            for (z, x, y), data in zip(tiles, got):
                path = part / "tiles" / str(z) / str(x) / f"{y}.pbf"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
                size += len(data)
                texts += tile_strings(data, keys)
            local = offline_style(style, tilejson, OFFLINE_PATH, box, minzoom)
            ranges = sorted(glyph_ranges(texts))
            fonts = fontstacks(local)
            jobs = [(f, r) for f in fonts for r in ranges]
            got = pool.map(lambda j: _get(client, f"{base}/fonts/{quote(j[0])}/{j[1] * 256}-{j[1] * 256 + 255}.pbf"), jobs)
            for (font, r), data in zip(jobs, got):
                path = part / "fonts" / font / f"{r * 256}-{r * 256 + 255}.pbf"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
                size += len(data)
        (part / "style.json").write_text(json.dumps(local, ensure_ascii=False), encoding="utf-8")
    finally:
        if own:
            client.close()
    shutil.rmtree(out, ignore_errors=True)
    part.replace(out)
    return {"dir": str(out), "bbox": box, "tiles": tiles, "glyph_ranges": ranges, "fonts": fonts, "bytes": size}
