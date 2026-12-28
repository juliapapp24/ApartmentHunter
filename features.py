"""Amenity and keyword detection.

A *feature* (e.g. ``dishwasher`` or ``in_unit_laundry``) is detected from three places:
structured tags provided by a site, the site's amenity list, and the free-text description.
Matches in the description are ignored when negated ("no dishwasher", "does not have a den").
Anything that is not a known feature is searched for as a literal phrase.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Pattern, Sequence, Tuple


@dataclass(frozen=True)
class Pat:
    regex: str
    before: Optional[str] = None  # ignore the match if the text right before it matches this
    after: Optional[str] = None   # ignore the match if the text right after it matches this


@dataclass
class Feature:
    name: str
    label: str
    aliases: Tuple[str, ...] = ()
    text: Tuple[Pat, ...] = ()
    amenity: Optional[Tuple[Pat, ...]] = None  # defaults to `text`
    any_of: Tuple[str, ...] = ()
    tags: Tuple[str, ...] = ()
    negatable: bool = True
    _compiled: list = field(default_factory=list, repr=False)
    _compiled_amenity: list = field(default_factory=list, repr=False)


@dataclass
class Evidence:
    term: str
    snippet: str
    where: str  # 'tag' | 'amenities' | 'description'
    source: str = ""

    def to_dict(self) -> dict:
        return {"term": self.term, "snippet": self.snippet, "where": self.where, "source": self.source}


_OUTDOOR_WORDS = r"(?:balcon(?:y|ies)|terraces?|patios?|decks?|back[\s-]*yards?|yards?|gardens?|roof[\s-]*(?:deck|top|terrace))"
_LAUNDRY_UNIT_WORDS = r"(?:unit|apartment|apt|residence|home|suite)"
_WD = r"(?:washers?\s*(?:/|and|&|\+)\s*dryers?|washer[\s-]*dryers?|w\s*/\s*d)"
_HOOKUPS = r"(?:hook[\s-]*ups?|hookups?|connections?|ready)"

FEATURES: List[Feature] = [
    Feature("den", "Den", ("den", "dens"), (Pat(r"\bdens?\b", before=r"(?:lion'?s|game|man)"),)),
    Feature(
        "office", "Home office", ("office", "home_office", "office_space", "workspace", "work_space", "wfh"),
        (
            Pat(r"\bhome[\s-]*offices?\b"),
            Pat(r"\bwork[\s-]*(?:from[\s-]*home\s+(?:space|room|area|nook)|space|station|area|nook)s?\b",
                before=r"(?:co|shared|community)"),
            Pat(r"\bwfh\b"),
            Pat(
                r"\boffices?\b",
                before=(r"(?:leasing|management|managing|rental|rentals|sales|post|doctor'?s?|medical|dental|dentist'?s?|"
                        r"box|front|our|the\s+building'?s|on[\s-]*site|onsite|site|property|realty|real\s+estate|broker'?s?|"
                        r"brokerage|main|corporate|head|super'?s?|superintendent'?s?|government|tax|law|lawyer'?s?|"
                        r"business|agent'?s?|agency|landlord'?s?|owner'?s?|management'?s|our\s+leasing|the\s+leasing|"
                        r"near|nearby|close\s+to|walking\s+distance\s+to|steps\s+(?:from|to))"),
                after=r"(?:hours|buildings?|parks?|depot|max|space\s+for\s+lease|for\s+rent|at\s+\d|located)",
            ),
        ),
    ),
    Feature(
        "dining_room", "Dining room", ("dining_room", "dining", "formal_dining", "separate_dining"),
        (
            Pat(r"\bdining[\s-]*rooms?\b"),
            Pat(r"\bformal\s+dining\b"),
            Pat(r"\bseparate\s+dining\b"),
            Pat(r"\bdining\s+alcove\b"),
        ),
    ),
    Feature("junior_4", "Junior 4", ("junior_4", "junior4", "jr_4", "jr4", "junior_four", "j4"),
            (Pat(r"\b(?:junior|jr\.?)[\s-]*(?:4|four)\b"),)),
    Feature(
        "flex", "Flex / bonus room", ("flex", "flex_room", "flex_space", "bonus_room", "extra_room", "convertible"),
        (
            Pat(r"\bflex[\s-]*(?:room|space|wall|bedroom|layout|area)\b"),
            Pat(r"\bbonus[\s-]*(?:room|space)\b"),
            Pat(r"\bextra\s+room\b"),
            Pat(r"\bconvertible\b"),
        ),
    ),
    Feature("study", "Study", ("study",), (Pat(r"\bstudy\b", after=r"(?:abroad|hall)"),)),
    Feature(
        "in_unit_laundry", "In-unit laundry",
        ("in_unit_laundry", "laundry_in_unit", "in_unit_washer", "in_unit_washer_dryer", "in_unit_wd", "washer_dryer",
         "washer_dryer_in_unit", "w_d", "wd", "w_d_in_unit", "in_apartment_laundry", "in_home_laundry", "inunit_laundry"),
        (
            Pat(rf"\b(?:in|inside)[\s-]*(?:the\s+|your\s+|each\s+|every\s+)?{_LAUNDRY_UNIT_WORDS}[\s-]*(?:{_WD}|washers?|laundry)",
                after=_HOOKUPS),
            Pat(rf"(?:\b{_WD}|\blaundry)\s+(?:is\s+|are\s+)?(?:located\s+)?(?:in|inside|within)\s+(?:the\s+|your\s+|each\s+|every\s+)?"
                rf"(?:{_LAUNDRY_UNIT_WORDS}|kitchen|bathroom|hall(?:way)?\s+closet|closet)\b", after=_HOOKUPS),
            Pat(r"\b(?:private|personal|your\s+own|own)\s+(?:washer|laundry|w\s*/\s*d)", after=r"(?:\s*/\s*dryers?)?\s*" + _HOOKUPS),
            Pat(
                rf"\b{_WD}",
                before=(r"(?:shared|common|communal|building|basement|cellar|coin[\s-]*op(?:erated)?|card[\s-]*op(?:erated)?|"
                        r"on[\s-]*site|onsite|central|public|laundry\s+room\s+with|laundry\s+room\s+has)"),
                after=(r"(?:hook[\s-]*ups?|hookups?|connections?|ready|allowed|permitted|room|facilit|"
                       r"(?:are\s+|is\s+)?(?:located\s+|available\s+)?(?:in|on|at)\s+(?:the\s+)?(?:building|basement|cellar|"
                       r"lobby|premises|property|ground\s+floor|lower\s+level|each\s+floor|every\s+floor)|on[\s-]*site)"),
            ),
        ),
        amenity=(
            Pat(r"^(?!.*\b(?:hook[\s-]*ups?|connections?)\b).*\b(?:laundry|washer|w\s*/\s*d)\b.*\bin[\s-]*(?:unit|home|apartment|residence)\b"),
            Pat(r"^(?!.*\b(?:hook[\s-]*ups?|connections?)\b).*\bin[\s-]*(?:unit|home|apartment|residence)\b.*\b(?:laundry|washer|w\s*/\s*d)\b"),
            Pat(rf"^\s*(?:washers?|dryers?|{_WD})\s*$"),
            Pat(r"^\s*laundry:\s*(?:washer|dryer|in[\s-]*unit)", after=r"(?:hook|connection)"),
        ),
        tags=("in_unit_laundry",),
    ),
    Feature(
        "building_laundry", "Laundry in building",
        ("building_laundry", "laundry_in_building", "in_house_laundry", "inhouse_laundry", "in_building_laundry",
         "shared_laundry", "common_laundry", "laundry_room", "on_site_laundry", "onsite_laundry", "laundry_on_site",
         "laundry_facilities", "basement_laundry"),
        (
            Pat(r"\blaundry\s+(?:rooms?|facilit(?:y|ies)|centers?|area)\b",
                before=r"(?:private|in[\s-]*unit|your\s+own|own)",
                after=r"(?:nearby|near|around\s+the\s+corner|across|down\s+the\s+(?:block|street)|close\s+by|steps\s+away|within|in\s+(?:the\s+)?(?:neighborhood|area))"),
            Pat(rf"\b(?:shared|common|communal|building|basement|cellar|on[\s-]*site|onsite|in[\s-]*building|in[\s-]*house|"
                rf"coin[\s-]*op(?:erated)?|card[\s-]*op(?:erated)?|central)\s+(?:laundry|washers?|{_WD})"),
            Pat(rf"(?:\blaundry|\b{_WD})\s+(?:is\s+|are\s+)?(?:located\s+|available\s+)?(?:in|on|at)\s+(?:the\s+)?"
                r"(?:building|basement|cellar|premises|property|site|lower\s+level|ground\s+floor|each\s+floor|every\s+floor|"
                r"first\s+floor|lobby\s+level)\b"),
            Pat(r"\blaundry\s+on[\s-]*(?:site|premises)\b"),
        ),
        amenity=(
            Pat(r"\blaundry\b", before=r"(?:no|in[\s-]*unit|private)",
                after=r"(?::\s*)?(?:in[\s-]*unit|none|no\b|hook|nearby|washer|dryer|in\s+(?:unit|home|apartment|residence))"),
        ),
        tags=("building_laundry",),
    ),
    Feature("laundry", "Laundry (in unit or building)", ("laundry", "any_laundry"),
            any_of=("in_unit_laundry", "building_laundry")),
    Feature("dishwasher", "Dishwasher", ("dishwasher", "dish_washer", "dw", "d_w"),
            (Pat(r"\bdish[\s-]*washers?\b"), Pat(r"\bd\s*/\s*w\b", after=r"\d")), tags=("dishwasher",)),
    Feature("elevator", "Elevator", ("elevator", "elevators", "lift", "elevator_building"),
            (Pat(r"\belevators?\b"),), tags=("elevator",)),
    Feature(
        "doorman", "Doorman", ("doorman", "door_man", "doormen", "concierge", "attended_lobby"),
        (
            Pat(r"\bdoor[\s-]*(?:man|men|person|staff|attendants?)\b", before=r"(?:virtual|video)"),
            Pat(r"\bconcierge\b", before=r"(?:virtual|digital|package)"),
            Pat(r"\b(?:attended|staffed)\s+lobby\b"),
        ),
        tags=("doorman",),
    ),
    Feature("gym", "Gym", ("gym", "fitness", "fitness_center", "fitness_room"),
            (Pat(r"\bgym\b"), Pat(r"\bfitness\s+(?:center|centre|room|studio|facility)\b")), tags=("gym",)),
    Feature("balcony", "Balcony", ("balcony", "balconies"), (Pat(r"\bbalcon(?:y|ies)\b"),), tags=("balcony",)),
    Feature("terrace", "Terrace", ("terrace", "terraces"), (Pat(r"\bterraces?\b"),), tags=("terrace",)),
    Feature("patio", "Patio", ("patio",), (Pat(r"\bpatios?\b"),), tags=("patio",)),
    Feature(
        "backyard", "Backyard / garden", ("backyard", "back_yard", "yard", "garden_access"),
        (
            Pat(r"\bback[\s-]*yards?\b"),
            Pat(r"\b(?:private|shared|common|communal|lush|large|huge|beautiful)\s+(?:back[\s-]*)?(?:yard|garden)s?\b"),
            Pat(r"\b(?:yard|garden)\s+access\b"),
            Pat(r"\baccess\s+to\s+(?:the\s+|a\s+)?(?:shared\s+|private\s+|common\s+)?(?:back[\s-]*)?(?:yard|garden)\b"),
        ),
        tags=("backyard",),
    ),
    Feature("roof_deck", "Roof deck", ("roof_deck", "rooftop", "roof", "roof_access", "roofdeck"),
            (Pat(r"\broof[\s-]*(?:deck|top|terrace|garden|access|lounge)s?\b"),), tags=("roof_deck",)),
    Feature(
        "private_outdoor_space", "Private outdoor space", ("private_outdoor_space", "private_outdoor"),
        (
            Pat(rf"\bprivate\s+(?:outdoor(?:\s+space)?|{_OUTDOOR_WORDS})"),
            Pat(rf"\b(?:your|its)\s+own\s+(?:private\s+)?{_OUTDOOR_WORDS}"),
        ),
        any_of=("balcony", "terrace"),
        tags=("private_outdoor_space",),
    ),
    Feature("outdoor_space", "Outdoor space", ("outdoor_space", "outdoor", "outdoors", "outside_space"),
            (Pat(r"\boutdoor\s+(?:space|area)s?\b"),),
            any_of=("private_outdoor_space", "balcony", "terrace", "patio", "backyard", "roof_deck"),
            tags=("outdoor_space",)),
    Feature(
        "pets", "Pets allowed", ("pets", "pet_friendly", "pets_allowed", "pets_ok", "pet_ok"),
        (
            Pat(r"\bpets?[\s-]*(?:friendly|welcome|allowed|ok|okay|considered|accepted|on\s+approval|case[\s-]+by[\s-]+case)\b"),
            Pat(r"\b(?:cats?|dogs?)\s+(?:and\s+(?:cats?|dogs?)\s+)?(?:are\s+)?(?:allowed|welcome|ok|okay|friendly|accepted)\b"),
            Pat(r"\bpet\s+(?:spa|wash|washing|park|run)\b"),
        ),
        amenity=(Pat(r"\b(?:pets?|cats?|dogs?)\b", after=r"(?::\s*)?(?:no\b|none|not)"),),
        tags=("pets",),
    ),
    Feature("cats", "Cats allowed", ("cats", "cat", "cat_friendly", "cats_allowed"),
            (Pat(r"\bcats?\s+(?:and\s+dogs?\s+)?(?:are\s+)?(?:allowed|welcome|ok|okay|friendly|accepted|only)\b"),
             Pat(r"\bpets?[\s-]*(?:friendly|welcome|allowed|ok|okay|accepted)\b")),
            amenity=(Pat(r"\b(?:cats?|pets?)\b", after=r"(?::\s*)?(?:no\b|none|not)"),), tags=("cats",)),
    Feature("dogs", "Dogs allowed", ("dogs", "dog", "dog_friendly", "dogs_allowed"),
            (Pat(r"\bdogs?\s+(?:and\s+cats?\s+)?(?:are\s+)?(?:allowed|welcome|ok|okay|friendly|accepted)\b"),
             Pat(r"\bpets?[\s-]*(?:friendly|welcome|allowed|ok|okay|accepted)\b")),
            amenity=(Pat(r"\b(?:dogs?|pets?)\b", after=r"(?::\s*)?(?:no\b|none|not)"),), tags=("dogs",)),
    Feature("central_air", "Central A/C", ("central_air", "central_ac", "central_a_c", "cac", "central_air_conditioning"),
            (Pat(r"\bcentral\s+(?:air|a\s*/?\s*c|cooling|heat(?:ing)?\s+and\s+(?:air|cooling|a\s*/?\s*c))\b"),),
            tags=("central_air",)),
    Feature("ac", "Air conditioning", ("ac", "a_c", "air_conditioning", "aircon", "air_conditioner"),
            (Pat(r"\ba\s*/\s*c\b"), Pat(r"\bair[\s-]*condition(?:ing|ed|ers?)?\b"), Pat(r"\bcentral\s+air\b"),
             Pat(r"\b(?:split|mini[\s-]*split|ptac|through[\s-]*the[\s-]*wall)\s+(?:units?|ac|a/c|systems?)\b"),
             Pat(r"\bmini[\s-]*splits?\b")),
            tags=("ac", "central_air")),
    Feature("parking", "Parking", ("parking", "garage", "parking_spot"),
            (Pat(r"\bparking\b", before=r"(?:street|alternate[\s-]+side|free\s+street|easy\s+street)",
                 after=r"(?:lots?\s+nearby|meters?|nearby|is\s+easy|on\s+the\s+street)"),
             Pat(r"\bgarage\b", after=r"(?:sale)")),
            tags=("parking",)),
    Feature("storage", "Storage", ("storage", "storage_unit", "storage_room", "extra_storage"),
            (Pat(r"\bstorage\s+(?:units?|rooms?|space|cages?|lockers?|areas?)\b"),
             Pat(r"\b(?:extra|additional|private|basement|bonus|ample|plenty\s+of)\s+storage\b")),
            tags=("storage",)),
    Feature("bike_room", "Bike room", ("bike_room", "bike_storage", "bicycle_storage", "bicycle_room"),
            (Pat(r"\b(?:bike|bicycle)\s+(?:rooms?|storage|racks?)\b"),), tags=("bike_room",)),
    Feature("fireplace", "Fireplace", ("fireplace", "fire_place"), (Pat(r"\bfire[\s-]*places?\b"),), tags=("fireplace",)),
    Feature("hardwood", "Hardwood floors", ("hardwood", "hardwood_floors", "hardwood_flooring", "wood_floors"),
            (Pat(r"\bhard[\s-]*wood\b"), Pat(r"\bwood\s+floor")), tags=("hardwood",)),
    Feature("renovated", "Renovated", ("renovated", "newly_renovated", "gut_renovated", "renovation"),
            (Pat(r"\b(?:newly|recently|fully|completely|gut)[\s-]+renovated\b"), Pat(r"\brenovated\b"),
             Pat(r"\bgut[\s-]+renovation\b"))),
    Feature("no_fee", "No broker fee", ("no_fee", "nofee", "no_broker_fee"),
            (Pat(r"\bno[\s-]+(?:broker'?s?\s+)?fees?\b"), Pat(r"\bfee[\s-]*free\b")), tags=("no_fee",), negatable=False),
    Feature("furnished", "Furnished", ("furnished", "fully_furnished"), (Pat(r"\b(?:fully\s+)?furnished\b"),),
            tags=("furnished",)),
    Feature("walk_in_closet", "Walk-in closet", ("walk_in_closet", "walk_in_closets", "walkin_closet", "walk_in"),
            (Pat(r"\bwalk[\s-]*in\s+closets?\b"),)),
    Feature("exposed_brick", "Exposed brick", ("exposed_brick",), (Pat(r"\bexposed\s+brick\b"),)),
    Feature("high_ceilings", "High ceilings", ("high_ceilings", "high_ceiling", "tall_ceilings"),
            (Pat(r"\b(?:high|soaring|tall|lofty|double[\s-]*height|\d{1,2}[\s-]*(?:ft|foot|feet|'|’))\s+ceilings?\b"),)),
    Feature("duplex", "Duplex / triplex", ("duplex", "triplex"), (Pat(r"\b(?:duplex|triplex)\b"),)),
    Feature("live_in_super", "Live-in super", ("live_in_super", "super", "superintendent"),
            (Pat(r"\blive[\s-]*in\s+super(?:intendent)?\b"), Pat(r"\bon[\s-]*site\s+super(?:intendent)?\b")),
            tags=("live_in_super",)),
    Feature("pool", "Pool", ("pool", "swimming_pool"), (Pat(r"\b(?:swimming\s+)?pools?\b", before=r"(?:car|motor)"),),
            tags=("pool",)),
    Feature("heat_included", "Heat included", ("heat_included", "heat_and_hot_water_included", "heat_hot_water_included"),
            (Pat(r"\bheat\s+(?:and|&|\+)?\s*(?:hot\s+water\s+)?(?:are\s+|is\s+)?included\b"),
             Pat(r"\bincludes?\s+heat\b")), negatable=True),
    Feature("utilities_included", "Utilities included", ("utilities_included", "all_utilities_included"),
            (Pat(r"\b(?:all\s+)?utilities\s+(?:are\s+)?included\b"), Pat(r"\bincludes?\s+(?:all\s+)?utilities\b"))),
    Feature("prewar", "Pre-war", ("prewar", "pre_war"), (Pat(r"\bpre[\s-]*war\b"),)),
    Feature("natural_light", "Natural light", ("natural_light", "sunny", "bright", "sunlight", "light"),
            (Pat(r"\b(?:natural|abundant|tons\s+of|lots\s+of|plenty\s+of|great|beautiful|amazing|excellent)\s+(?:natural\s+)?(?:light|sunlight|sun)\b"),
             Pat(r"\bsun[\s-]*(?:drenched|filled|lit|soaked|flooded)\b"), Pat(r"\b(?:bright|sunny)\b"))),
    Feature("views", "Views", ("views", "view", "city_view", "skyline_view"),
            (Pat(r"\b(?:skyline|city|water|river|park|manhattan|bridge|open|unobstructed|panoramic|sweeping)\s+views?\b"),),
            tags=("views",)),
]

_BY_NAME: Dict[str, Feature] = {}


def norm_name(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", (name or "").lower()).strip("_")


def _compile(p: Pat) -> Tuple[Pattern, Optional[Pattern], Optional[Pattern]]:
    return (
        re.compile(p.regex, re.I),
        re.compile(r"(?:" + p.before + r")[\s\W]*$", re.I) if p.before else None,
        re.compile(r"^[\s\W]*(?:" + p.after + r")", re.I) if p.after else None,
    )


for _f in FEATURES:
    _f._compiled = [_compile(p) for p in _f.text]
    _f._compiled_amenity = [_compile(p) for p in (_f.amenity if _f.amenity is not None else _f.text)]
    for _alias in (_f.name,) + tuple(_f.aliases):
        _BY_NAME.setdefault(norm_name(_alias), _f)


def lookup(name: str) -> Optional[Feature]:
    return _BY_NAME.get(norm_name(name))


def all_features() -> List[Feature]:
    return list(FEATURES)


# ---------------------------------------------------------------- negation handling

_CLAUSE_BREAK = re.compile(r"[.;:!?\n\r•|()\[\]*]|,|\s[-–—]\s|\b(?:and|but|plus|with|also|while|whereas)\b", re.I)
_NEG = re.compile(
    r"(?:\b(?:no|not|without|lacks?|lacking|non|never|none|nor|cannot|unavailable)\b|n['’]t\b)", re.I)
_NEG_AFTER = re.compile(
    r"^\s*(?:[:\-–—]\s*)?(?:no\b|none\b|n/a\b|unavailable\b|not\s+(?:included|available|provided|allowed|permitted|in)\b|"
    r"(?:is|are)\s+not\b)", re.I)


def _is_negated(text: str, start: int, end: int) -> bool:
    pre = text[max(0, start - 60):start]
    last = None
    for last in _CLAUSE_BREAK.finditer(pre):
        pass
    if last is not None:
        pre = pre[last.end():]
    if _NEG.search(pre):
        return True
    return bool(_NEG_AFTER.match(text[end:end + 40]))


def _snippet(text: str, start: int, end: int, width: int = 60) -> str:
    a = max(0, start - width)
    b = min(len(text), end + width)
    s = re.sub(r"\s+", " ", text[a:b]).strip()
    return ("…" if a > 0 else "") + s + ("…" if b < len(text) else "")


def _scan(compiled, text: str, negatable: bool, limit: int = 2) -> List[Tuple[int, int]]:
    hits: List[Tuple[int, int]] = []
    if not text:
        return hits
    for rx, before, after in compiled:
        for m in rx.finditer(text):
            s, e = m.start(), m.end()
            if before is not None and before.search(text[max(0, s - 40):s]):
                continue
            if after is not None and after.match(text[e:e + 50]):
                continue
            if negatable and _is_negated(text, s, e):
                continue
            hits.append((s, e))
            if len(hits) >= limit:
                return hits
    return hits


def find_feature(feature: Feature, description: str, amenities: Sequence[str], tags: Iterable[str],
                 title: str = "", _seen: Optional[set] = None) -> List[Evidence]:
    seen = _seen if _seen is not None else set()
    if feature.name in seen:
        return []
    seen.add(feature.name)
    out: List[Evidence] = []
    tagset = set(tags or ())
    for t in feature.tags:
        if t in tagset:
            out.append(Evidence(feature.label, feature.label, "tag"))
            break
    if not out:
        for a in amenities or ():
            if _scan(feature._compiled_amenity, a, feature.negatable, 1):
                out.append(Evidence(feature.label, a, "amenities"))
                break
    if not out:
        for text in (title, description):
            hits = _scan(feature._compiled, text or "", feature.negatable, 1)
            if hits:
                s, e = hits[0]
                out.append(Evidence(feature.label, _snippet(text, s, e), "description"))
                break
    if not out:
        for sub in feature.any_of:
            f2 = lookup(sub)
            if f2 is not None:
                ev = find_feature(f2, description, amenities, tags, title, seen)
                if ev:
                    out.extend(ev)
                    break
    return out


def phrase_regex(phrase: str) -> Optional[Pattern]:
    words = re.findall(r"[^\W_]+", phrase or "")
    if not words:
        return None
    body = r"[\s\-_/.]*".join(re.escape(w) for w in words)
    if words[-1].isalpha() and len(words[-1]) > 2:
        body += r"(?:s|es)?"
    return re.compile(r"(?<![^\W_])" + body + r"(?![^\W_])", re.I)


def find_phrase(rx: Optional[Pattern], label: str, description: str, amenities: Sequence[str],
                title: str = "") -> List[Evidence]:
    if rx is None:
        return []
    compiled = [(rx, None, None)]
    for a in amenities or ():
        if _scan(compiled, a, True, 1):
            return [Evidence(label, a, "amenities")]
    for text in (title, description):
        hits = _scan(compiled, text or "", True, 1)
        if hits:
            s, e = hits[0]
            return [Evidence(label, _snippet(text, s, e), "description")]
    return []


def match_spans(feature: Optional[Feature], rx: Optional[Pattern], text: str,
                _seen: Optional[set] = None) -> List[Tuple[int, int]]:
    """All (non-negated) match positions of a feature or phrase in `text`, for highlighting."""
    if not text:
        return []
    if feature is None:
        return _scan([(rx, None, None)], text, True, 50) if rx is not None else []
    seen = _seen if _seen is not None else set()
    if feature.name in seen:
        return []
    seen.add(feature.name)
    spans = _scan(feature._compiled, text, feature.negatable, 50)
    for sub in feature.any_of:
        f2 = lookup(sub)
        if f2 is not None:
            spans += match_spans(f2, None, text, seen)
    return spans


def catalog() -> List[dict]:
    return [{"name": f.name, "label": f.label, "aliases": [a for a in f.aliases if a != f.name]} for f in FEATURES]
