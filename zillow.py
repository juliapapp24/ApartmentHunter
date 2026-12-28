"""Zillow: search via the site's own search API, details from listing / building pages."""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple

from ..address import normalize_street, split_unit
from ..models import Listing
from .common import (DetailResult, ScrapeError, clean_text, days_ago_iso, epoch_ms_to_date, find_dict, loads,
                     next_data, to_float, to_int, zphoto)

REGIONS = {
    "Brooklyn": {"regionId": 37607, "regionType": 17,
                 "mapBounds": {"west": -74.041878, "east": -73.833552, "south": 40.570842, "north": 40.739135}},
    "Queens": {"regionId": 270915, "regionType": 17,
               "mapBounds": {"west": -73.962632, "east": -73.700272, "south": 40.541722, "north": 40.80071}},
}
SEARCH_URL = "https://www.zillow.com/async-create-search-page-state"
MAX_RESULTS = 800  # Zillow returns at most 20 pages x 41 results per search


def _abs(url: str) -> str:
    return url if url.startswith("http") else "https://www.zillow.com" + url


def _photo_from_key(key: str, caption: str = "") -> Dict[str, str]:
    return {"url": zphoto(key, "full"), "thumb": zphoto(key, "thumb"), "caption": caption}


def _best(sources: List[dict], prefer_width: int) -> str:
    items = [s for s in sources or [] if isinstance(s, dict) and s.get("url")]
    if not items:
        return ""
    items.sort(key=lambda s: s.get("width") or 0)
    for s in items:
        if (s.get("width") or 0) >= prefer_width:
            return s["url"]
    return items[-1]["url"]


def _photo_from_mixed(p: dict) -> Optional[Dict[str, str]]:
    ms = p.get("mixedSources") or {}
    src = ms.get("jpeg") or ms.get("webp") or []
    full = _best(src, 1400) or p.get("url") or ""
    if not full:
        return None
    thumb = _best(src, 384) or full
    return {"url": full, "thumb": thumb, "caption": p.get("caption") or ""}


_FP_RE = re.compile(r"floor\s*plan|floorplan|layout", re.I)


def _price(v: Any) -> Optional[int]:
    return to_int(v)


