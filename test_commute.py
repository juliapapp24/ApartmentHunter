import csv
import io
import zipfile
from datetime import date

import pytest

from apthunter import commute as C, db, geocode as G, transit as T
from apthunter.models import Group, Listing
from apthunter.planner import over_commute
from apthunter.query import compile_query

# A tiny subway: line A runs S1 -> S2 -> S3 every 10 minutes, line G runs T1 -> T2 at :05, :15, ...
# S3 and T1 are a 100 m walk apart, and the destination is next to T2.
STOPS = {"S1": (40.700, -73.950), "S2": (40.710, -73.950), "S3": (40.720, -73.950),
         "T1": (40.7205, -73.951), "T2": (40.730, -73.951)}
DEST = (40.7305, -73.951)
BASE = "http://127.0.0.1:8765"


def _hms(secs):
    return f"{secs // 3600:02d}:{secs % 3600 // 60:02d}:{secs % 60:02d}"


def _csv(z, name, rows):
    buf = io.StringIO()
    csv.writer(buf).writerows(rows)
    z.writestr(name, buf.getvalue())


def write_gtfs(path, stops, routes, trips, transfers=()):
    """trips: [(route, trip_id, [(stop, seconds, no_pickup, no_drop_off), ...])], all running on weekdays."""
    times = [["trip_id", "arrival_time", "departure_time", "stop_id", "stop_sequence", "pickup_type", "drop_off_type"]]
    for _route, tid, calls in trips:
        times += [[tid, "" if t is None else _hms(t), "" if t is None else _hms(t), stop, seq, pu, do]
                  for seq, (stop, t, pu, do) in enumerate(calls, 1)]
    times.append([])  # a blank line, as some published timetables have
    with zipfile.ZipFile(path, "w") as z:
        _csv(z, "stops.txt", [["stop_id", "stop_name", "stop_lat", "stop_lon"]] +
             [[k, f"Stop {k}", lat, lng] for k, (lat, lng) in stops.items()])
        _csv(z, "routes.txt", [["route_id", "route_short_name", "route_type", "route_color"]] +
             [[r, r, "1", color] for r, color in routes.items()])
        _csv(z, "calendar.txt", [["service_id", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday",
                                  "sunday", "start_date", "end_date"], ["WK", 1, 1, 1, 1, 1, 0, 0, "20200101", "20351231"]])
        _csv(z, "trips.txt", [["route_id", "service_id", "trip_id", "trip_headsign"]] +
             [[r, "WK", tid, f"{r} terminal"] for r, tid, _ in trips])
        _csv(z, "stop_times.txt", times)
        if transfers:
            _csv(z, "transfers.txt", [["from_stop_id", "to_stop_id", "transfer_type", "min_transfer_time"]] +
                 [list(t) for t in transfers])
    return path


def make_gtfs(path, restrict=None, transfers=()):
    """The tiny subway above; `restrict` maps an A-line stop to (no_pickup, no_drop_off)."""
    restrict = restrict or {}
    trips = []
    for i in range(18):  # 7:00 .. 9:50
        t0 = 7 * 3600 + i * 600
        trips.append(("A", f"A{i}", [(s, t0 + off) + restrict.get(s, (0, 0))
                                     for s, off in (("S1", 0), ("S2", 300), ("S3", 600))]))
        trips.append(("G", f"G{i}", [(s, t0 + off, 0, 0) for s, off in (("T1", 300), ("T2", 660))]))
    return write_gtfs(path, STOPS, {"A": "0039A6", "G": "6CBE45"}, trips, transfers)


def commute_times(path, arrive=9 * 3600):
    net = T.build_network({"subway": path}, arrive, date(2027, 3, 2), lambda m: None)
    return net, T.compute_commute(net, *DEST, arrive)


@pytest.fixture(scope="module")
def network(tmp_path_factory):
    return commute_times(make_gtfs(tmp_path_factory.mktemp("gtfs") / "subway.zip"))


def stop_index(net, name):
    return net.stop_name.index(f"Stop {name}")


# ---------------------------------------------------------------- timetables and routing

def test_service_date_skips_holiday_weeks_and_days_without_full_service():
    weekly = {"WK": ((True,) * 5 + (False, False), date(2026, 1, 1), date(2027, 12, 31))}
    removed = {date(2027, 1, 5): [("WK", "2")]}
    assert T.choose_service_date(weekly, removed, {"WK": 100}, date(2026, 12, 21)) == date(2027, 1, 6)


