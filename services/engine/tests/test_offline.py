"""The offline demo kit: a snapshot restored on a laptop, and a basemap that draws with no network."""

import gzip
import hashlib
import json
import math
import shutil
import tarfile
from pathlib import Path

import httpx
import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from dusttrace import db, offline
from dusttrace.config import load_seed

needs_pg_tools = pytest.mark.skipif(shutil.which("pg_dump") is None or shutil.which("pg_restore") is None,
                                    reason="pg_dump and pg_restore are not installed")


# --- restore safety ---------------------------------------------------------------------------------------

def test_restore_only_ever_writes_to_a_database_on_this_machine(tmp_path):
    for url in ("postgresql://postgres:pw@localhost:5432/demo", "postgresql://postgres@127.0.0.1/demo",
                "postgresql://postgres@[::1]:5432/demo", "host=/var/run/postgresql dbname=demo"):
        assert offline.is_local(url), url
    prod = "postgresql://postgres.ref:pw@aws-0-ap-south-1.pooler.supabase.com:5432/postgres"
    # With no host in the URL, libpq would take PGHOST or a service file's; the URL must say where.
    for url in (prod, "postgresql:///demo", "postgresql://postgres@localhost/demo?hostaddr=10.0.0.5"):
        assert not offline.is_local(url), url
    with pytest.raises(ValueError, match="this machine"):
        offline.restore(tmp_path / "snapshot.dump", prod)


def test_restore_reads_its_server_from_the_url_alone(tmp_path, monkeypatch):
    monkeypatch.setenv("PGHOST", "192.0.2.1")  # the verifier's bypass: PGHOST behind a URL with no host
    with pytest.raises(ValueError, match="this machine"):
        offline.restore(tmp_path / "snapshot.dump", "postgresql:///dt_offline_demo_x")
    with pytest.raises(ValueError, match="service"):  # a service file names its own server
        offline.restore(tmp_path / "snapshot.dump", "postgresql://postgres@localhost/dt_offline_demo_x?service=prod")


def test_a_newer_pg_restore_s_settings_the_server_lacks_are_left_out():
    # pg_restore 17+ writes SET transaction_timeout, which a Postgres 16 server refuses (CI, or a laptop whose
    # client tools are newer than its PostGIS image). Data rows are never touched, even one that reads like a SET.
    script = ["SET statement_timeout = 0;", "SET transaction_timeout = 0;", "SET client_encoding = 'UTF8';",
              "COPY public.notes (body) FROM stdin;", "SET transaction_timeout = 0;", "\\.", "SELECT 1;"]
    known = {"statement_timeout", "client_encoding"}
    assert list(offline.for_server(script, known)) == [
        "SET statement_timeout = 0;", "SET client_encoding = 'UTF8';",
        "COPY public.notes (body) FROM stdin;", "SET transaction_timeout = 0;", "\\.", "SELECT 1;"]
    assert list(offline.for_server(script, known | {"transaction_timeout"})) == script


def test_pg_tools_get_the_password_from_the_environment_not_the_command_line():
    env = offline.pg_env("postgresql://postgres.ref:s3cret@pooler.example.com:6543/postgres?sslmode=require")
    assert env == {"PGHOST": "pooler.example.com", "PGPORT": "6543", "PGUSER": "postgres.ref",
                   "PGPASSWORD": "s3cret", "PGDATABASE": "postgres", "PGSSLMODE": "require"}
    with pytest.raises(ValueError, match="gssencmode"):
        offline.pg_env("postgresql://u@h/d?gssencmode=disable")  # never silently drop a connection setting


# --- basemap ----------------------------------------------------------------------------------------------

def _tile_box(z, x, y):
    n = 2 ** z
    lat = lambda t: math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * t / n))))  # noqa: E731
    return x / n * 360 - 180, lat(y + 1), (x + 1) / n * 360 - 180, lat(y)