class Zillow:
    name = "zillow"

    # ------------------------------------------------------------------ search
    def search(self, sess, borough: str, scope, log) -> Tuple[List[Listing], bool]:
        """Returns (listings, complete). Price ranges with too many results are split in half."""
        region = REGIONS[borough]
        found: Dict[str, Listing] = {}
        complete = True
        bands: List[Tuple[Optional[int], Optional[int]]] = [(scope.price_min, scope.price_max)]
        req = 1
        while bands:
            lo, hi = bands.pop(0)
            page = 1
            while True:
                data = self._search_page(sess, region, lo, hi, scope, page, req)
                req += 1
                cat = data.get("cat1") or {}
                sl = cat.get("searchList") or {}
                total = sl.get("totalResultCount") or 0
                pages = sl.get("totalPages") or 1
                if page == 1 and total > MAX_RESULTS:
                    if lo is not None and hi is not None and hi - lo > 100:
                        mid = (lo + hi) // 2
                        bands[0:0] = [(lo, mid), (mid + 1, hi)]
                        log(f"Zillow {borough}: {total} results for ${lo:,}-${hi:,}; splitting the price range")
                        break
                    complete = False  # can't narrow further; Zillow only shows the first 20 pages
                results = (cat.get("searchResults") or {}).get("listResults") or []
                for r in results:
                    l = self._from_result(r, borough)
                    if l is not None:
                        found[l.source_id] = l
                log(f"Zillow {borough}: {len(found)} listings (page {page}/{min(pages, 20)})")
                if not results:
                    if page < min(pages, 20):
                        complete = False
                    break
                if page >= min(pages, 20):
                    break
                page += 1
        return list(found.values()), complete

    def _search_page(self, sess, region: dict, lo, hi, scope, page: int, req: int) -> dict:
        fs: Dict[str, Any] = {
            "isForRent": {"value": True}, "isForSaleByAgent": {"value": False}, "isForSaleByOwner": {"value": False},
            "isNewConstruction": {"value": False}, "isComingSoon": {"value": False}, "isAuction": {"value": False},
            "isForSaleForeclosure": {"value": False}, "isAllHomes": {"value": True},
            "sortSelection": {"value": "days"},
        }
        if lo is not None or hi is not None:
            fs["monthlyPayment"] = {k: v for k, v in (("min", lo), ("max", hi)) if v is not None}
        if scope.beds_min is not None or scope.beds_max is not None:
            fs["beds"] = {k: v for k, v in (("min", scope.beds_min), ("max", scope.beds_max)) if v is not None}
        body = {
            "searchQueryState": {
                "pagination": {"currentPage": page}, "isMapVisible": False, "isListVisible": True,
                "mapBounds": region["mapBounds"],
                "regionSelection": [{"regionId": region["regionId"], "regionType": region["regionType"]}],
                "filterState": fs,
            },
            "wants": {"cat1": ["listResults"], "cat2": ["total"]},
            "requestId": req, "isDebugRequest": False,
        }
        status, text = sess.fetch(self.name, SEARCH_URL, method="PUT", headers={"content-type": "application/json"},
                                  body=json.dumps(body))
        if status >= 400:
            raise ScrapeError(f"Zillow search returned HTTP {status}")
        return loads(text)

    def _from_result(self, r: dict, borough: str) -> Optional[Listing]:
        detail = _abs(r.get("detailUrl") or "")
        keys = [p.get("photoKey") for p in ((r.get("carouselPhotosComposable") or {}).get("photoData") or [])
                if isinstance(p, dict) and p.get("photoKey")]
        photos = [_photo_from_key(k) for k in keys]
        partial = not photos
        if not photos and r.get("imgSrc"):
            photos = [{"url": r["imgSrc"], "thumb": r["imgSrc"], "caption": ""}]
        city = r.get("addressCity") or ""
        hood = city if city and city.lower() not in ("brooklyn", "new york", "queens") else ""
        lat = (r.get("latLong") or {}).get("latitude")
        lng = (r.get("latLong") or {}).get("longitude")
        street, unit = split_unit(r.get("addressStreet") or "")
        flex = " · ".join(x.get("displayString", "") for x in ((r.get("listCardRecommendation") or {})
                                                                 .get("flexFieldRecommendations") or []))
        if r.get("isBuilding") or r.get("units"):
            units = r.get("units") or []
            prices = [p for p in (_price(u.get("price")) for u in units) if p]
            beds = [b for b in (to_float(0 if str(u.get("beds", "")).lower().startswith("studio") else u.get("beds")) for u in units)
                    if b is not None]
            bid = str(r.get("lotId") or re.sub(r"\W+", "-", detail.split("zillow.com")[-1]).strip("-"))
            return Listing(
                source=self.name, source_id="b:" + bid, kind="building", url=detail, street=street,
                borough=borough, neighborhood=hood, zip=r.get("addressZipcode") or "", lat=lat, lng=lng,
                price_min=min(prices) if prices else None, price_max=max(prices) if prices else None,
                beds_min=min(beds) if beds else None, beds_max=max(beds) if beds else None,
                title=r.get("buildingName") or "", description=flex,
                photos=photos, photo_count=len(photos), extra={"building_url": detail},
            )
        zpid = str(r.get("zpid") or "")
        if not zpid.isdigit():
            return None
        info = ((r.get("hdpData") or {}).get("homeInfo") or {})
        if not unit and info.get("unit"):
            unit = re.sub(r"^(?:apt|unit|#)\s*", "", info["unit"], flags=re.I)
        price = to_int(r.get("unformattedPrice")) or to_int(info.get("price"))
        beds = r.get("beds") if r.get("beds") is not None else info.get("bedrooms")
        extra: Dict[str, Any] = {}
        if "/homedetails/" not in detail:
            extra["building_url"] = detail
        if r.get("brokerName"):
            extra["broker"] = r["brokerName"]
        if partial:
            extra["partial_photos"] = True
        return Listing(
            source=self.name, source_id=zpid, url=detail, street=street, unit=unit, borough=borough,
            neighborhood=hood, zip=r.get("addressZipcode") or "", lat=lat, lng=lng, price_min=price, price_max=price,
            beds_min=beds, beds_max=beds, baths=to_float(r.get("baths") if r.get("baths") is not None else info.get("bathrooms")),
            sqft=to_int(r.get("area") or info.get("livingArea")), description=flex, photos=photos,
            photo_count=len(photos), available=(r.get("availabilityDate") or "")[:10],
            listed_at=days_ago_iso(info.get("daysOnZillow")) if info.get("daysOnZillow") is not None else "",
            extra=extra,
        )

    # ------------------------------------------------------------------ details
    def details(self, sess, l: Listing) -> DetailResult:
        url = l.extra.get("building_url") or l.url
        status, html = sess.fetch(self.name, url, kind="html")
        if status in (404, 410):
            return DetailResult(gone=True)
        if status >= 400:
            raise ScrapeError(f"HTTP {status} for {url}")
        nd = next_data(html)
        if not nd:
            raise ScrapeError("no __NEXT_DATA__ on Zillow page (layout may have changed)")
        if "/homedetails/" in url:
            return parse_homedetails(nd, l)
        res = parse_building(nd, l)
        mine = res.listing
        if mine is not None and mine.extra.pop("needs_hdp", False) and "/homedetails/" in mine.url:
            status2, html2 = sess.fetch(self.name, mine.url, kind="html")
            nd2 = next_data(html2) if status2 < 400 else None
            if nd2:
                own = parse_homedetails(nd2, Listing(source=l.source, source_id=l.source_id, url=mine.url,
                                                     street=mine.street, unit=mine.unit, borough=l.borough,
                                                     neighborhood=mine.neighborhood, zip=mine.zip))
                if own.listing is not None:
                    own.listing.amenities = list(dict.fromkeys(own.listing.amenities + mine.amenities))
                    if not own.listing.description:
                        own.listing.description = mine.description
                return own
        return res