def test_service_date_falls_back_to_an_expired_timetable():
    weekly = {"WK": ((True,) * 5 + (False, False), date(2025, 1, 1), date(2025, 6, 1))}
    assert T.choose_service_date(weekly, {}, {"WK": 10}, date(2026, 12, 28)) == date(2025, 5, 29)


def test_service_date_follows_a_new_schedule_with_fewer_trips():
    weekdays = (True,) * 5 + (False, False)
    weekly = {"FALL": (weekdays, date(2026, 9, 1), date(2026, 11, 30)),
              "WINTER": (weekdays, date(2026, 12, 1), date(2027, 3, 31))}
    assert T.choose_service_date(weekly, {}, {"FALL": 100, "WINTER": 80}, date(2026, 12, 1)) == date(2026, 12, 8)


def test_commute_uses_the_latest_connection_and_excludes_idle_time_at_the_end(network):
    net, times = network
    # Leave S1 at 8:30, A to S3 (8:40), walk to T1, G at 8:45 -> T2 8:51, walk 115 s. Arriving 8:53 for a 9:00
    # deadline doesn't count the 7 spare minutes; plus 2 minutes to get into the station.
    secs, stop = times.best_for(*STOPS["S1"])
    assert secs == 1375 + T.ACCESS_SEC[T.MODE_SUBWAY]
    assert times.stop_via[stop] == "A → G"
    assert times.best_for(40.7302, -73.951) == (33, -1)  # next door: just walk
    assert times.best_for(40.600, -73.950) == (None, -1)  # nothing within reach


def test_all_caps_bus_stop_names_are_tidied():
    assert T._tidy("GATES AV/SENECA AV") == "Gates Av/Seneca Av"
    assert T._tidy("W 8 ST/AV OF THE AMERICAS") == "W 8 St/Av Of The Americas"
    assert T._tidy("JFK AIRPORT 8TH ST") == "JFK Airport 8th St"
    assert T._tidy("Myrtle-Wyckoff Avs") == "Myrtle-Wyckoff Avs"


def test_journey_lists_every_leg(network):
    net, times = network
    secs, legs = times.journey(net, *STOPS["S1"])
    assert secs == 1495
    assert [l.kind for l in legs] == ["walk", "ride", "walk", "ride", "walk"]
    a, g = legs[1], legs[3]
    assert (a.route, a.from_name, a.to_name, a.depart, a.arrive, a.stops) == ("A", "Stop S1", "Stop S3", "8:30 AM", "8:40 AM", 2)
    assert (g.route, g.depart, g.arrive, g.color) == ("G", "8:45 AM", "8:51 AM", "6CBE45")
    assert (legs[2].from_name, legs[2].to_name, legs[-1].to_name) == ("Stop S3", "Stop T1", "destination")


def test_best_for_matches_brute_force(network):
    net, times = network

    def brute(lat, lng):
        best = T.metres(lat, lng, *DEST) * T.WALK_SEC_PER_M
        if best > T.MAX_WALK_M * T.WALK_SEC_PER_M * 2:
            best = 1 << 30
        for s in range(net.n_stops):
            d = T.metres(lat, lng, net.stop_lat[s], net.stop_lon[s])
            if times.stop_secs[s] >= 0 and d <= T.MAX_WALK_M:
                best = min(best, d * T.WALK_SEC_PER_M + times.stop_secs[s] + T.ACCESS_SEC[net.stop_mode[s]])
        return None if best > times.horizon else int(best)

    for i in range(25):
        for j in range(9):
            lat, lng = 40.690 + i * 0.002, -73.962 + j * 0.003
            assert times.best_for(lat, lng)[0] == brute(lat, lng), (lat, lng)


def test_transfer_times_are_used_in_the_direction_published(tmp_path):
    # Changing from the A at S3 to the G at T1 takes 400 s (only the reverse is quick), which misses the 8:45 G;
    # walking from S3 to the destination is then faster: leave S1 8:20, arrive 8:30 + 20 min walk.
    net, times = commute_times(make_gtfs(tmp_path / "g.zip", transfers=[("S3", "T1", 2, 400), ("T1", "S3", 2, 60)]))
    assert times.stop_secs[stop_index(net, "S1")] == 1823


