"""StreetEasy: GraphQL search (500 results per request) + listing page parsing."""
from __future__ import annotations

import json
import re
from typing import Dict, List, Optional, Tuple

from ..models import Listing
from .common import DetailResult, ScrapeError, clean_text, find_json_after, ld_json, loads, rsc_payload, to_int, zphoto

AREAS = {"Brooklyn": 300, "Queens": 400}
GRAPHQL = "https://api-v6.streeteasy.com/"
HEADERS = {
    "content-type": "application/json",
    "apollographql-client-name": "srp-frontend-service",
    "apollographql-client-version": "1.0.0",
    "app-version": "1.0.0",
}
_NODE = ("id areaName bedroomCount buildingType fullBathroomCount halfBathroomCount geoPoint { latitude longitude } "
         "price netEffectivePrice noFee street unit displayUnit zipCode urlPath availableAt livingAreaSize furnished "
         "photos { key } leadMedia { photo { key } } sourceGroupLabel status")
SEARCH_QUERY = ("query GetListingRental($input: SearchRentalsInput!) { searchRentals(input: $input) { totalCount edges { "
                "... on OrganicRentalEdge { node { %s } } ... on FeaturedRentalEdge { node { %s } } } } }" % (_NODE, _NODE))

# StreetEasy amenity codes -> (display text, canonical feature tag)
CODES: Dict[str, Tuple[str, Optional[str]]] = {
    "DISHWASHER": ("Dishwasher", "dishwasher"),
    "WASHER_DRYER": ("Washer/dryer in unit", "in_unit_laundry"),
    "LAUNDRY": ("Laundry in building", "building_laundry"),
    "ELEVATOR": ("Elevator", "elevator"),
    "DOORMAN": ("Doorman", "doorman"),
    "FULL_TIME_DOORMAN": ("Full-time doorman", "doorman"),
    "PART_TIME_DOORMAN": ("Part-time doorman", "doorman"),
    "VIRTUAL_DOORMAN": ("Virtual doorman", None),
    "CONCIERGE": ("Concierge", "doorman"),
    "GYM": ("Gym", "gym"),
    "POOL": ("Pool", "pool"),
    "PRIVATE_OUTDOOR_SPACE": ("Private outdoor space", "private_outdoor_space"),
    "SHARED_OUTDOOR_SPACE": ("Shared outdoor space", "outdoor_space"),
    "BALCONY": ("Balcony", "balcony"),
    "TERRACE": ("Terrace", "terrace"),
    "PATIO": ("Patio", "patio"),
    "GARDEN": ("Garden", "backyard"),
    "BACKYARD": ("Backyard", "backyard"),
    "ROOF_DECK": ("Roof deck", "roof_deck"),
    "ROOFDECK": ("Roof deck", "roof_deck"),
    "FIREPLACE": ("Fireplace", "fireplace"),
    "CENTRAL_AC": ("Central A/C", "central_air"),
    "FURNISHED": ("Furnished", "furnished"),
    "PETS": ("Pets allowed", "pets"),
    "PETS_ALLOWED": ("Pets allowed", "pets"),
    "CATS": ("Cats allowed", "cats"),
    "DOGS": ("Dogs allowed", "dogs"),
    "PARKING": ("Parking", "parking"),
    "GARAGE": ("Garage parking", "parking"),
    "STORAGE": ("Storage", "storage"),
    "STORAGE_SPACE": ("Storage", "storage"),
    "BIKE_ROOM": ("Bike room", "bike_room"),
    "LIVE_IN_SUPER": ("Live-in super", "live_in_super"),
    "VIEW": ("View", "views"),
}
_TYPE_LISTS = {
    "doormanTypes": ("Doorman", "doorman"),
    "parkingTypes": ("Parking", "parking"),
    "sharedOutdoorSpaceTypes": ("Shared outdoor space", "outdoor_space"),
    "storageSpaceTypes": ("Storage", "storage"),
    "privateOutdoorSpaceTypes": ("Private outdoor space", "private_outdoor_space"),
    "fireplaceTypes": ("Fireplace", "fireplace"),
    "views": ("View", "views"),
}


def _nice(code: str) -> str:
    return code.replace("_", " ").strip().capitalize()


def _photo(key: str, caption: str = "") -> Dict[str, str]:
    return {"url": zphoto(key, "se_full"), "thumb": zphoto(key, "se_thumb"), "caption": caption}


