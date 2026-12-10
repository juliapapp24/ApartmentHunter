"""Parsing helpers shared by the site scrapers."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator, List, Optional

from ..models import Listing


class ScrapeError(Exception):
    pass


class Blocked(ScrapeError):
    """The site is showing a captcha / bot check."""


class Stopped(Exception):
    """The user stopped the refresh."""


class BrowserClosed(ScrapeError):
    """The automated browser window was closed."""


@dataclass
class DetailResult:
    listing: Optional[Listing] = None
    units: List[Listing] = field(default_factory=list)
    gone: bool = False


def extract_json_at(s: str, start: int) -> Optional[Any]:
    """Parse the JSON object/array that begins at s[start]."""
    if start < 0 or start >= len(s) or s[start] not in "{[":
        return None
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(s)):
        c = s[i]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
            continue
        if c == '"':
            in_str = True
        elif c in "{[":
            depth += 1
        elif c in "}]":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(s[start:i + 1])
                except ValueError:
                    return None
    return None


def find_json_after(s: str, marker: str, start: int = 0) -> Optional[Any]:
    i = s.find(marker, start)
    if i < 0:
        return None
    j = i + len(marker)
    while j < len(s) and s[j] in " \t\r\n:":
        j += 1
    return extract_json_at(s, j)


def iter_json_after(s: str, marker: str) -> Iterator[Any]:
    i = s.find(marker)
    while i >= 0:
        obj = find_json_after(s, marker, i)
        if obj is not None:
            yield obj
        i = s.find(marker, i + len(marker))


def next_data(html: str) -> Optional[dict]:
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except ValueError:
        return None


def rsc_payload(html: str) -> str:
    """Concatenate the React Server Components payload of a Next.js app-router page."""
    out = []
    for chunk in re.findall(r"self\.__next_f\.push\((\[.*?\])\)\s*</script>", html, re.S):
        try:
            arr = json.loads(chunk)
        except ValueError:
            continue
        if len(arr) > 1 and isinstance(arr[1], str):
            out.append(arr[1])
    return "".join(out)


def ld_json(html: str) -> List[Any]:
    out = []
    for block in re.findall(r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', html, re.S):
        try:
            out.append(json.loads(block))
        except ValueError:
            continue
    return out


def walk(obj: Any) -> Iterator[Any]:
    stack = [obj]
    while stack:
        o = stack.pop()
        yield o
        if isinstance(o, dict):
            stack.extend(o.values())
        elif isinstance(o, list):
            stack.extend(o)


def find_dict(obj: Any, pred, max_nodes: int = 200000) -> Optional[dict]:
    for n, o in enumerate(walk(obj)):
        if n > max_nodes:
            return None
        if isinstance(o, dict) and pred(o):
            return o
    return None


def zphoto(key: str, size: str = "full") -> str:
    """Image URL on Zillow's CDN (used by both Zillow and StreetEasy)."""
    suffix = {
        "full": "uncropped_scaled_within_1536_1152.webp",
        "thumb": "p_e.webp",
        "se_full": "se_extra_large_1500_800.webp",
        "se_thumb": "se_medium_500_250.webp",
    }[size]
    return f"https://photos.zillowstatic.com/fp/{key}-{suffix}"


def to_int(v: Any) -> Optional[int]:
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return int(v)
    m = re.search(r"\d[\d,]*", str(v))
    return int(m.group(0).replace(",", "")) if m else None


def to_float(v: Any) -> Optional[float]:
    if v is None or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        m = re.search(r"\d+(?:\.\d+)?", str(v))
        return float(m.group(0)) if m else None


def epoch_ms_to_date(v: Any) -> str:
    try:
        ms = int(v)
        if ms <= 946684800000:  # treat 0 / pre-2000 values as "unknown"
            return ""
        return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).date().isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def days_ago_iso(days: Any) -> str:
    try:
        d = datetime.now(timezone.utc) - timedelta(days=float(days))
    except (TypeError, ValueError):
        return ""
    return d.replace(microsecond=0).isoformat()


def clean_text(s: Any) -> str:
    if not s:
        return ""
    s = re.sub(r"<br\s*/?>", "\n", str(s), flags=re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    s = s.replace("&amp;", "&").replace("&nbsp;", " ").replace("&#39;", "'").replace("&quot;", '"')
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\n\s*\n\s*\n+", "\n\n", s)
    return s.strip()


def strip_json_prefix(text: str) -> str:
    t = text.lstrip()
    return t[4:] if t.startswith("{}&&") else t


def loads(text: str) -> Any:
    try:
        return json.loads(strip_json_prefix(text))
    except ValueError as e:
        snippet = re.sub(r"\s+", " ", text[:200])
        raise ScrapeError(f"unexpected response (not JSON): {snippet}") from e
