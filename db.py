"""SQLite storage for listings, saved filters, settings and favorites."""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple

from . import config
from .address import normalize_street
from .models import LISTING_FIELDS, Listing, now_iso, parse_iso

SCHEMA = """
CREATE TABLE IF NOT EXISTS listings (
    source TEXT NOT NULL,
    source_id TEXT NOT NULL,
    url TEXT, kind TEXT NOT NULL DEFAULT 'unit', parent_id TEXT,
    street TEXT, unit TEXT, borough TEXT, neighborhood TEXT, zip TEXT,
    lat REAL, lng REAL,
    price_min INTEGER, price_max INTEGER, beds_min REAL, beds_max REAL, baths REAL, sqft INTEGER,
    title TEXT, description TEXT, description_full INTEGER NOT NULL DEFAULT 0,
    amenities TEXT, tags TEXT, photos TEXT, photo_count INTEGER NOT NULL DEFAULT 0, floorplans TEXT,
    available TEXT, no_fee INTEGER, furnished INTEGER, listed_at TEXT,
    details_at TEXT, first_seen TEXT, last_seen TEXT, active INTEGER NOT NULL DEFAULT 1,
    extra TEXT,
    PRIMARY KEY (source, source_id)
);
CREATE INDEX IF NOT EXISTS idx_listings_active ON listings(active, borough);
CREATE INDEX IF NOT EXISTS idx_listings_parent ON listings(source, parent_id);
CREATE TABLE IF NOT EXISTS filters (name TEXT PRIMARY KEY, expression TEXT NOT NULL, updated_at TEXT);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS marks (key TEXT PRIMARY KEY, mark TEXT NOT NULL, updated_at TEXT);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, started_at TEXT, finished_at TEXT, status TEXT, summary TEXT
);
"""

_init_lock = threading.Lock()
_initialized: set = set()


def db_path() -> Path:
    return config.DB_PATH


def _begin_write(conn: sqlite3.Connection) -> None:
    """Take the write lock *before* reading, so read-merge-write updates can't race each other."""
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")


@contextmanager
def session(path: Optional[Path] = None) -> Iterator[sqlite3.Connection]:
    p = Path(path or db_path())
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        key = str(p)
        if key not in _initialized:
            with _init_lock:
                if key not in _initialized:
                    conn.execute("PRAGMA journal_mode=WAL")
                    conn.executescript(SCHEMA)
                    _seed_defaults(conn)
                    _backfill_unit_coords(conn)
                    _initialized.add(key)
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _backfill_unit_coords(conn: sqlite3.Connection) -> None:
    """Units saved from a building page before v1.1 have no location; give them their building's when they're
    on the same street (a complex can span several streets; those units get theirs from their own page)."""
    conn.execute(
        "UPDATE listings SET "
        "lat = (SELECT p.lat FROM listings p WHERE p.source = listings.source AND p.source_id = listings.parent_id), "
        "lng = (SELECT p.lng FROM listings p WHERE p.source = listings.source AND p.source_id = listings.parent_id) "
        "WHERE (lat IS NULL OR lng IS NULL) AND parent_id IS NOT NULL AND EXISTS ("
        "SELECT 1 FROM listings p WHERE p.source = listings.source AND p.source_id = listings.parent_id "
        "AND p.lat IS NOT NULL AND p.lng IS NOT NULL "
        "AND (listings.street = '' OR p.street = '' OR lower(listings.street) = lower(p.street)))")
    conn.commit()


def _seed_defaults(conn: sqlite3.Connection) -> None:
    if conn.execute("SELECT COUNT(*) FROM filters").fetchone()[0] == 0 and \
            conn.execute("SELECT COUNT(*) FROM settings WHERE key='seeded'").fetchone()[0] == 0:
        for name, expr in config.DEFAULT_FILTERS.items():
            conn.execute("INSERT OR IGNORE INTO filters(name, expression, updated_at) VALUES (?,?,?)", (name, expr, now_iso()))
        conn.execute("INSERT OR REPLACE INTO settings(key, value) VALUES ('seeded', '1')")
    conn.commit()


# ---------------------------------------------------------------- listings

_COLS = ", ".join(LISTING_FIELDS)
_PLACEHOLDERS = ", ".join("?" for _ in LISTING_FIELDS)


