"""Redfin: rental search API + small per-rental JSON endpoints."""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode

from ..address import split_unit
from ..models import Listing
from .common import DetailResult, ScrapeError, clean_text, to_float, to_int

COUNTIES = {"Brooklyn": 1968, "Queens": 1985}
BASE = "https://www.redfin.com"
CDN = "https://ssl.cdn-redfin.com/photo/rent"
PER_PAGE = 350


def _positions(ranges: List[dict]) -> List[tuple]:
    out = []
    for r in ranges or []:
        try:
            for pos in range(int(r["startPos"]), int(r["endPos"]) + 1):
                out.append((pos, str(r.get("version", "1"))))
        except (KeyError, TypeError, ValueError):
            continue
    return out


def _photos(rental_id: str, ranges: List[dict], unit_type: Optional[str] = None) -> List[Dict[str, str]]:
    out = []
    for pos, ver in _positions(ranges):
        if unit_type:
            big = f"{CDN}/{rental_id}/bigphoto/ut/{unit_type}/{pos}_{ver}.jpg"
            out.append({"url": big, "thumb": big, "caption": ""})
        else:
            out.append({"url": f"{CDN}/{rental_id}/bigphoto/{pos}_{ver}.jpg",
                        "thumb": f"{CDN}/{rental_id}/mbphoto/genMid.{pos}_{ver}.jpg", "caption": ""})
    return out


class Redfin:
    name = "redfin"

    # ------------------------------------------------------------------ search
    def search(self, sess, borough: str, scope, log) -> Tuple[List[Listing], bool]:
        """Returns (listings, complete)."""
        found: Dict[str, Listing] = {}
        total = 0
        for page in range(1, 11):
            params: Dict[str, Any] = dict(
                al=1, isRentals="true", market="newyork", num_homes=PER_PAGE, ord="redfin-recommended-asc",
                page_number=page, region_id=COUNTIES[borough], region_type=5, sf="1,2,3,5,6,7",
                start=(page - 1) * PER_PAGE, status=9, uipt="1,2,3,4", use_map="false", v=8)
            if scope.price_min:
                params["min_price"] = scope.price_min
            if scope.price_max:
                params["max_price"] = scope.price_max
            if scope.beds_min:
                params["num_beds"] = scope.beds_min
            if scope.beds_max is not None:
                params["max_num_beds"] = scope.beds_max
            data = sess.fetch_json(self.name, f"{BASE}/stingray/api/v1/search/rentals?{urlencode(params)}")
            if not isinstance(data, dict):
                raise ScrapeError("Redfin search returned no data")
            homes = data.get("homes") or []
            before = len(found)
            for h in homes:
                l = self._from_home(h, borough)
                if l is not None:
                    found[l.source_id] = l
            total = data.get("numMatchedHomes") or 0
            log(f"Redfin {borough}: {len(found)}/{total}")
            if not homes or len(found) == before or len(found) >= total:
                break
        return list(found.values()), len(found) >= total

    def _from_home(self, h: dict, borough: str) -> Optional[Listing]:
        hd = h.get("homeData") or {}
        rx = h.get("rentalExtension") or {}
        rid = rx.get("rentalId")
        if not rid:
            return None
        addr = hd.get("addressInfo") or {}
        street, unit = split_unit(addr.get("formattedStreetLine") or "")
        city = addr.get("city") or ""
        hood = city if city and city.lower() not in ("brooklyn", "new york", "queens") else ""
        c = ((addr.get("centroid") or {}).get("centroid") or {})
        pr = rx.get("rentPriceRange") or {}
        br = rx.get("bedRange") or {}
        ba = rx.get("bathRange") or {}
        sq = rx.get("sqftRange") or {}
        photos = _photos(rid, (hd.get("photosInfo") or {}).get("photoRanges") or [])
        n_units = rx.get("numAvailableUnits") or 1
        is_building = n_units > 1 or (br.get("min") is not None and br.get("min") != br.get("max"))
        return Listing(
            source=self.name, source_id=rid, kind="building" if is_building else "unit",
            url=BASE + (hd.get("url") or ""), street=street, unit=unit, borough=borough, neighborhood=hood,
            zip=addr.get("zip") or "", lat=c.get("latitude"), lng=c.get("longitude"),
            price_min=to_int(pr.get("min")), price_max=to_int(pr.get("max")),
            beds_min=to_float(br.get("min")), beds_max=to_float(br.get("max")),
            baths=to_float(ba.get("min")), sqft=to_int(sq.get("min")) or None,
            title=rx.get("propertyName") or "", description=clean_text(rx.get("description")),
            photos=photos, photo_count=len(photos),
            extra={k: v for k, v in (("rental_id", rid), ("property_id", hd.get("propertyId")),
                                     ("feed", rx.get("feedSource")), ("units_available", n_units)) if v},
        )

    # ------------------------------------------------------------------ details
    def details(self, sess, l: Listing) -> DetailResult:
        rid = l.extra.get("rental_id") or l.source_id
        api = f"{BASE}/stingray/api/v1/rentals/{rid}"
        about = sess.fetch_json(self.name, f"{api}/about?")
        if about is None:
            return DetailResult(gone=True)
        amen = sess.fetch_json(self.name, f"{api}/amenities?") or {}
        plans = sess.fetch_json(self.name, f"{api}/floorPlans?showPriceDrop=true&showPriceDropAmount=true") or {}
        try:
            fees = sess.fetch_json(self.name, f"{api}/feesAndPolicies?") or {}
        except ScrapeError:
            fees = {}
        return parse_details(l, rid, about, amen, plans, fees)


