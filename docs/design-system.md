# DustTrace design system

One look across the console, the deck, the video and anything new: a near-black graphite console with white type, where **dust amber is the only accent** and marks dust or the one thing to look at. Reference images were the Financia and Nexora dark dashboards. No blue anywhere.

Tokens live in code at `apps/web/app/globals.css` (`:root`). Keep that file and this page in sync.

## Colour

| Token | Hex | Use |
|---|---|---|
| `--ink-black` | `#0B0B0C` | Page and video background |
| `--panel` | `#141416` | Cards, windows, stat tiles |
| `--sunk` | `#1A1A1D` | Inputs, tracks, code |
| `--line` | `#25252A` | 1 px borders, chart grid |
| `--line-2` | `#34343A` | Stronger borders, hover |
| `--text` | `#F2F2F2` | Headlines, values, cursor |
| `--text-2` | `#A3A3A8` | Body copy, secondary lines |
| `--text-3` | `#6F6F75` | Meta, table headers |
| `--dust` | `#E0A245` | Dust, focus ring, the single accent |
| `--dust-mark` | `#C27F26` | Amber for chart lines, bands, plume fills |
| `--avoid` | `#EB6E5B` | Avoid status, critical readings only |
| `--caution` | `#E0A245` | Caution status (same hue as dust) |
| `--go` | `#6CC59A` | Go status, improvements, our nodes |
| `--info` | `#86BDB9` | Monitoring stations, BEST buses |

Each status has a dark tint (`--avoid-tint #2E1714`, `--caution-tint #2B2216`, `--go-tint #14261C`) for pill and banner fills.

Rules:
- Status colours are reserved. Never reuse red, amber or green for an ordinary data series.
- Observed data is grey (`#8E8E94`); forecasts are amber. A chart has at most one amber series.
- Backgrounds get one effect only: a faint amber radial glow top-right (9% in the app, 22% in video).
- Card fill is a very soft white glass gradient over `--panel` (4% → 1.2%). No coloured gradients.

## Type

Manrope only (`@fontsource/manrope`, weights 300–700). Numbers use tabular figures (`.tab`).

| Role | App | Video (1920×1080) |
|---|---|---|
| Hero number | 42 px Light 300, −3% tracking | 220 px Light 300, −5% |
| Page title (h1) | 30 px SemiBold 600, −2.5% | 88 px SemiBold 600, −3.5% |
| Panel title (h2) | 17 px SemiBold 600 | – |
| Body | 14 px Regular, 1.45 | – |
| Lede | 15 px, `--text-2` | Kicker 28 px Medium, muted |
| Meta / labels | 12.5 px, `--text-3` | Scene chip 24 px SemiBold |
| Caption | – | 34 px Medium on 80% black plate, ≤42 chars × 2 lines |

Writing rules: sentence case everywhere. No all-caps eyebrows, no labels stacked above headings, no single accented word in a headline. Name things the way an officer or contractor would ("Hold dusty work", not "Exceedance event"). Always write `µg/m³`. Synthetic or demo data is always labelled on screen.

## Shape and layout

- Card radius 18 px, inner items 14 px, small 10 px, pills and buttons fully round.
- Active nav item is a white pill with black text.
- App shell: 220 px left rail (logo, nav, team footer), 50 px top bar (ward, issued time, data-mode pill), content padding 22–24 px, 16 px gaps. Under 760 px the rail becomes a scrolling row, and the top bar wraps and scrolls away with the page.
- Overview grid: main column + 380 px side column; collapses to one column under 1100 px.
- Stat tiles: big light numeral left, two-line description right.
- Focus: 2 px amber outline, 2 px offset.

## Components (in `apps/web`)