def _amenity_strings_from_reso(rf: dict) -> List[str]:
    out: List[str] = []
    for f in rf.get("laundryFeatures") or []:
        out.append(f"Laundry: {f}")
    for key, label in (("appliances", None), ("flooring", "Flooring"), ("cooling", "Cooling"), ("heating", "Heating"),
                       ("parkingFeatures", "Parking"), ("interiorFeatures", None), ("exteriorFeatures", None),
                       ("patioAndPorchFeatures", None), ("communityFeatures", None), ("associationAmenities", None)):
        vals = rf.get(key) or []
        if isinstance(vals, str):
            vals = [v.strip() for v in vals.split(",") if v.strip()]
        for v in vals:
            out.append(f"{label}: {v}" if label else str(v))
    for fact in rf.get("atAGlanceFacts") or []:
        if isinstance(fact, dict) and fact.get("factLabel") and fact.get("factValue"):
            lab = fact["factLabel"]
            if lab.lower() in ("laundry", "pets", "parking", "cooling", "heating"):
                out.append(f"{lab}: {fact['factValue']}")
    for f in rf.get("otherFacts") or []:
        if isinstance(f, dict) and f.get("name") and f.get("value"):
            out.append(f"{f['name']}: {f['value']}")
    return list(dict.fromkeys(a for a in out if a and a.lower() not in ("none",)))


def parse_homedetails(nd: dict, l: Listing) -> DetailResult:
    cp = ((nd.get("props") or {}).get("pageProps") or {}).get("componentProps") or {}
    cache = cp.get("gdpClientCache")
    if isinstance(cache, str):
        try:
            cache = json.loads(cache)
        except ValueError:
            cache = None
    prop = None
    if isinstance(cache, dict):
        for v in cache.values():
            if isinstance(v, dict) and isinstance(v.get("property"), dict):
                prop = v["property"]
                break
    if prop is None:
        prop = find_dict(nd, lambda d: "zpid" in d and "resoFacts" in d)
    if prop is None:
        raise ScrapeError("could not find property data on the Zillow page")
    if (prop.get("homeStatus") or "FOR_RENT") not in ("FOR_RENT",):
        return DetailResult(gone=True)
    out = Listing(source=l.source, source_id=l.source_id, url=l.url, borough=l.borough)
    addr = prop.get("address") or {}
    street, unit = split_unit(addr.get("streetAddress") or prop.get("streetAddress") or l.street)
    out.street, out.unit = street or l.street, unit or l.unit
    out.zip = addr.get("zipcode") or prop.get("zipcode") or l.zip
    hood = addr.get("neighborhood") or ((prop.get("neighborhoodRegion") or {}).get("name") if isinstance(prop.get("neighborhoodRegion"), dict) else "")
    out.neighborhood = hood or l.neighborhood
    out.lat, out.lng = prop.get("latitude") or l.lat, prop.get("longitude") or l.lng
    price = to_int(prop.get("price"))
    out.price_min = out.price_max = price or l.price_min
    out.beds_min = out.beds_max = prop.get("bedrooms") if prop.get("bedrooms") is not None else l.beds_min
    out.baths = to_float(prop.get("bathrooms")) or l.baths
    out.sqft = to_int(prop.get("livingArea")) or l.sqft
    out.description = clean_text(prop.get("description"))
    rf = prop.get("resoFacts") or {}
    out.amenities = _amenity_strings_from_reso(rf)
    photos, plans = [], []
    for p in prop.get("originalPhotos") or prop.get("responsivePhotos") or prop.get("photos") or []:
        ph = _photo_from_mixed(p) if isinstance(p, dict) else None
        if ph is None:
            continue
        (plans if _FP_RE.search(ph.get("caption") or "") else photos).append(ph)
    out.photos = photos or l.photos
    out.floorplans = plans
    out.photo_count = len(out.photos)
    for fact in rf.get("atAGlanceFacts") or []:
        if isinstance(fact, dict) and (fact.get("factLabel") or "").lower() == "date available":
            out.available = fact.get("factValue") or ""
    if prop.get("daysOnZillow") is not None:
        out.listed_at = days_ago_iso(prop["daysOnZillow"])
    out.extra = {"broker": (prop.get("attributionInfo") or {}).get("brokerName")} if isinstance(prop.get("attributionInfo"), dict) else {}
    return DetailResult(listing=out)