def test_tiles_cover_the_pilot_wards_and_nothing_far_off():
    box = offline.wards_box(margin=0)
    assert box == [72.7792, 19.09, 72.91, 19.2256]
    assert offline.tiles_for(box, 0) == [(0, 0, 0)]
    tiles = offline.tiles_for(box, 14)
    for corner in [(box[0], box[1]), (box[0], box[3]), (box[2], box[1]), (box[2], box[3])]:
        assert any(b[0] <= corner[0] <= b[2] and b[1] <= corner[1] <= b[3] for b in map(lambda t: _tile_box(*t), tiles))
    for t in tiles:  # every tile touches the box
        w, s, e, n = _tile_box(*t)
        assert w <= box[2] and e >= box[0] and s <= box[3] and n >= box[1]
    assert len(tiles) == 7 * 7  # x 11504-11510, y 7300-7306


def _varint(n):
    out = bytearray()
    while True:
        out.append((n & 0x7F) | (0x80 if n > 0x7F else 0))
        n >>= 7
        if not n:
            return bytes(out)


def _field(num, payload: bytes):  # length-delimited protobuf field
    return _varint(num << 3 | 2) + _varint(len(payload)) + payload


def _tile(*names, other=()):
    """A vector tile with one layer of point features, each tagged name=<one of `names`>, and one feature
    tagged name:ja=<each of `other`> (MVT: Tile.layers=3; Layer keys=3, values=4, features=2; Feature tags=2)."""
    values = [*names, *other]
    feats = [_field(2, _varint(0) + _varint(i)) for i in range(len(names))]
    feats += [_field(2, _varint(1) + _varint(len(names) + i)) for i in range(len(other))]
    layer = _field(1, b"place") + b"".join(_field(2, f) for f in feats) + _field(3, b"name") + _field(3, b"name:ja")
    layer += b"".join(_field(4, _field(1, s.encode())) for s in values) + _varint(15 << 3) + _varint(2)
    return _field(3, layer)


def test_glyphs_cover_every_label_in_the_tiles():
    # Tiles carry names in dozens of languages; only the fields the style labels with count.
    assert offline.label_keys(STYLE) == {"name"}
    texts = offline.tile_strings(_tile("Andheri East", "अंधेरी", "Powai", other=["アンデリ"]), {"name"})
    assert texts == ["Andheri East", "अंधेरी", "Powai"]
    # Latin-1, Devanagari (U+0900), and the punctuation and arrows (U+2000-21FF) our own map labels use
    assert offline.glyph_ranges(texts) == {0, 9, 32, 33}


STYLE = {
    "version": 8,
    "sources": {"ne2_shaded": {"type": "raster", "tiles": ["https://tiles.example.org/ne2/{z}/{x}/{y}.png"]},
                "openmaptiles": {"type": "vector", "url": "https://tiles.example.org/planet"}},
    "sprite": "https://tiles.example.org/sprites/ofm",
    "glyphs": "https://tiles.example.org/fonts/{fontstack}/{range}.pbf",
    "layers": [
        {"id": "background", "type": "background", "paint": {"background-color": "#0B0B0C"}},
        {"id": "road", "type": "line", "source": "openmaptiles", "source-layer": "transportation"},
        {"id": "oneway", "type": "symbol", "source": "openmaptiles", "source-layer": "transportation",
         "layout": {"icon-image": "oneway"}},
        {"id": "place", "type": "symbol", "source": "openmaptiles", "source-layer": "place",
         "layout": {"icon-image": ["step", ["zoom"], "circle-11", 9, ""], "text-field": ["get", "name"],
                    "text-font": ["Noto Sans Regular"]}},
    ],
}
TILEJSON = {"tiles": ["https://tiles.example.org/planet/v1/{z}/{x}/{y}.pbf"], "minzoom": 0, "maxzoom": 14,
            "attribution": "OpenFreeMap © OpenMapTiles Data from OpenStreetMap"}


