from __future__ import annotations

import os
from pathlib import Path

APP_NAME = "Apartment Hunter"
ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("APTHUNTER_DATA_DIR", str(ROOT / "data")))
DB_PATH = DATA_DIR / "listings.db"
BROWSER_PROFILE_DIR = DATA_DIR / "browser-profile"
DEFAULT_PORT = int(os.environ.get("APTHUNTER_PORT", "8765"))

BOROUGHS = ("Brooklyn", "Queens")
SOURCES = ("streeteasy", "zillow", "redfin")
SOURCE_LABELS = {"streeteasy": "StreetEasy", "zillow": "Zillow", "redfin": "Redfin"}

# When the same apartment is listed on several sites we show the listing with the most
# photos. Ties go to StreetEasy, then Zillow, then Redfin.
SOURCE_PRIORITY = {"streeteasy": 3, "zillow": 2, "redfin": 1}

DEFAULT_QUERY = (
    '((beds == 1 AND has(den, office, "dining room", "junior 4")) OR beds == 2)\n'
    "AND has(in_unit_laundry, building_laundry)\n"
    "AND has(dishwasher)"
)

DEFAULT_FILTERS = {
    "one_bed_plus": 'beds == 1 AND has(den, office, "dining room", "junior 4")',
    "two_bed": "beds == 2",
    "laundry": "has(in_unit_laundry, building_laundry)",
}

DEFAULT_SETTINGS = {
    "price_min": 2000,
    "price_max": 4500,
    "boroughs": list(BOROUGHS),
    "sources": list(SOURCES),
    "query": DEFAULT_QUERY,
    "sort": "newest",
    "include_pending": True,
    "favorites_only": False,
    "show_hidden": False,
    "auto_refresh_hours": 0,
    "max_details_per_run": 1000,
    "show_browser": True,
    "commute_max": 0,  # minutes; 0 = no limit
}

# Seconds between requests to the same site during a refresh (randomized +/- 40%).
SITE_INTERVALS = {"streeteasy": 3.0, "zillow": 3.0, "redfin": 1.5}
