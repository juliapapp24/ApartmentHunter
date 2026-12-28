"""Group listings from different sites that describe the same apartment."""
from __future__ import annotations

import re
from collections import defaultdict
from typing import Dict, List, Optional

from .address import normalize_street, normalize_unit
from .models import Group, Listing


def _price(l: Listing) -> Optional[int]:
    return l.price_min if l.price_min is not None else l.price_max


def _zip_ok(a: Listing, b: Listing) -> bool:
    return not a.zip or not b.zip or a.zip[:5] == b.zip[:5]


def _similar(a: Listing, b: Listing) -> bool:
    """Same apartment when at least one side has no unit number: same beds and price within 5%."""
    if not _zip_ok(a, b):
        return False
    if a.beds_min is not None and b.beds_min is not None and a.beds_min != b.beds_min:
        return False
    pa, pb = _price(a), _price(b)
    if pa and pb and abs(pa - pb) > 0.05 * max(pa, pb):
        return False
    return True


def _zip5(members: List[Listing]) -> str:
    return min((m.zip[:5] for m in members if m.zip), default="")


def build_groups(listings: List[Listing], marks: Optional[Dict[str, str]] = None, commute=None) -> List[Group]:
    """Cluster listings by normalized street address + unit.

    A listing without a unit number joins another site's listing at the same address only when the match is
    unambiguous on both sides: same beds, price within 5%, and no lookalike that it could be confused with.
    `commute` (a CommuteView) lets each group report its transit commute.
    """
    def make(members: List[Listing], key: str) -> Group:
        return Group(members, key=key, marks=marks, commute=commute)

    groups: List[Group] = []
    by_street: Dict[str, List[Listing]] = defaultdict(list)
    for l in listings:
        if l.kind == "building":
            groups.append(make([l], l.key))
            continue
        sk = normalize_street(l.street)
        if not sk or not re.match(r"^\d", sk):
            groups.append(make([l], l.key))
            continue
        by_street[sk].append(l)

    for sk, items in by_street.items():
        clusters: List[List[Listing]] = []
        no_unit: List[Listing] = []
        by_unit: Dict[str, List[List[Listing]]] = defaultdict(list)
        for l in items:
            u = normalize_unit(l.unit)
            if not u:
                no_unit.append(l)
                continue
            for c in by_unit[u]:
                if all(_zip_ok(l, m) for m in c):
                    c.append(l)
                    break
            else:
                c = [l]
                by_unit[u].append(c)
                clusters.append(c)

        def has_twin(l: Listing) -> bool:
            # The same site lists a lookalike at this address, so we can't tell which one matches.
            return any(o is not l and o.source == l.source and _similar(l, o) for o in no_unit)

        rest: List[Listing] = []
        for l in no_unit:
            cands = [c for c in clusters
                     if all(m.source != l.source for m in c) and any(_similar(l, m) for m in c)]
            if len(cands) == 1 and not has_twin(l):
                cands[0].append(l)
            else:
                rest.append(l)

        # Pair unit-less listings across sites when each is the other's only lookalike on that site.
        parent = {id(l): id(l) for l in rest}
        sources = {id(l): {l.source} for l in rest}

        def find(x: int) -> int:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def partners(l: Listing, src: str) -> List[Listing]:
            return [m for m in rest if m is not l and m.source == src and _similar(l, m)]

        for l in rest:
            for src in {m.source for m in rest} - {l.source}:
                ps = partners(l, src)
                if len(ps) == 1 and partners(ps[0], l.source) == [l]:
                    a, b = find(id(l)), find(id(ps[0]))
                    if a != b and not (sources[a] & sources[b]):
                        parent[b] = a
                        sources[a] |= sources[b]
        loose: Dict[int, List[Listing]] = defaultdict(list)
        for l in rest:
            loose[find(id(l))].append(l)

        for c in clusters:
            groups.append(make(c, f"{sk}|{normalize_unit(c[0].unit)}|{_zip5(c)}"))
        loose_list = list(loose.values())
        for c in loose_list:
            key = f"{sk}||{_zip5(c)}" if len(loose_list) == 1 else f"{sk}|~{min(m.key for m in c)}"
            groups.append(make(c, key))
    return groups
