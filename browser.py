"""Runs all site requests inside one real Chrome window.

StreetEasy, Zillow and Redfin block plain HTTP clients, so every request is made with ``fetch()``
from inside a normal browser tab on the site (same cookies and fingerprint as you browsing).
If a site shows a captcha, the app waits for you to solve it in that window.

Playwright objects must be used from the thread that created them, so a single worker thread
owns the browser and other threads submit work to it.
"""
from __future__ import annotations

import concurrent.futures
import itertools
import logging
import queue
import random
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

from ..config import SOURCE_LABELS
from .common import Blocked, BrowserClosed, ScrapeError, Stopped, loads

log = logging.getLogger("apthunter.browser")

SITE_LANDING = {
    "streeteasy": "https://streeteasy.com/for-rent/brooklyn",
    "zillow": "https://www.zillow.com/brooklyn-new-york-ny/rentals/",
    "redfin": "https://www.redfin.com/county/1968/NY/Kings-County/apartments-for-rent",
}

_BLOCK_MARKERS = (
    "px-captcha", "captcha-container", '"blockScript"', "captcha.px-cdn.net", "/_Incapsula_Resource",
    "Access to this page has been denied", "Let's confirm you are human", "Please verify you are a human",
    "<title>Human Verification",
)
_BLOCK_TITLES = ("Access to this page has been denied", "Let's confirm you are human", "Human Verification",
                 "Pardon Our Interruption")

FETCH_JS = """async ([url, method, headers, body, timeoutMs]) => {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const r = await fetch(url, {method, headers: headers || {}, body: body || undefined,
                                credentials: 'include', signal: ctrl.signal, redirect: 'follow'});
    const text = await r.text();
    return {status: r.status, text, url: r.url, waf: r.headers.get('x-amzn-waf-action') || ''};
  } catch (e) {
    return {status: 0, text: String(e), url, waf: ''};
  } finally { clearTimeout(timer); }
}"""


def looks_blocked(status: int, text: str, waf: str = "") -> bool:
    if waf:
        return True
    head = (text or "")[:40000]
    if any(m in head for m in _BLOCK_MARKERS):
        return True
    return status in (405, 429)


def _is_closed_error(e: BaseException) -> bool:
    msg = str(e)
    return any(s in msg for s in ("has been closed", "Target closed", "Browser closed", "browser has disconnected",
                                  "Connection closed"))


