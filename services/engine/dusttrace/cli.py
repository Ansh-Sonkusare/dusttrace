"""Command line: `dusttrace <command>`.

  init-db   apply SQL migrations
  seed      load the ward, seed stations, demo sites and receptors
  osm       replace demo receptors with real OSM schools and hospitals (needs network)
  osm-sites add construction sites mapped in OSM inside the ward (needs network)
  node-add  provision a DustTrace Node (--id --name --host-kind --lat --lon [--receptor | --site]) and print its key once
  osm-housing  estimated housing exposure: Census 2011 people over OSM residential land (needs network)
  ingest    load weather + readings (--mode auto|live|synthetic, --days N)
  run       train, forecast 72 h (and P(24 h mean > 100) for days 1-3), 48 h of plumes and Safe-Work Windows
  backtest  replay the last N days with only past data visible, and each day measured above 100 against the
            forecast issued 24-48 h before it (--days N; --compare-inputs tries each new input)
  discover  Sentinel-2 change detection: possible unregistered sites, and the run's precision and recall against
            OSM construction areas and officers' verdicts (needs network)
  replay-outage  verify the CAMS fill: hide 4 days before each forecast and score it (--days N)
  verify    data check: how much of the latest run is real; stores data_checks
  replay-rules  the evidence rules (D1, D6-D10) as of a past hour (--as-of), data up to it only; writes nothing
  case-file <id>  one case in the PRD's shape (JSON), with its state history; id as 142 or DT-KE-0142
  label-photos  label every unlabelled resident photo, in every ward, with the photo model (needs the vision extra)
  prune     delete old runs' plumes, exposures and Safe-Work Windows that nothing reads, every ward, so the
            database stays inside the free plan (--detail-days, default 3; --window-days, default 14)
  all       init-db, seed, ingest, run

Offline demo kit (docs/demo.md):
  snapshot  dump DATABASE_URL to one compressed file (--out; default offline/dusttrace-<UTC time>.dump)
  restore   load a snapshot into a fresh database on this machine (FILE --into URL); never DATABASE_URL
  basemap   save the pilot wards' map tiles, fonts and style for the console to serve (needs network)
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import logging
import re
import sys

import pandas as pd

from . import casefile, db, notify, offline, photos, pipeline, retention
from .config import REPO_ROOT, WARDS, load_seed, load_settings


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    p = argparse.ArgumentParser(prog="dusttrace")
    p.add_argument("--ward", choices=sorted(WARDS), help="pilot ward (default: DUSTTRACE_WARD, else K-East)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init-db")
    sub.add_parser("seed")
    sub.add_parser("osm")
    sub.add_parser("osm-sites")
    sub.add_parser("osm-housing")
    na = sub.add_parser("node-add", help="provision a DustTrace Node and print its key (shown once)")
    na.add_argument("--id", required=True, help="node-<slug>, e.g. node-marol-school")
    na.add_argument("--name", required=True)
    na.add_argument("--host-kind", required=True, choices=["school", "hospital", "housing", "site_gate", "other"])
    na.add_argument("--lat", type=float, required=True)
    na.add_argument("--lon", type=float, required=True)
    na.add_argument("--receptor", help="receptor id of the school or society hosting it")
    na.add_argument("--site", help="site id, for a node at that site's gate (host kind site_gate)")
    ing = sub.add_parser("ingest")
    ing.add_argument("--mode", choices=["auto", "live", "synthetic"], default="auto")
    ing.add_argument("--days", type=int, default=420)
    sub.add_parser("run")
    sub.add_parser("discover")
    sub.add_parser("verify")
    sub.add_parser("label-photos")
    sub.add_parser("notify-test", help="send one test alert on each free channel that is set (issue #92)")
    pr = sub.add_parser("prune", help="delete old runs' detail that nothing reads (issue #84)")
    pr.add_argument("--detail-days", type=int, default=3, help="plumes and exposures of runs older than this")
    pr.add_argument("--window-days", type=int, default=14, help="Safe-Work Windows of runs older than this")
    rr = sub.add_parser("replay-rules")
    rr.add_argument("--as-of", required=True, help="UTC hour, e.g. 2026-10-07T14:00Z; nothing after it is visible")
    cf = sub.add_parser("case-file", help="one case in the PRD's shape, as JSON")
    cf.add_argument("case_id", help="142 or DT-KE-0142")
    ro = sub.add_parser("replay-outage")
    ro.add_argument("--days", type=int, default=30)
    bt = sub.add_parser("backtest")
    bt.add_argument("--compare-cams", action="store_true", help="same window with and without the CAMS features (#32)")
    bt.add_argument("--compare-inputs", action="store_true",
                    help="same window with and without the festival calendar and upwind sites (#55); runs follow it")
    bt.add_argument("--days", type=int, default=60)
    al = sub.add_parser("all")
    al.add_argument("--mode", choices=["auto", "live", "synthetic"], default="auto")
    al.add_argument("--days", type=int, default=420)
    sn = sub.add_parser("snapshot", help="dump DATABASE_URL to one compressed file for the offline demo")
    sn.add_argument("--out", help="file to write (default offline/dusttrace-<UTC time>.dump in the repo)")
    rs = sub.add_parser("restore", help="load a snapshot into a fresh database on this machine")
    rs.add_argument("file")
    rs.add_argument("--into", required=True, help="the local database to (re)create, e.g. postgresql://postgres@localhost:5432/dusttrace_demo")
    bm = sub.add_parser("basemap", help="save the pilot wards' basemap for the console to serve offline")
    bm.add_argument("--out", default=str(REPO_ROOT / "apps" / "web" / "public" / "offline" / "basemap"))
    args = p.parse_args(argv)

    settings = load_settings()
    if args.ward:
        settings = dataclasses.replace(settings, ward_id=args.ward)
    if args.cmd == "snapshot":
        stamp = pd.Timestamp.now(tz="UTC").strftime("%Y%m%d-%H%M")
        out = args.out or REPO_ROOT / "offline" / f"dusttrace-{stamp}.dump"
        took = offline.snapshot(settings.database_url, out)
        print(f"snapshot: {took['file']} ({took['bytes'] / 1e6:.1f} MB) from Postgres {took['server_version']}; "
              f"latest runs {json.dumps(took['latest_runs'])}; hashes blanked in {json.dumps(took['rows_blanked'])}")
        for line in took["missing"]:
            print(f"missing for the demo: {line}, then snapshot again (docs/demo.md)")
        return 0
    if args.cmd == "restore":
        got = offline.restore(args.file, args.into)
        print(f"restored {args.file} into {got['database']}: {got['tables']} tables, PostGIS in {got['postgis_schema']}, "
              f"migrations applied {got['migrations_applied'] or 'none'}; latest runs {json.dumps(got['latest_runs'])}")
        return 0
    if args.cmd == "notify-test":
        for line in notify.test_message():
            print("notify:", line)
        return 0
    if args.cmd == "basemap":
        got = offline.fetch_basemap(args.out)
        print(f"basemap: {len(got['tiles'])} tiles and {len(got['glyph_ranges'])} glyph ranges for {', '.join(got['fonts'])} "
              f"({got['bytes'] / 1e6:.1f} MB) in {got['dir']}; box {got['bbox']}")
        return 0
    with db.connect(settings.database_url) as conn:
        if args.cmd in ("init-db", "all"):
            print("migrations:", db.migrate(conn))
        if args.cmd in ("seed", "all"):
            db.upsert_seed(conn, load_seed(settings.ward_id))
            print("seeded ward, stations, sites, receptors")
        if args.cmd == "osm":
            print("receptors from OSM:", pipeline.load_receptors_osm(conn, settings))
        if args.cmd == "node-add":
            if not re.fullmatch(r"node-[a-z0-9-]{1,48}", args.id):
                p.error("--id must look like node-<lowercase-slug>")
            if args.site and args.host_kind != "site_gate":
                p.error("--site is for a node at a site's gate: use --host-kind site_gate")
            key = db.add_node(conn, {"id": args.id, "name": args.name, "host_kind": args.host_kind, "lat": args.lat,
                                     "lon": args.lon, "receptor_id": args.receptor, "site_id": args.site}, settings.ward_id)
            conn.commit()
            print(f"node {args.id} in {settings.ward_id}. Its key (shown once; flash it into the node):\n{key}")
        if args.cmd == "osm-housing":
            h = pipeline.load_housing_osm(conn, settings)
            print(f"housing: {h['receptors']} cells, {h['residential_km2']} km² of homes in the ward, "
                  f"{h['people_per_km2_of_homes']:,} people per km² of homes; estimate in the ward "
                  f"{h['population_in_ward']:,} vs census 2011 {h['census_2011']:,}")
        if args.cmd == "osm-sites":
            print("construction sites from OSM:", pipeline.load_sites_osm(conn, settings))
        if args.cmd in ("ingest", "all"):
            print("ingest:", json.dumps(pipeline.ingest(conn, settings, args.mode, args.days)))
        if args.cmd == "replay-outage":
            print("replay:", json.dumps(pipeline.replay_outage(conn, settings, args.days), indent=2, default=str))
        if args.cmd == "verify":
            chk = pipeline.verify(conn, settings)
            sh = chk["shares"]
            print(f"run {chk['run_id']} ({chk['data_mode']}): last week's station hours "
                  f"{sh['real']:.0%} measured, {sh['filled']:.0%} filled, {sh['synthetic']:.0%} synthetic; "
                  f"weather {chk['weather_live']:.0%} live")
            for p in chk["problems"] or ["Everything in this run is real, live data."]:
                print(" -", p)
        if args.cmd == "prune":
            was = retention.database_size(conn)
            out = retention.prune(conn, pipeline.now_hour(), args.detail_days, args.window_days)
            print("prune:", json.dumps(out), f"database {was} -> {retention.database_size(conn)}")
        if args.cmd == "replay-rules":
            as_of = pd.Timestamp(args.as_of)
            as_of = (as_of.tz_localize("UTC") if as_of.tzinfo is None else as_of.tz_convert("UTC")).floor("h")
            print(json.dumps(pipeline.replay_rules(conn, settings, as_of), indent=2, default=str, ensure_ascii=False))
        if args.cmd == "case-file":
            case_id = casefile.parse_id(args.case_id)
            doc = casefile.export(conn, case_id) if case_id is not None else None
            if doc is None:
                print(f"No case {args.case_id}.", file=sys.stderr)
                return 1
            print(json.dumps(doc, indent=2, ensure_ascii=False))
        if args.cmd == "label-photos":
            print("photos:", json.dumps(photos.label_photos(conn)))
        if args.cmd == "discover":
            print("discover:", json.dumps(pipeline.discover_sites(conn, settings), indent=2, default=str))
        if args.cmd == "backtest":
            if args.compare_cams:
                print("cams feature:", json.dumps(pipeline.compare_cams(conn, settings, args.days), indent=2, default=str))
            elif args.compare_inputs:
                print("inputs:", json.dumps(pipeline.compare_inputs(conn, settings, args.days), indent=2, default=str))
            else:
                print("backtest:", json.dumps(pipeline.backtest(conn, settings, args.days), indent=2, default=str))
        if args.cmd in ("run", "all"):
            print("run:", json.dumps(pipeline.run(conn, settings), indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