class StreetEasy:
    name = "streeteasy"
    CAP = 1000  # the search API stops returning results after 1,000 per query

    # ------------------------------------------------------------------ search
    def _query(self, sess, borough: str, scope, lo: Optional[int], hi: Optional[int], page: int) -> dict:
        filters: dict = {"rentalStatus": "ACTIVE", "areas": [AREAS[borough]],
                         "price": {"lowerBound": lo or 0, "upperBound": hi if hi is not None else 100000}}
        if scope.beds_min is not None or scope.beds_max is not None:
            filters["bedrooms"] = {"lowerBound": scope.beds_min or 0,
                                   "upperBound": scope.beds_max if scope.beds_max is not None else 20}
        body = {"query": SEARCH_QUERY, "variables": {"input": {
            "filters": filters, "page": page, "perPage": 500,
            "sorting": {"attribute": "LISTED_AT", "direction": "DESCENDING"}, "adStrategy": "NONE"}}}
        status, text = sess.fetch(self.name, GRAPHQL, method="POST", headers=HEADERS, body=json.dumps(body))
        data = loads(text)
        errors = data.get("errors") or []
        sr = (data.get("data") or {}).get("searchRentals") if isinstance(data, dict) else None
        if not isinstance(sr, dict):
            msgs = "; ".join(str(e.get("message", "?")) for e in errors[:3]) or f"HTTP {status}, no results object"
            raise ScrapeError("StreetEasy search failed: " + msgs)
        if errors:
            sr["_partial"] = True  # some data came back with errors: use it, but don't treat the search as complete
        return sr

    def search(self, sess, borough: str, scope, log) -> Tuple[List[Listing], bool]:
        """Returns (listings, complete). Price ranges with more than CAP results are split in half."""
        found: Dict[str, Listing] = {}
        complete = True
        bands: List[Tuple[Optional[int], Optional[int]]] = [(scope.price_min or 0, scope.price_max or 100000)]
        while bands:
            lo, hi = bands.pop(0)
            band: Dict[str, Listing] = {}
            total = 0
            split = False
            for page in (1, 2):
                sr = self._query(sess, borough, scope, lo, hi, page)
                if sr.get("_partial"):
                    complete = False
                total = sr.get("totalCount") or 0
                if page == 1 and total > self.CAP and hi - lo > 50:
                    mid = (lo + hi) // 2
                    bands[0:0] = [(lo, mid), (mid + 1, hi)]
                    log(f"StreetEasy {borough}: {total} results for ${lo:,}-${hi:,}; splitting the price range")
                    split = True
                    break
                edges = sr.get("edges") or []
                before = len(band)
                for e in edges:
                    node = (e or {}).get("node")
                    if node and node.get("id"):
                        l = self._from_node(node, borough)
                        band[l.source_id] = l
                if not edges or len(band) >= total or len(band) == before:
                    break
            if split:
                continue
            found.update(band)
            if len(band) < total:
                complete = False
            log(f"StreetEasy {borough}: {len(found)} listings so far")
        return list(found.values()), complete

    def _from_node(self, n: dict, borough: str) -> Listing:
        keys = [p["key"] for p in (n.get("photos") or []) if p and p.get("key")]
        lead = ((n.get("leadMedia") or {}).get("photo") or {}).get("key")
        if lead and lead not in keys:
            keys.insert(0, lead)
        price = to_int(n.get("price"))
        beds = n.get("bedroomCount")
        baths = (n.get("fullBathroomCount") or 0) + 0.5 * (n.get("halfBathroomCount") or 0)
        geo = n.get("geoPoint") or {}
        unit = (n.get("unit") or n.get("displayUnit") or "").lstrip("#").strip()
        return Listing(
            source=self.name, source_id=str(n["id"]), url="https://streeteasy.com" + (n.get("urlPath") or ""),
            street=n.get("street") or "", unit=unit, borough=borough, neighborhood=n.get("areaName") or "",
            zip=n.get("zipCode") or "", lat=geo.get("latitude"), lng=geo.get("longitude"),
            price_min=price, price_max=price, beds_min=beds, beds_max=beds, baths=baths or None,
            sqft=to_int(n.get("livingAreaSize")) or None, photos=[_photo(k) for k in keys], photo_count=len(keys),
            available=n.get("availableAt") or "", no_fee=n.get("noFee"), furnished=n.get("furnished"),
            tags=["no_fee"] if n.get("noFee") else [],
            extra={k: v for k, v in (("broker", n.get("sourceGroupLabel")), ("building_type", n.get("buildingType")),
                                     ("net_effective", n.get("netEffectivePrice") or None)) if v},
        )

    # ------------------------------------------------------------------ details
    def details(self, sess, l: Listing) -> DetailResult:
        status, html = sess.fetch(self.name, l.url, kind="html")
        if status in (404, 410):
            return DetailResult(gone=True)
        if status >= 400:
            raise ScrapeError(f"HTTP {status} for {l.url}")
        return parse_detail(html, l)


