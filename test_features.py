import pytest

from apthunter import features as F


def has(name, desc="", amenities=(), tags=()):
    return bool(F.find_feature(F.lookup(name), desc, list(amenities), list(tags)))


@pytest.mark.parametrize("name,desc,expected", [
    ("den", "1 bedroom plus den", True),
    ("den", "Lovely garden apartment", False),
    ("office", "Bonus home office off the living room", True),
    ("office", "Den/office perfect for working from home", True),
    ("office", "Contact our leasing office to schedule", False),
    ("office", "Steps from the post office", False),
    ("dining_room", "Separate dining room and eat-in kitchen", True),
    ("dining_room", "Dining area in living room", False),
    ("junior_4", "Classic Jr. 4 in prewar building", True),
    ("junior_4", "junior-four layout", True),
    ("in_unit_laundry", "Washer/dryer in unit", True),
    ("in_unit_laundry", "In-unit W/D and dishwasher", True),
    ("in_unit_laundry", "W/D hookups available", False),
    ("in_unit_laundry", "In-unit washer/dryer hookups", False),
    ("in_unit_laundry", "Your own washer/dryer connections", False),
    ("in_unit_laundry", "Laundry in the building", False),
    ("in_unit_laundry", "No in-unit laundry, but laundry room in basement", False),
    ("building_laundry", "Laundry room in the basement", True),
    ("building_laundry", "Shared laundry on every floor", True),
    ("building_laundry", "In-house laundry", True),
    ("building_laundry", "Laundry room nearby", False),
    ("building_laundry", "Laundromat around the corner", False),
    ("dishwasher", "No dishwasher", False),
    ("dishwasher", "Dishwasher: no", False),
    ("dishwasher", "Unit does not include a dishwasher", False),
    ("dishwasher", "No fee, dishwasher, hardwood floors", True),
    ("dishwasher", "No pets. Brand new dishwasher.", True),
    ("pets", "Pet friendly building", True),
    ("pets", "Sorry, no pets allowed", False),
    ("elevator", "Non-elevator building", False),
    ("doorman", "Virtual doorman", False),
    ("laundry", "Laundry room in the basement", True),
])
def test_description_detection(name, desc, expected):
    assert has(name, desc) is expected


@pytest.mark.parametrize("name,amenity,expected", [
    ("in_unit_laundry", "Laundry: In Unit", True),
    ("in_unit_laundry", "Washer/dryer", True),
    ("in_unit_laundry", "Laundry: Washer Hookup", False),
    ("in_unit_laundry", "In-unit W/D hookups", False),
    ("building_laundry", "Laundry: In Unit", False),
    ("building_laundry", "Laundry: Shared", True),
    ("building_laundry", "Laundry: None", False),
    ("building_laundry", "Laundry in building", True),
    ("dishwasher", "Dishwasher", True),
    ("pets", "Pets: No Pets", False),
    ("pets", "Pets: Large dogs", True),
])
def test_amenity_detection(name, amenity, expected):
    assert has(name, amenities=[amenity]) is expected


def test_tags_win():
    assert has("in_unit_laundry", tags=["in_unit_laundry"]) is True


def test_aliases_from_users_wording():
    assert F.lookup("in-unit_laundry").name == "in_unit_laundry"
    assert F.lookup("in-house_laundry").name == "building_laundry"
    assert F.lookup("dining room").name == "dining_room"
    assert F.lookup("junior 4").name == "junior_4"


def test_phrase_search():
    rx = F.phrase_regex("walk in closet")
    assert F.find_phrase(rx, "walk in closet", "Two walk-in closets", [])
    assert not F.find_phrase(F.phrase_regex("den"), "den", "Golden hour views", [])
