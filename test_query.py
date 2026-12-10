import pytest

from apthunter.models import Group, Listing, now_iso
from apthunter.planner import search_scope
from apthunter.query import QueryError, compile_query


def apt(beds=1, price=3000, desc="", amenities=(), details=True, source="streeteasy", sid="1", **kw):
    return Group([Listing(source=source, source_id=sid, street="1 Main St", unit="1", beds_min=beds, beds_max=beds,
                          price_min=price, price_max=price, description=desc, amenities=list(amenities),
                          description_full=details, details_at=now_iso() if details else None,
                          photo_count=kw.pop("photos", 5), **kw)])


USER_QUERY = ("((bedroom # == 1 AND has (den, office, dining room) OR (bedroom # == 2) ) "
              "AND (has in-unit_laundry OR has in-house_laundry) AND (has dishwasher)")


@pytest.mark.parametrize("subject,expected", [
    (apt(1, desc="Charming 1BR with a den. Washer/dryer in unit, dishwasher."), True),
    (apt(1, desc="Charming 1BR. Washer/dryer in unit, dishwasher."), False),  # no den/office/dining
    (apt(2, desc="2BR, laundry room in the basement, new dishwasher."), True),
    (apt(2, desc="2BR, laundry room in the basement. No dishwasher."), False),
    (apt(2, desc="2BR with dishwasher, laundromat around the corner."), False),
    (apt(3, desc="3BR with den, washer/dryer in unit, dishwasher."), False),
    (apt(1, desc="1BR + home office", amenities=["Washer/dryer in unit", "Dishwasher"]), True),
])
def test_users_example_query(subject, expected):
    q = compile_query(USER_QUERY)
    assert q.evaluate(subject) is expected


def test_precedence_and_binds_tighter_than_or():
    q = compile_query("beds == 1 AND has(den) OR beds == 2")
    assert q.evaluate(apt(2, desc="nothing")) is True
    assert q.evaluate(apt(1, desc="nothing")) is False
    assert q.evaluate(apt(1, desc="has a den")) is True


def test_xor_and_not():
    q = compile_query("has(in_unit_laundry) XOR has(building_laundry)")
    assert q.evaluate(apt(desc="washer/dryer in unit")) is True
    assert q.evaluate(apt(desc="laundry in the building")) is True
    assert q.evaluate(apt(desc="washer/dryer in unit plus laundry room in the building")) is False
    assert q.evaluate(apt(desc="nothing")) is False
    assert compile_query("NOT has(doorman)").evaluate(apt(desc="full-time doorman")) is False
    assert compile_query("!has(doorman)").evaluate(apt(desc="walk-up")) is True


def test_unknown_details_are_three_valued():
    q = compile_query("beds == 1 AND has(den)")
    assert q.evaluate(apt(1, desc="", details=False)) is None
    assert q.evaluate(apt(2, desc="", details=False)) is False  # decided by beds alone
    assert q.evaluate(apt(1, desc="snippet mentions a den", details=False)) is True
    assert compile_query("has(den) XOR beds == 1").evaluate(apt(1, details=False)) is None


def test_comparisons_and_values():
    g = apt(1, price=3450, desc="x", neighborhood="Astoria", borough="Queens", baths=1.5)
    assert compile_query("price <= $3,500").evaluate(g) is True
    assert compile_query("price < 3.4k").evaluate(g) is False
    assert compile_query("price between 3000 and 3500").evaluate(g) is True
    assert compile_query("beds in (1, 2)").evaluate(g) is True
    assert compile_query("beds not in (1, 2)").evaluate(g) is False
    assert compile_query("beds != studio").evaluate(g) is True
    assert compile_query('neighborhood in ("Astoria", "Greenpoint")').evaluate(g) is True
    assert compile_query("borough == queens").evaluate(g) is True
    assert compile_query('neighborhood ~ "stor"').evaluate(g) is True
    assert compile_query("baths >= 1.5 && photos > 3").evaluate(g) is True


