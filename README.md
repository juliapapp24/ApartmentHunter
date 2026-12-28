# Apartment Hunter: Brooklyn & Queens

A small app that runs on your Mac. It pulls rental listings from **StreetEasy, Zillow and Redfin**,
merges duplicates, and lets you filter them with real boolean logic (AND / OR / XOR / NOT), which
the sites themselves can't do. For example:

```
((beds == 1 AND has(den, office, "dining room", "junior 4")) OR beds == 2)
AND has(in_unit_laundry, building_laundry)
AND has(dishwasher)
```

That's "1-bedrooms that have a den, office, dining room or are a junior 4, **or** any 2-bedroom,
as long as there's laundry in the unit or building **and** a dishwasher". Your original wording works too:
`((bedroom # == 1 AND has (den, office, dining room) OR (bedroom # == 2) ) AND (has in-unit_laundry OR has in-house_laundry) AND (has dishwasher)`.

## What it does

- **Searches all three sites** for Brooklyn and Queens rentals in your price range, then downloads each
  candidate listing's full description and amenities so keywords like *den* or *dishwasher* can be checked.
- **One card per apartment.** If the same address and unit appears on several sites, you see the listing with
  the **most photos**. If they tie, StreetEasy wins (then Zillow, then Redfin). Links to the other sites stay on the card.
- **Photos and floor plans in the app**: a full gallery for each listing, plus a floor plan tab that collects
  layouts from every site the apartment is listed on.
- **Price slider**, borough and site toggles, sorting, favorites (★) and hiding listings.
- **Commute times by public transit**: enter your work or school address and an arrival time, and every listing
  shows its door-to-door time by subway, bus, train or ferry (e.g. "🚇 38 min · G → A"). You can cap it with a
  slider, sort by it, or use it in queries like `commute <= 40`.
