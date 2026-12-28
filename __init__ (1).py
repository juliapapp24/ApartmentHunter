from __future__ import annotations

from .redfin import Redfin
from .streeteasy import StreetEasy
from .zillow import Zillow

SCRAPERS = {"streeteasy": StreetEasy(), "zillow": Zillow(), "redfin": Redfin()}
