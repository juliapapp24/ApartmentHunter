"""Parser tests using small synthetic pages that mirror each site's real data layout."""
import json

import pytest

from apthunter import db
from apthunter.models import Listing
from apthunter.scrapers import redfin, streeteasy, zillow
from apthunter.scrapers.common import ScrapeError, next_data
from apthunter.scrapers.browser import looks_blocked


def _rsc_page(payload: str, ld: dict) -> str:
    chunk = json.dumps([1, payload])
    return (f'<html><head><script type="application/ld+json">{json.dumps(ld)}</script></head><body>'
            f"<script>self.__next_f.push({chunk})</script></body></html>")


def test_streeteasy_detail_page():
    listing = {
        "id": "42", "status": "ACTIVE", "onMarketAt": "2026-12-01", "availableAt": "2027-01-01", "description": "$3a",
        "propertyDetails": {
            "address": {"street": "24-11 37th Avenue", "zipCode": "11101", "displayUnit": "#2"},
            "bedroomCount": 1, "fullBathroomCount": 1, "halfBathroomCount": 0, "livingAreaSize": 650, "roomCount": 3,
            "amenities": {"list": ["LAUNDRY", "ELEVATOR"], "doormanTypes": []},
            "features": {"list": ["DISHWASHER", "WASHER_DRYER"], "privateOutdoorSpaceTypes": ["BALCONY"]},
        },
        "pricing": {"price": 3100},
        "media": {"photos": [{"key": "aaa"}, {"key": "bbb"}, {"key": "ccc"}], "floorPlans": [{"key": "fff"}]},
        "signatureMediaGallery": {"featuredMedia": [{"key": "ccc", "displayLabel": "Floor plan"}]},
    }
    payload = '0:["x"]\n5:["$","div",null,{"listing":' + json.dumps(listing) + ',"listingType":"rental"}]\n'
    ld = {"@graph": [{"@type": "ItemPage", "about": {"description": "Sunny 1BR with a den."},
                      "mainEntity": {"amenityFeature": [{"name": "dishwasher", "value": True}]}}]}
    stub = Listing(source="streeteasy", source_id="42", url="https://streeteasy.com/x", street="24-11 37th Avenue")
    out = streeteasy.parse_detail(_rsc_page(payload, ld), stub).listing
    assert out.description == "Sunny 1BR with a den."
    assert (out.unit, out.zip, out.beds_min, out.price_min, out.sqft) == ("2", "11101", 1, 3100, 650)
    assert {"dishwasher", "in_unit_laundry", "building_laundry", "elevator", "balcony"} <= set(out.tags)
    assert [p["url"].split("/")[-1].split("-")[0] for p in out.photos] == ["aaa", "bbb"]
    assert len(out.floorplans) == 2  # the dedicated floor plan + the photo labeled "Floor plan"


def test_streeteasy_rented_listing_is_gone():
    payload = '5:["$","div",null,{"listing":' + json.dumps({"id": "7", "status": "RENTED"}) + "}]\n"
    stub = Listing(source="streeteasy", source_id="7")
    assert streeteasy.parse_detail(_rsc_page(payload, {}), stub).gone


def _next_page(data: dict) -> str:
    return f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(data)}</script>'


def test_zillow_homedetails():
    prop = {
        "zpid": 1, "homeStatus": "FOR_RENT", "price": 2950, "bedrooms": 1, "bathrooms": 1, "livingArea": 700,
        "address": {"streetAddress": "1147 Blake Ave #2L", "zipcode": "11208", "neighborhood": "East New York"},
        "description": "Home office nook.", "daysOnZillow": 2,
        "resoFacts": {"laundryFeatures": ["In Unit"], "appliances": ["Dishwasher"], "atAGlanceFacts": []},
        "originalPhotos": [
            {"caption": "", "mixedSources": {"jpeg": [{"url": "https://p/a-800.jpg", "width": 800}, {"url": "https://p/a-1536.jpg", "width": 1536}]}},
            {"caption": "Floor plan", "mixedSources": {"jpeg": [{"url": "https://p/fp.jpg", "width": 1024}]}},
        ],
    }
    nd = {"props": {"pageProps": {"componentProps": {"gdpClientCache": json.dumps({"q": {"property": prop}})}}}}
    out = zillow.parse_homedetails(next_data(_next_page(nd)), Listing(source="zillow", source_id="1", url="u")).listing
    assert (out.street, out.unit, out.neighborhood) == ("1147 Blake Ave", "2L", "East New York")
    assert "Laundry: In Unit" in out.amenities and "Dishwasher" in out.amenities
    assert out.photos[0]["url"] == "https://p/a-1536.jpg" and out.floorplans[0]["url"] == "https://p/fp.jpg"