def test_stops_where_you_cant_get_on_or_off_are_respected(tmp_path):
    net, times = commute_times(make_gtfs(tmp_path / "a.zip", restrict={"S2": (1, 0)}))
    assert times.stop_secs[stop_index(net, "S2")] == -1 and times.stop_secs[stop_index(net, "S1")] == 1375
    net, times = commute_times(make_gtfs(tmp_path / "b.zip", restrict={"S3": (0, 1)}))
    assert times.stop_secs[stop_index(net, "S1")] == -1


def test_gets_off_where_the_same_train_arrives_soonest(tmp_path):
    # One train an hour: P1 -> P2 (60 m short of the destination) -> P3 (180 m past it). Staying on to P3 and
    # walking back would arrive 7 minutes later.
    stops = {"P1": (40.690, -73.951), "P2": (40.729957, -73.951), "P3": (40.732128, -73.951)}
    trips = [("X", f"X{h}", [("P1", t, 0, 0), ("P2", t + 1800, 0, 0), ("P3", t + 2100, 0, 0)])
             for h, t in enumerate((7 * 3600 + 1200, 8 * 3600 + 1200))]
    net, times = commute_times(write_gtfs(tmp_path / "x.zip", stops, {"X": "FF0000"}, trips))
    assert times.stop_secs[stop_index(net, "P1")] == 1920  # 30 min ride + 2 min walk


def test_late_night_trips_listed_after_24_00_count_for_the_next_morning(tmp_path):
    stops = {"N1": (40.700, -73.951), "N2": (40.729957, -73.951)}
    trips = [("N", "owl", [("N1", 24 * 3600 + 300, 0, 0), ("N2", 24 * 3600 + 1200, 0, 0)])]  # 12:05 -> 12:20 AM
    net, times = commute_times(write_gtfs(tmp_path / "n.zip", stops, {"N": "808183"}, trips), arrive=30 * 60)
    assert times.stop_secs[stop_index(net, "N1")] == 15 * 60 + 120
    # A stop listed without a time between 10:10 PM and 12:20 AM is placed in between (11:15 PM).
    stops["NB"] = (40.715, -73.951)
    trips = [("N", "owl", [("N1", 22 * 3600 + 600, 0, 0), ("NB", None, 0, 0), ("N2", 24 * 3600 + 1200, 0, 0)])]
    net, times = commute_times(write_gtfs(tmp_path / "m.zip", stops, {"N": "808183"}, trips), arrive=30 * 60)
    assert times.stop_secs[stop_index(net, "NB")] == 65 * 60 + 120


def test_arriving_passengers_keep_a_walking_connection_that_a_later_departure_would_hide(tmp_path):
    # At X, line B leaves at 8:38:30, which is the latest way to set off from X. But someone arriving at X on
    # line A at 8:38 can't make that same-stop change; they can still walk 60 m to Y for line C at 8:40.
    stops = {"S1": (40.690, -73.951), "X": (40.700, -73.951), "Y": (40.70054, -73.951),
             "D1": (40.730, -73.951), "D2": (40.730, -73.9505)}
    h = 3600
    trips = [("A", "a", [("S1", 8 * h + 28 * 60, 0, 0), ("X", 8 * h + 38 * 60, 0, 0)]),
             ("B", "b", [("X", 8 * h + 38 * 60 + 30, 0, 0), ("D2", 8 * h + 55 * 60, 0, 0)]),
             ("C", "c", [("Y", 8 * h + 40 * 60, 0, 0), ("D1", 8 * h + 50 * 60, 0, 0)])]
    net, times = commute_times(write_gtfs(tmp_path / "x.zip", stops, {"A": "", "B": "", "C": ""}, trips))
    assert times.stop_secs[stop_index(net, "S1")] == 23 * 60 + 55  # 8:28 -> 8:50 + 115 s walk


