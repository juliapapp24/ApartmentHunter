"""Public-transit travel times computed on your own computer from official GTFS timetables.

The app downloads the published schedules of the MTA (subway, buses, LIRR) and NYC Ferry, keeps the
trips of a typical weekday morning, and runs a reverse RAPTOR search ("the latest you can leave each stop and
still arrive by 9:00") from your commute address to every stop. A listing's commute is then the walk to its
best nearby stop plus that stop's travel time, so thousands of listings are scored from a single search.
"""
from __future__ import annotations

import array
import bisect
import csv
import io
import logging
import math
import os
import re
import ssl
import time
import urllib.request
import zipfile
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Callable, Dict, Iterable, Iterator, List, Optional, Sequence, Tuple

log = logging.getLogger("apthunter.transit")

USER_AGENT = "ApartmentHunter/1.0 (personal apartment search tool)"

# ------------------------------------------------------------------------------------------ constants

MODE_BUS, MODE_TRAM, MODE_SUBWAY, MODE_RAIL, MODE_FERRY = 0, 1, 2, 3, 4
MODE_NAMES = {MODE_BUS: "bus", MODE_TRAM: "tram", MODE_SUBWAY: "subway", MODE_RAIL: "train", MODE_FERRY: "ferry"}

WALK_SEC_PER_M = 1.0          # straight-line metres -> seconds (≈ 1.25 street detour at 4.5 km/h)
TRANSFER_PENALTY = 60          # extra seconds when walking between two different stops
SAME_STOP_TRANSFER = 60        # minimum time to change vehicles at the same stop
ACCESS_SEC = {MODE_BUS: 30, MODE_TRAM: 60, MODE_SUBWAY: 120, MODE_RAIL: 180, MODE_FERRY: 180}
MAX_WALK_M = 1500              # furthest a stop can be from the apartment or the destination
MAX_TRANSFER_M = 350           # furthest walk between two stops when changing
ROUNDS = 5                     # vehicles per journey (4 transfers)
DEADLINE_OFFSETS = (0, 600, 1200)  # also try arriving 10 and 20 minutes early, keep the shortest trip
DEFAULT_HORIZON = 100 * 60     # commutes longer than this are reported as "100+ min"
DAY = 24 * 3600

DEST, WALK = -1, -2            # parent-pointer kinds (trip parents use a pattern index >= 0)


@dataclass(frozen=True)
class Feed:
    key: str
    label: str
    url: str
    namespace: str  # stops with the same id in the same namespace are one physical stop
    required: bool = False
    route_label: str = ""  # how to name routes, e.g. "{long} Ferry", when short names are missing or cryptic


_MTA = "https://rrgtfsfeeds.s3.amazonaws.com/"
FEEDS: Tuple[Feed, ...] = (
    Feed("subway", "Subway", _MTA + "gtfs_subway.zip", "subway", required=True),
    Feed("bus_bk", "Brooklyn buses", _MTA + "gtfs_b.zip", "bus"),
    Feed("bus_qn", "Queens buses", _MTA + "gtfs_q.zip", "bus"),
    Feed("bus_mn", "Manhattan buses", _MTA + "gtfs_m.zip", "bus"),
    Feed("bus_bx", "Bronx buses", _MTA + "gtfs_bx.zip", "bus"),
    Feed("bus_mtabc", "MTA Bus Company buses", _MTA + "gtfs_busco.zip", "bus"),
    Feed("lirr", "LIRR", _MTA + "gtfslirr.zip", "lirr", route_label="LIRR"),
    Feed("ferry", "NYC Ferry", "https://nycferry.connexionz.net/rtt/public/utility/gtfs.aspx", "ferry",
         route_label="{long} Ferry"),
)
FEED_MAX_AGE_DAYS = 30

Progress = Callable[[str], None]


class TransitError(Exception):
    pass


# ------------------------------------------------------------------------------------------ helpers

def ssl_context() -> ssl.SSLContext:
    """Use certifi's CA bundle when available (python.org builds on macOS ship without system certificates)."""
    try:
        import certifi  # type: ignore
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:  # noqa: BLE001
        return ssl.create_default_context()


def http_open(url: str, timeout: float = 60):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    return urllib.request.urlopen(req, timeout=timeout, context=ssl_context())