def _insert(conn: sqlite3.Connection, l: Listing) -> None:
    row = l.to_row()
    conn.execute(f"INSERT OR REPLACE INTO listings ({_COLS}) VALUES ({_PLACEHOLDERS})", [row[k] for k in LISTING_FIELDS])


def get_listing(conn: sqlite3.Connection, source: str, source_id: str) -> Optional[Listing]:
    row = conn.execute("SELECT * FROM listings WHERE source=? AND source_id=?", (source, source_id)).fetchone()
    return Listing.from_row(row) if row else None


def load_listings(conn: sqlite3.Connection, boroughs: Optional[Iterable[str]] = None,
                  sources: Optional[Iterable[str]] = None, active_only: bool = True) -> List[Listing]:
    """`None` means no restriction; an empty list means nothing is selected."""
    sql = "SELECT * FROM listings WHERE 1=1"
    args: List[Any] = []
    if active_only:
        sql += " AND active=1"
    for column, values in (("borough", boroughs), ("source", sources)):
        if values is None:
            continue
        vals = list(values)
        if not vals:
            return []
        sql += f" AND {column} IN ({','.join('?' for _ in vals)})"
        args += vals
    out = []
    for row in conn.execute(sql, args):
        l = Listing.from_row(row)
        if l.kind == "building" and l.extra.get("expanded"):
            continue  # represented by its units
        out.append(l)
    return out


def merge_summary(old: Listing, new: Listing, now: str) -> Listing:
    """Fold fresh search-result data into an existing row without losing downloaded details."""
    m = Listing(**{k: getattr(old, k) for k in LISTING_FIELDS})
    for attr in ("url", "street", "borough", "zip", "title", "available", "listed_at"):
        v = getattr(new, attr)
        if v:
            setattr(m, attr, v)
    for attr in ("unit", "neighborhood"):
        if getattr(new, attr) and not (old.has_details and getattr(old, attr)):
            setattr(m, attr, getattr(new, attr))
    for attr in ("lat", "lng", "price_min", "price_max", "beds_min", "beds_max", "no_fee", "furnished"):
        v = getattr(new, attr)
        if v is not None:
            setattr(m, attr, v)
    for attr in ("baths", "sqft"):
        v = getattr(new, attr)
        if v:
            setattr(m, attr, v)
    if new.description and not old.description_full:
        m.description = new.description
        m.description_full = new.description_full
    if new.photos and (not old.has_details or len(new.photos) > len(old.photos)):
        m.photos = new.photos
    m.photo_count = len(m.photos) if m.photos else max(new.photo_count, 0)
    if not old.floorplans and new.floorplans:
        m.floorplans = new.floorplans
    if not old.has_details:
        if new.amenities:
            m.amenities = new.amenities
        if new.tags:
            m.tags = new.tags
    else:
        m.tags = sorted(set(old.tags) | set(new.tags))
    m.kind = new.kind or old.kind
    m.parent_id = old.parent_id or new.parent_id
    m.extra = dict(old.extra, **new.extra)
    m.last_seen = now
    m.active = True
    return m


def upsert_summary(conn: sqlite3.Connection, l: Listing, now: Optional[str] = None) -> str:
    now = now or now_iso()
    _begin_write(conn)
    old = get_listing(conn, l.source, l.source_id)
    if old is None:
        l.first_seen = l.first_seen or now
        l.last_seen = now
        l.active = True
        if l.photos and not l.photo_count:
            l.photo_count = len(l.photos)
        _insert(conn, l)
        return "new"
    merged = merge_summary(old, l, now)
    if old.kind != l.kind:
        # A building now has a single unit left (or a unit became a multi-unit building): start over.
        if old.kind == "building":
            conn.execute("UPDATE listings SET active=0 WHERE source=? AND parent_id=?", (l.source, l.source_id))
        merged.details_at = None
        merged.description_full = False
        merged.description = l.description
        merged.amenities, merged.tags, merged.floorplans = list(l.amenities), list(l.tags), list(l.floorplans)
        merged.photos, merged.photo_count = list(l.photos), l.photo_count
        merged.extra.pop("expanded", None)
        merged.extra.pop("unit_count", None)
    if merged.kind == "building" and merged.extra.get("expanded"):
        # Re-check a building's available units every few days.
        d = parse_iso(merged.details_at)
        if d is None or (datetime.now(timezone.utc) - d).days >= 3:
            merged.extra["expanded"] = False
            merged.details_at = None
            merged.description_full = False
    _insert(conn, merged)
    if merged.kind == "building" and merged.extra.get("expanded"):
        conn.execute("UPDATE listings SET last_seen=? WHERE source=? AND parent_id=? AND active=1",
                     (now, l.source, l.source_id))
    return "updated"