def test_published_same_stop_change_times_and_bad_coordinates(tmp_path):
    # Change from E to F at Q2: 8:30 arrival, 8:32 departure. Fine with the default minute, not with a published
    # 3-minute minimum or a "no transfers here" rule. A stop with unusable coordinates is skipped, not fatal.
    stops = {"Q1": (40.690, -73.951), "Q2": (40.710, -73.951), "Q3": (40.729957, -73.951), "BAD": ("NaN", "NaN")}
    trips = [("E", "e", [("Q1", 8 * 3600, 0, 0), ("Q2", 8 * 3600 + 1800, 0, 0)]),
             ("F", "f", [("Q2", 8 * 3600 + 1920, 0, 0), ("Q3", 8 * 3600 + 2400, 0, 0), ("BAD", 8 * 3600 + 2500, 0, 0)])]
    results = []
    for rules in ((), [("Q2", "Q2", 2, 180)], [("Q2", "Q2", 3, "")]):
        path = write_gtfs(tmp_path / f"q{len(results)}.zip", stops, {"E": "", "F": ""}, trips, rules)
        net, times = commute_times(path)
        results.append(times.stop_secs[stop_index(net, "Q1")])
    assert results == [2400 + 120, -1, -1]


def test_commute_in_queries_and_the_max_commute_filter(network):
    view = C.CommuteView(network[1])
    near = Group([Listing(source="zillow", source_id="1", lat=STOPS["S1"][0], lng=STOPS["S1"][1])], commute=view)
    far = Group([Listing(source="zillow", source_id="2", lat=40.600, lng=-73.950)], commute=view)
    unknown = Group([Listing(source="zillow", source_id="3")], commute=view)
    q = compile_query("commute <= 30")
    assert near.commute_minutes() == (25, 25) and q.evaluate(near) is True
    assert far.commute_minutes()[0] > 100 and q.evaluate(far) is False
    assert unknown.commute_minutes() is None and q.evaluate(unknown) is None
    assert over_commute(far, 30) and not over_commute(near, 30) and not over_commute(unknown, 30)
    assert not over_commute(far, 0)  # 0 means no limit
    assert compile_query("(beds == 2 OR @x) AND travel_time < 40", {"x": "has(den)"}).fields() == {"beds", "commute"}


# ---------------------------------------------------------------- geocoding

def test_geocode_coordinates_and_places_outside_the_area():
    p = G.geocode("40.7130, -74.0132", providers=[])
    assert (p.lat, p.lng) == (40.713, -74.0132)
    with pytest.raises(G.GeocodeError):
        G.geocode("51.5, -0.12", providers=[])
    with pytest.raises(G.GeocodeError):
        G.geocode("1 Main St", providers=[lambda t: G.Place("1 MAIN ST, SPRINGFIELD, OH", 39.9, -83.8, "census")])


def test_geocode_judges_the_city_and_zip_not_the_street_name():
    for text in ("388 Greenwich St, New York, NY 10013", "15 Nassau St, New York, NY 10005", "200 Elizabeth St",
                 "10 Clinton Ct", "123 New Jersey Ave, Brooklyn, NY"):
        assert not G.looks_outside_nyc(text), text
    for text in ("1 Main St, Mineola, NY 11501", "1 Main St, Mineola, NY", "30 Hudson St Jersey City NJ"):
        assert G.looks_outside_nyc(text), text
    # Outside NYC, GeoSearch's same-named NYC street is skipped, but the Census geocoder's answer is trusted.
    nyc = lambda t: G.Place("1 Main St, Queens, NY", 40.75, -73.83, G.GEOSEARCH)
    census = lambda t: G.Place("1 MAIN ST, MINEOLA, NY, 11501", 40.749, -73.64, G.CENSUS)
    assert G.geocode("1 Main St, Mineola, NY 11501", providers=[nyc, census]).label.startswith("1 MAIN ST, MINEOLA")


# ---------------------------------------------------------------- app

@pytest.fixture()
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "db_path", lambda: tmp_path / "t.db")
    feed = make_gtfs(tmp_path / "subway.zip")
    monkeypatch.setattr(T, "ensure_feeds", lambda feed_dir, progress, **kw: ({"subway": feed}, []))
    monkeypatch.setattr(C, "geocode", lambda text: G.Place("Test Office, New York, NY", *DEST, "test"))
    from apthunter.server import App
    with db.session() as conn:
        for sid, lat in (("1", STOPS["S1"][0]), ("2", 40.600)):
            db.upsert_summary(conn, Listing(source="streeteasy", source_id=sid, street=f"{sid} Main St", borough="Brooklyn",
                                            price_min=3000, price_max=3000, beds_min=1, beds_max=1, lat=lat, lng=-73.950))
        db.save_settings(conn, {"query": "", "price_min": 0, "price_max": 100000})
    return App(commute_root=tmp_path / "transit")


def _listings(client):
    return client.get("/api/listings", base_url=BASE).get_json()