def test_has_modes_and_phrases():
    g = apt(desc="Spacious Junior-4 with a dining alcove and walk-in closets.")
    assert compile_query('has("junior 4")').evaluate(g) is True
    assert compile_query("has(junior 4)").evaluate(g) is True
    assert compile_query("has_all(dining room, walk in closet)").evaluate(g) is True
    assert compile_query("has_all(dining room, den)").evaluate(g) is False
    assert compile_query("lacks(den, office)").evaluate(g) is True
    assert compile_query('"walk-in closet"').evaluate(g) is True


def test_saved_filter_references():
    filters = {"one_bed_plus": "beds == 1 AND has(den, office)", "two_bed": "beds == 2",
               "laundry": "has(in_unit_laundry, building_laundry)", "combo": "(@one_bed_plus OR @two_bed) AND @laundry"}
    q = compile_query("@combo AND has(dishwasher)", filters)
    assert q.evaluate(apt(2, desc="shared laundry, dishwasher")) is True
    assert q.evaluate(apt(1, desc="shared laundry, dishwasher")) is False
    trace = q.explain(apt(1, desc="den, shared laundry, dishwasher"))
    assert any(a["origin"] == "one_bed_plus" and a["value"] for a in trace)


@pytest.mark.parametrize("text,fragment", [
    ("beds == 1 AND has(den))", "Unmatched ')'"),
    ("beds == 1 has(den)", "Missing AND / OR / XOR"),
    ("bedz == 1", "Did you mean"),
    ("@nope", "No saved filter named @nope"),
    ("beds", "needs a comparison"),
    ("price < cheap", "needs a number"),
    ("has()", "Empty keyword"),
    ("beds == 1 AND", "Expected a condition"),
])
def test_errors_are_helpful(text, fragment):
    with pytest.raises(QueryError) as e:
        compile_query(text)
    assert fragment in e.value.message
    assert e.value.pos is not None


def test_missing_close_parens_are_added_with_a_warning():
    q = compile_query(USER_QUERY)
    assert q.warnings == ["Added 1 missing ')' at the end of the query."]
    assert compile_query("beds == 1 AND (has(den)").warnings


def test_cyclic_filters_rejected():
    with pytest.raises(QueryError) as e:
        compile_query("@a", {"a": "@b", "b": "@a"})
    assert "refers to itself" in e.value.message


def test_search_scope_from_query():
    s = search_scope(compile_query(USER_QUERY), 2000, 4000)
    assert (s.beds_min, s.beds_max) == (1, 2)
    s = search_scope(compile_query("beds >= 2 AND has(dishwasher)"), None, None)
    assert (s.beds_min, s.beds_max) == (2, None)
    s = search_scope(compile_query("has(dishwasher)"), None, None)
    assert (s.beds_min, s.beds_max) == (0, None)
    assert search_scope(compile_query("beds == 1 AND beds == 2"), None, None).feasible is False


def test_shown_listing_must_have_details_before_ruling_out():
    se = Listing(source="streeteasy", source_id="1", street="1 Main St", unit="1", photo_count=40, beds_min=1, beds_max=1)
    z = Listing(source="zillow", source_id="2", street="1 Main St", unit="1", photo_count=30, beds_min=1, beds_max=1,
                description="Lovely unit.", description_full=True, details_at=now_iso())
    q = compile_query("has(dishwasher)")
    assert q.evaluate(Group([se, z])) is None  # StreetEasy (shown) copy not downloaded yet
    se.details_at, se.description_full, se.amenities = now_iso(), True, ["Dishwasher"]
    assert q.evaluate(Group([se, z])) is True


def test_description_preview_is_not_conclusive():
    q = compile_query('description ~ "dishwasher"')
    assert q.evaluate(apt(desc="Sunny apartment", details=False)) is None
    assert q.evaluate(apt(desc="Sunny apartment", details=True)) is False


def test_building_ranges_are_uncertain():
    b = Group([Listing(source="zillow", source_id="b:1", kind="building", street="1 Main St",
                       beds_min=0, beds_max=2, price_min=2800, price_max=4200)])
    assert compile_query("beds == 1").evaluate(b) is None
    assert compile_query("beds == 3").evaluate(b) is False
    assert compile_query("price < 2500").evaluate(b) is False