class BrowserSession:
    def __init__(self, profile_dir: Path, show_window: bool = True,
                 on_status: Optional[Callable[..., None]] = None, should_stop: Optional[Callable[[], bool]] = None):
        self.profile_dir = Path(profile_dir)
        self.show_window = show_window
        self.on_status = on_status or (lambda **kw: None)
        self.should_stop = should_stop or (lambda: False)
        self._pw = None
        self.ctx = None
        self.pages: Dict[str, Any] = {}
        self.channel = ""
        self._spare = None

    def start(self) -> None:
        try:
            from patchright.sync_api import sync_playwright
        except ImportError:  # pragma: no cover - fallback if patchright is unavailable
            from playwright.sync_api import sync_playwright
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        self._pw = sync_playwright().start()
        errors = []
        for channel in ("chrome", "msedge", None):
            try:
                kw: Dict[str, Any] = dict(user_data_dir=str(self.profile_dir), headless=not self.show_window,
                                          no_viewport=True, args=["--window-size=1200,850"])
                if channel:
                    kw["channel"] = channel
                self.ctx = self._pw.chromium.launch_persistent_context(**kw)
                self.channel = channel or "chromium"
                break
            except Exception as e:  # noqa: BLE001 - try the next browser
                errors.append(f"{channel or 'bundled chromium'}: {str(e).splitlines()[0]}")
        if self.ctx is None:
            self._pw.stop()
            raise ScrapeError("Could not start a browser. Install Google Chrome (recommended) or run "
                              "'python -m patchright install chromium'. Details: " + " | ".join(errors))
        self._spare = self.ctx.pages[0] if self.ctx.pages else None
        log.info("browser started (%s)", self.channel)

    def close(self) -> None:
        try:
            if self.ctx is not None:
                self.ctx.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            if self._pw is not None:
                self._pw.stop()
        except Exception:  # noqa: BLE001
            pass
        self.ctx = None
        self._pw = None
        self.pages = {}

    # ------------------------------------------------------------------ pages
    def page(self, site: str):
        p = self.pages.get(site)
        if p is not None and not p.is_closed():
            return p
        if self._spare is not None and not self._spare.is_closed():
            p, self._spare = self._spare, None
        else:
            p = self.ctx.new_page()
        self.pages[site] = p
        self._goto(p, SITE_LANDING[site])
        time.sleep(3)  # give the site's bot-protection script time to set its cookies
        return p

    def _goto(self, page, url: str) -> int:
        try:
            resp = page.goto(url, wait_until="domcontentloaded", timeout=60000)
            return resp.status if resp else 0
        except Exception as e:  # noqa: BLE001 - slow pages time out but are usually usable
            if _is_closed_error(e):
                raise BrowserClosed("The browser window was closed") from e
            log.warning("navigation to %s: %s", url, str(e).splitlines()[0])
            return 0

    def _fetch_once(self, page, url: str, method: str, headers, body, timeout: float) -> dict:
        try:
            return page.evaluate(FETCH_JS, [url, method, headers or {}, body, int(timeout * 1000)])
        except Exception as e:  # noqa: BLE001
            if _is_closed_error(e):
                raise BrowserClosed("The browser window was closed") from e
            # The page may be navigating (e.g. a captcha reload); retry once after a pause.
            time.sleep(3)
            return page.evaluate(FETCH_JS, [url, method, headers or {}, body, int(timeout * 1000)])

    def fetch(self, site: str, url: str, method: str = "GET", headers: Optional[dict] = None,
              body: Optional[str] = None, kind: str = "api", timeout: float = 45) -> Tuple[int, str]:
        page = self.page(site)
        res = self._fetch_once(page, url, method, headers, body, timeout)
        if not looks_blocked(res["status"], res["text"], res.get("waf", "")):
            return res["status"], res["text"]
        log.info("%s: request blocked (%s); checking for a captcha", site, res["status"])
        is_page = kind == "html" and method == "GET"
        self._human_check(site, page, url if is_page else SITE_LANDING[site])
        res = self._fetch_once(page, url, method, headers, body, timeout)
        if not looks_blocked(res["status"], res["text"], res.get("waf", "")):
            return res["status"], res["text"]
        if is_page:  # last resort: a real page load
            self._goto(page, url)
            time.sleep(2)
            html = page.content()
            if not looks_blocked(200, html):
                return 200, html
        raise Blocked(f"{SOURCE_LABELS.get(site, site)} is still blocking requests after the verification step.")

    def _page_blocked(self, page) -> bool:
        try:
            title = page.title()
            html = page.content()
        except Exception as e:  # noqa: BLE001 - page is mid-navigation
            if _is_closed_error(e):
                raise BrowserClosed("The browser window was closed") from e
            return True
        return looks_blocked(200, html) or any(t in title for t in _BLOCK_TITLES)

    def _human_check(self, site: str, page, url: str) -> None:
        self._goto(page, url)
        time.sleep(3)
        if not self._page_blocked(page):
            return
        label = SOURCE_LABELS.get(site, site)
        if not self.show_window:
            raise Blocked(f"{label} wants a captcha solved. Turn on 'Show browser window' in Settings and refresh again.")
        try:
            page.bring_to_front()
        except Exception:  # noqa: BLE001
            pass
        log.info("%s: waiting for the user to complete the captcha", site)
        self.on_status(waiting_for=site)
        try:
            deadline = time.time() + 15 * 60
            while time.time() < deadline:
                if self.should_stop():
                    raise Stopped()
                time.sleep(2)
                if not self._page_blocked(page):
                    time.sleep(2)
                    return
            raise Blocked(f"{label}: the captcha was not completed within 15 minutes.")
        finally:
            self.on_status(waiting_for=None)


