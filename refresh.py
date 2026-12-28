"""Background refresh: search every site, then download details for the listings that need them."""
from __future__ import annotations

import logging
import threading
import time
import traceback
from collections import deque
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from . import config, db, planner
from .config import SOURCE_LABELS
from .dedupe import build_groups
from .models import Listing, now_iso
from .query import QueryError, compile_query
from .scrapers import SCRAPERS
from .scrapers.browser import BrowserWorker, RateLimiter, RemoteSession
from .scrapers.common import Blocked, BrowserClosed, DetailResult, Stopped

log = logging.getLogger("apthunter.refresh")


class Status:
    def __init__(self):
        self.lock = threading.Lock()
        self.running = False
        self.phase = "idle"
        self.message = ""
        self.started_at: Optional[str] = None
        self.finished_at: Optional[str] = None
        self.waiting_for: Optional[str] = None
        self.counts: Dict[str, Dict[str, Any]] = {}
        self.details_done = 0
        self.details_total = 0
        self.errors: List[str] = []
        self.outcome = ""  # how the last refresh ended: completed | stopped | failed
        self.log: deque = deque(maxlen=300)

    def add(self, msg: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        with self.lock:
            self.log.append(f"{stamp}  {msg}")
            self.message = msg
        log.info(msg)

    def to_dict(self) -> dict:
        with self.lock:
            return {
                "running": self.running, "phase": self.phase, "message": self.message,
                "started_at": self.started_at, "finished_at": self.finished_at, "waiting_for": self.waiting_for,
                "waiting_for_label": SOURCE_LABELS.get(self.waiting_for or "", self.waiting_for),
                "counts": self.counts, "details_done": self.details_done, "details_total": self.details_total,
                "errors": list(self.errors)[-20:], "log": list(self.log)[-120:], "outcome": self.outcome,
            }


class RefreshManager:
    def __init__(self, commute=None):
        self.status = Status()
        self.commute = commute  # CommuteManager: skip downloading details for apartments over the max commute
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._settings_cache: Dict[str, Any] = {}
        self.worker = BrowserWorker(config.BROWSER_PROFILE_DIR, self._show_window, self._on_browser_status)
        self.worker.stop_event = self._stop
        self.limiter = RateLimiter(config.SITE_INTERVALS)
        self.interactive_limiter = RateLimiter(config.SITE_INTERVALS, scale=0.25)
        self._details_lock = threading.Lock()
        self._start_lock = threading.Lock()

    # ------------------------------------------------------------------ helpers
    def _show_window(self) -> bool:
        with db.session() as conn:
            return bool(db.get_settings(conn).get("show_browser", True))

    def _on_browser_status(self, waiting_for: Optional[str] = None, **_kw) -> None:
        with self.status.lock:
            self.status.waiting_for = waiting_for
        if waiting_for:
            self.status.add(f"{SOURCE_LABELS.get(waiting_for, waiting_for)} is asking you to verify you're human - "
                            f"please complete the check in the browser window that opened.")

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, options: Optional[dict] = None) -> bool:
        with self._start_lock:  # manual and automatic refreshes may race
            if self.running:
                return False
            self._stop.clear()
            st = self.status
            with st.lock:
                st.running = True
                st.phase = "starting"
                st.started_at = now_iso()
                st.finished_at = None
                st.errors = []
                st.outcome = ""
                st.counts = {}
                st.details_done = st.details_total = 0
                st.log.clear()
            self._thread = threading.Thread(target=self._run, args=(options or {},), name="refresh", daemon=True)
            self._thread.start()
            return True

    def stop(self) -> None:
        self._stop.set()
        self.status.add("Stopping…")

    def _error(self, msg: str) -> None:
        with self.status.lock:
            self.status.errors.append(msg)
        self.status.add("⚠ " + msg)

    # ------------------------------------------------------------------ main loop
    def _run(self, options: dict) -> None:
        st = self.status
        run_started = now_iso()
        summary = "completed"
        try:
            with db.session() as conn:
                settings = db.get_settings(conn)
                filters = db.get_filters(conn)
            settings.update({k: v for k, v in options.items() if k in settings})
            try:
                query = compile_query(settings.get("query") or "", filters)
            except QueryError as e:
                self._error(f"The query has an error ({e.message}); searching without it.")
                query = compile_query("")
            scope = planner.search_scope(query, settings.get("price_min"), settings.get("price_max"))
            if not scope.feasible:
                self._error("No bedroom count can satisfy the query, nothing to search.")
                return
            sources = [s for s in settings.get("sources", config.SOURCES) if s in SCRAPERS]
            boroughs = [b for b in settings.get("boroughs", config.BOROUGHS) if b in config.BOROUGHS]
            if not sources or not boroughs:
                self._error("Select at least one site and one borough, then refresh again.")
                return
            st.add(f"Searching {', '.join(SOURCE_LABELS[s] for s in sources)} in {' & '.join(boroughs)} ({scope.describe()})")
            sess = RemoteSession(self.worker, self.limiter, priority=10, should_stop=self._stop.is_set)

            with st.lock:
                st.phase = "searching"
            for src in sources:
                scraper = SCRAPERS[src]
                for borough in boroughs:
                    if self._stop.is_set():
                        raise Stopped()
                    try:
                        found, complete = scraper.search(sess, borough, scope, st.add)
                    except (Stopped, BrowserClosed):
                        raise
                    except Blocked as e:
                        self._error(str(e))
                        continue
                    except Exception as e:  # noqa: BLE001 - keep going with the other sites
                        self._error(f"{SOURCE_LABELS[src]} {borough} search failed: {e}")
                        log.debug(traceback.format_exc())
                        continue
                    new = 0
                    gone = 0
                    held_back = False
                    with db.session() as conn:
                        for l in found:
                            if db.upsert_summary(conn, l, run_started) == "new":
                                new += 1
                        if complete:
                            gone, held_back = db.mark_unseen_inactive(
                                conn, src, borough, run_started, scope.price_min, scope.price_max,
                                scope.beds_min, scope.beds_max)
                    if not complete:
                        st.add(f"{SOURCE_LABELS[src]} {borough}: the site didn't return every result, so no listings "
                               "were marked as gone this time.")
                    elif held_back:
                        st.add(f"{SOURCE_LABELS[src]} {borough}: unusually few results, so recently seen listings were "
                               "kept for now.")
                    with st.lock:
                        c = st.counts.setdefault(src, {"found": 0, "new": 0, "gone": 0, "details": 0})
                        c["found"] += len(found)
                        c["new"] += new
                        c["gone"] += gone
                    st.add(f"{SOURCE_LABELS[src]} {borough}: {len(found)} listings ({new} new, {gone} no longer listed)")

            with st.lock:
                st.phase = "details"
            budget = int(settings.get("max_details_per_run") or 0)
            attempted: set = set()
            for _pass in range(3):
                if budget <= 0:
                    break
                with db.session() as conn:
                    listings = db.load_listings(conn, boroughs, sources)
                    marks = db.get_marks(conn)
                view = self.commute.view() if self.commute is not None else None
                groups = build_groups(listings, marks, commute=view)
                cands = [l for l in planner.detail_candidates(groups, query, settings.get("price_min"),
                                                              settings.get("price_max"), budget + len(attempted),
                                                              commute_max=settings.get("commute_max") or None)
                         if l.key not in attempted][:budget]
                if not cands:
                    break
                with st.lock:
                    st.details_total += len(cands)
                st.add(f"Downloading details for {len(cands)} listings (needed to check keywords/amenities)…")
                attempted.update(l.key for l in cands)
                budget -= len(cands)
                self._fetch_details_parallel(sess, cands)
            if budget <= 0:
                st.add("Reached the per-refresh detail limit (Settings); the rest will be fetched next time.")
        except Stopped:
            summary = "stopped"
            st.add("Refresh stopped.")
        except BrowserClosed:
            summary = "stopped"
            st.add("The browser window was closed, so the refresh stopped. Click Refresh to continue, and leave "
                   "that window open while it works (minimizing it is fine).")
        except Exception as e:  # noqa: BLE001
            summary = "failed"
            self._error(f"Refresh failed: {e}")
            log.error(traceback.format_exc())
        finally:
            finished = now_iso()
            try:
                with db.session() as conn:
                    db.set_state(conn, "last_refresh", {"finished_at": finished, "status": summary,
                                                        "counts": st.counts})
            except Exception:  # noqa: BLE001
                log.error(traceback.format_exc())
            if summary != "stopped":
                st.add(f"Refresh {summary}.")
            with st.lock:  # publish the outcome last, so the UI never sees a half-finished state
                st.running = False
                st.phase = "idle"
                st.finished_at = finished
                st.waiting_for = None
                st.outcome = summary

    def _fetch_details_parallel(self, sess: RemoteSession, cands: List[Listing]) -> None:
        """One thread per site, each politely paced; the browser itself runs requests one at a time."""
        by_source: Dict[str, List[Listing]] = {}
        for l in cands:
            by_source.setdefault(l.source, []).append(l)
        fatal: List[BaseException] = []
        abort = threading.Event()
        local = RemoteSession(self.worker, self.limiter, priority=10,
                              should_stop=lambda: self._stop.is_set() or abort.is_set())

        def run(items: List[Listing]) -> None:
            failures = 0
            try:
                for l in items:
                    if self._stop.is_set() or abort.is_set():
                        return
                    res = self._fetch_details(local, l)
                    failures = 0 if res is not None else failures + 1
                    with self.status.lock:
                        self.status.details_done += 1
                    if failures >= 8:
                        self._error(f"Skipping the remaining {SOURCE_LABELS[l.source]} details after repeated errors "
                                    "(the site may have changed or be blocking requests).")
                        return
            except Stopped:
                return
            except Blocked as e:
                self._error(str(e))
                return
            except BaseException as e:  # noqa: BLE001 - e.g. the browser window was closed
                fatal.append(e)
                abort.set()

        threads = [threading.Thread(target=run, args=(items,), name=f"details-{src}", daemon=True)
                   for src, items in by_source.items()]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        if self._stop.is_set():
            raise Stopped()
        if fatal:
            raise fatal[0]

    def _fetch_details(self, sess: RemoteSession, l: Listing) -> Optional[DetailResult]:
        label = SOURCE_LABELS[l.source]
        try:
            res = SCRAPERS[l.source].details(sess, l)
        except (Stopped, BrowserClosed, Blocked):
            raise
        except Exception as e:  # noqa: BLE001
            self._error(f"{label}: couldn't load {l.address or l.url} ({e})")
            return None
        self.save_detail_result(l, res)
        with self.status.lock:
            c = self.status.counts.setdefault(l.source, {"found": 0, "new": 0, "gone": 0, "details": 0})
            c["details"] += 1
        return res

    @staticmethod
    def save_detail_result(l: Listing, res: DetailResult) -> None:
        with db.session() as conn:
            if res.gone:
                db.deactivate(conn, l.source, l.source_id)
            elif res.units or (res.listing is not None and res.listing.kind == "building"):
                parent = res.listing or l
                parent.borough = parent.borough or l.borough
                parent.neighborhood = parent.neighborhood or l.neighborhood
                db.save_building_units(conn, parent, res.units)
            elif res.listing is not None:
                res.listing.parent_id = l.parent_id
                res.listing.kind = "unit"
                db.save_details(conn, res.listing)

    # ------------------------------------------------------------------ on-demand
    def load_details_now(self, listings: List[Listing], timeout: float = 120) -> List[str]:
        """Fetch details for one apartment right away (when you open it). Returns error messages."""
        errors: List[str] = []
        sess = RemoteSession(self.worker, self.interactive_limiter, priority=0)
        deadline = time.time() + timeout
        with self._details_lock:
            for l in listings:
                if time.time() > deadline:
                    break
                try:
                    res = SCRAPERS[l.source].details(sess, l)
                    self.save_detail_result(l, res)
                except Exception as e:  # noqa: BLE001
                    errors.append(f"{SOURCE_LABELS[l.source]}: {e}")
        return errors

    def shutdown(self) -> None:
        self._stop.set()
        self.worker.close_browser()


class AutoRefresher(threading.Thread):
    """Starts a refresh every N hours (Settings → auto refresh) while the app is open."""

    def __init__(self, manager: RefreshManager):
        super().__init__(name="auto-refresh", daemon=True)
        self.manager = manager

    def run(self) -> None:
        while True:
            time.sleep(60)
            try:
                with db.session() as conn:
                    hours = float(db.get_settings(conn).get("auto_refresh_hours") or 0)
                    last = (db.get_state(conn, "last_refresh") or {}).get("finished_at")
                if hours <= 0 or self.manager.running:
                    continue
                if last:
                    elapsed = (datetime.now(timezone.utc) - datetime.fromisoformat(last)).total_seconds()
                    if elapsed < hours * 3600:
                        continue
                self.manager.start()
            except Exception:  # noqa: BLE001
                log.debug(traceback.format_exc())