def _building_amenities(b: dict) -> List[str]:
    out: List[str] = []
    sa = b.get("structuredAmenities") or {}
    for section in sa.values():
        if isinstance(section, dict):
            for grp in section.get("amenityGroups") or []:
                out += [str(a) for a in grp.get("amenities") or []]
        elif isinstance(section, list):
            out += [str(a) for a in section]
    ad = b.get("amenityDetails") or {}
    out += [str(a) for a in ad.get("unitFeatures") or []]
    out += [f"Pets: {p}" for p in ad.get("pets") or []]
    custom = (ad.get("customAmenities") or {}).get("rawAmenities") if isinstance(ad.get("customAmenities"), dict) else None
    out += [str(a) for a in custom or []]
    out += [str(a) for a in b.get("commonUnitAmenities") or []]
    return list(dict.fromkeys(a for a in out if a))


def _fp_images(photos: List[dict]) -> List[Dict[str, str]]:
    by_key: Dict[str, Dict[str, str]] = {}
    for p in photos or []:
        if not isinstance(p, dict):
            continue
        url = p.get("url") or (_photo_from_mixed(p) or {}).get("url") or ""
        if not url:
            continue
        m = re.search(r"/fp/([0-9a-f]{16,})-", url)
        key = m.group(1) if m else url
        entry = by_key.get(key)
        if entry is None or "-o_a." in url:
            by_key[key] = {"url": url, "thumb": url, "caption": "Floor plan"}
    return list(by_key.values())


