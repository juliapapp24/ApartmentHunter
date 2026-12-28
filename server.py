"""Local web server: JSON API + the single-page UI."""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from flask import Flask, jsonify, request, send_from_directory

from . import config, db, features as F
from .commute import CommuteManager
from .config import SOURCE_LABELS
from .dedupe import build_groups
from .geocode import GeocodeError
from .models import Group, parse_iso
from .planner import in_price_range, over_commute, search_scope
from .query import QueryError, compile_query, help_info, validate_filter_name
from .refresh import RefreshManager

log = logging.getLogger("apthunter.server")

MAX_MATCHES = 2000
MAX_PENDING = 300


def _sanitize_settings(data: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}

    def num(v, lo, hi, cast=int):
        try:
            return max(lo, min(hi, cast(v)))
        except (TypeError, ValueError):
            return None

    for k in ("price_min", "price_max"):
        if k in data:
            v = num(data[k], 0, 100000)
            if v is not None:
                out[k] = v
    if "boroughs" in data and isinstance(data["boroughs"], list):
        out["boroughs"] = [b for b in config.BOROUGHS if b in data["boroughs"]]
    if "sources" in data and isinstance(data["sources"], list):
        out["sources"] = [s for s in config.SOURCES if s in data["sources"]]
    if "query" in data:
        out["query"] = str(data["query"] or "")[:5000]
    if "sort" in data and data["sort"] in ("newest", "price_asc", "price_desc", "photos", "beds", "commute"):
        out["sort"] = data["sort"]
    for k in ("include_pending", "favorites_only", "show_hidden", "show_browser"):
        if k in data:
            out[k] = bool(data[k])
    if "commute_max" in data:
        v = num(data["commute_max"] or 0, 0, 300)
        if v is not None:
            out["commute_max"] = v
    if "auto_refresh_hours" in data:
        v = num(data["auto_refresh_hours"], 0, 168, float)
        if v is not None:
            out["auto_refresh_hours"] = v
    if "max_details_per_run" in data:
        v = num(data["max_details_per_run"], 0, 5000)
        if v is not None:
            out["max_details_per_run"] = v
    return out


def _price_text(lo: Optional[int], hi: Optional[int]) -> str:
    if lo is None:
        return "Price n/a"
    if hi and hi != lo:
        return f"${lo:,} – ${hi:,}"
    return f"${lo:,}"


def _beds_text(lo, hi) -> str:
    def one(b):
        return "Studio" if b == 0 else f"{b:g} bd"
    if lo is None:
        return ""
    return one(lo) if hi in (None, lo) else f"{one(lo)} – {one(hi)}"


def _sort_groups(groups: List[Group], sort: str) -> None:
    if sort == "price_asc":
        groups.sort(key=lambda g: (g.price_interval() or (1e9, 1e9))[0])
    elif sort == "price_desc":
        groups.sort(key=lambda g: (g.price_interval() or (0, 0))[0], reverse=True)
    elif sort == "photos":
        groups.sort(key=lambda g: g.winner.photo_count, reverse=True)
    elif sort == "beds":
        groups.sort(key=lambda g: (-(g.winner.beds_min or 0), (g.price_interval() or (1e9, 1e9))[0]))
    elif sort == "commute":
        groups.sort(key=lambda g: ((g.commute_minutes() or (1e9, 1e9))[0], (g.price_interval() or (1e9, 1e9))[0]))
    else:
        groups.sort(key=lambda g: g.listed_at or g.first_seen or "", reverse=True)