def test_zillow_building_expands_units_and_skips_off_market():
    building = {
        "buildingName": "The Example", "streetAddress": "158 Lott St", "zipcode": "11226", "description": "Nice building",
        "latitude": 40.6512, "longitude": -73.9551,
        "photos": [], "floorPlans": [{
            "name": "A1", "beds": 1, "baths": 1, "sqft": 600, "minPrice": 3200,
            "photos": [{"url": "https://photos.zillowstatic.com/fp/abcdef0123456789abcd-r_b.jpg"},
                       {"url": "https://photos.zillowstatic.com/fp/abcdef0123456789abcd-o_a.jpg"}],
            "units": [{"zpid": "11", "unitNumber": "Unit 0322", "price": 3200, "beds": 1, "baths": 1}],
        }],
        "ungroupedUnits": [
            {"zpid": "21", "listingType": "FOR_RENT", "unitNumber": "Unit 125B", "price": 3250, "beds": 0,
             "hdpUrl": "/homedetails/2363-Bedford-Ave-125B-Brooklyn-NY-11226/21_zpid/"},
            {"zpid": "22", "listingType": "OTHER", "unitNumber": "Unit 9C"},
        ],
    }
    nd = {"props": {"pageProps": {"componentProps": {"initialReduxState": {"gdp": {"building": building}}}}}}
    res = zillow.parse_building(nd, Listing(source="zillow", source_id="b:1", kind="building", url="https://z/b/"))
    by_id = {u.source_id: u for u in res.units}
    assert set(by_id) == {"11", "21"}
    assert by_id["11"].unit == "0322" and by_id["11"].floorplans[0]["url"].endswith("-o_a.jpg")
    assert by_id["21"].street == "2363 Bedford Ave"  # the unit's own address, not the complex's
    assert (by_id["11"].lat, by_id["11"].lng) == (40.6512, -73.9551)
    assert (by_id["21"].lat, by_id["21"].lng) == (None, None)  # another street: its own page has its location


def test_redfin_search_result_and_building_details():
    home = {"homeData": {"url": "/NY/Brooklyn/x/apartment/1", "photosInfo": {"photoRanges": [{"startPos": 0, "endPos": 2, "version": "9"}]},
                         "addressInfo": {"formattedStreetLine": "1515 Surf Ave", "city": "Brooklyn", "zip": "11224"}},
            "rentalExtension": {"rentalId": "rid", "bedRange": {"min": 1, "max": 2}, "rentPriceRange": {"min": 3050, "max": 4620},
                                "numAvailableUnits": 4, "description": "Oceanfront…"}}
    l = redfin.Redfin()._from_home(home, "Brooklyn")
    assert l.kind == "building" and l.photo_count == 3 and l.photos[0]["url"].endswith("/rid/bigphoto/0_9.jpg")
    plans = {"unitTypesByBedroom": [{"bedroomTitle": "All", "availableUnitTypes": [{
        "unitTypeId": "ut1", "bedrooms": 1, "fullBaths": 1, "sqftMin": 609, "rentPriceMin": 3220,
        "availablePhotos": [{"startPos": 1, "endPos": 2, "version": "6"}],
        "availableFloorPlanImage": {"startPos": 0, "endPos": 0, "version": "18"},
        "units": [{"unitId": "u1", "name": "0924", "rentPrice": 3220, "bedrooms": 1, "specificAmenities": ["Washer", "Dryer"]}],
    }]}]}
    res = redfin.parse_details(l, "rid", {"description": "Full text"}, {"unitAmenities": ["Dishwasher"]}, plans, {})
    (u,) = res.units
    assert (u.source_id, u.unit, u.price_min, u.sqft) == ("u1", "0924", 3220, 609)
    assert u.floorplans[0]["url"].endswith("/rid/bigphoto/ut/ut1/0_18.jpg")
    assert u.photo_count == 5 and "Washer" in u.amenities and u.description == "Full text"