class BrowserWorker:
    """Owns the BrowserSession on a dedicated thread; other threads call `call(fn)`."""

    def __init__(self, profile_dir: Path, show_window: Callable[[], bool],
                 on_status: Optional[Callable[..., None]] = None, idle_timeout: float = 900):
        self.profile_dir = profile_dir
        self.show_window = show_window
        self.on_status = on_status or (lambda **kw: None)
        self.idle_timeout = idle_timeout
        self.stop_event = threading.Event()
        self._q: "queue.PriorityQueue" = queue.PriorityQueue()
        self._seq = itertools.count()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self.session: Optional[BrowserSession] = None
        self._last_used = time.time()

    @property
    def running(self) -> bool:
        return self.session is not None

    def call(self, fn: Callable[[BrowserSession], Any], priority: int = 10, timeout: Optional[float] = None) -> Any:
        fut: concurrent.futures.Future = concurrent.futures.Future()
        self._q.put((priority, next(self._seq), fn, fut))
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._loop, name="browser-worker", daemon=True)
                self._thread.start()
        return fut.result(timeout=timeout)

    def close_browser(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            try:
                self.call(lambda s: "close", priority=100, timeout=30)
            except Exception:  # noqa: BLE001
                pass

    def _close(self) -> None:
        if self.session is not None:
            self.session.close()
            self.session = None
            log.info("browser closed")

    def _loop(self) -> None:
        while True:
            try:
                _prio, _seq, fn, fut = self._q.get(timeout=5)
            except queue.Empty:
                if self.session is not None and time.time() - self._last_used > self.idle_timeout:
                    self._close()
                continue
            if not fut.set_running_or_notify_cancel():
                continue
            try:
                if self.session is None:
                    s = BrowserSession(self.profile_dir, self.show_window(), self.on_status, self.stop_event.is_set)
                    s.start()
                    self.session = s
                result = fn(self.session)
                if result == "close":
                    self._close()
                fut.set_result(result)
            except BaseException as e:  # noqa: BLE001 - always hand the error to the caller
                if isinstance(e, BrowserClosed) or _is_closed_error(e):
                    self._close()
                    e = e if isinstance(e, BrowserClosed) else BrowserClosed("The browser window was closed")
                fut.set_exception(e)
            finally:
                self._last_used = time.time()


class RateLimiter:
    def __init__(self, intervals: Dict[str, float], scale: float = 1.0):
        self.intervals = intervals
        self.scale = scale
        self._next: Dict[str, float] = {}
        self._lock = threading.Lock()

    def wait(self, site: str, should_stop: Callable[[], bool]) -> None:
        with self._lock:
            now = time.monotonic()
            t = max(now, self._next.get(site, 0.0))
            self._next[site] = t + self.intervals.get(site, 2.0) * self.scale * random.uniform(0.6, 1.4)
        while True:
            d = t - time.monotonic()
            if d <= 0:
                return
            if should_stop():
                raise Stopped()
            time.sleep(min(d, 0.5))


class RemoteSession:
    """What scrapers use: rate-limited requests executed by the browser worker."""

    def __init__(self, worker: BrowserWorker, limiter: RateLimiter, priority: int = 10,
                 should_stop: Optional[Callable[[], bool]] = None):
        self.worker = worker
        self.limiter = limiter
        self.priority = priority
        self.should_stop = should_stop or (lambda: False)

    def fetch(self, site: str, url: str, method: str = "GET", headers: Optional[dict] = None,
              body: Optional[str] = None, kind: str = "api") -> Tuple[int, str]:
        if self.should_stop():
            raise Stopped()
        self.limiter.wait(site, self.should_stop)
        return self.worker.call(lambda s: s.fetch(site, url, method, headers, body, kind), self.priority)

    def fetch_json(self, site: str, url: str, **kw) -> Any:
        status, text = self.fetch(site, url, **kw)
        if status == 404:
            return None
        if status >= 400:
            raise ScrapeError(f"HTTP {status} from {url[:120]}")
        return loads(text)
