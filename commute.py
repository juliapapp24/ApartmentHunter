"""Your commute address: settings, the background calculation, and caching (routing itself is in transit.py)."""
from __future__ import annotations

import logging
import os
import pickle
import threading
import time
import traceback
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import db, transit as T
from .geocode import geocode
from .models import now_iso

log = logging.getLogger("apthunter.commute")

CACHE_VERSION = 4
MAX_AGE = 30 * 86400  # rebuild from fresh timetables after this many seconds


class CommuteView:
    """Read-only lookups for listings: door-to-door transit seconds from a point to the commute address."""

    def __init__(self, times: T.CommuteTimes):
        self.times = times
        self.horizon = times.horizon
        self._memo: Dict[Tuple[float, float], Tuple[Optional[int], int]] = {}

    def lookup(self, lat: float, lng: float) -> Tuple[Optional[int], int]:
        """(seconds or None when longer than the horizon, boarding stop or -1 when it's quickest to walk)."""
        key = (round(lat, 5), round(lng, 5))
        hit = self._memo.get(key)
        if hit is None:
            hit = self._memo[key] = self.times.best_for(lat, lng)
        return hit

    def via(self, stop: int) -> str:
        if stop < 0:
            return "walk"
        names = self.times.stop_via[stop] if stop < len(self.times.stop_via) else ""
        return names


