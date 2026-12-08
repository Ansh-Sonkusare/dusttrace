# Demo script for the judges

About 8 minutes of demo plus questions, on the live site: https://dusttrace-mumbai.vercel.app. For a demo with no internet, use the offline kit in [demo.md](demo.md); its 10-minute script covers the same ground click by click.

Team ARA IGNITE: Ansh, Dhruv, Anuj, Sarang.

## Before you go on stage

- **Laptop:** sign in to the console in the browser you'll present from (any username, the `DUSTTRACE_PASSWORD` from Vercel). Open these tabs in order: Overview, Forecast, Inspect today, Cases, Today's visits, then `/s/A/board`.
- **Phone:** Telegram open on the chat with **@dusttrace_bot**, with today's alerts visible. Mirror it on the projector, or hand it to a judge.
- **Top bar:** read the data-mode pill. "Live" means real station readings; "Filled" means the hours since the last reading (stations post about 5 h late) come from the CAMS model. Say whichever it is.
- **Cases:** check the cards show the "Written by AI" note. If they don't, run the hourly workflow a few times beforehand (each run writes up to 5 notes).
- **Numbers:** read every number off the screen. They change every hour; don't learn them by heart.

## The script

| Time | Screen | Say |
|---|---|---|
| 0:00–0:45 | Title, or **Overview** | "Construction dust is the biggest source of PM10 in Mumbai. The rules exist: every site must have a monitor and must mist, and dusty work must stop when the air is bad. But no ward officer can watch every site every hour. DustTrace tells a ward officer which sites to act on, when, and why, before the spike happens." |
| 0:45–1:45 | **Overview** | "This is K-East right now. It runs every hour on live data: OpenAQ station readings, the weather forecast and real construction sites mapped from OpenStreetMap and satellite images." Read the four tiles: spike risk tomorrow, sites holding work, monitors we don't trust, decisions waiting. |
| 1:45–2:45 | **Forecast** | "We forecast PM10 72 hours ahead with a LightGBM model and give the chance the 24-hour mean goes above 100 µg/m³, India's limit." Open "Replay a past spike day": "A real spike day. This is what the forecast said 24 to 48 hours before, using only the data it had then." |
| 2:45–3:45 | **Overview** map → **Play** | "Each amber plume is where one site's dust goes, hour by hour, from a Gaussian plume model and the wind. When a plume reaches a school, a hospital or homes in a likely-spike hour, that hour becomes an Avoid window for the site. The dashed lines show where each station's air came from, so we can see which sites are upwind." |
| 3:45–4:45 | **Inspect today**, then **Today's visits** | "The officer gets a ranked list of where to go today, each with its top two reasons. Each site's monitor is audited too: a flatlined sensor or one that reads too clean for an active site is caught and flagged." On Today's visits: "On site, the officer logs the outcome in one tap, and the list re-ranks on the next run." |
| 4:45–6:00 | **Cases** | "Every trigger opens a case. Our Dust Response Agent picks actions under ten written rules, D1 to D10, each with who must approve it. It never takes enforcement action on one signal, and a stop-work order is only ever a recommendation." Point to the note at the top of a card: "Claude turns each decision into plain words for the officer: what happened, the likely cause and how sure we are, what's been done, and what needs them. It reads only the case file, and the actions underneath stay the record." |
| 6:00–6:45 | The **phone**: Telegram | "Alerts reach the officer's phone. These came from the run tonight: a spike likely tomorrow morning at sites with no misting arranged. Each carries an action, not just a reading. It's a free Telegram bot today; WhatsApp is the same code with a paid sender." |
| 6:45–7:30 | `/s/A/board`, then a **judge's phone** | "Every site gets a public board with a QR code. A resident scans it, reports dust with a photo, and our photo model labels the photo before an officer checks it." Let a judge scan the QR and send a report. |
| 7:30–8:00 | Close | "Built on sensors and data Mumbai already has, ward by ward: K-East and P-North are running now. Next with the BMC: the real site-monitor feed, relays that switch misting on remotely, and the officers' outcomes to tune the ranking." |

## Say what's real and what isn't

Say it before a judge asks; it builds trust.

- **Real:** the station readings, the weather, the forecast and plumes, the OpenStreetMap and satellite-found sites, the schools and hospitals, and the alerts and Claude notes produced from them.
- **Demo:** sites **A–F** are demo sites at approximate positions, with simulated monitors that have faults we injected on purpose. Their alerts start with "Demo site ·", and the console marks them with a Demo pill.
- **Simulated until the city joins:** the site monitors (BMC's feed isn't public), the misting relays, and site managers accepting plans. "No misting arranged" means no plan was accepted in the app, not that someone checked the site.
- **Homes** are estimates from the census spread over mapped residential land, and labelled so.

## Likely questions

- **How accurate is the forecast?** Show the "Back-test on …" scores on Forecast: they compare the forecast with what the stations later measured.
- **Why trust the AI?** The decisions come from written rules (D1–D10), not from the language model. Claude only words a decision the rules already made, from the case file alone, and the note is labelled as written by AI.
- **What if a site's monitor lies?** The audit compares each monitor with nearby stations and with satellite activity, and flags flatlines and readings that are too clean. A flagged monitor can't clear its site.
- **What does it cost?** It runs today on free tiers: GitHub Actions, Supabase, Vercel, a free Telegram bot. The Claude notes cost a few cents each and are written only when a decision changes. A ward needs no new hardware to start.
- **Why not WhatsApp or SMS?** Both cost money per message. The sending code handles any channel, so WhatsApp is a configuration change once the BMC has a business number.
- **Who acts on it?** Ward officers decide. The agent proposes actions, and enforcement needs an officer's approval, with a stop-work order going to the senior officer.

## If something fails

- **Console says Unauthorized:** reload and enter any username with the Vercel password, or use a private window.
- **A page is slow or down:** switch to the offline kit ([demo.md](demo.md)), or show the screenshots in `docs/screens/`.
- **No new Telegram alert during the demo:** show the ones already in the chat. Each place sends at most one alert of each kind a day, so a repeat won't come.
- **A Cases note is missing:** it's written on the next run after the decision changes. Talk to the actions on the card instead.