def _commute_card(g: Group) -> Dict[str, Any]:
    info = g.commute_info()
    if info is None:
        return {"commute": None}
    secs, stop = info
    if secs is None:
        return {"commute": None, "commute_over": g.commute.horizon // 60}
    return {"commute": int(round(secs / 60.0)), "commute_via": g.commute.via(stop)}


def _is_new(g: Group) -> bool:
    d = parse_iso(g.first_seen)
    return bool(d and (time.time() - d.timestamp()) < 48 * 3600)


def _card(g: Group, terms) -> dict:
    w = g.winner
    matched = []
    for t in terms:
        v, _ = g.has_term(t)
        if v and t.label not in matched:
            matched.append(t.label)
    iv = g.price_interval()
    return {
        "key": w.key, "group_key": g.key, "source": w.source, "source_label": SOURCE_LABELS[w.source], "url": w.url,
        "kind": w.kind, "address": w.address or w.title, "title": w.title if w.title and w.title != w.street else "",
        "neighborhood": w.neighborhood or next((m.neighborhood for m in g.members if m.neighborhood), ""),
        "borough": w.borough, "price": _price_text(*(iv or (None, None))), "price_min": iv[0] if iv else None,
        "beds": _beds_text(w.beds_min, w.beds_max), "baths": w.baths, "sqft": w.sqft,
        "thumb": w.photos[0]["thumb"] if w.photos else "", "photo_count": w.photo_count,
        "floorplan_count": len(g.floorplans), "details": g.details_complete,
        "sites": [{"source": m.source, "label": SOURCE_LABELS[m.source], "url": m.url, "photo_count": m.photo_count}
                  for m in g.members],
        "matched": matched[:8], "no_fee": any(m.no_fee for m in g.members), "available": w.available,
        "listed_at": g.listed_at, "is_new": _is_new(g), "mark": g.mark,
        "units_available": w.extra.get("units_available") if w.kind == "building" else None,
        **_commute_card(g),
    }


class App:
    def __init__(self, commute_root=None):
        self.commute = CommuteManager(commute_root or (config.DATA_DIR / "transit"))
        self.commute.startup()
        self.refresh = RefreshManager(commute=self.commute)
        self.flask = self._make_flask()

    # ------------------------------------------------------------------ data
    def _load(self, settings: Dict[str, Any]) -> Tuple[List[Group], Dict[str, str]]:
        with db.session() as conn:
            listings = db.load_listings(conn, settings.get("boroughs", config.BOROUGHS),
                                        settings.get("sources", config.SOURCES))
            marks = db.get_marks(conn)
        return build_groups(listings, marks, commute=self.commute.view()), marks

    def results(self, settings: Dict[str, Any]) -> dict:
        with db.session() as conn:
            filters = db.get_filters(conn)
        out: Dict[str, Any] = {"matches": [], "pending": [], "error": None, "warnings": []}
        try:
            q = compile_query(settings.get("query") or "", filters)
            out["warnings"] = list(q.warnings)
        except QueryError as e:
            out["error"] = e.to_dict()
            return out
        if not settings.get("boroughs") or not settings.get("sources"):
            out["warnings"].append("Select at least one borough and one site to see listings.")
        if "commute" in q.fields() and self.commute.view() is None:
            out["warnings"].append(
                "Commute times are still being calculated, so “commute” can't be checked yet."
                if self.commute.status()["state"] == "working" else
                "Your query uses “commute”, but no commute address is set. Add one under “Commute by transit”.")
        t0 = time.time()
        groups, _ = self._load(settings)
        pmin, pmax = settings.get("price_min"), settings.get("price_max")
        cmax = settings.get("commute_max") or None
        matches, pending = [], []
        hidden = over_limit = 0
        for g in groups:
            if g.mark == "hide" and not settings.get("show_hidden"):
                hidden += 1
                continue
            if settings.get("favorites_only") and g.mark != "fav":
                continue
            if not in_price_range(g, pmin, pmax):
                continue
            if over_commute(g, cmax):
                over_limit += 1
                continue
            v = q.evaluate(g)
            if v is True:
                matches.append(g)
            elif v is None:
                pending.append(g)
        _sort_groups(matches, settings.get("sort") or "newest")
        _sort_groups(pending, settings.get("sort") or "newest")
        terms = q.terms()
        out["matches"] = [_card(g, terms) for g in matches[:MAX_MATCHES]]
        if settings.get("include_pending", True):
            out["pending"] = [_card(g, terms) for g in pending[:MAX_PENDING]]
        out["stats"] = {
            "matches": len(matches), "pending": len(pending), "hidden": hidden, "over_commute": over_limit,
            "apartments": len(groups), "listings": sum(len(g.members) for g in groups),
            "scope": search_scope(q, pmin, pmax).describe(), "ms": int((time.time() - t0) * 1000),
        }
        return out

    def _find_group(self, key: str, settings: Dict[str, Any]) -> Optional[Group]:
        groups, marks = self._load(settings)
        for g in groups:
            if any(m.key == key for m in g.members):
                return g
        source, _, sid = key.partition(":")
        with db.session() as conn:
            l = db.get_listing(conn, source, sid)
        return Group([l], marks=marks, commute=self.commute.view()) if l else None

    def detail(self, key: str) -> Optional[dict]:
        with db.session() as conn:
            settings = db.get_settings(conn)
            filters = db.get_filters(conn)
        g = self._find_group(key, settings)
        if g is None:
            return None
        w = g.winner
        if w.kind == "building" and w.extra.get("expanded"):
            return {"replaced": True, "unit_count": w.extra.get("unit_count", 0)}
        try:
            q = compile_query(settings.get("query") or "", filters)
            explain = q.explain(g)
            terms = q.terms()
        except QueryError:
            explain, terms = [], []
        desc_member = next((m for m in g.members if m.description_full and m.description), None) or \
            next((m for m in g.members if m.description), w)
        description = desc_member.description or ""
        spans: List[List[int]] = []
        for t in terms:
            for s, e in F.match_spans(t.feature, t.phrase, description):
                spans.append([s, e])
        amenities: List[str] = []
        for m in g.members:
            for a in m.amenities:
                if a not in amenities:
                    amenities.append(a)
        iv = g.price_interval()
        return {
            "key": w.key, "group_key": g.key, "mark": g.mark, "source": w.source, "source_label": SOURCE_LABELS[w.source],
            "url": w.url, "kind": w.kind, "address": w.address or w.title, "title": w.title,
            "neighborhood": w.neighborhood, "borough": w.borough, "zip": w.zip,
            "price": _price_text(*(iv or (None, None))), "beds": _beds_text(w.beds_min, w.beds_max), "baths": w.baths,
            "sqft": w.sqft, "available": w.available, "listed_at": g.listed_at, "first_seen": g.first_seen,
            "photos": w.photos, "floorplans": g.floorplans, "description": description,
            "description_source": SOURCE_LABELS[desc_member.source], "description_full": desc_member.description_full,
            "highlights": sorted(spans), "amenities": amenities, "explain": explain,
            "needs_details": not g.details_complete or any(m.extra.get("partial_photos") and not m.has_details
                                                           for m in g.members),
            "no_fee": any(m.no_fee for m in g.members),
            "lat": w.lat, "lng": w.lng, "extra": {k: v for k, v in w.extra.items() if isinstance(v, (str, int, float))},
            **_commute_card(g),
            "members": [{"key": m.key, "source": m.source, "label": SOURCE_LABELS[m.source], "url": m.url,
                         "photo_count": m.photo_count, "price": _price_text(m.price_min, m.price_max),
                         "address": m.address, "details": m.has_details, "winner": m is w} for m in g.members],
        }

    # ------------------------------------------------------------------ routes
    def _make_flask(self) -> Flask:
        app = Flask(__name__, static_folder="static", static_url_path="/static")
        app.json.sort_keys = False  # type: ignore[attr-defined]
        local_hosts = ("127.0.0.1", "localhost")

        @app.before_request
        def only_local():
            # Block DNS-rebinding and cross-site requests from other web pages you might have open.
            if (request.host or "").rsplit(":", 1)[0] not in local_hosts:
                return "Forbidden", 403
            origin = request.headers.get("Origin")
            if request.method != "GET" and origin and urlparse(origin).hostname not in local_hosts:
                return "Forbidden", 403
            return None

        @app.after_request
        def no_cache(resp):
            if request.path.startswith("/api/"):
                resp.headers["Cache-Control"] = "no-store"
            elif request.path.startswith("/static/"):
                resp.headers["Cache-Control"] = "no-cache"  # always pick up a newer app.js / app.css
            return resp

        @app.get("/")
        def index():
            resp = send_from_directory(app.static_folder, "index.html")
            resp.headers["Cache-Control"] = "no-store"
            return resp

        @app.get("/api/state")
        def state():
            with db.session() as conn:
                settings = db.get_settings(conn)
                filters = db.get_filters(conn)
                last = db.get_state(conn, "last_refresh")
                counts = db.counts(conn)
            return jsonify({"settings": settings, "filters": self._filters_payload(filters), "help": help_info(),
                            "last_refresh": last, "counts": counts, "refresh": self.refresh.status.to_dict(),
                            "commute": self.commute.status(),
                            "labels": SOURCE_LABELS, "boroughs": list(config.BOROUGHS)})

        @app.post("/api/settings")
        def save_settings():
            values = _sanitize_settings(request.get_json(force=True) or {})
            with db.session() as conn:
                s = db.save_settings(conn, values)
            return jsonify(s)

        @app.get("/api/listings")
        def listings():
            with db.session() as conn:
                settings = db.get_settings(conn)
            return jsonify(self.results(settings))

        @app.post("/api/validate")
        def validate():
            data = request.get_json(force=True) or {}
            with db.session() as conn:
                filters = db.get_filters(conn)
                settings = db.get_settings(conn)
            if data.get("filters"):
                filters = dict(filters, **data["filters"])
            try:
                q = compile_query(data.get("query") or "", filters)
            except QueryError as e:
                return jsonify({"ok": False, "error": e.to_dict()})
            return jsonify({"ok": True, "warnings": q.warnings,
                            "scope": search_scope(q, settings.get("price_min"), settings.get("price_max")).describe()})

        @app.get("/api/listing")
        def listing():
            d = self.detail(request.args.get("key", ""))
            return (jsonify(d), 200) if d else (jsonify({"error": "not found"}), 404)

        @app.post("/api/listing/load")
        def listing_load():
            key = (request.get_json(force=True) or {}).get("key", "")
            with db.session() as conn:
                settings = db.get_settings(conn)
            g = self._find_group(key, settings)
            if g is None:
                return jsonify({"error": "not found"}), 404
            todo = [m for m in g.members if not m.has_details][:3]
            errors = self.refresh.load_details_now(todo) if todo else []
            d = self.detail(key)
            if d is None or d.get("replaced"):  # e.g. a building that was split into units
                return jsonify({"replaced": True, "unit_count": (d or {}).get("unit_count", 0), "errors": errors})
            d["errors"] = errors
            return jsonify(d)

        @app.post("/api/mark")
        def mark():
            data = request.get_json(force=True) or {}
            m = data.get("mark") or ""
            if m not in ("", "fav", "hide"):
                return jsonify({"error": "bad mark"}), 400
            with db.session() as conn:
                db.set_mark(conn, data.get("group_key", ""), m)
            return jsonify({"ok": True})

        @app.get("/api/filters")
        def filters_list():
            with db.session() as conn:
                return jsonify(self._filters_payload(db.get_filters(conn)))

        @app.post("/api/filters")
        def filters_save():
            data = request.get_json(force=True) or {}
            name = (data.get("name") or "").strip().lstrip("@")
            expr = (data.get("expression") or "").strip()
            old = (data.get("old_name") or "").strip() or None
            err = validate_filter_name(name)
            if err:
                return jsonify({"ok": False, "error": {"message": err}})
            if not expr:
                return jsonify({"ok": False, "error": {"message": "The filter expression is empty."}})
            with db.session() as conn:
                filters = db.get_filters(conn)
                if old and old != name:
                    filters.pop(old, None)
                filters[name] = expr
                try:
                    compile_query(expr, filters)  # precise error positions within the expression
                    compile_query("@" + name, filters)  # catches filters that refer to themselves
                except QueryError as e:
                    return jsonify({"ok": False, "error": e.to_dict()})
                db.save_filter(conn, name, expr, old)
                return jsonify({"ok": True, "filters": self._filters_payload(db.get_filters(conn))})

        @app.delete("/api/filters/<name>")
        def filters_delete(name: str):
            with db.session() as conn:
                db.delete_filter(conn, name)
                return jsonify({"ok": True, "filters": self._filters_payload(db.get_filters(conn))})

        @app.post("/api/refresh/start")
        def refresh_start():
            started = self.refresh.start()
            return jsonify({"started": started, "status": self.refresh.status.to_dict()})

        @app.post("/api/refresh/stop")
        def refresh_stop():
            self.refresh.stop()
            return jsonify({"ok": True})

        @app.get("/api/refresh/status")
        def refresh_status():
            with db.session() as conn:
                last = db.get_state(conn, "last_refresh")
                counts = db.counts(conn)
            return jsonify({"status": self.refresh.status.to_dict(), "last_refresh": last, "counts": counts})

        @app.post("/api/browser/close")
        def browser_close():
            if not self.refresh.running:
                threading.Thread(target=self.refresh.worker.close_browser, daemon=True).start()
            return jsonify({"ok": True})

        @app.get("/api/commute")
        def commute_status():
            return jsonify(self.commute.status())

        @app.post("/api/commute")
        def commute_set():
            data = request.get_json(force=True) or {}
            address, arrive = data.get("address"), data.get("arrive")
            try:
                st = self.commute.set_destination(None if address is None else str(address)[:300],
                                                  None if arrive is None else str(arrive)[:10])
            except (GeocodeError, ValueError) as e:
                return jsonify({"ok": False, "error": str(e), "status": self.commute.status()})
            return jsonify({"ok": True, "status": st})

        @app.delete("/api/commute")
        def commute_clear():
            return jsonify({"ok": True, "status": self.commute.clear()})

        @app.get("/api/commute/route")
        def commute_route():
            with db.session() as conn:
                settings = db.get_settings(conn)
            g = self._find_group(request.args.get("key", ""), settings)
            if g is None:
                return jsonify({"ok": False, "error": "Listing not found."}), 404
            c = g.coords()
            if c is None:
                return jsonify({"ok": False, "error": "This listing has no map location, so its commute is unknown."})
            j = self.commute.journey(*c)
            if j is None:
                updating = self.commute.status()["state"] == "working"
                return jsonify({"ok": False, "retry": updating,
                                "error": "Commute times are being updated. This will refresh in a moment."
                                if updating else "Commute times aren't ready yet."})
            st = self.commute.status()
            return jsonify({"ok": True, **j, "to": st["label"], "arrive": st["arrive_label"]})

        return app

    @staticmethod
    def _filters_payload(filters: Dict[str, str]) -> List[dict]:
        out = []
        for name, expr in filters.items():
            err = None
            try:
                compile_query("@" + name, filters)
            except QueryError as e:
                err = e.message
            out.append({"name": name, "expression": expr, "error": err})
        return out
