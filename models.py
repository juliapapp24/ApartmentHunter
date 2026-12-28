from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from .config import SOURCE_PRIORITY

LISTING_FIELDS = (
    "source", "source_id", "url", "kind", "parent_id", "street", "unit", "borough", "neighborhood", "zip",
    "lat", "lng", "price_min", "price_max", "beds_min", "beds_max", "baths", "sqft", "title", "description",
    "description_full", "amenities", "tags", "photos", "photo_count", "floorplans", "available", "no_fee",
    "furnished", "listed_at", "details_at", "first_seen", "last_seen", "active", "extra",
)
JSON_FIELDS = ("amenities", "tags", "photos", "floorplans", "extra")
BOOL_FIELDS = ("description_full", "active")
TRISTATE_FIELDS = ("no_fee", "furnished")
_UNSET = object()


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def parse_iso(s: Optional[str]) -> Optional[datetime]:
    if not s:
        return None
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        try:
            d = datetime.strptime(s[:10], "%Y-%m-%d")
        except ValueError:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d


@dataclass
class Listing:
    source: str
    source_id: str
    url: str = ""
    kind: str = "unit"  # 'unit' or 'building' (a multi-unit placeholder that is expanded into units)
    parent_id: Optional[str] = None
    street: str = ""
    unit: str = ""
    borough: str = ""
    neighborhood: str = ""
    zip: str = ""
    lat: Optional[float] = None
    lng: Optional[float] = None
    price_min: Optional[int] = None
    price_max: Optional[int] = None
    beds_min: Optional[float] = None
    beds_max: Optional[float] = None
    baths: Optional[float] = None
    sqft: Optional[int] = None
    title: str = ""
    description: str = ""
    description_full: bool = False
    amenities: List[str] = field(default_factory=list)
    tags: List[str] = field(default_factory=list)
    photos: List[Dict[str, str]] = field(default_factory=list)  # {"url": full, "thumb": small, "caption": ...}
    photo_count: int = 0
    floorplans: List[Dict[str, str]] = field(default_factory=list)
    available: str = ""
    no_fee: Optional[bool] = None
    furnished: Optional[bool] = None
    listed_at: str = ""
    details_at: Optional[str] = None
    first_seen: str = ""
    last_seen: str = ""
    active: bool = True
    extra: Dict[str, Any] = field(default_factory=dict)

    @property
    def key(self) -> str:
        return f"{self.source}:{self.source_id}"

    @property
    def address(self) -> str:
        return f"{self.street} #{self.unit}".strip() if self.unit else self.street

    @property
    def has_details(self) -> bool:
        return bool(self.details_at) or self.description_full

    def to_row(self) -> Dict[str, Any]:
        d = asdict(self)
        for k in JSON_FIELDS:
            d[k] = json.dumps(d[k])
        for k in BOOL_FIELDS:
            d[k] = 1 if d[k] else 0
        for k in TRISTATE_FIELDS:
            d[k] = None if d[k] is None else (1 if d[k] else 0)
        return d

    @classmethod
    def from_row(cls, row) -> "Listing":
        d = {k: row[k] for k in LISTING_FIELDS}
        for k in JSON_FIELDS:
            try:
                d[k] = json.loads(d[k]) if d[k] else ({} if k == "extra" else [])
            except (TypeError, ValueError):
                d[k] = {} if k == "extra" else []
        for k in BOOL_FIELDS:
            d[k] = bool(d[k])
        for k in TRISTATE_FIELDS:
            d[k] = None if d[k] is None else bool(d[k])
        for k in ("url", "street", "unit", "borough", "neighborhood", "zip", "title", "description",
                  "available", "listed_at", "first_seen", "last_seen", "kind"):
            d[k] = d[k] or ""
        return cls(**d)


