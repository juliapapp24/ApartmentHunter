"""Turn a typed address into map coordinates.

NYC addresses and landmarks go to NYC Planning Labs' GeoSearch (free, no key). An address whose city, state or
ZIP is outside the five boroughs (e.g. "1 Main St, Mineola, NY 11501") goes to the US Census Bureau geocoder
first, because GeoSearch only knows NYC and would match a same-named street here. You can also type coordinates
like "40.7130, -74.0132".
"""
from __future__ import annotations

import json
import re
import urllib.parse
from dataclasses import dataclass
from typing import Callable, List, Optional

from .transit import http_open

GEOSEARCH = "NYC GeoSearch"
CENSUS = "US Census geocoder"


class GeocodeError(Exception):
    pass


@dataclass
class Place:
    label: str
    lat: float
    lng: float
    source: str

    def to_dict(self) -> dict:
        return {"label": self.label, "lat": self.lat, "lng": self.lng, "source": self.source}


_LATLNG = re.compile(r"^\s*\(?\s*(-?\d{1,3}(?:\.\d+)?)\s*[, ]\s*(-?\d{1,3}(?:\.\d+)?)\s*\)?\s*$")
_STREET_TYPE = re.compile(r"\b(?:St|Street|Ave?|Avenue|Blvd|Boulevard|Rd|Road|Pl|Place|Dr|Drive|Ln|Lane|Ct|Court|"
                          r"Pkwy|Parkway|Ter|Terrace|Sq|Square|Plz|Plaza|Hwy|Highway|Broadway|Way)\b\.?", re.I)
_OTHER_STATE = re.compile(r"\b(?:NJ|CT)\b|\bN\.J\.|\b(?:New\s+Jersey|Connecticut)\b")  # "Ct" alone is Court
_OTHER_PLACE = re.compile(
    r"\b(?:Hoboken|Jersey\s+City|Newark|Weehawken|Secaucus|Bayonne|Fort\s+Lee|Union\s+City|Edgewater|Harrison|"
    r"Elizabeth|Paramus|Montclair|Nassau|Suffolk|Westchester(?!\s+Sq)|Yonkers|White\s+Plains|New\s+Rochelle|"
    r"Mineola|Great\s+Neck|Hempstead|Garden\s+City|Long\s+Island(?!\s+City)|Stamford|Greenwich(?!\s+Village))\b",
    re.I)
_NYC_LABEL = re.compile(r"\b(?:New York|Brooklyn|Queens|Bronx|Staten Island|Manhattan)\b.*\bNY\b", re.I)
_ZIP = re.compile(r"\b(\d{5})(?:-\d{4})?\b")


def _nyc_zip(z: str) -> bool:
    n = int(z)
    return 10001 <= n <= 10499 or 11004 <= n <= 11005 or 11101 <= n <= 11499 or 11690 <= n <= 11697


def in_region(lat: float, lng: float) -> bool:
    """Roughly the area the downloaded timetables cover (NYC, Long Island, Westchester)."""
    return 39.5 <= lat <= 42 and -75.5 <= lng <= -72


def _locality(text: str) -> str:
    """The part after the street, e.g. ' New York, NY 10013' in '388 Greenwich St, New York, NY 10013'."""
    if "," in text:
        return text.split(",", 1)[1]
    m = _STREET_TYPE.search(text)
    return text[m.end():] if m else text


def looks_outside_nyc(text: str) -> bool:
    """True when the city, state or ZIP is outside the five boroughs. Street names never count, so
    "15 Nassau St" or "388 Greenwich St" stay in NYC."""
    loc = _locality(text)
    if _OTHER_STATE.search(loc) or _OTHER_PLACE.search(loc):
        return True
    zips = _ZIP.findall(loc)
    return bool(zips) and not any(_nyc_zip(z) for z in zips)


def _get_json(url: str, timeout: float = 20):
    with http_open(url, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def geosearch(text: str) -> Optional[Place]:
    data = _get_json("https://geosearch.planninglabs.nyc/v2/search?" + urllib.parse.urlencode({"text": text, "size": 1}))
    for feat in data.get("features") or []:
        props = feat.get("properties") or {}
        lng, lat = (feat.get("geometry") or {}).get("coordinates") or (None, None)
        if lat is None:
            continue
        label = props.get("label") or text
        return Place(re.sub(r",\s*USA$", "", label), float(lat), float(lng), GEOSEARCH)
    return None


def census(text: str) -> Optional[Place]:
    data = _get_json("https://geocoding.geo.census.gov/geocoder/locations/onelineaddress?" + urllib.parse.urlencode(
        {"address": text, "benchmark": "Public_AR_Current", "format": "json"}))
    for m in (data.get("result") or {}).get("addressMatches") or []:
        c = m.get("coordinates") or {}
        if "x" in c and "y" in c:
            return Place(m.get("matchedAddress") or text, float(c["y"]), float(c["x"]), CENSUS)
    return None


def geocode(text: str, providers: Optional[List[Callable[[str], Optional[Place]]]] = None) -> Place:
    text = (text or "").strip()
    if not text:
        raise GeocodeError("Enter an address.")
    m = _LATLNG.match(text)
    if m:
        lat, lng = float(m.group(1)), float(m.group(2))
        if in_region(lat, lng):
            return Place(f"{lat:.5f}, {lng:.5f}", lat, lng, "coordinates")
        raise GeocodeError("Those coordinates aren't in the New York area.")
    outside = looks_outside_nyc(text)
    if providers is None:
        providers = [census, geosearch] if outside else [geosearch, census]
    errors = []
    for provider in providers:
        try:
            place = provider(text)
        except Exception as e:  # noqa: BLE001 - try the next service
            errors.append(str(e))
            continue
        if place is None or not in_region(place.lat, place.lng):
            continue
        if outside and place.source == GEOSEARCH and _NYC_LABEL.search(place.label):
            continue  # GeoSearch only knows NYC, so it matched a same-named street here instead
        return place
    if errors and len(errors) == len(providers):
        raise GeocodeError("Couldn't reach the address lookup service. Check your internet connection and try again.")
    raise GeocodeError("Couldn't find that address in the New York area. Try the full street address with the "
                       "borough or ZIP code, e.g. \"350 5th Ave, New York, NY 10118\".")