def save_details(conn: sqlite3.Connection, l: Listing, now: Optional[str] = None) -> None:
    """Store a listing whose full details were downloaded (overwrites summary data)."""
    now = now or now_iso()
    _begin_write(conn)
    old = get_listing(conn, l.source, l.source_id)
    if old is not None:
        l.first_seen = old.first_seen or now
        l.parent_id = l.parent_id or old.parent_id
        for attr in ("lat", "lng", "zip", "neighborhood", "borough", "listed_at", "available", "title", "street"):
            if not getattr(l, attr) and getattr(old, attr):
                setattr(l, attr, getattr(old, attr))
        for attr in ("price_min", "price_max", "beds_min", "beds_max", "baths", "sqft", "no_fee", "furnished"):
            if getattr(l, attr) is None and getattr(old, attr) is not None:
                setattr(l, attr, getattr(old, attr))
        if not l.unit and old.unit:
            l.unit = old.unit
        if len(old.photos) > len(l.photos):
            l.photos = old.photos
        if not l.floorplans and old.floorplans:
            l.floorplans = old.floorplans
        l.tags = sorted(set(l.tags) | set(old.tags))
        l.extra = dict(old.extra, **l.extra)
    else:
        l.first_seen = l.first_seen or now
    l.photo_count = len(l.photos) if l.photos else l.photo_count
    l.details_at = now
    l.description_full = True
    l.last_seen = now
    l.active = True
    _insert(conn, l)


def save_building_units(conn: sqlite3.Connection, parent: Listing, units: List[Listing], now: Optional[str] = None) -> None:
    """Replace a building placeholder by its individual units."""
    now = now or now_iso()
    _begin_write(conn)
    old = get_listing(conn, parent.source, parent.source_id)
    lat = parent.lat if parent.lat is not None else (old.lat if old else None)
    lng = parent.lng if parent.lng is not None else (old.lng if old else None)
    street = parent.street or (old.street if old else "")
    keep = set()
    for u in units:
        u.parent_id = parent.source_id
        u.borough = u.borough or parent.borough
        u.neighborhood = u.neighborhood or parent.neighborhood
        known = get_listing(conn, u.source, u.source_id)
        if known is not None and known.lat is not None and known.lng is not None:
            u.lat, u.lng = known.lat, known.lng  # a unit's own location beats its complex's (can be a block away)
        elif (u.lat is None or u.lng is None) and (
                not u.street or not street or normalize_street(u.street) == normalize_street(street)):
            u.lat, u.lng = lat, lng  # units at the building's address share its location
        if u.description_full:
            save_details(conn, u, now)
        else:
            upsert_summary(conn, u, now)
        keep.add(u.source_id)
    rows = conn.execute("SELECT source_id FROM listings WHERE source=? AND parent_id=? AND active=1",
                        (parent.source, parent.source_id)).fetchall()
    for r in rows:
        if r["source_id"] not in keep:
            conn.execute("UPDATE listings SET active=0 WHERE source=? AND source_id=?", (parent.source, r["source_id"]))
    old = get_listing(conn, parent.source, parent.source_id)
    if old is not None:
        old.extra = dict(old.extra, expanded=bool(units), unit_count=len(units))
        old.details_at = now
        old.description = parent.description or old.description
        old.description_full = True
        _insert(conn, old)


def deactivate(conn: sqlite3.Connection, source: str, source_id: str) -> None:
    _begin_write(conn)
    conn.execute("UPDATE listings SET active=0 WHERE source=? AND source_id=?", (source, source_id))
    conn.execute("UPDATE listings SET active=0 WHERE source=? AND parent_id=?", (source, source_id))