- **Saved filters** you can name and combine, e.g. `(@one_bed_plus OR @two_bed) AND @laundry`.
- **"How it compares to your query"** on every listing shows which conditions matched and the exact sentence that matched.
- Everything stays on your computer. No accounts or passwords are needed, so don't type them anywhere in the app.
  (The one exception is your commute address. See [Commute times](#commute-times).)

## Install and run (Mac)

1. Unzip `apartment-hunter.zip` somewhere permanent, for example your Documents folder.
2. The first time, open **Terminal** (press ⌘-Space, type *Terminal*, press Return). Type `bash ` with a space
   after it, drag **`start.command`** from Finder into the Terminal window, and press Return.
   - Starting it this way gets past macOS's "Apple could not verify…" warning, which appears because the app
     isn't from the App Store. Alternatively, double-click `start.command`, click **Done**, then go to
     **System Settings → Privacy & Security**, scroll down and click **Open Anyway**.
   - Setup takes about a minute. If Python is missing, macOS offers to install the "command line developer
     tools". Click **Install**, wait for it to finish, then run the same command again. If Google Chrome isn't
     installed, a private copy of Chromium is downloaded once.
   - After the first run, you can simply double-click `start.command`.
3. Your browser opens **http://127.0.0.1:8765**. Keep the Terminal window open while you use the app;
   closing it quits the app.
4. Click **↻ Refresh listings**.

On Windows, double-click `start-windows.bat` instead. It needs Python 3.9+ from python.org and uses Chrome or Edge.

## What happens during a refresh

StreetEasy, Zillow and Redfin block automated tools, so the app uses a **real Chrome window** and visits the
sites much like you would. Your listings are only read from those sites, never posted anywhere.

- A Chrome window opens. You can minimize it, but don't close it until the refresh finishes.
- If a site shows a **"press & hold" or "confirm you're human" check**, a yellow banner appears in the app.
  Complete the check in that Chrome window and the refresh continues on its own.
- **Search** takes a minute or two. **Details** (descriptions and amenities) are downloaded one listing at a time,
  spaced a few seconds apart per site, and only for listings that could match your query. The first refresh
  takes a while: about 30 minutes per 1,000 listings. Matches appear as they come in, and details are kept,
  so later refreshes only fetch new listings.
- Until a listing's details are downloaded it shows under **Possible matches**. Opening one downloads it right away.
- In ⚙ Settings you can turn on **automatic refresh** (every few hours while the app is open) and change how
  many listings get details per refresh (default 1000).

## Commute times

1. Under **Commute by transit** in the sidebar, type where you commute to, for example `1 World Trade Center`,
   `350 5th Ave, New York` or `388 Greenwich St, New York, NY 10013`. Coordinates like `40.7130, -74.0132` work too.
2. Pick the time you need to **arrive by** on a weekday (default 9:00 AM) and click **Set**.
3. The first time takes about a minute while the app downloads the official timetables. After that, every card shows
   its commute and the listing page shows the route, step by step, plus a **Check in Google Maps** link that opens
   Google's transit directions from that apartment to your address (free, no account needed; Google opens with
   "leave now", and you can switch to "Arrive by" there).
4. Drag the **Max commute** slider to hide apartments that are too far, choose **Sort by → Shortest commute**,
   or write it into a query: `((beds == 1 AND has(den)) OR beds == 2) AND commute <= 40`.

How it works: the app downloads the published schedules of the **MTA** (subway, buses in Brooklyn, Queens,
Manhattan and the Bronx, plus the LIRR) and **NYC Ferry**. It then works out, on your computer, the
quickest way from every stop to your address on a typical weekday. It may have you arrive up to 20 minutes
early if that makes the trip shorter, and time spent waiting at your destination isn't counted. A listing's
commute is the walk to its best stop plus that trip.

- It's a schedule-based estimate. In spot checks against an independent trip planner, it was within a few
  minutes. It doesn't include delays, weekend or late-night service changes, or Citi Bike.
- Walking is estimated from straight-line distance plus a detour allowance. Up to 4 transfers and about 25
  minutes of walking at each end are considered. Commutes over 100 minutes show as "100+ min".
- Listings without a map location show "commute unknown". The Max commute slider never hides them.
- **Privacy:** to turn your address into map coordinates, the app sends it, and nothing else, to NYC's free
  [GeoSearch](https://geosearch.planninglabs.nyc/) service. Addresses outside NYC go to the
  [US Census geocoder](https://geocoding.geo.census.gov/). Timetables are refreshed every 30 days.

## Query cheat sheet

Click **Syntax help** in the app for the full list.

| You write | Meaning |
|---|---|
| `A AND B`, `A OR B`, `A XOR B`, `NOT A`, `( … )` | combine conditions (`&&`, `\|\|`, `^`, `!` also work) |
| `has(den, office, "dining room")` | mentions **any** of them |
| `has_all(dishwasher, elevator)` / `lacks(doorman)` | mentions all of them / none of them |
| `has dishwasher` | single keyword without parentheses |
| `beds == 1`, `beds >= 2`, `beds != studio` | bedrooms (studio = 0) |
| `price <= 3500`, `price between 2800 and 3600` | rent (the slider sets the overall range) |
| `neighborhood in ("Astoria", "Greenpoint")`, `borough == Queens` | location |
| `neighborhood ~ "heights"` | `~` means "contains" |
| `photos >= 10`, `has_floorplan`, `no_fee`, `days <= 7` | other fields |
| `commute <= 40` | door-to-door minutes by public transit (set your commute address first) |
| `@two_bed` | a saved filter |

Precedence is NOT, then AND, then XOR, then OR, so `beds == 1 AND has(den) OR beds == 2` means
`(beds == 1 AND has(den)) OR beds == 2`. Missing `)` at the end of a query are added for you, with a notice.

**Smart amenity names** understand how listings phrase things. `in_unit_laundry` matches "W/D in unit"
and "washer/dryer in apartment" but not "W/D hookups". `building_laundry` (alias `in_house_laundry`)
matches "laundry room in basement". `dishwasher` ignores "no dishwasher", and `office` ignores
"leasing office". Others include `den`, `dining_room`, `junior_4`, `flex`, `elevator`, `doorman`, `gym`,
`outdoor_space`, `balcony`, `pets`, `parking` and more. Anything else, like `has("sunroom")`, is searched
as a phrase.

## Good to know

- The sites' terms of service restrict automated access. This tool is meant for your own apartment search,
  is deliberately slow and polite, and reads only public listing pages. You don't need to log in to any site.
- Sites change their pages from time to time. If one site starts failing, the refresh log (**Log** button)
  says so and the other sites keep working.
- Your data lives in the `data/` folder next to the app: listings database, browser profile, log and transit
  timetables (about 60 MB, in `data/transit`). Delete that folder to start fresh.
- Optional: `./start.command --port 9000` uses a different port.

## For developers

```
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt pytest
.venv/bin/python -m pytest -q        # unit tests: query language, matching, dedupe, parsers, transit routing
.venv/bin/python -m apthunter        # run the app
```

Code layout: `apthunter/query.py` (query language), `features.py` (amenity and keyword matching),
`dedupe.py` and `address.py` (cross-site merging), `scrapers/` (one module per site plus the browser driver),
`refresh.py` (background refresh), `transit.py` (timetables and the RAPTOR transit router), `geocode.py` and
`commute.py` (commute address and cached travel times), `server.py` and `static/` (web UI).
