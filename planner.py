"""Turns a query into site search parameters and decides which listings need details downloaded."""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Tuple

from .models import Group, Listing
from .query import Query

MAX_BEDS_PROBE = 5  # 5 means "5 or more"


@dataclass
class SearchScope:
    price_min: Optional[int]
    price_max: Optional[int]
    beds_min: Optional[int]
    beds_max: Optional[int]  # None = no upper limit
    feasible: bool = True

    def describe(self) -> str:
        def beds(b: Optional[int]) -> str:
            return "studio" if b == 0 else str(b)
        if not self.feasible:
            return "no bedroom count can match the query"
        bed_txt = "any beds" if self.beds_min in (None, 0) and self.beds_max is None else (
            f"{beds(self.beds_min)}+ beds" if self.beds_max is None else
            (f"{beds(self.beds_min)} beds" if self.beds_min == self.beds_max else f"{beds(self.beds_min)}-{beds(self.beds_max)} beds"))
        return f"${self.price_min or 0:,}-${self.price_max or 0:,}, {bed_txt}"


class _Probe:
    """A hypothetical listing with only the bedroom count known."""

    def __init__(self, beds: int):
        self.beds = beds

    def num(self, f: str):
        if f == "beds":
            return (self.beds, self.beds) if self.beds < MAX_BEDS_PROBE else (MAX_BEDS_PROBE, 99)
        return None

    def text_field(self, f: str):
        return None

    def boolean(self, f: str):
        return None

    def has_term(self, term):
        return None, []


def search_scope(query: Query, price_min: Optional[int], price_max: Optional[int]) -> SearchScope:
    feasible = [b for b in range(0, MAX_BEDS_PROBE + 1) if query.evaluate(_Probe(b)) is not False]
    if not feasible:
        return SearchScope(price_min, price_max, None, None, feasible=False)
    lo, hi = min(feasible), max(feasible)
    return SearchScope(price_min, price_max, lo, None if hi >= MAX_BEDS_PROBE else hi)


def in_price_range(g: Group, price_min: Optional[int], price_max: Optional[int]) -> bool:
    iv = g.price_interval()
    if iv is None:
        return False
    lo, hi = iv
    if price_max is not None and lo > price_max:
        return False
    if price_min is not None and hi < price_min:
        return False
    return True


def over_commute(g: Group, commute_max: Optional[int]) -> bool:
    """True only when the commute is known to exceed the limit (unknown commutes are kept)."""
    if not commute_max:
        return False
    iv = g.commute_minutes()
    return iv is not None and iv[0] > commute_max


def detail_candidates(groups: List[Group], query: Query, price_min: Optional[int], price_max: Optional[int],
                      limit: int, include_matches: bool = True, commute_max: Optional[int] = None) -> List[Listing]:
    """Listings whose details we should download, most useful first.

    1. Groups whose match is still undecided (e.g. has(den) on a listing without a description).
    2. Groups that already match but have no details (to show the full description / floor plans).
    3. Duplicate copies whose search result only showed a thumbnail: their page may have more photos,
       which can change which site's listing is shown.
    """
    undecided: List[Tuple[str, Listing]] = []
    matched: List[Tuple[str, Listing]] = []
    photo_check: List[Tuple[str, Listing]] = []
    for g in groups:
        if not in_price_range(g, price_min, price_max) or over_commute(g, commute_max):
            continue
        v = query.evaluate(g)
        if v is False:
            continue
        stamp = g.listed_at or g.first_seen or ""
        target: Optional[Listing] = None
        if g.winner.kind == "building":
            target = None if g.winner.has_details else g.winner
        elif not g.details_complete:
            target = g.winner
        elif v is None:
            target = next((m for m in g.members if not m.has_details), None)
        if target is not None:
            (undecided if v is None else matched).append((stamp, target))
        partial = next((m for m in g.members if m.extra.get("partial_photos") and not m.has_details
                        and m is not target), None)
        if partial is not None:
            photo_check.append((stamp, partial))
    for bucket in (undecided, matched, photo_check):
        bucket.sort(key=lambda t: t[0], reverse=True)
    out = [l for _, l in undecided]
    if include_matches:
        out += [l for _, l in matched] + [l for _, l in photo_check]
    return out[:limit]