def test_offline_style_names_only_files_served_by_the_console():
    box = [72.75, 19.07, 72.93, 19.25]
    style = offline.offline_style(STYLE, TILEJSON, "/offline/basemap", box, minzoom=8)
    assert "http" not in json.dumps(style)
    assert style["sources"] == {"openmaptiles": {
        "type": "vector", "tiles": ["/offline/basemap/tiles/{z}/{x}/{y}.pbf"], "minzoom": 8, "maxzoom": 14,
        "bounds": box, "attribution": TILEJSON["attribution"]}}
    assert style["glyphs"] == "/offline/basemap/fonts/{fontstack}/{range}.pbf"
    # MapLibre needs an absolute sprite URL, which a static file can't know: icons go, their labels stay.
    assert "sprite" not in style
    assert [layer["id"] for layer in style["layers"]] == ["background", "road", "place"]
    assert "icon-image" not in style["layers"][2]["layout"]
    assert offline.fontstacks(style) == ["Noto Sans Bold", "Noto Sans Regular"]


def test_basemap_fetch_saves_every_file_the_offline_style_asks_for(tmp_path):
    requested = []

    def serve(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        requested.append(url)
        if url.endswith("/planet"):
            return httpx.Response(200, json=TILEJSON)
        if url.endswith("/styles/dark"):
            return httpx.Response(200, json=STYLE)
        if "/planet/v1/" in url:
            return httpx.Response(200, content=_tile("Marol", "मरोळ", other=["マロル"]))
        if "/fonts/" in url:
            return httpx.Response(200, content=b"glyphs " + url.encode())
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(serve))
    out = tmp_path / "basemap"
    got = offline.fetch_basemap(out, base="https://tiles.example.org", client=client, minzoom=12)
    style = json.loads((out / "style.json").read_text())
    box = style["sources"]["openmaptiles"]["bounds"]
    want = [t for z in range(12, 15) for t in offline.tiles_for(box, z)]
    assert sorted(got["tiles"]) == sorted(want)
    for z, x, y in want:
        assert (out / "tiles" / str(z) / str(x) / f"{y}.pbf").read_bytes() == _tile("Marol", "मरोळ", other=["マロル"])
    for font in ["Noto Sans Regular", "Noto Sans Bold"]:
        for r in [0, 9, 32, 33]:
            assert (out / "fonts" / font / f"{r * 256}-{r * 256 + 255}.pbf").exists()
    assert got["glyph_ranges"] == [0, 9, 32, 33]
    assert not any("/ne2/" in u or "/sprites/" in u for u in requested)


# --- snapshot and restore (database) ----------------------------------------------------------------------

def _url(db_url, suffix):
    return make_conninfo(db_url, dbname=conninfo_to_dict(db_url)["dbname"] + suffix)


def _drop(db_url, name):
    with psycopg.connect(make_conninfo(db_url, dbname="postgres"), autocommit=True) as c:
        c.execute(sql.SQL("drop database if exists {} with (force)").format(sql.Identifier(name)))


def _counts(url):
    with psycopg.connect(url) as c:
        tables = [r[0] for r in c.execute("""select tablename from pg_tables where schemaname='public'
                                             and tablename <> 'spatial_ref_sys' order by 1""")]
        return {t: c.execute(sql.SQL("select count(*) from {}").format(sql.Identifier(t))).fetchone()[0] for t in tables}