class CommuteManager:
    def __init__(self, root: Path):
        self.root = Path(root)
        self._lock = threading.RLock()
        self._run_lock = threading.Lock()  # one calculation at a time (they share the cache files)
        self._gen = 0
        self._thread: Optional[threading.Thread] = None
        self._view: Optional[CommuteView] = None
        self._net: Optional[T.Network] = None
        self.config: Optional[Dict[str, Any]] = None
        self._state = "off"
        self._message = ""
        self._warnings: List[str] = []
        self._computed_at: Optional[str] = None

    # ------------------------------------------------------------------ public
    def view(self) -> Optional[CommuteView]:
        return self._view

    def status(self) -> Dict[str, Any]:
        with self._lock:
            cfg = self.config or {}
            return {
                "configured": bool(cfg), "address": cfg.get("address", ""), "label": cfg.get("label", ""),
                "lat": cfg.get("lat"), "lng": cfg.get("lng"), "arrive": cfg.get("arrive", "09:00"),
                "arrive_label": T.fmt_clock(T.parse_hhmm(cfg.get("arrive", "09:00"))),
                "state": self._state, "message": self._message, "warnings": list(self._warnings),
                "computed_at": self._computed_at, "horizon": T.DEFAULT_HORIZON // 60,
            }

    def startup(self) -> None:
        """Load the saved commute address and its cached travel times (recomputing in the background if needed)."""
        with db.session() as conn:
            cfg = db.get_state(conn, "commute")
        if not cfg or cfg.get("lat") is None:
            return
        self.config = cfg
        cached = self._read(self._commute_file())
        if cached and cached.get("key") == self._key(cfg):
            times = cached["times"]
            self._view = CommuteView(times)
            self._state, self._computed_at = "ready", cached.get("computed_at")
            self._warnings = cached.get("warnings", [])
            if time.time() - times.network_built_at < MAX_AGE:
                return
        self._start()

    def set_destination(self, address: Optional[str] = None, arrive: Optional[str] = None) -> Dict[str, Any]:
        """Geocode a new address and/or change the arrival time, then recalculate. Raises GeocodeError/ValueError."""
        cfg = dict(self.config or {})
        if arrive is not None:
            try:
                secs = T.parse_hhmm(arrive)
            except (ValueError, TypeError):
                raise ValueError("Enter the arrival time as hours:minutes, e.g. 09:00.") from None
            cfg["arrive"] = f"{secs // 3600:02d}:{secs % 3600 // 60:02d}"
        if address is not None and (address.strip() != cfg.get("address") or cfg.get("lat") is None):
            place = geocode(address)
            cfg.update(address=address.strip(), label=place.label, lat=place.lat, lng=place.lng, source=place.source)
        if cfg.get("lat") is None:
            raise ValueError("Enter an address first.")
        cfg.setdefault("arrive", "09:00")
        with self._lock:  # save, cancel the old calculation and hide its times in one step
            changed = self._key(cfg) != self._key(self.config or {})
            with db.session() as conn:
                db.set_state(conn, "commute", cfg)
            self.config = cfg
            if changed:
                self._view = None
            if changed or self._state in ("off", "error"):
                self._start()
            return self.status()

    def clear(self) -> Dict[str, Any]:
        with self._lock:  # in one step with the database, so a Set at the same moment can't be undone on restart
            self._gen += 1
            self.config = None
            self._view = None
            self._state, self._message, self._warnings, self._computed_at = "off", "", [], None
            with db.session() as conn:
                db.set_state(conn, "commute", None)
            return self.status()

    def journey(self, lat: float, lng: float) -> Optional[Dict[str, Any]]:
        view = self._view
        if view is None:
            return None
        net = self._network_for(view.times)
        if net is None:
            with self._lock:  # the saved network was deleted or replaced: recalculate both together
                if self._state != "working" and self.config:
                    self._start()
            return None
        secs, legs = view.times.journey(net, lat, lng)
        return {"minutes": None if secs is None else round(secs / 60), "legs": [leg.to_dict() for leg in legs]}

    def wait_idle(self, timeout: float = 120) -> None:
        t = self._thread
        if t is not None:
            t.join(timeout)

    # ------------------------------------------------------------------ internals
    @staticmethod
    def _key(cfg: Dict[str, Any]) -> Tuple:
        if not cfg or cfg.get("lat") is None:
            return ()
        return (round(float(cfg["lat"]), 5), round(float(cfg["lng"]), 5), cfg.get("arrive", "09:00"), CACHE_VERSION)

    def _commute_file(self) -> Path:
        return self.root / "commute.pkl"

    def _network_file(self) -> Path:
        return self.root / "network.pkl"

    @staticmethod
    def _read(path: Path) -> Optional[dict]:
        try:
            with open(path, "rb") as fh:
                data = pickle.load(fh)
            return data if isinstance(data, dict) and data.get("version") == CACHE_VERSION else None
        except (OSError, pickle.UnpicklingError, EOFError, AttributeError, ImportError, ValueError):
            return None

    @staticmethod
    def _write(path: Path, data: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        with open(tmp, "wb") as fh:
            pickle.dump(dict(data, version=CACHE_VERSION), fh, protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(tmp, path)

    def _network_for(self, times: T.CommuteTimes) -> Optional[T.Network]:
        net = self._net
        if net is not None and net.built_at == times.network_built_at:
            return net
        cached = self._read(self._network_file())
        if cached and cached["net"].built_at == times.network_built_at:
            self._net = cached["net"]
            return self._net
        return None

    def _start(self) -> None:
        with self._lock:
            self._gen += 1
            gen = self._gen
            cfg = dict(self.config or {})
            self._state, self._message = "working", "Starting…"
        t = threading.Thread(target=self._run, args=(gen, cfg), name="commute", daemon=True)
        self._thread = t
        t.start()

    def _progress(self, gen: int, msg: str) -> None:
        with self._lock:
            if gen == self._gen:
                self._message = msg
        log.info(msg)

    def _run(self, gen: int, cfg: Dict[str, Any]) -> None:
        with self._run_lock:  # a superseded calculation stops at its next progress report
            if gen == self._gen:
                self._calculate(gen, cfg)

    def _calculate(self, gen: int, cfg: Dict[str, Any]) -> None:
        def progress(msg: str) -> None:
            if gen != self._gen:
                raise _Cancelled()
            self._progress(gen, msg)

        try:
            arrive = T.parse_hhmm(cfg.get("arrive", "09:00"))
            progress("Checking transit timetables…")
            paths, warnings = T.ensure_feeds(self.root / "feeds", progress)
            stamp = {k: os.path.getmtime(p) for k, p in paths.items()}
            net = self._net
            if net is None or net.arrive != arrive or net.feed_stamp != stamp:
                cached = self._read(self._network_file())
                net = cached["net"] if cached else None
            if (net is None or net.arrive != arrive or net.feed_stamp != stamp
                    or time.time() - net.built_at > MAX_AGE):
                progress("Reading timetables (about a minute the first time)…")
                net = T.build_network(paths, arrive, date.today(), progress)
                self._write(self._network_file(), {"net": net})
            self._net = net
            times = T.compute_commute(net, float(cfg["lat"]), float(cfg["lng"]), arrive, progress=progress)
            warnings = warnings + list(net.warnings)
            computed_at = now_iso()
            self._write(self._commute_file(), {"key": self._key(cfg), "times": times, "warnings": warnings,
                                               "computed_at": computed_at})
            with self._lock:
                if gen != self._gen:
                    return
                self._view = CommuteView(times)
                self._state, self._message = "ready", ""
                self._warnings, self._computed_at = warnings, computed_at
            log.info("commute times ready for %s", cfg.get("label"))
        except _Cancelled:
            return
        except Exception as e:  # noqa: BLE001
            log.error(traceback.format_exc())
            with self._lock:
                if gen == self._gen:
                    self._state = "error"
                    self._message = str(e) if isinstance(e, T.TransitError) else f"Couldn't calculate commute times: {e}"


class _Cancelled(Exception):
    pass
