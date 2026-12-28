from apthunter import db, refresh
from apthunter.scrapers.common import BrowserClosed


class _ClosedWindow:
    def search(self, *args, **kwargs):
        raise BrowserClosed("The browser window was closed")


def test_closing_the_browser_window_reports_a_stopped_refresh(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "db_path", lambda: tmp_path / "t.db")
    monkeypatch.setattr(refresh, "SCRAPERS", {s: _ClosedWindow() for s in ("streeteasy", "zillow", "redfin")})
    m = refresh.RefreshManager()
    assert m.start()
    m._thread.join(10)
    s = m.status.to_dict()
    assert not s["running"] and s["outcome"] == "stopped"
    assert "window was closed" in s["message"] and "leave that window open" in s["message"]
    with db.session() as conn:
        assert db.get_state(conn, "last_refresh")["status"] == "stopped"
