# Offline demo runbook

The PRD's Round 2 promise: DustTrace is "demoable live in 10 minutes without internet" at the finals (15–18 Dec). This page is how: a snapshot of production taken while online, one command that runs the console and the engine on a laptop against it, maps that draw with no network, and the 10-minute script, click by click.

## The kit

| Piece | What it is | Command |
|---|---|---|
| Snapshot | Production's database (public schema) in one compressed file (`pg_dump`'s directory format, packed with tar). No hashed client address or node key hash leaves production: the public API's request log keeps no rows, reports keep no address hash, and each node's key hash is replaced, so restored nodes have no usable key (they can't post readings to the laptop; the demo doesn't need them to). The real-data copy (70 MB in Postgres) gives a 3.1 MB file; production holds more runs, so expect more. | `scripts/offline-demo.sh snapshot`, or the **Offline snapshot** workflow |
| Basemap | OpenFreeMap's dark map for both pilot wards plus about 2 km around them, zoom 8 to 14 (closer zooms reuse 14), with the fonts its labels need: 123 tiles and 7 glyph ranges, 7.9 MB, in `apps/web/public/offline/basemap/`. | part of `snapshot`, or `python -m dusttrace basemap` |
| Start | Restores a snapshot into a fresh local database, builds the console with the offline basemap, serves it on localhost with a demo password, and writes `offline/demo.env` so the engine CLI uses the same database. | `scripts/offline-demo.sh start <snapshot>` |
| Database (optional) | The Postgres + PostGIS server in Docker. The laptop still needs the client tools (`psql`, `pg_isready`, `pg_restore`). | `docker compose -f scripts/offline-demo.compose.yml up -d` |

Snapshots (`offline/`, `*.dump`), the basemap and the photo model (`.cache/`) are gitignored. A snapshot holds residents' reports and photos: keep it on the demo laptop and delete it after the finals.

## The laptop (install while online)

Linux or macOS, with:

- **Postgres with PostGIS**, running, at production's major version or newer (the snapshot command prints production's version; a dump from a newer Postgres can't be restored by older tools).
  - Ubuntu: `sudo apt install postgresql-16 postgresql-16-postgis-3` (other versions from [apt.postgresql.org](https://wiki.postgresql.org/wiki/Apt)). The kit connects as `postgres` (a superuser: it creates the database and the PostGIS extension); give it a password and put it in `DEMO_DATABASE_URL`, e.g. `postgresql://postgres:<password>@localhost:5432/dusttrace_demo`.
  - macOS: [Postgres.app](https://postgresapp.com) (bundles PostGIS and the client tools; add its `bin` to `PATH`).
  - Or Docker for the server: `DEMO_PG_MAJOR=<version> docker compose -f scripts/offline-demo.compose.yml pull`, then `up -d` and `export DEMO_DATABASE_URL=postgresql://postgres@localhost:5433/dusttrace_demo`. The start command still runs `psql`, `pg_isready` and `pg_restore` on the laptop, so install the client tools of that version too (Ubuntu `sudo apt install postgresql-client-<version>`, macOS `brew install libpq` and add its `bin` to `PATH`).
  - The kit reads the database only from `DEMO_DATABASE_URL`: `PGHOST`, `PGPASSWORD`, `PGSERVICE` and the other `PG*` settings are ignored, so a password goes in the URL.
- **Node 22**, then `cd apps/web && npm ci`.
- **Python 3.11+**, then `pip install -e "services/engine[vision]"` (the `vision` extra is the photo model's runtime, for step 5).
- **The photo model**, cached once: `cd services/engine && python -c "from dusttrace import photos; print(photos.fetch())"`. It downloads CLIP ViT-B/32, about 300 MB, into `.cache/clip/` at the repository root (or `DUSTTRACE_MODEL_DIR`) and checks each file's SHA-256; from then on `label-photos` reads the files there and needs no network. (`label-photos` alone loads the model only when a photo waits for a label, so it may not download anything.) Copy `.cache/clip/` along if you move the checkout.
- **openssl**, for a snapshot from the workflow (macOS: if the system `openssl enc` lacks `-pbkdf2`, use Homebrew's `openssl@3`).

The kit needs no network once these are in place: the build, the console, `python -m dusttrace run`, `python -m dusttrace label-photos` and the maps all work offline.

## Before the finals (online)

0. **Check production has what the script shows**, on the live console, for each ward you will demo:
   - Forecast → "Replay a past spike day" shows day pills (step 2). If not: Actions → **Back-test** (Run workflow, set the ward), or `python -m dusttrace --ward K-East backtest --days 60` with `DATABASE_URL` set to production.
   - Overview → Play shows dashed teal back-trajectory lines with a note under the map (step 3). If not: every hourly run since #71 stores them; wait for the next one, or Actions → **Hourly forecast** → Run workflow.
   - Inspect today → "Found from satellite" lists a site off the list (step 5). If not: Actions → **Satellite discovery** → Run workflow, or `python -m dusttrace --ward K-East discover` against production (needs network).
   - The snapshot command checks the same three and prints a "missing for the demo" line, with the command, for each gap (in the workflow's log too). Fill the gap and snapshot again.
1. **Take a snapshot** the evening before your slot. `python -m dusttrace run` needs weather for the hours after the forecast origin, and the snapshot only holds the forecast stored at its last hourly run, about 2 to 3 days ahead (58 h for K-East and 82 h for P-North in the real-data copy), so a snapshot more than a day or two old may not run (see "If something fails").
   - From GitHub: Actions → **Offline snapshot** → Run workflow. It needs two repository secrets: `DATABASE_URL` (already set) and `SNAPSHOT_PASSPHRASE` (set it once; share the passphrase in person, never in the repo or chat). The artifact `dusttrace-snapshot-<run id>` holds `dusttrace-<run id>.dump.enc`, encrypted because anyone signed in to GitHub can download a public repository's artifacts. It is kept 7 days and never made on a schedule.
   - From a laptop: `export DATABASE_URL=<production's session pooler URL>` then `scripts/offline-demo.sh snapshot`. It writes `offline/dusttrace-<UTC time>.dump` and also saves the basemap.
2. **Save the basemap** if you took the snapshot from GitHub: `python -m dusttrace basemap` (from `services/engine`).
3. **Cache the photo model** if you haven't (see the laptop list), then **rehearse with Wi-Fi off.** `scripts/offline-demo.sh start <snapshot>`, open the address it prints, sign in with the password it prints (any user name), and run the whole script below, including the resident report, `python -m dusttrace label-photos`, the officer outcome and `python -m dusttrace run`. Time each step.
4. **Reset**: `scripts/offline-demo.sh start <snapshot>` again restores a clean copy, dropping the rehearsal's outcomes and runs.

## On the day

- **30 min before:** Wi-Fi off. `scripts/offline-demo.sh start <snapshot>` (restore, then a build only if the code changed; `start` with no file serves the restored database again in seconds). Sign in once in the browser; it remembers the password.
- Open a tab per step: Overview, Forecast, Inspect today, Sites, Today's visits, Resident reports. Pick the K-East ward in the top bar.
- Second terminal, ready for steps 5 and 6: `source offline/demo.env && cd services/engine`.
- Note the issue time in the top bar: the data is the snapshot's, and you should say so.

## The 10-minute script

| Time | Step | Page and click | Say |
|---|---|---|---|
| 1 min | The problem in numbers | **Overview**: the stat tiles (spike risk tomorrow, sites holding, untrusted monitors), then **Sites**: trust pills and "No sensor" | Construction is the leading source of PM10. Every site must have a monitor, yet many are offline or untrusted, and many sites have none: read the counts off the screen. |
| 2 min | Replay a real past spike day | **Forecast** → "Replay a past spike day": it opens on the worst day; the pills pick others. "Back-test on …" above it has the scores | A real spike day from CPCB readings against the forecast issued 24 to 48 h before it, with only the data available then: when the measured mean passed 100 µg/m³ and what the forecast said. Then the 72 h chart and the "Chance the 24 h mean goes above 100 µg/m³" panel for the coming days. |
| 2 min | Attribution and the ranked list | **Overview** → map → **Play**: the dashed teal lines are each station's back-trajectory, where its air was over the last 3 h; in an hour likely to spike, a site the line passes gets a white ring (the note under the map says whether the hour counts). Then **Inspect today** | The air reaching each station passed over these sites; when a spike is likely, a site under the line is upwind of that station, and the list says so ("Sits upwind of … for N likely-spike hours") among the two biggest reasons for each visit. The amber plumes show where each site's dust goes next. |
| 1.5 min | Audit catches injected faults | **Sites** → "How well the audit finds faults"; then site **E** (flatline) and site **C** (too clean) → "Site sensor" | Simulated monitors with known faults: a flatlined sensor and one reading too clean for a site Sentinel-2 shows as active. Quote the precision and recall on the Sites page. |
| 1.5 min | Discover | **Inspect today** → "Found from satellite" (precision and recall, then a site with no sensor); then a citizen report: open `/s/A` (Report dust from this site), pick what you see, attach a photo, send. Terminal: `python -m dusttrace label-photos` (seconds), then reload **Resident reports**: "Photo model: …, N% sure" | Sentinel-2 change finds unregistered sites. Residents report from the QR on the site board, and the photo model labels the photo on this laptop: it is a guess until an officer marks it right or wrong (Right / Wrong under it). For a phone: start with `DEMO_HOST=0.0.0.0`, join the phone to the laptop's hotspot and open `http://<laptop IP>:3000/s/A` (location sharing needs https, so skip it there). |
| 1 min | Officer logs an outcome; the list re-ranks | **Today's visits** → the stop for a site 4th to 6th on Inspect today, with another site less than 5 points above it → tap "Violation confirmed" (one tap logs it: "Logged today at …"). Terminal: `python -m dusttrace run`. Then reload **Inspect today** | The outcome counts as a past violation on the next run: the site gains 5 points ("1 confirmed violation in the last 30 days") and passes the sites just above it. Sites with a Dust Score under 40 always lead the list, so a site right below them can't move up; pick one further down at rehearsal. The run takes minutes, not seconds (time it at rehearsal; HANDOFF measured about 95 s for K-East): start it, go on to step 7, come back to Inspect today. |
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
| Today's visits says "Kept on this phone, waiting to send" | The browser thinks it has no network. On the laptop, open the console at `http://localhost:<port>` (with Wi-Fi off the browser says offline, and the officer app sends anyway only to localhost); on a phone, join the laptop's hotspot. It sends by itself once it can. |
| `run` connects to the wrong database | The second terminal hasn't sourced `offline/demo.env`. |
| Forecast has no "Replay a past spike day", the map no teal lines, or Inspect today no "Found from satellite" | The snapshot was taken without them ("missing for the demo" when it was made). Say what the step shows and move on; next time fill the gap before the snapshot (Before the finals, step 0). |
| `label-photos` fails with "No module named 'onnxruntime'" | The `vision` extra isn't installed: `pip install -e "services/engine[vision]"` (online). |
| `label-photos` tries to download the model | It isn't cached in `.cache/clip/` (or `DUSTTRACE_MODEL_DIR` points elsewhere). Offline there is no fix: show the report without its label. Cache it at rehearsal. |
| No Postgres answering | Start it (`sudo systemctl start postgresql`, Postgres.app, or `docker compose -f scripts/offline-demo.compose.yml up -d`). |
| `pg_restore: unsupported version` or `server version mismatch` | The laptop's Postgres tools are older than production: install the version the snapshot command printed (or use the compose file with `DEMO_PG_MAJOR`). Fix this at rehearsal, not on stage. |

## How it stays offline

- Every map takes its style from `apps/web/lib/basemap.ts`: OpenFreeMap online, `NEXT_PUBLIC_DUSTTRACE_BASEMAP` (set only by the start command) offline. A unit test fails if a map names its own tile server. Production builds don't set it, so they are unchanged.
- The offline style asks only for files under `/offline/basemap/` and only inside the wards' box. It has no sprite (MapLibre needs an absolute sprite URL, which a static file can't know), so the few map icons (one-way arrows, town dots) are dropped and their labels kept.
- `restore` only ever writes to a database the URL itself puts on the laptop (localhost or a socket directory; a URL with no host is refused), and replaces only a database an earlier restore made. It and the start command ignore `PGHOST`, `PGHOSTADDR`, `PGSERVICE`, service files and every other `PG*` setting. It applies migrations newer than the snapshot, so a snapshot taken before a feature merged still opens.
- The photo model runs on the laptop's CPU from `.cache/clip/`; it downloads only when a file is missing.