@needs_pg_tools
def test_snapshot_restores_into_a_fresh_local_database(conn, db_url, tmp_path):
    conn.execute("insert into inspections (site_id, outcome, note, at) values ('A', 'violation', 'dust over the wall', '2026-11-23T08:00Z')")
    conn.execute("insert into api_requests (ip_hash, path) values ('abc', '/api/public/v1/forecast')")
    conn.commit()
    dump = tmp_path / "dusttrace.dump"
    took = offline.snapshot(db_url, dump)
    assert took["bytes"] == dump.stat().st_size > 0
    # The seeded database has no back-test, run or satellite pass: the snapshot says what the demo will miss.
    assert any(m.startswith("K-East: no back-test") and m.endswith("--ward K-East backtest --days 60") for m in took["missing"])
    assert any("satellite candidate" in m and m.endswith("discover") for m in took["missing"])
    assert tarfile.is_tarfile(dump)  # pg_dump's directory format, packed into one file

    target = _url(db_url, "_restored")
    try:
        got = offline.restore(dump, target)
        want = _counts(db_url)
        want["api_requests"] = 0  # hashed client addresses for the public API's rate limit stay behind
        assert _counts(target) == want
        assert got["tables"] == len(want)
        with psycopg.connect(target) as c:
            assert c.execute("select note from inspections").fetchone()[0] == "dust over the wall"
            assert c.execute("select count(*) from sites where st_dwithin(geom, st_makepoint(72.87, 19.11)::geography, 10000)").fetchone()[0] > 0
            assert db.migrate(c) == []  # the snapshot's schema is already up to date
        offline.restore(dump, target)  # a second restore replaces the demo database it made
        assert _counts(target) == want
    finally:
        _drop(db_url, conninfo_to_dict(target)["dbname"])


@needs_pg_tools
def test_restore_never_replaces_a_database_it_did_not_make(db_url, tmp_path):
    other = _url(db_url, "_mine")
    name = conninfo_to_dict(other)["dbname"]
    _drop(db_url, name)
    with psycopg.connect(make_conninfo(db_url, dbname="postgres"), autocommit=True) as c:
        c.execute(sql.SQL("create database {}").format(sql.Identifier(name)))
    try:
        with psycopg.connect(other, autocommit=True) as c:
            c.execute("create table notes (body text)")
            c.execute("insert into notes values ('keep me')")
        with pytest.raises(RuntimeError, match="not made by the demo kit"):
            offline.restore(tmp_path / "any.dump", other)
        with psycopg.connect(other) as c:
            assert c.execute("select body from notes").fetchone()[0] == "keep me"
    finally:
        _drop(db_url, name)


@needs_pg_tools
def test_restore_follows_postgis_in_its_own_schema(db_url, tmp_path):
    # Supabase's dashboard installs extensions into a schema of their own ("extensions"); the snapshot's
    # tables then name extensions.geography, and the laptop's database must match.
    source, target = _url(db_url, "_ext"), _url(db_url, "_ext_restored")
    names = [conninfo_to_dict(u)["dbname"] for u in (source, target)]
    for n in names:
        _drop(db_url, n)
    with psycopg.connect(make_conninfo(db_url, dbname="postgres"), autocommit=True) as c:
        c.execute(sql.SQL("create database {}").format(sql.Identifier(names[0])))
    try:
        with psycopg.connect(source, autocommit=True) as c:
            c.execute("create schema extensions")
            c.execute("create extension postgis schema extensions")
            c.execute(sql.SQL('alter database {} set search_path = "$user", public, extensions').format(sql.Identifier(names[0])))
        with db.connect(source) as c:
            db.migrate(c)
            db.upsert_seed(c, load_seed())
            c.commit()
        offline.snapshot(source, tmp_path / "ext.dump")
        offline.restore(tmp_path / "ext.dump", target)
        with psycopg.connect(target) as c:
            assert c.execute("select extnamespace::regnamespace::text from pg_extension where extname='postgis'").fetchone()[0] == "extensions"
            assert c.execute("select count(*) from sites where st_dwithin(geom, st_makepoint(72.87, 19.11)::geography, 10000)").fetchone()[0] > 0
    finally:
        for n in names:
            _drop(db_url, n)


def _snapshot_bytes(dump):
    """Every byte of every file in the snapshot, decompressed."""
    with tarfile.open(dump) as tar:
        raw = [(m.name, tar.extractfile(m).read()) for m in tar.getmembers() if m.isfile()]
    return b"".join(gzip.decompress(b) if name.endswith(".gz") else b for name, b in raw)