def metres(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Equirectangular distance; accurate to well under 1% at city scale."""
    k = math.cos(math.radians((lat1 + lat2) / 2.0))
    dx = (lon2 - lon1) * 111320.0 * k
    dy = (lat2 - lat1) * 110540.0
    return math.sqrt(dx * dx + dy * dy)


def parse_hhmm(text: str) -> int:
    """'09:00' -> seconds after midnight."""
    h, m = (text or "09:00").strip().split(":")[:2]
    value = int(h) * 3600 + int(m) * 60
    if not 0 <= value < 24 * 3600:
        raise ValueError(text)
    return value


def fmt_clock(secs: int) -> str:
    secs %= 24 * 3600
    h, m = divmod(secs // 60, 60)
    return f"{(h % 12) or 12}:{m:02d} {'AM' if h < 12 else 'PM'}"


def _secs(text: str) -> int:
    h, m, s = text.strip().split(":")
    return int(h) * 3600 + int(m) * 60 + int(s)


def _mode(route_type: str) -> int:
    try:
        t = int(route_type)
    except (TypeError, ValueError):
        return MODE_BUS
    if t == 1 or 400 <= t < 500:
        return MODE_SUBWAY
    if t == 2 or 100 <= t < 200:
        return MODE_RAIL
    if t == 4 or 1000 <= t < 1300:
        return MODE_FERRY
    if t == 0 or 900 <= t < 1000:
        return MODE_TRAM
    return MODE_BUS


def _rows(z: zipfile.ZipFile, name: str) -> Iterator[Dict[str, str]]:
    if name not in z.namelist():
        return
    with z.open(name) as fh:
        reader = csv.DictReader(io.TextIOWrapper(fh, encoding="utf-8-sig", newline=""))
        reader.fieldnames = [f.strip() for f in (reader.fieldnames or [])]
        for row in reader:
            yield {k: (v or "").strip() for k, v in row.items() if k}


_KEEP_CAPS = {"JFK", "LGA", "LIRR", "MTA", "PATH", "WTC", "NYU", "CUNY", "SUNY", "LIJ", "YMCA", "NYCHA", "US", "UN",
              "PS", "IS", "HS", "SI", "NY", "NJ", "II", "III"}


def _tidy(name: str) -> str:
    """'GATES AV/SENECA AV' -> 'Gates Av/Seneca Av' (the bus timetables are written in capitals)."""
    if not name.isupper():
        return name

    def word(m: "re.Match[str]") -> str:
        w = m.group(0)
        if w in _KEEP_CAPS:
            return w
        return w.lower() if w[0].isdigit() else w[0] + w[1:].lower()
    return re.sub(r"[A-Z0-9']+", word, name)


# ------------------------------------------------------------------------------------------ downloads

def feed_path(feed_dir: Path, feed: Feed) -> Path:
    return feed_dir / f"{feed.key}.zip"


def ensure_feeds(feed_dir: Path, progress: Progress, max_age_days: int = FEED_MAX_AGE_DAYS,
                 feeds: Sequence[Feed] = FEEDS) -> Tuple[Dict[str, Path], List[str]]:
    """Download missing or outdated timetables. Returns (paths, warnings); keeps old copies if a download fails."""
    feed_dir.mkdir(parents=True, exist_ok=True)
    paths: Dict[str, Path] = {}
    warnings: List[str] = []
    for n, feed in enumerate(feeds, 1):
        path = feed_path(feed_dir, feed)
        fresh = path.exists() and (time.time() - path.stat().st_mtime) < max_age_days * 86400
        if not fresh:
            progress(f"Downloading {feed.label} timetable ({n}/{len(feeds)})…")
            tmp = path.with_suffix(".part")
            try:
                with http_open(feed.url, timeout=180) as r, open(tmp, "wb") as out:
                    while True:
                        chunk = r.read(1 << 20)
                        if not chunk:
                            break
                        out.write(chunk)
                with zipfile.ZipFile(tmp) as z:
                    names = set(z.namelist())
                    missing = [f for f in ("stops.txt", "routes.txt", "trips.txt", "stop_times.txt") if f not in names]
                    if missing or not names & {"calendar.txt", "calendar_dates.txt"}:
                        raise TransitError("not a GTFS timetable")
                    if z.testzip() is not None:
                        raise TransitError("the download is damaged")
                os.replace(tmp, path)
            except Exception as e:  # noqa: BLE001
                try:
                    tmp.unlink()
                except OSError:
                    pass
                if path.exists():
                    warnings.append(f"Couldn't update the {feed.label} timetable ({e}); using the copy from "
                                    f"{time.strftime('%b %d', time.localtime(path.stat().st_mtime))}.")
                elif feed.required:
                    raise TransitError(f"Couldn't download the {feed.label} timetable: {e}") from e
                else:
                    warnings.append(f"Couldn't download the {feed.label} timetable ({e}); it's left out.")
                    continue
        paths[feed.key] = path
    return paths, warnings


# ------------------------------------------------------------------------------------------ service dates

def _calendar(z: zipfile.ZipFile):
    weekly: Dict[str, Tuple[Tuple[bool, ...], date, date]] = {}
    for r in _rows(z, "calendar.txt"):
        try:
            days = tuple(r.get(d) == "1" for d in
                         ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"))
            weekly[r["service_id"]] = (days, _ymd(r["start_date"]), _ymd(r["end_date"]))
        except (KeyError, ValueError):
            continue
    exceptions: Dict[date, List[Tuple[str, str]]] = defaultdict(list)
    for r in _rows(z, "calendar_dates.txt"):
        try:
            exceptions[_ymd(r["date"])].append((r["service_id"], r.get("exception_type", "")))
        except (KeyError, ValueError):
            continue
    return weekly, exceptions


def _ymd(s: str) -> date:
    return date(int(s[:4]), int(s[4:6]), int(s[6:8]))


def active_services(weekly, exceptions, d: date) -> set:
    out = {sid for sid, (days, start, end) in weekly.items() if start <= d <= end and days[d.weekday()]}
    for sid, kind in exceptions.get(d, ()):
        if kind == "1":
            out.add(sid)
        elif kind == "2":
            out.discard(sid)
    return out


def _holiday_period(d: date) -> bool:
    """Weeks with holiday or school-break schedules that don't represent a normal commute."""
    return ((d.month == 12 and d.day >= 20) or (d.month == 1 and d.day <= 3)
            or (d.month == 11 and 22 <= d.day <= 28) or (d.month == 7 and 1 <= d.day <= 5))


def _weekday_candidates(lo: date, hi: date) -> Iterator[date]:
    d = lo
    while d <= hi:
        if d.weekday() in (1, 2, 3):  # Tue / Wed / Thu
            yield d
        d += timedelta(days=1)


def choose_service_date(weekly, exceptions, trips_per_service: Dict[str, int], today: date) -> Optional[date]:
    """A normal weekday the timetable covers: full weekday service (no holiday), as close to next week as possible.

    Published timetables are often a few weeks out of date (or not yet in effect), so this looks both ahead of and
    behind today. A day counts as normal when it has close to the most trips of the weekdays around it, which skips
    holidays without mistaking a new, slimmer schedule for one. A timetable that has expired entirely falls back to
    its most recent normal weekday.
    """
    def count(days: Iterable[date]) -> Dict[date, int]:
        out = {}
        for d in days:
            n = sum(trips_per_service.get(s, 0) for s in active_services(weekly, exceptions, d))
            if n:
                out[d] = n
        return out

    counts = count(_weekday_candidates(today - timedelta(days=200), today + timedelta(days=120)))
    if not counts:
        dates = [d for _days, start, end in weekly.values() for d in (start, end)] + list(exceptions)
        if not dates:
            return None
        hi = max(dates)
        counts = count(_weekday_candidates(max(min(dates), hi - timedelta(days=400)), hi))
    if not counts:
        return None
    good = [d for d, n in counts.items()
            if n >= 0.9 * max(m for e, m in counts.items() if abs((e - d).days) <= 7)]
    normal = [d for d in good if not _holiday_period(d)] or good
    target = today + timedelta(days=7)
    ahead = sorted(d for d in normal if d >= target)
    return ahead[0] if ahead else max(normal)


# ------------------------------------------------------------------------------------------ network

@dataclass
class Pattern:
    route: int
    headsign: str
    stops: array.array          # stop index at each position
    arr: List[array.array]      # arr[position][trip], trips sorted so no trip overtakes another
    dep: List[array.array]
    flags: bytes = b""          # per position: NO_BOARD and/or NO_ALIGHT (empty when there are none)


NO_BOARD, NO_ALIGHT = 1, 2      # GTFS pickup_type / drop_off_type 1: "no pickup" / "no drop-off" at that stop


@dataclass
class Network:
    built_at: float
    arrive: int                 # seconds after midnight the network was built around
    window: Tuple[int, int]
    service_dates: Dict[str, str]
    feed_stamp: Dict[str, float]
    warnings: List[str]
    stop_name: List[str]
    stop_lat: array.array
    stop_lon: array.array
    stop_mode: bytearray
    routes: List[Tuple[str, str, int, str]]  # short name, long name, mode, colour
    patterns: List[Pattern]
    stop_patterns: List[List[Tuple[int, int]]]
    footpaths: List[List[Tuple[int, int]]]  # footpaths[s]: (t, seconds) for every stop t you can walk from to s
    grid: Dict[Tuple[int, int], List[int]] = field(default_factory=dict)
    change_secs: Dict[int, int] = field(default_factory=dict)  # published time to change vehicles at a stop; -1: not allowed

    @property
    def n_stops(self) -> int:
        return len(self.stop_name)

    def stops_near(self, lat: float, lon: float, radius_m: float) -> Iterator[Tuple[int, float]]:
        cy, cx = _cell(lat, lon)
        reach_y = int(radius_m / CELL_M) + 1
        reach_x = reach_y
        for dy in range(-reach_y, reach_y + 1):
            for dx in range(-reach_x, reach_x + 1):
                for s in self.grid.get((cy + dy, cx + dx), ()):
                    d = metres(lat, lon, self.stop_lat[s], self.stop_lon[s])
                    if d <= radius_m:
                        yield s, d


CELL_M = 400.0
_CELL_LAT = CELL_M / 110540.0
_CELL_LON = CELL_M / (111320.0 * math.cos(math.radians(40.7)))


def _cell(lat: float, lon: float) -> Tuple[int, int]:
    return int(math.floor(lat / _CELL_LAT)), int(math.floor(lon / _CELL_LON))


class _StopTable:
    def __init__(self):
        self.index: Dict[str, int] = {}
        self.name: List[str] = []
        self.lat = array.array("d")
        self.lon = array.array("d")

    def add(self, key: str, name: str, lat: float, lon: float) -> int:
        i = self.index.get(key)
        if i is None:
            i = self.index[key] = len(self.name)
            self.name.append(name)
            self.lat.append(lat)
            self.lon.append(lon)
        return i


def _interpolate(times: List[int]) -> None:
    known = [i for i, t in enumerate(times) if t >= 0]
    if not known:
        return
    for a, b in zip(known, known[1:]):
        for i in range(a + 1, b):
            times[i] = times[a] + (times[b] - times[a]) * (i - a) // (b - a)
    for i in range(known[0]):
        times[i] = times[known[0]]
    for i in range(known[-1] + 1, len(times)):
        times[i] = times[known[-1]]


def _load_feed(feed: Feed, path: Path, window: Tuple[int, int], today: date, stops: _StopTable,
               routes: List[Tuple[str, str, int, str]], route_index: Dict[Tuple[str, str], int],
               trips_out: Dict[tuple, list], transfers: Dict[Tuple[int, int], int],
               warnings: List[str]) -> Optional[date]:
    """Add one timetable's trips that run during `window` (seconds; negative means the evening before).

    `transfers[(a, b)]` gets the published time to change from stop a to stop b, or -1 when that change isn't
    possible.
    """
    w0, w1 = window
    with zipfile.ZipFile(path) as z:
        local: Dict[str, int] = {}
        children: Dict[str, List[str]] = defaultdict(list)
        for r in _rows(z, "stops.txt"):
            sid = r.get("stop_id", "")
            if r.get("parent_station"):
                children[r["parent_station"]].append(sid)
            if r.get("location_type", "") not in ("", "0"):
                continue
            try:
                lat, lon = float(r["stop_lat"]), float(r["stop_lon"])
            except (KeyError, ValueError):
                continue
            if not (math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180):
                continue  # e.g. "NaN"
            local[sid] = stops.add(f"{feed.namespace}:{sid}", _tidy(r.get("stop_name") or sid), lat, lon)

        route_of: Dict[str, int] = {}
        for r in _rows(z, "routes.txt"):
            rid = r.get("route_id", "")
            key = (feed.key, rid)
            if key not in route_index:
                route_index[key] = len(routes)
                short, long_ = r.get("route_short_name", ""), r.get("route_long_name", "")
                label = feed.route_label.format(short=short, long=long_).strip() if feed.route_label else ""
                routes.append((label or short or long_ or rid, long_, _mode(r.get("route_type", "3")),
                               (r.get("route_color") or "").lstrip("#")))
            route_of[rid] = route_index[key]

        trip_meta: Dict[str, Tuple[int, str, str]] = {}
        per_service: Counter = Counter()
        for r in _rows(z, "trips.txt"):
            rid, sid = r.get("route_id", ""), r.get("service_id", "")
            if rid in route_of:
                trip_meta[r.get("trip_id", "")] = (route_of[rid], sid, _tidy(r.get("trip_headsign", "")))
                per_service[sid] += 1
        weekly, exceptions = _calendar(z)
        service_day = choose_service_date(weekly, exceptions, per_service, today)
        if service_day is None:
            warnings.append(f"The {feed.label} timetable has no weekday service; it's left out.")
            return None
        services = active_services(weekly, exceptions, service_day)
        night_before = active_services(weekly, exceptions, service_day - timedelta(days=1))
        on_day = {tid for tid, meta in trip_meta.items() if meta[1] in services}
        # The previous day's late trips are listed with times past 24:00; they count 24 hours earlier.
        on_eve = {tid for tid, meta in trip_meta.items() if meta[1] in night_before}
        eve_from = DAY + w0 - 3 * 3600  # with room to interpolate any stops listed without a time

        rows_by_trip: Dict[Tuple[str, int], list] = defaultdict(list)
        with z.open("stop_times.txt") as fh:
            reader = csv.reader(io.TextIOWrapper(fh, encoding="utf-8-sig", newline=""))
            header = [h.strip() for h in next(reader, [])]
            try:
                it, ist, iseq = header.index("trip_id"), header.index("stop_id"), header.index("stop_sequence")
                ia, idp = header.index("arrival_time"), header.index("departure_time")
            except ValueError:
                raise TransitError("stop_times.txt is missing a column") from None
            ipu = header.index("pickup_type") if "pickup_type" in header else -1
            ido = header.index("drop_off_type") if "drop_off_type" in header else -1
            width = max(it, ist, iseq, ia, idp, ipu, ido) + 1
            for row in reader:
                if len(row) < width:
                    continue  # blank or cut-off line
                tid = row[it]
                day, eve = tid in on_day, tid in on_eve
                if not (day or eve):
                    continue
                s = local.get(row[ist].strip())
                if s is None:
                    continue
                try:
                    a, d = row[ia].strip(), row[idp].strip()
                    ta = _secs(a) if a else -1
                    td = _secs(d) if d else ta
                    seq = int(row[iseq])
                except ValueError:
                    continue  # a malformed line; skip it rather than the whole timetable
                flags = ((NO_BOARD if ipu >= 0 and row[ipu].strip() == "1" else 0)
                         | (NO_ALIGHT if ido >= 0 and row[ido].strip() == "1" else 0))
                rec = (seq, s, ta if ta >= 0 else td, td, flags)
                if day:
                    rows_by_trip[(tid, 0)].append(rec)
                if eve and (td >= eve_from or (td < 0 and (tid, -DAY) in rows_by_trip)):
                    rows_by_trip[(tid, -DAY)].append(rec)

        for (tid, shift), rows in rows_by_trip.items():
            if len(rows) < 2:
                continue
            rows.sort()
            arr = [r[2] for r in rows]
            dep = [r[3] for r in rows]
            if min(arr) < 0 or min(dep) < 0:
                _interpolate(arr)
                _interpolate(dep)
                if min(arr) < 0 or min(dep) < 0:
                    continue  # no times at all
            if shift:
                arr = [t + shift for t in arr]
                dep = [t + shift for t in dep]
            if dep[0] > w1 or arr[-1] < w0:
                continue  # the trip doesn't run during the window
            route, _sid, headsign = trip_meta[tid]
            key = (route, tuple(r[1] for r in rows), bytes(r[4] for r in rows))
            trips_out.setdefault(key, []).append((array.array("i", arr), array.array("i", dep), headsign))

        for r in _rows(z, "transfers.txt"):
            if any(r.get(f) for f in ("from_trip_id", "to_trip_id", "from_route_id", "to_route_id")):
                continue  # a rule for particular trips or routes, not for the stop in general
            if r.get("transfer_type", "0") == "3":
                secs = -1
            else:
                try:
                    secs = max(0, int(float(r.get("min_transfer_time") or "")))
                except ValueError:
                    continue  # no time given: keep the walking estimate
            a_ids = children.get(r.get("from_stop_id", ""), []) or [r.get("from_stop_id", "")]
            b_ids = children.get(r.get("to_stop_id", ""), []) or [r.get("to_stop_id", "")]
            for a in a_ids:
                for b in b_ids:
                    ia_, ib_ = local.get(a), local.get(b)
                    if ia_ is not None and ib_ is not None:
                        transfers[(ia_, ib_)] = secs  # a == b: changing vehicles at the same stop
    return service_day


def _split_fifo(trips: list) -> List[list]:
    """Group trips so later trips never arrive earlier than earlier ones at any stop (needed for binary search)."""
    trips.sort(key=lambda t: (t[1][0], t[0][-1]))
    groups: List[list] = []
    for trip in trips:
        arr, dep, _ = trip
        for g in groups:
            last_arr, last_dep, _ = g[-1]
            if all(a >= b for a, b in zip(arr, last_arr)) and all(a >= b for a, b in zip(dep, last_dep)):
                g.append(trip)
                break
        else:
            groups.append([trip])
    return groups


def build_network(paths: Dict[str, Path], arrive: int, today: date, progress: Progress,
                  horizon: int = DEFAULT_HORIZON, feeds: Sequence[Feed] = FEEDS) -> Network:
    window = (arrive - max(DEADLINE_OFFSETS) - horizon - 900, arrive + 300)
    stops = _StopTable()
    routes: List[Tuple[str, str, int, str]] = []
    route_index: Dict[Tuple[str, str], int] = {}
    trips: Dict[tuple, list] = {}
    transfers: Dict[Tuple[int, int], int] = {}
    warnings: List[str] = []
    service_dates: Dict[str, str] = {}
    feed_stamp: Dict[str, float] = {}
    for n, feed in enumerate(feeds, 1):
        path = paths.get(feed.key)
        if path is None:
            continue
        progress(f"Reading the {feed.label} timetable ({n}/{len(feeds)})…")
        try:
            stamp = os.path.getmtime(path)
            day = _load_feed(feed, path, window, today, stops, routes, route_index, trips, transfers, warnings)
        except Exception as e:  # noqa: BLE001
            try:
                os.remove(path)  # damaged: download it again next time rather than reusing it for a month
            except OSError:
                pass
            if feed.required:
                raise TransitError(f"Couldn't read the {feed.label} timetable ({e}). It will be downloaded again "
                                   f"when you try again.") from e
            warnings.append(f"Couldn't read the {feed.label} timetable ({e}); it's left out.")
            continue
        feed_stamp[feed.key] = stamp
        if day is not None:
            service_dates[feed.key] = day.isoformat()
            if abs((day - today).days) > 90:
                warnings.append(f"The published {feed.label} timetable is from {day:%B %Y}, so its times may be "
                                f"slightly off.")

    progress("Building the transit network…")
    patterns: List[Pattern] = []
    for (route, stop_seq, flags), trip_list in trips.items():
        for group in _split_fifo(trip_list):
            n_pos = len(stop_seq)
            patterns.append(Pattern(
                route=route, headsign=group[0][2], stops=array.array("i", stop_seq),
                arr=[array.array("i", (t[0][j] for t in group)) for j in range(n_pos)],
                dep=[array.array("i", (t[1][j] for t in group)) for j in range(n_pos)],
                flags=flags if any(flags) else b"",
            ))
    trips.clear()

    n = len(stops.name)
    stop_patterns: List[List[Tuple[int, int]]] = [[] for _ in range(n)]
    stop_mode = bytearray(n)
    served = bytearray(n)
    for p, pat in enumerate(patterns):
        mode = routes[pat.route][2]
        for j, s in enumerate(pat.stops):
            stop_patterns[s].append((p, j))
            served[s] = 1
            if mode > stop_mode[s]:
                stop_mode[s] = mode

    grid: Dict[Tuple[int, int], List[int]] = defaultdict(list)
    for s in range(n):
        if served[s]:
            grid[_cell(stops.lat[s], stops.lon[s])].append(s)

    # Walking between nearby stops, then the timetable's own transfer rules, which can differ by direction.
    links: List[Dict[int, int]] = [{} for _ in range(n)]  # links[a][b]: seconds to change from a to b
    reach = int(MAX_TRANSFER_M / CELL_M) + 1
    for s in range(n):
        if not served[s]:
            continue
        lat, lon = stops.lat[s], stops.lon[s]
        cy, cx = _cell(lat, lon)
        for dy in range(-reach, reach + 1):
            for dx in range(-reach, reach + 1):
                for t in grid.get((cy + dy, cx + dx), ()):
                    if t == s:
                        continue
                    d = metres(lat, lon, stops.lat[t], stops.lon[t])
                    if d <= MAX_TRANSFER_M:
                        links[s][t] = int(d * WALK_SEC_PER_M) + TRANSFER_PENALTY
    change_secs: Dict[int, int] = {}
    for (a, b), secs in transfers.items():
        if not (served[a] and served[b]):
            continue
        if a == b:
            change_secs[a] = secs if secs < 0 else max(secs, 30)
        elif secs < 0:
            links[a].pop(b, None)  # the timetable says this change isn't possible
        else:
            links[a][b] = secs
    footpaths: List[List[Tuple[int, int]]] = [[] for _ in range(n)]
    for a, out in enumerate(links):
        for b, secs in out.items():
            footpaths[b].append((a, secs))  # the search runs backwards, so index walks by where they end
    del links

    return Network(
        built_at=time.time(), arrive=arrive, window=window, service_dates=service_dates,
        feed_stamp=feed_stamp, warnings=warnings,
        stop_name=stops.name, stop_lat=stops.lat, stop_lon=stops.lon, stop_mode=stop_mode, routes=routes,
        patterns=patterns, stop_patterns=stop_patterns, footpaths=footpaths, grid=dict(grid), change_secs=change_secs,
    )


# ------------------------------------------------------------------------------------------ search

@dataclass
class Run:
    deadline: int
    best: List[int]          # latest you can set off from each stop and still arrive by the deadline
    arrive_at: List[int]     # when that journey actually reaches the destination
    round_of: List[int]
    parents: List[Tuple[Dict[int, tuple], Dict[int, tuple]]]  # per round: (how `best` is reached, how `lim` is)

    def duration(self, s: int) -> int:
        return self.arrive_at[s] - self.best[s] if self.best[s] > NEG else -1


NEG = -(1 << 30)


def reverse_raptor(net: Network, init: Dict[int, int], deadline: int, horizon: int, rounds: int = ROUNDS) -> Run:
    """Latest departures from every stop that reach the destination by `deadline`.

    `init` maps stops near the destination to the seconds needed to walk from them to it. Every stop has two
    labels: `best`, the latest you can set off from it, and `lim`, the latest a vehicle can drop you there and
    still connect (changing to another vehicle at the same stop takes extra time; walking on already includes
    it). Labels also remember when the journey really arrives, so idle time at the end isn't counted, and among
    equally late departures the earlier arrival wins.
    """
    n = net.n_stops
    t_min = deadline - horizon
    change = net.change_secs
    best, best_arr, best_round = [NEG] * n, [0] * n, [0] * n
    lim, lim_arr, lim_round = [NEG] * n, [0] * n, [0] * n
    lim_dest = bytearray(n)              # lim is "walk to the destination", whose arrival depends on the vehicle
    ride_dep, ride_arr = [NEG] * n, [0] * n  # latest boarding found at each stop
    dest_walk = [0] * n
    p0: Dict[int, tuple] = {}
    for s, w in init.items():
        tau = deadline - w
        if tau >= t_min:
            best[s] = lim[s] = tau
            best_arr[s] = lim_arr[s] = deadline
            lim_dest[s], dest_walk[s] = 1, w
            p0[s] = (DEST, w)
    parents: List[Tuple[Dict[int, tuple], Dict[int, tuple]]] = [(p0, p0)]
    marked = set(p0)
    patterns, stop_patterns, footpaths = net.patterns, net.stop_patterns, net.footpaths
    find = bisect.bisect_right

    for k in range(1, rounds + 1):
        snap_lim, snap_arr, snap_dest, snap_round = lim[:], lim_arr[:], bytes(lim_dest), lim_round[:]
        queue: Dict[int, int] = {}
        for s in marked:
            for p, j in stop_patterns[s]:
                if queue.get(p, -1) < j:
                    queue[p] = j
        boarded: Dict[int, Tuple[int, int, tuple]] = {}
        for p, jmax in queue.items():
            pat = patterns[p]
            pstops, parr, pdep, pflags = pat.stops, pat.arr, pat.dep, pat.flags
            trip, trip_arrival, alight, alight_round = -1, 0, -1, 0
            for j in range(jmax, -1, -1):
                s = pstops[j]
                flag = pflags[j] if pflags else 0
                if trip >= 0 and not flag & NO_BOARD:
                    d = pdep[j][trip]
                    if d >= t_min and (d > ride_dep[s] or (d == ride_dep[s] and trip_arrival < ride_arr[s])):
                        ride_dep[s], ride_arr[s] = d, trip_arrival
                        boarded[s] = (d, trip_arrival, (p, trip, j, alight, alight_round))
                limit = snap_lim[s]
                if limit > NEG and not flag & NO_ALIGHT:
                    col = parr[j]
                    i = find(col, limit) - 1
                    if i >= 0 and i >= trip:
                        cand = col[i] + dest_walk[s] if snap_dest[s] else snap_arr[s]
                        if i > trip or cand < trip_arrival:  # same trip: get off where it arrives soonest
                            trip, trip_arrival, alight, alight_round = i, cand, j, snap_round[s]
        pb: Dict[int, tuple] = {}
        pl: Dict[int, tuple] = {}
        improved = set()
        for s, (d, a, ride) in boarded.items():
            if d > best[s] or (d == best[s] and a < best_arr[s]):
                best[s], best_arr[s], best_round[s] = d, a, k
                pb[s] = ride
            c = change.get(s, SAME_STOP_TRANSFER)
            if c >= 0 and (d - c > lim[s] or (d - c == lim[s] and a < lim_arr[s])):
                lim[s], lim_arr[s], lim_dest[s], lim_round[s] = d - c, a, 0, k
                pl[s] = ride
                improved.add(s)
        # Walking from a nearby stop to catch one of these rides. The walk keeps the exact ride it was timed against.
        for s, (d, a, ride) in boarded.items():
            for nb, w in footpaths[s]:
                t = d - w
                if t < t_min:
                    continue
                if t > best[nb] or (t == best[nb] and a < best_arr[nb]):
                    best[nb], best_arr[nb], best_round[nb] = t, a, k
                    pb[nb] = (WALK, s, w, ride)
                if t > lim[nb] or (t == lim[nb] and a < lim_arr[nb]):
                    lim[nb], lim_arr[nb], lim_dest[nb], lim_round[nb] = t, a, 0, k
                    pl[nb] = (WALK, s, w, ride)
                    improved.add(nb)
        parents.append((pb, pl))
        marked = improved
        if not marked:
            break
    return Run(deadline, best, best_arr, best_round, parents)


# ------------------------------------------------------------------------------------------ results

@dataclass
class Leg:
    kind: str                 # 'walk' | 'ride'
    minutes: int
    route: str = ""
    mode: str = ""
    color: str = ""
    headsign: str = ""
    from_name: str = ""
    to_name: str = ""
    depart: str = ""
    arrive: str = ""
    stops: int = 0

    def to_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if v not in ("", None) or k in ("kind", "minutes")}


