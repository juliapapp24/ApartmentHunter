from apthunter.address import normalize_street, normalize_unit, split_unit
from apthunter.dedupe import build_groups
from apthunter.models import Listing


def L(source, sid, street, unit="", photos=5, beds=1, price=3000, zip_="11101", **kw):
    return Listing(source=source, source_id=sid, street=street, unit=unit, photo_count=photos,
                   beds_min=beds, beds_max=beds, price_min=price, price_max=price, zip=zip_, **kw)


def test_split_and_normalize():
    assert split_unit("7 Dekalb Ave APT 12S") == ("7 Dekalb Ave", "12S")
    assert split_unit("532 Neptune Ave # 307E") == ("532 Neptune Ave", "307E")
    assert split_unit("1948 Bay Ridge Ave FLOOR 2") == ("1948 Bay Ridge Ave", "2")
    assert split_unit("8329 Talbot St") == ("8329 Talbot St", "")
    assert split_unit("1457 Flatbush Ave Unit Penthouse 12") == ("1457 Flatbush Ave", "Penthouse 12")
    assert normalize_unit("Penthouse 12") == normalize_unit("PH12") == "PH12"
    assert normalize_street("24-11 37th Avenue") == normalize_street("2411 37th Ave")
    assert normalize_street("East 3rd Street") == normalize_street("E 3rd St")
    assert normalize_street("Saint Johns Place") == normalize_street("St. John's Pl")
    assert normalize_unit("Unit 0322") == normalize_unit("#322") == "322"
    assert normalize_unit("FLOOR 2") == normalize_unit("#2") == "2"


def test_same_apartment_across_sites_picks_most_photos():
    groups = build_groups([
        L("streeteasy", "1", "24-11 37th Avenue", "2", photos=7),
        L("zillow", "2", "2411 37th Ave", "APT 2", photos=12),
        L("redfin", "3", "2411 37th Ave", "#2", photos=9),
    ])
    assert len(groups) == 1
    assert groups[0].winner.source == "zillow"


def test_photo_tie_goes_to_streeteasy_then_zillow():
    g = build_groups([L("redfin", "3", "5 Main St", "1A", photos=8), L("streeteasy", "1", "5 Main Street", "1a", photos=8),
                      L("zillow", "2", "5 Main St", "1A", photos=8)])
    assert g[0].winner.source == "streeteasy"
    g = build_groups([L("redfin", "3", "5 Main St", "1A", photos=8), L("zillow", "2", "5 Main St", "1A", photos=8)])
    assert g[0].winner.source == "zillow"


def test_different_units_stay_separate_and_unitless_attaches_when_unambiguous():
    groups = build_groups([
        L("streeteasy", "1", "100 Grand St", "2A", beds=1, price=3000),
        L("streeteasy", "2", "100 Grand St", "3B", beds=2, price=4000),
        L("redfin", "9", "100 Grand St", "", beds=2, price=4050),
    ])
    by_key = {g.key: g for g in groups}
    assert len(groups) == 2
    assert {m.source for m in by_key["100 grand st|3B|11101"].members} == {"streeteasy", "redfin"}


def test_unitless_lookalikes_on_one_site_block_merging():
    groups = build_groups([
        L("streeteasy", "1", "100 Grand St", "", beds=1, price=3000),
        L("streeteasy", "2", "100 Grand St", "", beds=1, price=3000),
        L("zillow", "9", "100 Grand St", "", beds=1, price=3000),
    ])
    assert len(groups) == 3  # Zillow's listing could be either StreetEasy one


def test_unitless_pairs_merge_when_unambiguous():
    groups = build_groups([L("zillow", "9", "100 Grand St", "", beds=2, price=4000),
                           L("streeteasy", "1", "100 Grand St", "", beds=2, price=3950)])
    assert len(groups) == 1 and groups[0].winner.source == "streeteasy"


def test_same_address_in_different_zips_gets_different_keys():
    a, b = build_groups([L("streeteasy", "1", "30 Main St", "1", zip_="11201"), L("zillow", "2", "30 Main St", "1", zip_="11101")])
    assert a.key != b.key


def test_unitless_listing_ambiguous_stays_alone():
    groups = build_groups([
        L("streeteasy", "1", "100 Grand St", "2A", beds=1, price=3000),
        L("streeteasy", "2", "100 Grand St", "3B", beds=1, price=3000),
        L("redfin", "9", "100 Grand St", "", beds=1, price=3000),
    ])
    assert len(groups) == 3


def test_different_zip_not_merged():
    groups = build_groups([L("streeteasy", "1", "30 Main St", "1", zip_="11201"), L("zillow", "2", "30 Main St", "1", zip_="11101")])
    assert len(groups) == 2