| Component | What it shows |
|---|---|
| `TopBar` | Ward name, forecast issue time (IST), data-mode pill: Live (green), Partly synthetic (amber), Synthetic (dust) |
| `DustMap` | MapLibre, OpenFreeMap dark vector basemap (no key; CARTO now needs one), from `lib/basemap.ts` like every map; the offline demo serves an extract of the same style without its few icons (`docs/demo.md`); amber plume polygons, white school and hospital dots with labels, small unlabelled grey `#6F6F75` dots for estimated homes, the ward's real boundary as a dashed grey `#A3A3A8` line, teal stations with their place name in teal, DustTrace Nodes as a teal ring on a dark fill (grey ring once a node has been silent for two hours), site discs coloured by status with the site letter; each station's back-trajectory (the air's last 3 h) as a dashed teal `--info` line, at 35% in hours under the ranking's 40% spike chance, and a 2 px white `--text` ring round each site a line passes (within about 1 km) in a likely-spike hour; Play + hour slider; wind and legend line, and a line saying whether the hour counts toward the ranking |
| `ReplayChart` | Forecast page, one past day measured above 100: grey measured line, amber forecast issued 24–48 h before with its band at 14%, white standard line, a dashed white vertical at the hour the measured 24 h mean passed 100 with a plain label, the measured peak labelled; static SVG |
| `.daypick` | The days to replay: small outlined pills that wrap; the day shown is a white pill with black text, as in the nav. Never amber |
| Satellite score (`/inspect`) | Precision and recall as two stat tiles (light numeral, reason beside it), the reference named under them, and a dust `.banner` when the reference is weak |
| `ForecastChart` | SVG: amber forecast line, 10–90% band at 14% opacity, grey observed line, white line at the 100 standard, "Now" marker, peak label, hover crosshair and tooltip |
| `WindowStrip` | One cell per hour, Go / Caution / Avoid; night hours (22:00–06:00 IST) at 35% |
| `.item` list | 4 px status bar on the left, bold head, muted reason |
| `.banner` | Amber outline on dust tint, for honesty notices (synthetic data) |
| `.pill` | Status or mode chip; tinted fill + coloured border |
| `.meter` | Priority score as segments, one per component; upwind is the one amber segment, the rest are greys, with a key below |
| Dust Score pill (Inspect today) | On a site the Dust Score moved: "Dust Score 31.5: inspect first" in the avoid tone, "Dust Score 86: fewer routine visits" in the go tone |
| `.wards` | Ward switcher in the top bar: a pill-shaped segmented control; the current ward is bold on the panel colour, the other is grey text. Never amber, never a status colour |
| `@media print` | Weekly report and the officer's daily list print on white: rail, top bar, banner and `.no-print` hidden, panels and stops kept whole |
| `.meter.split` | Data check: where the run's station hours came from. Measured is light grey `#C9C9CE`, filled from CAMS is amber `--dust-mark`, synthetic is dark grey `#4A4A50`; key below with percentages |
| Public site page (`/s/[id]`) | No console rail; one 640 px column, phone first. Big light score numeral, band pill (Good go, Fair caution, Poor avoid), grey part bars, demo banner, 44 px report choices. Beside the score (stacked under 560 px): PM10 at the nearest real station as a second light numeral, with the station's name, distance, IST time and a Measured (plain) or Model-filled (dust) pill, and the line that it is not the site's own reading |
| Public map (`/map`) | Same public column at 1100 px, ward switcher (`.wards`), the OpenFreeMap dark basemap with the ward boundary, one 34 px disc per scored site in its band colour with the score in black, a dashed white ring for demo sites; legend dots and a table, lowest score first, below |
| Board view (`/s/[id]/board`) | For a screen at the site gate, sized to the viewport (1920×1080 first): 88 px site name, three glass panels (Dust Score and PM10 numerals at about 210 px Light, the QR code on its own white quiet zone), body text about 26 px; reloads every 5 minutes; stacks into one column under 900 px |
| `ReportForm` (`/s/[id]`, `/report-dust`) | Kind choices, note, a file picker styled as a round button (44 px), and "Share my location" with the accuracy the phone gave. The photo is redrawn at 1280 px on its longest side as a JPEG before upload. Errors show in the dust banner. `/report-dust` uses the public page layout |
| Resident reports (`/resident-reports`) | Console list: photo thumbnail (`.thumb`, 168 × 126 px, 10 px corners, cropped to fill), kind, time in IST, note, place, Verify and Reject buttons. The item bar stays grey: a report waiting for a check is not a status. The photo model's label is a neutral grey `.pill` ("Photo model: …, 86% sure", confidence rounded down) with the label's record from officers' marks beside it in muted text; an optional Right / Wrong choice (`.mark`, native radios in amber) goes in with Verify or Reject. A last panel tabulates marks, right and precision per label, "Not enough marks yet" below 10 marks |
| `TrustPill` | Sensor trust score and band: Trusted (go), Check (caution), Untrusted (avoid); "No sensor" plain |
| Overview alerts | `.item` per alert, node alerts first (measured at a school or hospital now), bar by kind: critical and node (a DustTrace Node above 100 µg/m³ at a school or hospital in its last complete hour) `--avoid`, action `--caution`, receptor `--dust`, sensor `--line-2`. A node alert names a place, not a site, so it is not a link |
| `PhotoReply` (`/cases`) | Under a waiting photo request: the file picker styled as on `ReportForm` (`.reply`), and three plain `.btn`s: "Received: shows a dust problem", "Received: site in order", "Not received". The photo is redrawn at 1280 px in the browser. A received photo shows as a `.thumb` beside what the officer found |
| Case history and file (`/cases`) | Each case lists its states with the time each began (a numbered list in the side column) and links "Case file (JSON)" in the panel meta |
| Case search (`/cases`) | `.search`: a plain GET form under the lede (`?q=`, works without JavaScript, shareable). Pill-shaped `type="search"` input on `--sunk` with a `--line-2` border that turns amber on focus, 40 px tall, then a plain `.btn` "Search". With a query, "N of M open cases · Clear" in small grey; no match gets a muted empty state with examples. Every word must match |
| Case layout (`/cases`) | An "Open cases" `.tbl` first: case number (links to the case, `scroll-margin-top` clears the top bar), site with its Demo pill, triggers as plain-word pills ("Resident report", "Satellite: new bare ground"), state in grey, and an amber "N to decide" pill or a dash. Each case then shows its trigger pills, the AI note in a `--sunk` box with a 3 px amber left edge (label column 120 px, stacked on phones), "Needs your decision (N)" with full action cards, and everything automatic or sent to the site folded into one `<details>` "Already done or sent to the site (N)", one line per action. The side column leads with the likely cause at 16 px |
| Run log (`/runs`) | "Latest run, Mon 21:47 IST" with the data-mode pill and "next run about …" in the meta; a checklist (`.steps`), one row per step: a 9 px dot (green `--go` done, amber `--caution` look at this, grey nothing to do), the step in bold (regular grey when quiet), and what it did in grey. Beside it, what changed: cases (linking to `/cases?q=<id>`), alerts sent to phones, AI notes. Earlier runs are `<details>` rows: time, then only the steps that did something, and a "Look at this" pill when one needs a look |
| Asked of your site (`/plan/<site>`) | First panel on the site manager's plan, only when the site's open case has actions routed to the site: one `.item` per action, amber bar while waiting and a `--line-2` bar once done, the action in bold with "at Mon 18:00" when it has a time, its reason, and a primary "Done" button; once tapped, "You marked this done …" in small grey. On Cases the same action shows a green "Done by site" pill instead of "Sent to site", with the time in its line |
| Fixes per cause (`/cases`) | `.tbl` with one row per fix and a column for all causes, then one per top cause: average change in PM10 with the number of checks in small grey, or "Not enough checks". Never coloured: a change is a number, not a status |
| Officer app (`/officer`) | Phone first. `.sync` line on top: "N waiting to send" in bold, a plain line after it; it turns into the dust banner while offline and sticks to the top of the screen on phones. An outcome the server refuses stays on the phone in a "Not accepted" panel (dust bar, the reason, "Remove from this phone") until the officer removes it. With no signal the page is the copy kept for that ward: names and places only, under a dust banner saying so. `StopMap` (MapLibre, lighter than `DustMap`): white 28 px numbered discs (`.stop-pin`, black numerals) in visiting order, grey once logged today; the start is a small square ring; the route a white line at 55%; the ward boundary dashed as in `DustMap`. With no basemap (no signal) the map falls back to the panel colour and keeps outline, route and numbers. Each stop card repeats its number in a white disc (`.stop-no`), "Take a photo" as a round button (44 px, the file input hidden inside it) with a 96 × 72 px preview, a note, and four outcome buttons in a 2 × 2 grid (52 px, 12 px corners, neutral: an outcome is not a status); one tap logs it |
| Officer's daily list (`/officer/print`) | One `.visit` block per stop: number, name, "(demo site, approximate position)" where it applies, rank, points and position, the top two reasons, open asks, outcome tick boxes (`.box`), a time blank and two ruled lines for the note. Prints to A4 (`@page officer-list`, 12 mm margins) on white |

## Charts

- Amber `#C27F26` for the mark, the band is the same amber at 14%.
- Grid lines `#25252A`, axis text 12 px `#8E8E94`; y ticks every 50 (100 when the max exceeds 300).
- Reference lines (standards) are white at 50% with a plain label, never red.
- Label the peak directly on the chart instead of relying on a legend.
- Times are IST. x labels every 6 h; midnight gets the weekday.

## Motion

- One easing curve: `cubic-bezier(0.2, 0.7, 0.2, 1)`.
- Entrances: 400 ms fade with a 24 px rise. Nothing spins, bounces or swipes.
- Motion only for user actions (Play on the map, hover) in the app. No scroll-triggered effects.

## Video spec (pitch film and teaser)

- 1920×1080, 30 fps, H.264. 4K masters possible (all screens captured at 3840×2160).
- Every frame: amber glow top-right, scene chip top-left at (96, 72), product in a floating window (18 px corners, 1 px border, deep shadow, no fake browser bar), one focus point, caption plate 64 px from bottom.
- Focus: spotlight dims the rest to 58% and draws a 2 px amber ring, eased over 300 ms.
- Taps: 30 px white cursor with an amber ripple.
- Numbers count up over 1.2 s; charts draw left to right over 1.5 s; product shots push in 3–5%.
- Transitions: 0.4 s crossfade inside an act, 0.3 s dip to black between acts, hard cut into the end card.
- Audio: voice around −16 LUFS, music 12 dB under.
- Full storyboard: `docs/video/storyboard.md`. Renderer used for the teaser: `docs/video/tools/anim2.py`.

## Slides

The deck (`docs/pitch/deck-source`) uses the same tokens at 1920×1080: Manrope, ink-black background, amber glow, glass cards, amber chart marks. `deck.json` gives the slide order: 16 pitch slides then 7 backups (A1–A7).