@needs_pg_tools
def test_snapshot_leaves_out_hashed_addresses_and_node_keys(conn, db_url, tmp_path):
    # Every column of hashed client addresses or node keys is blanked, or its table's rows stay behind. A
    # new one fails here until the snapshot learns of it.
    hashed = set(conn.execute("""select table_name, column_name from information_schema.columns
                                 where table_schema = 'public' and column_name like '%%hash%%'""").fetchall())
    assert hashed >= {("citizen_reports", "ip_hash"), ("nodes", "key_hash"), ("api_requests", "ip_hash")}
    for table, column in hashed:
        assert table in offline.SKIP_DATA or column in offline.BLANK.get(table, {}), f"{table}.{column}"

    address = hashlib.sha256(b"report-salt:203.0.113.9").hexdigest()
    report = conn.execute("""insert into citizen_reports (site_id, ward_id, kind, note, ip_hash)
                             values ('A', 'K-East', 'uncovered_debris', 'dust over the wall', %s) returning id""",
                          (address,)).fetchone()[0]
    conn.execute("insert into report_photos (report_id, jpeg, width, height) values (%s, %s, 4, 3)",
                 (report, b"\xff\xd8 a photo \xff\xd9"))
    key = db.add_node(conn, {"id": "node-school-gate", "name": "School gate", "host_kind": "school",
                             "lat": 19.11, "lon": 72.87}, "K-East")
    key_hash = hashlib.sha256(key.encode()).hexdigest()
    conn.execute("insert into api_requests (ip_hash, path) values (%s, '/api/public/v1/forecast')", (address,))
    conn.commit()

    dump = tmp_path / "dusttrace.dump"
    offline.snapshot(db_url, dump)
    data = _snapshot_bytes(dump)
    assert address.encode() not in data and key_hash.encode() not in data
    assert b"dust over the wall" in data and b"a photo".hex().encode() in data  # the rows the demo shows stay

    target = _url(db_url, "_scrubbed")
    try:
        offline.restore(dump, target)
        with psycopg.connect(target) as c:
            assert c.execute("select id, note, ip_hash from citizen_reports").fetchall() == [(report, "dust over the wall", None)]
            assert c.execute("select report_id, width, height from report_photos").fetchall() == [(report, 4, 3)]
            node = c.execute("select name, active, key_hash from nodes where id = 'node-school-gate'").fetchone()
            assert node[:2] == ("School gate", True) and node[2] == offline.BLANK["nodes"]["key_hash"]
            assert c.execute("select count(*) from api_requests").fetchone()[0] == 0
    finally:
        _drop(db_url, conninfo_to_dict(target)["dbname"])


@needs_pg_tools
def test_restore_ignores_the_libpq_environment_and_service_files(conn, db_url, tmp_path, monkeypatch):
    dump = tmp_path / "dusttrace.dump"
    offline.snapshot(db_url, dump)
    services = tmp_path / "pg_service.conf"
    services.write_text("[prod]\nhost=192.0.2.1\nhostaddr=192.0.2.1\nport=5432\ndbname=postgres\n")
    remote = {"PGHOST": "192.0.2.1", "PGHOSTADDR": "192.0.2.1", "PGSERVICE": "prod", "PGSERVICEFILE": str(services),
              "PGCONNECT_TIMEOUT": "2"}  # 192.0.2.1 is TEST-NET-1: reading any of these would time out
    target = _url(db_url, "_env")
    try:
        for k, v in remote.items():
            monkeypatch.setenv(k, v)
        assert offline.restore(dump, target)["tables"] > 30
        assert {k: offline.os.environ[k] for k in remote} == remote  # and the caller's environment is as it was
    finally:
        monkeypatch.undo()
        _drop(db_url, conninfo_to_dict(target)["dbname"])