class Group:
    """One apartment, possibly listed on several sites. This is what queries are evaluated against."""

    def __init__(self, members: List[Listing], key: str = "", marks: Optional[Dict[str, str]] = None,
                 commute=None):
        self.members = sorted(members, key=_winner_sort_key, reverse=True)
        self.winner = self.members[0]
        self.key = key or self.winner.key
        self.mark = (marks or {}).get(self.key, "")
        self.commute = commute  # a commute.CommuteView, or None when no commute address is set up
        self._commute_info: Any = _UNSET
        self._has_cache: Dict[int, Tuple[Optional[bool], list]] = {}

    # -- helpers
    def _first(self, attr: str):
        for m in self.members:
            v = getattr(m, attr)
            if v not in (None, "", [], {}):
                return v
        return None

    def coords(self) -> Optional[Tuple[float, float]]:
        for m in self.members:
            if m.lat is not None and m.lng is not None and 40.3 < m.lat < 41.3 and -74.6 < m.lng < -73.3:
                return m.lat, m.lng
        return None

    def commute_info(self) -> Optional[Tuple[Optional[int], int]]:
        """(door-to-door seconds or None if over the limit, boarding stop); None when unknown."""
        if self._commute_info is _UNSET:
            c = self.coords()
            self._commute_info = None if (self.commute is None or c is None) else self.commute.lookup(*c)
        return self._commute_info

    def commute_minutes(self) -> Optional[Tuple[int, int]]:
        """Commute as an interval in minutes: exact, (horizon+1, ∞) when longer than we search, None if unknown."""
        info = self.commute_info()
        if info is None:
            return None
        secs = info[0]
        if secs is None:
            return (self.commute.horizon // 60 + 1, 100000)
        m = int(round(secs / 60.0))
        return (m, m)

    @property
    def any_details(self) -> bool:
        return any(m.has_details for m in self.members)

    @property
    def details_complete(self) -> bool:
        """Enough detail to rule things out: the displayed listing's own details (or every site's)."""
        return self.winner.has_details or all(m.has_details for m in self.members)

    @property
    def floorplans(self) -> List[Dict[str, str]]:
        seen, out = set(), []
        for m in self.members:
            for fp in m.floorplans:
                if fp.get("url") and fp["url"] not in seen:
                    seen.add(fp["url"])
                    out.append(dict(fp, source=m.source))
        return out

    @property
    def first_seen(self) -> str:
        vals = [m.first_seen for m in self.members if m.first_seen]
        return min(vals) if vals else ""

    @property
    def listed_at(self) -> str:
        vals = [m.listed_at for m in self.members if m.listed_at]
        return min(vals) if vals else self.first_seen

    def price_interval(self) -> Optional[Tuple[float, float]]:
        w = self.winner
        lo = w.price_min if w.price_min is not None else self._first("price_min")
        hi = w.price_max if w.price_max is not None else lo
        if lo is None:
            return None
        return (lo, hi if hi is not None and hi >= lo else lo)

    # -- query subject protocol
    def num(self, f: str) -> Optional[Tuple[float, float]]:
        w = self.winner
        if f == "price":
            return self.price_interval()
        if f == "beds":
            lo = w.beds_min if w.beds_min is not None else self._first("beds_min")
            if lo is None:
                return None
            hi = w.beds_max if w.beds_max is not None and w.beds_max >= lo else lo
            return (lo, hi)
        if f == "baths":
            v = w.baths if w.baths is not None else self._first("baths")
            return None if v is None else (v, v)
        if f == "sqft":
            v = w.sqft or self._first("sqft")
            return None if not v else (v, v)
        if f == "photos":
            return (w.photo_count, w.photo_count)
        if f == "commute":
            return self.commute_minutes()
        if f == "floorplans":
            n = len(self.floorplans)
            if n == 0 and not self.details_complete:
                return None
            return (n, n)
        if f == "days":
            d = parse_iso(self.listed_at)
            if d is None:
                return None
            days = max(0.0, (datetime.now(timezone.utc) - d).total_seconds() / 86400.0)
            return (round(days, 1), round(days, 1))
        return None

    def text_field(self, f: str) -> Optional[str]:
        w = self.winner
        if f == "borough":
            return w.borough or None
        if f == "neighborhood":
            return w.neighborhood or self._first("neighborhood")
        if f == "source":
            return w.source
        if f == "sites":
            return ", ".join(sorted({m.source for m in self.members}))
        if f == "address":
            return w.address
        if f == "zip":
            return w.zip or self._first("zip")
        if f == "unit":
            return w.unit or self._first("unit") or ""
        if f == "description":
            if not self.details_complete:
                return None  # only a preview so far; more text could change the answer
            return "\n".join(m.description for m in self.members if m.description)
        return None

    def boolean(self, f: str) -> Optional[bool]:
        if f == "no_fee":
            vals = [m.no_fee for m in self.members if m.no_fee is not None]
            if any(vals):
                return True
            from .query import make_term  # local import to avoid a cycle
            v, _ = self.has_term(make_term("no_fee"))
            if v:
                return True
            return False if vals else v
        if f == "has_floorplan":
            r = self.num("floorplans")
            return None if r is None else r[0] > 0
        if f == "favorite":
            return self.mark == "fav"
        if f == "new":
            d = parse_iso(self.first_seen)
            return bool(d and datetime.now(timezone.utc) - d < timedelta(hours=48))
        if f == "details_loaded":
            return self.details_complete
        return None

    def has_term(self, term) -> Tuple[Optional[bool], list]:
        k = id(term)
        hit = self._has_cache.get(k)
        if hit is not None:
            return hit
        evidence = []
        for m in self.members:
            ev = _member_term(m, term)
            evidence.extend(ev)
            if evidence:
                break
        if evidence:
            res = (True, evidence)
        else:
            res = (False if self.details_complete else None, [])
        self._has_cache[k] = res
        return res


_TERM_CACHE: Dict[tuple, list] = {}


def _member_term(m: Listing, term) -> list:
    """Keyword/amenity matches for one listing, cached across requests."""
    key = (m.key, m.details_at or "", hash(m.description), hash(tuple(m.amenities)), tuple(m.tags), term.raw.lower(),
           term.feature.name if term.feature is not None else "")
    ev = _TERM_CACHE.get(key)
    if ev is None:
        ev = term.find(m.description, m.amenities, m.tags, m.title)
        for e in ev:
            e.source = m.source
        if len(_TERM_CACHE) > 300000:
            _TERM_CACHE.clear()
        _TERM_CACHE[key] = ev
    return ev


def _winner_sort_key(m: Listing):
    # Most photos wins; ties go to StreetEasy > Zillow > Redfin.
    return (m.photo_count or 0, SOURCE_PRIORITY.get(m.source, 0), 1 if m.has_details else 0, m.last_seen or "")