@dataclass
class CommuteTimes:
    """Travel times from every stop to one destination, plus the means to score any point."""
    dest_lat: float
    dest_lng: float
    arrive: int
    horizon: int
    network_built_at: float
    stop_lat: array.array
    stop_lon: array.array
    stop_mode: bytearray
    stop_secs: array.array          # best door-to-destination seconds from each stop, -1 if out of reach
    stop_run: bytearray             # which deadline run produced it
    runs: List[Run]
    grid: Dict[Tuple[int, int], List[Tuple[int, int]]]  # cell -> [(seconds incl. access, stop)] sorted
    stop_via: List[str] = field(default_factory=list)   # e.g. "G → L → 1" for each stop

    def _walk_to_dest(self, lat: float, lng: float) -> int:
        return int(metres(lat, lng, self.dest_lat, self.dest_lng) * WALK_SEC_PER_M)

    def best_for(self, lat: float, lng: float) -> Tuple[Optional[int], int]:
        """(seconds door to door, stop index or -1 for walking all the way); seconds None if over the horizon."""
        best = self._walk_to_dest(lat, lng)
        best_stop = -1
        if best > MAX_WALK_M * WALK_SEC_PER_M * 2:
            best = 1 << 30
        cy, cx = _cell(lat, lng)
        reach = int(MAX_WALK_M / CELL_M) + 1
        # Cells are a fixed number of degrees wide, so they get narrower in metres further north; measure the
        # skipped columns at a latitude north of anything in reach so the pruning bound never overestimates.
        col_m = _CELL_LON * 111320.0 * math.cos(math.radians(abs(lat) + 0.05))
        for dy in range(-reach, reach + 1):
            for dx in range(-reach, reach + 1):
                cell = self.grid.get((cy + dy, cx + dx))
                if not cell:
                    continue
                gap_y = max(0, abs(dy) - 1) * CELL_M
                gap_x = max(0, abs(dx) - 1) * col_m
                floor_walk = math.sqrt(gap_y * gap_y + gap_x * gap_x) * WALK_SEC_PER_M
                if floor_walk + cell[0][0] >= best:
                    continue
                for secs, s in cell:
                    if floor_walk + secs >= best:
                        break
                    d = metres(lat, lng, self.stop_lat[s], self.stop_lon[s])
                    if d > MAX_WALK_M:
                        continue
                    total = d * WALK_SEC_PER_M + secs
                    if total < best:
                        best, best_stop = int(total), s
        if best > self.horizon:
            return None, best_stop
        return best, best_stop

    def _steps(self, net: Network, s: int) -> Iterator[Tuple[int, tuple]]:
        """(stop, parent record) for each step of the journey from stop `s`: rides, walks to other stops, the
        final walk."""
        run = self.runs[self.stop_run[s]]
        k = run.round_of[s]
        par = run.parents[k][0].get(s) if k < len(run.parents) else None  # setting off from s
        for _ in range(40):
            if par is None:
                return
            yield s, par
            if par[0] == DEST:
                return
            if par[0] == WALK:
                s, par = par[1], par[3]  # the ride this walk was timed against
                continue
            s, k = net.patterns[par[0]].stops[par[3]], par[4]
            par = run.parents[k][1].get(s) if k < len(run.parents) else None  # arriving at s by vehicle

    def journey(self, net: Network, lat: float, lng: float) -> Tuple[Optional[int], List[Leg]]:
        secs, s = self.best_for(lat, lng)
        if s < 0:
            if secs is None:
                return None, []
            return secs, [Leg("walk", max(1, round(secs / 60)), to_name="destination")]
        legs: List[Leg] = []
        walk_first = metres(lat, lng, self.stop_lat[s], self.stop_lon[s]) * WALK_SEC_PER_M + ACCESS_SEC[self.stop_mode[s]]
        legs.append(Leg("walk", max(1, round(walk_first / 60)), to_name=net.stop_name[s]))
        for at, par in self._steps(net, s):
            if par[0] == DEST:
                legs.append(Leg("walk", max(1, round(par[1] / 60)), from_name=net.stop_name[at], to_name="destination"))
            elif par[0] == WALK:
                legs.append(Leg("walk", max(1, round(par[2] / 60)), from_name=net.stop_name[at],
                                to_name=net.stop_name[par[1]]))
            else:
                p, trip, jb, ja, _kr = par
                pat = net.patterns[p]
                short, _long, mode, color = net.routes[pat.route]
                dep, arr = pat.dep[jb][trip], pat.arr[ja][trip]
                legs.append(Leg("ride", max(1, round((arr - dep) / 60)), route=short, mode=MODE_NAMES.get(mode, ""),
                                color=color, headsign=pat.headsign, from_name=net.stop_name[pat.stops[jb]],
                                to_name=net.stop_name[pat.stops[ja]], depart=fmt_clock(dep), arrive=fmt_clock(arr),
                                stops=ja - jb))
        merged: List[Leg] = []
        for leg in legs:  # fold consecutive walks together
            if merged and leg.kind == "walk" and merged[-1].kind == "walk":
                merged[-1].minutes += leg.minutes
                merged[-1].to_name = leg.to_name
            else:
                merged.append(leg)
        return secs, merged

    def via(self, net: Network, s: int) -> List[str]:
        """Route names of the journey from stop `s`, e.g. ['G', 'A']."""
        if s < 0:
            return []
        out: List[str] = []
        for _at, par in self._steps(net, s):
            if par[0] >= 0:
                name = net.routes[net.patterns[par[0]].route][0]
                if not out or out[-1] != name:
                    out.append(name)
        return out


