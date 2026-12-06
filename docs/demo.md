# Offline demo runbook

The PRD's Round 2 promise: DustTrace is "demoable live in 10 minutes without internet" at the finals (15–18 Dec). This page is how: a snapshot of production taken while online, one command that runs the console and the engine on a laptop against it, maps that draw with no network, and the 10-minute script, click by click.

## The kit

| Piece | What it is | Command |
|---|---|---|
| Snapshot | Production's database (public schema) in one compressed `pg_dump` file. The public API's rate-limit log stays behind. The real-data copy (70 MB in Postgres) gives a 3.0 MB file; production holds more runs, so expect more. | `scripts/offline-demo.sh snapshot`, or the **Offline snapshot** workflow |
| Basemap | OpenFreeMap's dark map for both pilot wards plus about 2 km around them, zoom 8 to 14 (closer zooms reuse 14), with the fonts its labels need: 123 tiles and 7 glyph ranges, 7.9 MB, in `apps/web/public/offline/basemap/`. | part of `snapshot`, or `python -m dusttrace basemap` |
| Start | Restores a snapshot into a fresh local database, builds the console with the offline basemap, serves it on localhost with a demo password, and writes `offline/demo.env` so the engine CLI uses the same database. | `scripts/offline-demo.sh start <snapshot>` |
| Database (optional) | Postgres + PostGIS in Docker, for a laptop without them. | `docker compose -f scripts/offline-demo.compose.yml up -d` |

Snapshots (`offline/`, `*.dump`) and the basemap are gitignored. A snapshot holds residents' reports and photos: keep it on the demo laptop and delete it after the finals.

## The laptop (install while online)

Linux or macOS, with:

- **Postgres with PostGIS**, running, at production's major version or newer (the snapshot command prints production's version; a dump from a newer Postgres can't be restored by older tools).
  - Ubuntu: `sudo apt install postgresql-16 postgresql-16-postgis-3` (other versions from [apt.postgresql.org](https://wiki.postgresql.org/wiki/Apt)). The kit connects as `postgres` (a superuser: it creates the database and the PostGIS extension); give it a password and put it in `DEMO_DATABASE_URL`, e.g. `postgresql://postgres:<password>@localhost:5432/dusttrace_demo`.
  - macOS: [Postgres.app](https://postgresapp.com) (bundles PostGIS and the client tools; add its `bin` to `PATH`).
  - Or Docker: `DEMO_PG_MAJOR=<version> docker compose -f scripts/offline-demo.compose.yml pull`, then `up -d` and `export DEMO_DATABASE_URL=postgresql://postgres@localhost:5433/dusttrace_demo`.
- **Node 22**, then `cd apps/web && npm ci`.
- **Python 3.11+**, then `pip install -e services/engine`.
- **openssl**, for a snapshot from the workflow (macOS: if the system `openssl enc` lacks `-pbkdf2`, use Homebrew's `openssl@3`).

The kit needs no network once these are in place: the build, the console, `python -m dusttrace run` and the maps all work offline.

## Before the finals (online)

1. **Take a snapshot** the evening before your slot. `python -m dusttrace run` needs weather for the hours after the forecast origin, and the snapshot only holds the forecast stored at its last hourly run, about 2 to 3 days ahead (58 h for K-East and 82 h for P-North in the real-data copy), so a snapshot more than a day or two old may not run (see "If something fails").
   - From GitHub: Actions → **Offline snapshot** → Run workflow. It needs two repository secrets: `DATABASE_URL` (already set) and `SNAPSHOT_PASSPHRASE` (set it once; share the passphrase in person, never in the repo or chat). The artifact `dusttrace-snapshot-<run id>` holds `dusttrace-<run id>.dump.enc`, encrypted because anyone signed in to GitHub can download a public repository's artifacts. It is kept 7 days and never made on a schedule.
   - From a laptop: `export DATABASE_URL=<production's session pooler URL>` then `scripts/offline-demo.sh snapshot`. It writes `offline/dusttrace-<UTC time>.dump` and also saves the basemap.
2. **Save the basemap** if you took the snapshot from GitHub: `python -m dusttrace basemap` (from `services/engine`).
3. **Rehearse with Wi-Fi off.** `scripts/offline-demo.sh start <snapshot>`, open the address it prints, sign in with the password it prints (any user name), and run the whole script below, including the officer outcome and `python -m dusttrace run`. Time each step.
4. **Reset**: `scripts/offline-demo.sh start <snapshot>` again restores a clean copy, dropping the rehearsal's outcomes and runs.

## On the day

- **30 min before:** Wi-Fi off. `scripts/offline-demo.sh start <snapshot>` (restore, then a build only if the code changed; `start` with no file serves the restored database again in seconds). Sign in once in the browser; it remembers the password.
- Open a tab per step: Overview, Forecast, Inspect today, Sites, Today's visits, Resident reports. Pick the K-East ward in the top bar.
- Second terminal, ready for step 6: `source offline/demo.env && cd services/engine`.
- Note the issue time in the top bar: the data is the snapshot's, and you should say so.

## The 10-minute script

| Time | Step | Page and click | Say |
|---|---|---|---|
| 1 min | The problem in numbers | **Overview**: the stat tiles (spike risk tomorrow, sites holding, untrusted monitors), then **Sites**: trust pills and "No sensor" | Construction is the leading source of PM10. Every site must have a monitor, yet many are offline or untrusted, and many sites have none: read the counts off the screen. |
| 2 min | Replay a real past spike day | **Forecast** → "Back-test on …" → "Worst day" | A real spike day from CPCB readings, and the chance of going above 100 µg/m³ the forecast gave it the day before: replayed with only the data available then. Then the 72 h chart and the "Chance the 24 h mean goes above 100 µg/m³" panel for the coming days. |
| 2 min | Attribution and the ranked list | **Overview** → Plume map → **Play** (plumes drift with the forecast wind), then **Inspect today** | The wind carries each site's dust toward the stations; the list ranks sites for a visit and gives the two biggest reasons for each ("Sits upwind of … for N likely-spike hours"). |
| 1.5 min | Audit catches injected faults | **Sites** → "How well the audit finds faults"; then site **E** (flatline) and site **C** (too clean) → "Site sensor" | Simulated monitors with known faults: a flatlined sensor and one reading too clean for a site Sentinel-2 shows as active. Quote the precision and recall on the Sites page. |
| 1.5 min | Discover | **Inspect today** → "Found from satellite" (a site with no sensor); then a citizen report: open `/s/A` (Report dust from this site), attach a photo, send; it lands on **Resident reports** | Sentinel-2 change finds unregistered sites. Residents report from the QR on the site board. For a phone: start with `DEMO_HOST=0.0.0.0`, join the phone to the laptop's hotspot and open `http://<laptop IP>:3000/s/A` (location sharing needs https, so skip it there). |
| 1 min | Officer logs an outcome; the list re-ranks | **Today's visits** → pick a site a few places down → "Violation confirmed" → **Log outcome**. Terminal: `python -m dusttrace run`. Then reload **Inspect today** | The outcome counts as a past violation on the next run, which re-ranks the list. The run takes minutes, not seconds (time it at rehearsal; HANDOFF measured about 95 s for K-East): start it, go on to step 7, come back to Inspect today. |
| 1 min | Cost, pilot plan, scale | Pitch deck (`docs/pitch/DustTrace-Round1-Pitch.pdf`, offline) | Built on sensors Mumbai already has; ward by ward. |

Links that leave the console need the internet and will not open offline: "Directions" and "Satellite view" (Google Maps) and the map's attribution links. Don't click them on stage.

## Demo and synthetic data: say it as the screen says it

- **Demo sites A–F** are approximate positions with simulated monitors (shown with their letter; the public page carries "Demo site for the DustTrace prototype"). Real sites go by their OpenStreetMap or satellite names.
- **Site monitors are simulated** from real station data with injected faults, until BMC shares the feed. The Sites page and each site's "Site sensor" panel say so.
- **The data-mode pill and the amber banner** in the top bar say how much of the run is live, filled from CAMS or synthetic. Read it out if it isn't green.
- **Homes** are estimates (Census 2011 spread over mapped residential land), labelled "estimated".
- **The snapshot is frozen**: the forecast and ranking are as of the issue time in the top bar, not today.

## If something fails on stage

| Symptom | Do this |
|---|---|
| The console stopped or hangs | Ctrl-C, then `scripts/offline-demo.sh start` (no file): serves the restored database again in seconds, keeping the outcomes logged so far. |
| "Something is already serving port 3000" | An earlier start is still running: use that tab, or stop it. `DEMO_PORT=3001` picks another port. |
| Password prompt and you don't know it | `grep PASSWORD offline/demo.env`. |
| The map shows overlays on black, no streets | You zoomed out past zoom 8, where the extract stops: zoom back in. If it is blank at the ward too, the basemap is missing: the start command refuses to run without it, so check `apps/web/public/offline/basemap/style.json` and rebuild with `rm apps/web/.next/OFFLINE_DEMO && scripts/offline-demo.sh start`. |
| `python -m dusttrace run` fails with "Input data must be 2 dimensional and non empty" | The laptop's clock is past the weather forecast the snapshot holds. Say the run takes a couple of minutes and show the ranking from the rehearsal instead; next time take the snapshot closer to the slot. |
| `run` connects to the wrong database | The second terminal hasn't sourced `offline/demo.env`. |
| No Postgres answering | Start it (`sudo systemctl start postgresql`, Postgres.app, or `docker compose -f scripts/offline-demo.compose.yml up -d`). |
| `pg_restore: unsupported version` or `server version mismatch` | The laptop's Postgres tools are older than production: install the version the snapshot command printed (or use the compose file with `DEMO_PG_MAJOR`). Fix this at rehearsal, not on stage. |

## How it stays offline

- Every map takes its style from `apps/web/lib/basemap.ts`: OpenFreeMap online, `NEXT_PUBLIC_DUSTTRACE_BASEMAP` (set only by the start command) offline. A unit test fails if a map names its own tile server. Production builds don't set it, so they are unchanged.
- The offline style asks only for files under `/offline/basemap/` and only inside the wards' box. It has no sprite (MapLibre needs an absolute sprite URL, which a static file can't know), so the few map icons (one-way arrows, town dots) are dropped and their labels kept.
- `restore` only ever writes to a database on the laptop, and replaces only a database an earlier restore made. It applies migrations newer than the snapshot, so a snapshot taken before a feature merged still opens.