def parse_details(l: Listing, rid: str, about: dict, amen: dict, plans: dict, fees: dict) -> DetailResult:
    desc = clean_text((about or {}).get("description")) or l.description
    amenities: List[str] = []
    for key in ("unitAmenities", "standardizedAmenities", "otherAmenities", "buildingAmenities", "communityAmenities"):
        amenities += [str(a) for a in (amen or {}).get(key) or []]
    for p in (fees or {}).get("petPolicies") or []:
        name = str(p.get("policyName") or "").replace("_", " ")
        if name:
            amenities.append(f"Pets: {name}")
    amenities = list(dict.fromkeys(amenities))

    unit_types: List[dict] = []
    for sec in (plans or {}).get("unitTypesByBedroom") or []:
        if (sec.get("bedroomTitle") or "").lower() == "all":
            unit_types = sec.get("availableUnitTypes") or []
            break
    if not unit_types:
        seen = set()
        for sec in (plans or {}).get("unitTypesByBedroom") or []:
            for ut in sec.get("availableUnitTypes") or []:
                if ut.get("unitTypeId") not in seen:
                    seen.add(ut.get("unitTypeId"))
                    unit_types.append(ut)

    def fp_images(ut: dict) -> List[Dict[str, str]]:
        img = ut.get("availableFloorPlanImage")
        if not img or not ut.get("unitTypeId"):
            return []
        out = _photos(rid, [img], ut["unitTypeId"])
        for o in out:
            o["caption"] = "Floor plan"
        return out

    if l.kind != "building":
        out = Listing(source=l.source, source_id=l.source_id, url=l.url, street=l.street, unit=l.unit,
                      borough=l.borough, neighborhood=l.neighborhood, zip=l.zip, title=l.title, description=desc,
                      amenities=amenities, photos=l.photos, photo_count=len(l.photos))
        if unit_types:
            ut = unit_types[0]
            out.floorplans = fp_images(ut)
            out.sqft = to_int(ut.get("sqftMin")) or l.sqft
            if ut.get("bedrooms") is not None:
                out.beds_min = out.beds_max = ut["bedrooms"]
            if ut.get("fullBaths") is not None:
                out.baths = (ut.get("fullBaths") or 0) + 0.5 * (ut.get("halfBaths") or 0)
            units = ut.get("units") or []
            if len(units) == 1 and units[0].get("specificAmenities"):
                out.amenities = list(dict.fromkeys(amenities + [str(a) for a in units[0]["specificAmenities"]]))
            if len(units) == 1 and units[0].get("name") and not out.unit:
                out.unit = str(units[0]["name"])
        return DetailResult(listing=out)

    units_out: List[Listing] = []
    for ut in unit_types:
        utid = ut.get("unitTypeId") or ""
        ut_photos = _photos(rid, ut.get("availablePhotos") or [], utid) if utid else []
        photos = ut_photos + l.photos
        baths = (ut.get("fullBaths") or 0) + 0.5 * (ut.get("halfBaths") or 0)
        units = ut.get("units") or []
        if not units:
            units = [{"unitId": utid, "name": "", "rentPrice": ut.get("rentPriceMin"), "bedrooms": ut.get("bedrooms")}]
        for u in units:
            uid = u.get("unitId") or utid
            if not uid:
                continue
            price = to_int(u.get("rentPrice")) or to_int(ut.get("rentPriceMin"))
            beds = u.get("bedrooms") if u.get("bedrooms") is not None else ut.get("bedrooms")
            ua = amenities + [str(a) for a in (u.get("specificAmenities") or ut.get("specificAmenities") or [])]
            units_out.append(Listing(
                source="redfin", source_id=uid, url=l.url, street=l.street, unit=str(u.get("name") or ""),
                borough=l.borough, neighborhood=l.neighborhood, zip=l.zip, lat=l.lat, lng=l.lng,
                price_min=price, price_max=to_int(ut.get("rentPriceMax")) if not u.get("rentPrice") else price,
                beds_min=beds, beds_max=beds, baths=baths or None,
                sqft=to_int(ut.get("sqftMin")) or None, title=l.title, description=desc, description_full=True,
                amenities=list(dict.fromkeys(ua)), photos=photos, photo_count=len(photos), floorplans=fp_images(ut),
                extra={"rental_id": rid, "unit_type": ut.get("name") or ""},
            ))
    building = Listing(source=l.source, source_id=l.source_id, kind="building", url=l.url, description=desc)
    return DetailResult(listing=building, units=units_out)