def test_block_detection():
    assert looks_blocked(403, '<html><div id="px-captcha"></div></html>')
    assert looks_blocked(200, "<title>Human Verification</title><div id='captcha-container'></div>")
    assert looks_blocked(200, "{}", waf="captcha")
    assert not looks_blocked(200, "<script>window.awsWafCookieDomainList = []</script><h1>Listing</h1>")


def test_db_merge_keeps_downloaded_details(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "db_path", lambda: tmp_path / "t.db")
    with db.session() as conn:
        db.upsert_summary(conn, Listing(source="zillow", source_id="1", street="1 Main St", price_min=3000, price_max=3000,
                                        description="snippet", photos=[{"url": "a"}]))
        db.save_details(conn, Listing(source="zillow", source_id="1", street="1 Main St", description="Full description",
                                      amenities=["Dishwasher"], photos=[{"url": "a"}, {"url": "b"}]))
        db.upsert_summary(conn, Listing(source="zillow", source_id="1", street="1 Main St", price_min=2900, price_max=2900,
                                        description="snippet", photos=[{"url": "a"}]))
        l = db.get_listing(conn, "zillow", "1")
    assert l.description == "Full description" and l.amenities == ["Dishwasher"]
    assert l.price_min == 2900 and len(l.photos) == 2 and l.photo_count == 2


def test_db_unseen_listings_in_scope_are_deactivated(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "db_path", lambda: tmp_path / "t.db")
    with db.session() as conn:
        for sid, price in (("in", 3000), ("out", 6000)):
            db.upsert_summary(conn, Listing(source="redfin", source_id=sid, borough="Queens", street="1 A St",
                                            price_min=price, price_max=price, beds_min=1, beds_max=1), "2026-01-01T00:00:00+00:00")
        removed, held_back = db.mark_unseen_inactive(conn, "redfin", "Queens", "2026-02-01T00:00:00+00:00", 2000, 4000, 1, 2)
        active = {l.source_id for l in db.load_listings(conn)}
    assert (removed, held_back) == (1, False) and active == {"out"}


def test_db_holds_back_recent_listings_after_a_suspiciously_small_search(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "db_path", lambda: tmp_path / "t.db")
    with db.session() as conn:
        for i in range(30):
            db.upsert_summary(conn, Listing(source="zillow", source_id=str(i), borough="Brooklyn", street="1 A St",
                                            price_min=3000, price_max=3000), "2026-03-01T00:00:00+00:00")
        removed, held_back = db.mark_unseen_inactive(conn, "zillow", "Brooklyn", "2026-03-02T00:00:00+00:00", 2000, 4000, None, None)
        assert (removed, held_back) == (0, True)
        removed, _ = db.mark_unseen_inactive(conn, "zillow", "Brooklyn", "2026-03-20T00:00:00+00:00", 2000, 4000, None, None)
        assert removed == 30  # unseen for over a week: gone for real


def test_building_that_shrinks_to_one_unit_retires_old_units(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "db_path", lambda: tmp_path / "t.db")
    with db.session() as conn:
        db.upsert_summary(conn, Listing(source="redfin", source_id="b", kind="building", street="1 A St", borough="Queens"))
        db.save_building_units(conn, Listing(source="redfin", source_id="b", kind="building"), [
            Listing(source="redfin", source_id="u1", street="1 A St", unit="1", description="x", description_full=True),
            Listing(source="redfin", source_id="u2", street="1 A St", unit="2", description="y", description_full=True)])
        db.upsert_summary(conn, Listing(source="redfin", source_id="b", kind="unit", street="1 A St", borough="Queens"))
        active = {l.source_id: l for l in db.load_listings(conn)}
    assert set(active) == {"b"} and not active["b"].has_details


def test_streeteasy_error_response_is_not_an_empty_search():
    class Sess:
        def fetch(self, *a, **kw):
            return 200, json.dumps({"data": {"searchRentals": None}, "errors": [{"message": "boom"}]})

    from apthunter.planner import SearchScope
    with pytest.raises(ScrapeError):
        streeteasy.StreetEasy().search(Sess(), "Brooklyn", SearchScope(2000, 4000, 1, 2), lambda m: None)