def test_commute_endpoints(app):
    c = app.flask.test_client()
    c.post("/api/settings", json={"query": "commute <= 40"}, base_url=BASE)
    assert any("no commute address" in w for w in _listings(c)["warnings"])
    c.post("/api/settings", json={"query": ""}, base_url=BASE)

    r = c.post("/api/commute", json={"address": "1 Test Plaza", "arrive": "9:00"}, base_url=BASE).get_json()
    assert r["ok"] and r["status"]["state"] == "working"
    app.commute.wait_idle()
    st = c.get("/api/commute", base_url=BASE).get_json()
    assert (st["state"], st["label"], st["arrive"], st["arrive_label"]) == ("ready", "Test Office, New York, NY", "09:00", "9:00 AM")

    cards = {m["key"]: m for m in _listings(c)["matches"]}
    assert (cards["streeteasy:1"]["commute"], cards["streeteasy:1"]["commute_via"]) == (25, "A → G")
    assert cards["streeteasy:2"]["commute"] is None and cards["streeteasy:2"]["commute_over"] == 100
    route = c.get("/api/commute/route?key=streeteasy:1", base_url=BASE).get_json()
    assert route["ok"] and route["minutes"] == 25 and [l["route"] for l in route["legs"] if l["kind"] == "ride"] == ["A", "G"]

    c.post("/api/settings", json={"commute_max": 30, "sort": "commute"}, base_url=BASE)
    res = _listings(c)
    assert [m["key"] for m in res["matches"]] == ["streeteasy:1"] and res["stats"]["over_commute"] == 1

    from apthunter.server import App
    (app.commute.root / "network.pkl").unlink()  # e.g. deleted by hand: the route view rebuilds it
    restarted = App(commute_root=app.commute.root)  # cached times load instantly after a restart
    assert restarted.commute.status()["state"] == "ready"
    assert restarted.commute.journey(*STOPS["S1"]) is None and restarted.commute.status()["state"] == "working"
    restarted.commute.wait_idle()
    assert restarted.commute.journey(*STOPS["S1"])["minutes"] == 25

    st = c.delete("/api/commute", base_url=BASE).get_json()["status"]
    assert st["state"] == "off" and not st["configured"]
    res = _listings(c)
    assert len(res["matches"]) == 2 and all(m["commute"] is None for m in res["matches"])  # unknown is never filtered out


def test_commute_input_errors_are_reported(app, monkeypatch):
    c = app.flask.test_client()

    def not_found(text):
        raise G.GeocodeError("Couldn't find that address in the New York area.")

    monkeypatch.setattr(C, "geocode", not_found)
    r = c.post("/api/commute", json={"address": "nowhere"}, base_url=BASE).get_json()
    assert not r["ok"] and r["error"].startswith("Couldn't find") and r["status"]["state"] == "off"
    r = c.post("/api/commute", json={"address": "x", "arrive": "25:99"}, base_url=BASE).get_json()
    assert not r["ok"] and "arrival time" in r["error"]


# ---------------------------------------------------------------- listing locations

def test_building_units_get_the_building_location(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "db_path", lambda: tmp_path / "t.db")
    with db.session() as conn:
        db.upsert_summary(conn, Listing(source="zillow", source_id="u3", street="2363 Bedford Ave", unit="3",
                                        lat=40.640, lng=-73.955))  # found in a search with its own location
        b = Listing(source="zillow", source_id="b", kind="building", street="1 A St", lat=40.65, lng=-73.95)
        db.upsert_summary(conn, b)
        db.save_building_units(conn, b, [Listing(source="zillow", source_id="u1", street="1 A St", unit="1"),
                                         Listing(source="zillow", source_id="u3", street="2363 Bedford Ave", unit="3",
                                                 lat=40.65, lng=-73.95),
                                         Listing(source="zillow", source_id="u4", street="2 B St", unit="4")])
        db.upsert_summary(conn, Listing(source="zillow", source_id="u2", street="1 A St", unit="2", parent_id="b"))
        db._backfill_unit_coords(conn)  # units saved by older versions
        units = [db.get_listing(conn, "zillow", sid) for sid in ("u1", "u2", "u3", "u4")]
    # Same address: the building's pin. Own pin known: kept. Another street of the complex: unknown until its page.
    assert [(u.lat, u.lng) for u in units] == [(40.65, -73.95)] * 2 + [(40.640, -73.955), (None, None)]
