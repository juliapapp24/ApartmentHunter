"""Address normalization used to recognize the same apartment across sites."""
from __future__ import annotations

import re
from typing import Tuple

_SUFFIXES = {
    "street": "st", "str": "st", "st": "st",
    "avenue": "ave", "av": "ave", "ave": "ave", "aven": "ave", "avenu": "ave",
    "place": "pl", "pl": "pl",
    "road": "rd", "rd": "rd",
    "boulevard": "blvd", "blvd": "blvd", "boul": "blvd",
    "parkway": "pkwy", "pkwy": "pkwy", "pky": "pkwy",
    "drive": "dr", "dr": "dr",
    "court": "ct", "ct": "ct",
    "lane": "ln", "ln": "ln",
    "terrace": "ter", "ter": "ter", "terr": "ter",
    "highway": "hwy", "hwy": "hwy",
    "expressway": "expy", "expy": "expy",
    "square": "sq", "sq": "sq",
    "plaza": "plz", "plz": "plz",
    "crescent": "cres", "cres": "cres",
    "turnpike": "tpke", "tpke": "tpke",
    "circle": "cir", "cir": "cir",
    "alley": "aly",
    "saint": "st",
    "fort": "ft",
    "mount": "mt",
}
_DIRS = {"east": "e", "west": "w", "north": "n", "south": "s"}
_ORD_WORDS = {
    "first": "1", "second": "2", "third": "3", "fourth": "4", "fifth": "5", "sixth": "6",
    "seventh": "7", "eighth": "8", "ninth": "9", "tenth": "10", "eleventh": "11", "twelfth": "12",
}

_UNIT_RE = re.compile(
    r"""^(?P<street>.*?\S)\s*,?\s+
        (?:
            (?:\#|apt\.?|apartment|unit|ste\.?|suite|fl\.?|flr\.?|floor|rm\.?|room)\s*\#?\s*
                (?P<unit>(?:penthouse|ph)\s*[A-Za-z0-9\-]*|[A-Za-z0-9][A-Za-z0-9\-]*)
          | \#\s*(?P<unit2>[A-Za-z0-9][A-Za-z0-9\-]*)
        )\s*$""",
    re.I | re.X,
)


def split_unit(street: str) -> Tuple[str, str]:
    """Split '123 Main St APT 4B' into ('123 Main St', '4B')."""
    s = (street or "").strip()
    m = _UNIT_RE.match(s)
    if not m:
        return s, ""
    return m.group("street").strip(" ,"), (m.group("unit") or m.group("unit2") or "").strip()


def normalize_unit(unit: str) -> str:
    u = (unit or "").upper().strip()
    if not u:
        return ""
    u = re.sub(r"^(?:#|APT\.?|APARTMENT|UNIT|STE\.?|SUITE|NO\.?)\s*", "", u)
    u = u.replace("#", "")
    u = re.sub(r"[\s\-\.]", "", u)
    u = u.replace("PENTHOUSE", "PH")
    m = re.fullmatch(r"(?:FLOOR|FLR|FL)(\d+)", u) or re.fullmatch(r"(\d+)(?:ST|ND|RD|TH)?(?:FLOOR|FLR|FL)", u)
    if m:
        u = m.group(1)
    u = re.sub(r"^0+(?=\d)", "", u)
    return u


def normalize_street(street: str) -> str:
    s = (street or "").lower()
    s = re.sub(r"[.,'’]", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    if not s:
        return ""
    out = []
    for i, tok in enumerate(s.split(" ")):
        if i == 0 and re.fullmatch(r"\d+[a-z]?(?:-\d+[a-z]?)?", tok):
            out.append(tok.replace("-", ""))  # Queens-style '24-11' == '2411'
            continue
        tok = _ORD_WORDS.get(tok, tok)
        m = re.fullmatch(r"(\d+)(?:st|nd|rd|th)", tok)
        if m:
            tok = m.group(1)
        tok = _DIRS.get(tok, tok)
        tok = _SUFFIXES.get(tok, tok)
        out.append(tok)
    return " ".join(out)


def address_key(street: str, unit: str) -> str:
    return f"{normalize_street(street)}|{normalize_unit(unit)}"