def parse_detail(html: str, l: Listing) -> DetailResult:
    rsc = rsc_payload(html)
    listing_obj = None
    for pattern in (r'"listing"\s*:\s*\{\s*"id"\s*:\s*"%s"' % re.escape(l.source_id), r'"listing"\s*:\s*\{\s*"id"\s*:'):
        m = re.search(pattern, rsc)
        if m:
            listing_obj = find_json_after(rsc, '"listing"', m.start())
            if listing_obj:
                break
    description = ""
    ld_amenities: List[str] = []
    for block in ld_json(html):
        for node in (block.get("@graph") if isinstance(block, dict) and "@graph" in block else [block]):
            if not isinstance(node, dict):
                continue
            about = node.get("about") if isinstance(node.get("about"), dict) else None
            if about and about.get("description") and not description:
                description = about["description"]
            main = node.get("mainEntity") if isinstance(node.get("mainEntity"), dict) else None
            for af in (main or {}).get("amenityFeature") or []:
                if isinstance(af, dict) and af.get("value") and af.get("name"):
                    ld_amenities.append(str(af["name"]).upper())
    if listing_obj is None and not description:
        if "Access to this page has been denied" in html:
            raise ScrapeError("blocked")
        raise ScrapeError("could not find listing data on the StreetEasy page (layout may have changed)")

    out = Listing(source=l.source, source_id=l.source_id, url=l.url, street=l.street, unit=l.unit, borough=l.borough,
                  neighborhood=l.neighborhood, zip=l.zip)
    lo = listing_obj or {}
    status = (lo.get("status") or "").upper()
    if status and status not in ("ACTIVE", "OPEN"):
        return DetailResult(gone=True)
    if not description and isinstance(lo.get("description"), str) and not lo["description"].startswith("$"):
        description = lo["description"]
    out.description = clean_text(description)
    pd = lo.get("propertyDetails") or {}
    addr = pd.get("address") or {}
    out.street = addr.get("street") or l.street
    out.unit = (addr.get("displayUnit") or l.unit or "").lstrip("#").strip()
    out.zip = addr.get("zipCode") or l.zip
    beds = pd.get("bedroomCount")
    if beds is not None:
        out.beds_min = out.beds_max = beds
    fb, hb = pd.get("fullBathroomCount"), pd.get("halfBathroomCount")
    if fb is not None:
        out.baths = fb + 0.5 * (hb or 0)
    out.sqft = to_int(pd.get("livingAreaSize")) or l.sqft
    price = to_int((lo.get("pricing") or {}).get("price"))
    if price:
        out.price_min = out.price_max = price
    out.available = lo.get("availableAt") or l.available
    out.listed_at = lo.get("onMarketAt") or lo.get("createdAt") or ""
    if pd.get("roomCount"):
        out.extra["rooms"] = pd["roomCount"]

    codes: List[str] = []
    for group in ("amenities", "features"):
        g = pd.get(group) or {}
        codes += [str(c).upper() for c in g.get("list") or []]
    codes += ld_amenities
    amenities: List[str] = []
    tags = set(l.tags)
    for c in dict.fromkeys(codes):
        text, tag = CODES.get(c, (_nice(c), None))
        if text not in amenities:
            amenities.append(text)
        if tag:
            tags.add(tag)
    for group in ("amenities", "features"):
        g = pd.get(group) or {}
        for key, (label, tag) in _TYPE_LISTS.items():
            for t in g.get(key) or []:
                amenities.append(f"{label}: {_nice(str(t))}")
                tags.add(tag)
                if key == "privateOutdoorSpaceTypes":
                    sub = CODES.get(str(t).upper())
                    if sub and sub[1]:
                        tags.add(sub[1])
    out.amenities = list(dict.fromkeys(amenities))
    out.tags = sorted(tags)

    media = lo.get("media") or {}
    photo_keys = [p.get("key") for p in media.get("photos") or [] if isinstance(p, dict) and p.get("key")]
    fp_keys = [p.get("key") for p in media.get("floorPlans") or [] if isinstance(p, dict) and p.get("key")]
    labels = {}
    gallery = lo.get("signatureMediaGallery") or {}
    for fm in gallery.get("featuredMedia") or []:
        if isinstance(fm, dict) and fm.get("key"):
            labels[fm["key"]] = fm.get("displayLabel") or ""
    photos, plans = [], []
    for k in photo_keys:
        lab = labels.get(k, "")
        if re.search(r"floor\s*plan|layout", lab, re.I):
            fp_keys.append(k)
        else:
            photos.append(_photo(k, lab))
    for k in dict.fromkeys(fp_keys):
        plans.append(_photo(k, "Floor plan"))
    out.photos = photos or l.photos
    out.floorplans = plans
    out.photo_count = len(out.photos)
    out.no_fee = l.no_fee
    out.furnished = l.furnished
    return DetailResult(listing=out)