def parse_building(nd: dict, l: Listing) -> DetailResult:
    b = find_dict(nd, lambda d: "floorPlans" in d and ("ungroupedUnits" in d or "buildingName" in d))
    if b is None:
        raise ScrapeError("could not find building data on the Zillow page")
    desc = clean_text(b.get("description"))
    amenities = _building_amenities(b)
    bphotos = [ph for ph in (_photo_from_mixed(p) for p in (b.get("photos") or b.get("galleryPhotos") or [])
                             if isinstance(p, dict)) if ph]
    street, _ = split_unit(b.get("streetAddress") or (b.get("address") or {}).get("streetAddress") or l.street)
    zipc = b.get("zipcode") or (b.get("address") or {}).get("zipcode") or l.zip
    hood = (b.get("address") or {}).get("neighborhood") or b.get("neighborhood") or l.neighborhood
    if isinstance(hood, dict):
        hood = hood.get("name") or ""
    name = b.get("buildingName") or l.title
    url = l.extra.get("building_url") or l.url
    units: List[Listing] = []
    for fp in b.get("floorPlans") or []:
        plans = _fp_images(fp.get("photos") or [])
        for u in fp.get("units") or []:
            zpid = str(u.get("zpid") or "")
            if not zpid:
                continue
            uphotos = [ph for ph in (_photo_from_mixed(p) for p in (u.get("photos") or []) if isinstance(p, dict)) if ph]
            uplans = _fp_images(u.get("floorPlanPhotos") or []) or plans
            price = to_int(u.get("price")) or to_int(fp.get("minPrice"))
            beds = u.get("beds") if u.get("beds") is not None else fp.get("beds")
            unit_desc = "\n\n".join(x for x in (clean_text(u.get("description")), clean_text(fp.get("description")), desc) if x)
            photos = [p for p in uphotos if not _FP_RE.search(p.get("caption") or "")] + bphotos
            unit_amen = amenities + [str(a) for a in (u.get("amenityDetails") or []) if isinstance(a, str)]
            unit_amen += [f"Pets: {p}" for p in u.get("allowedPets") or []]
            units.append(Listing(
                source="zillow", source_id=zpid, url=url,
                street=street, unit=re.sub(r"^(?:unit|apt|#)\s*", "", u.get("unitNumber") or "", flags=re.I),
                borough=l.borough, neighborhood=hood or l.neighborhood, zip=zipc, lat=b.get("latitude") or l.lat,
                lng=b.get("longitude") or l.lng, price_min=price, price_max=price, beds_min=beds, beds_max=beds,
                baths=to_float(u.get("baths") if u.get("baths") is not None else fp.get("baths")),
                sqft=to_int(u.get("sqft") or fp.get("sqft")), title=name, description=unit_desc, description_full=True,
                amenities=list(dict.fromkeys(unit_amen)), photos=photos, photo_count=len(photos), floorplans=uplans,
                available=epoch_ms_to_date(u.get("availableFrom") or fp.get("availableFrom")),
                extra={"building_url": url, "floorplan_name": fp.get("name") or ""},
            ))
    for u in b.get("ungroupedUnits") or []:
        zpid = str(u.get("zpid") or "")
        if not zpid or (u.get("listingType") or "FOR_RENT") != "FOR_RENT":
            continue  # big complexes also list off-market units
        ph = (u.get("photo") or {}).get("url")
        price = to_int(u.get("price"))
        unit_no = re.sub(r"^(?:unit|apt|#)\s*", "", u.get("unitNumber") or "", flags=re.I)
        hdp = u.get("hdpUrl") or ""
        # Complexes span several street addresses; the unit's own address is in its link.
        u_street = street
        m = re.match(r"/homedetails/(.+?)-[A-Z]{2}-\d{5}/", hdp)
        if m and unit_no:
            slug = m.group(1)
            cut = slug.lower().find("-" + unit_no.lower() + "-")
            if cut > 0:
                u_street = slug[:cut].replace("-", " ")
        # The complex's pin can be a block away from a unit on another street; that unit's own page has its location.
        here = normalize_street(u_street) == normalize_street(street)
        units.append(Listing(
            source="zillow", source_id=zpid, url=_abs(hdp or url), street=u_street,
            unit=unit_no, borough=l.borough,
            neighborhood=hood or l.neighborhood, zip=zipc, lat=(b.get("latitude") or l.lat) if here else None,
            lng=(b.get("longitude") or l.lng) if here else None, price_min=price, price_max=price,
            beds_min=u.get("beds"), beds_max=u.get("beds"), baths=to_float(u.get("baths")), sqft=to_int(u.get("sqft")),
            title=name, photos=[{"url": ph, "thumb": ph, "caption": ""}] if ph else [], photo_count=1 if ph else 0,
            available=epoch_ms_to_date(u.get("availableFrom")),
            extra={"partial_photos": True},  # the building page only shows one thumbnail per unit
        ))
    if l.kind != "building":
        # A single unit whose link points at its building page: keep just that unit.
        mine = next((u for u in units if u.source_id == l.source_id), None)
        if mine is not None and not mine.description_full:
            # Listed in the building's unit table only; its real description is on its own page.
            mine.extra["needs_hdp"] = True
            mine.description = mine.description or desc
            mine.amenities = mine.amenities or amenities
        if mine is None:
            mine = Listing(source=l.source, source_id=l.source_id, url=url, street=l.street, unit=l.unit,
                           borough=l.borough, neighborhood=hood or l.neighborhood, zip=zipc,
                           price_min=l.price_min, price_max=l.price_max, beds_min=l.beds_min, beds_max=l.beds_max,
                           baths=l.baths, sqft=l.sqft, title=name, description=desc, amenities=amenities,
                           photos=bphotos or l.photos, photo_count=len(bphotos or l.photos))
        mine.description_full = True
        return DetailResult(listing=mine)
    building = Listing(source=l.source, source_id=l.source_id, kind="building", url=url, description=desc)
    return DetailResult(listing=building, units=units)