def mark_unseen_inactive(conn: sqlite3.Connection, source: str, borough: str, run_started: str,
                         price_min: Optional[int], price_max: Optional[int],
                         beds_min: Optional[float], beds_max: Optional[float]) -> Tuple[int, bool]:
    """After a *complete* search, deactivate top-level listings in the searched scope that were not seen.

    Returns (removed, held_back). Listings seen in the last week are held back when the search came back
    suspiciously small (fewer listings than would be removed), which points at a site hiccup rather than a
    mass delisting; anything unseen for over a week is removed regardless.
    """
    _begin_write(conn)
    cutoff = (parse_iso(run_started) or datetime.now(timezone.utc)) - timedelta(days=7)
    rows = conn.execute(
        "SELECT source_id, price_min, price_max, beds_min, beds_max, last_seen FROM listings "
        "WHERE source=? AND borough=? AND active=1 AND parent_id IS NULL",
        (source, borough)).fetchall()
    in_scope = 0
    recent, stale = [], []
    for r in rows:
        plo = r["price_min"] if r["price_min"] is not None else r["price_max"]
        phi = r["price_max"] if r["price_max"] is not None else plo
        if plo is not None:
            if price_max is not None and plo > price_max:
                continue
            if price_min is not None and phi is not None and phi < price_min:
                continue
        blo, bhi = r["beds_min"], r["beds_max"] if r["beds_max"] is not None else r["beds_min"]
        if blo is not None:
            if beds_max is not None and blo > beds_max:
                continue
            if beds_min is not None and bhi is not None and bhi < beds_min:
                continue
        in_scope += 1
        if not r["last_seen"] or r["last_seen"] < run_started:
            seen_at = parse_iso(r["last_seen"])
            (recent if seen_at is not None and seen_at >= cutoff else stale).append(r["source_id"])
    seen = in_scope - len(recent) - len(stale)
    held_back = len(recent) > 20 and seen < len(recent)
    remove = stale + ([] if held_back else recent)
    for sid in remove:
        deactivate(conn, source, sid)
    return len(remove), held_back


def counts(conn: sqlite3.Connection) -> Dict[str, Any]:
    rows = conn.execute(
        "SELECT source, COUNT(*) AS n, SUM(CASE WHEN details_at IS NOT NULL THEN 1 ELSE 0 END) AS d "
        "FROM listings WHERE active=1 AND kind='unit' GROUP BY source").fetchall()
    return {r["source"]: {"listings": r["n"], "details": r["d"] or 0} for r in rows}


# ---------------------------------------------------------------- filters / settings / marks

def get_filters(conn: sqlite3.Connection) -> Dict[str, str]:
    return {r["name"]: r["expression"] for r in conn.execute("SELECT name, expression FROM filters ORDER BY name")}


def save_filter(conn: sqlite3.Connection, name: str, expression: str, old_name: Optional[str] = None) -> None:
    _begin_write(conn)
    if old_name and old_name != name:
        conn.execute("DELETE FROM filters WHERE name=?", (old_name,))
    conn.execute("INSERT OR REPLACE INTO filters(name, expression, updated_at) VALUES (?,?,?)", (name, expression, now_iso()))


def delete_filter(conn: sqlite3.Connection, name: str) -> None:
    conn.execute("DELETE FROM filters WHERE name=?", (name,))


def get_settings(conn: sqlite3.Connection) -> Dict[str, Any]:
    s = dict(config.DEFAULT_SETTINGS)
    for r in conn.execute("SELECT key, value FROM settings"):
        if r["key"] in s:
            try:
                s[r["key"]] = json.loads(r["value"])
            except ValueError:
                pass
    return s


def save_settings(conn: sqlite3.Connection, values: Dict[str, Any]) -> Dict[str, Any]:
    for k, v in values.items():
        if k in config.DEFAULT_SETTINGS:
            conn.execute("INSERT OR REPLACE INTO settings(key, value) VALUES (?,?)", (k, json.dumps(v)))
    return get_settings(conn)


def get_state(conn: sqlite3.Connection, key: str, default: Any = None) -> Any:
    r = conn.execute("SELECT value FROM settings WHERE key=?", ("state:" + key,)).fetchone()
    return json.loads(r["value"]) if r else default


def set_state(conn: sqlite3.Connection, key: str, value: Any) -> None:
    conn.execute("INSERT OR REPLACE INTO settings(key, value) VALUES (?,?)", ("state:" + key, json.dumps(value)))


def get_marks(conn: sqlite3.Connection) -> Dict[str, str]:
    return {r["key"]: r["mark"] for r in conn.execute("SELECT key, mark FROM marks")}


def set_mark(conn: sqlite3.Connection, key: str, mark: str) -> None:
    if mark:
        conn.execute("INSERT OR REPLACE INTO marks(key, mark, updated_at) VALUES (?,?,?)", (key, mark, now_iso()))
    else:
        conn.execute("DELETE FROM marks WHERE key=?", (key,))