def compute_commute(net: Network, dest_lat: float, dest_lng: float, arrive: int,
                    horizon: int = DEFAULT_HORIZON, progress: Progress = lambda m: None) -> CommuteTimes:
    init: Dict[int, int] = {}
    for s, d in net.stops_near(dest_lat, dest_lng, MAX_WALK_M):
        init[s] = int(d * WALK_SEC_PER_M) + ACCESS_SEC[net.stop_mode[s]] // 2
    if not init:
        raise TransitError("No bus, subway, train or ferry stop is within walking distance of that address.")
    runs: List[Run] = []
    for i, offset in enumerate(DEADLINE_OFFSETS, 1):
        progress(f"Calculating travel times ({i}/{len(DEADLINE_OFFSETS)})…")
        runs.append(reverse_raptor(net, init, arrive - offset, horizon))
    n = net.n_stops
    stop_secs = array.array("i", [-1]) * n
    stop_run = bytearray(n)
    for r, run in enumerate(runs):
        for s in range(n):
            d = run.duration(s)
            if d >= 0 and (stop_secs[s] < 0 or d < stop_secs[s]):
                stop_secs[s] = d
                stop_run[s] = r
    grid: Dict[Tuple[int, int], List[Tuple[int, int]]] = defaultdict(list)
    for s in range(n):
        if stop_secs[s] >= 0:
            grid[_cell(net.stop_lat[s], net.stop_lon[s])].append((stop_secs[s] + ACCESS_SEC[net.stop_mode[s]], s))
    for cell in grid.values():
        cell.sort()
    times = CommuteTimes(dest_lat=dest_lat, dest_lng=dest_lng, arrive=arrive, horizon=horizon,
                         network_built_at=net.built_at, stop_lat=net.stop_lat, stop_lon=net.stop_lon,
                         stop_mode=net.stop_mode, stop_secs=stop_secs, stop_run=stop_run, runs=runs, grid=dict(grid))
    times.stop_via = [" → ".join(times.via(net, s)) if stop_secs[s] >= 0 else "" for s in range(n)]
    return times
