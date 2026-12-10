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
- **Saved filters** you can name and combine, e.g. `(@one_bed_plus OR @two_bed) AND @laundry`.
- **"How it compares to your query"** on every listing shows which conditions matched and the exact sentence that matched.
- Everything stays on your computer. No accounts or passwords are needed, so don't type them anywhere in the app.

## Install and run (Mac)

1. Unzip `apartment-hunter.zip` somewhere permanent, for example your Documents folder.
2. Double-click **`start.command`**.
   - macOS may say it can't verify the developer. If so, right-click `start.command`, choose **Open**, then
     click **Open** again. Or open Terminal and run `bash ~/Documents/apartment-hunter/start.command`.
   - The first run sets up a private Python environment, which takes about a minute. If Python 3.9+ is missing,
     the window tells you how to install it. If Google Chrome isn't installed, it downloads a private Chromium once.
3. Your browser opens **http://127.0.0.1:8765**. Keep the Terminal window open while you use the app;
   closing it quits the app.
4. Click **↻ Refresh listings**.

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
- Your data lives in the `data/` folder next to the app: listings database, browser profile and log.
  Delete that folder to start fresh.
- Optional: `./start.command --port 9000` uses a different port.

## For developers

```
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt pytest
.venv/bin/python -m pytest -q        # unit tests for the query language, matching, dedupe and parsers
.venv/bin/python -m apthunter        # run the app
```

Code layout: `apthunter/query.py` (query language), `features.py` (amenity and keyword matching),
`dedupe.py` and `address.py` (cross-site merging), `scrapers/` (one module per site plus the browser driver),
`refresh.py` (background refresh), `server.py` and `static/` (web UI).
