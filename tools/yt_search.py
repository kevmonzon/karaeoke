"""
yt_search.py — the shared YouTube embed blocklist and the keyless YouTube search behind
/api/youtube-search and /api/youtube-block.

Split out of serve.py with the code unchanged. The blocklist file path (YOUTUBE_BLOCKLIST_PATH,
under DATA_DIR) is read from serve at call time. Stdlib only.
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import urllib.parse
import urllib.request

_host = None   # the serve module, bound by serve.py at import: the shared settings are read from it
               # at call time, so anything set on serve (DATA_DIR, in the tests) is seen here too.


def bind(host) -> None:
    global _host
    _host = host


# A browser-like UA for the /api/youtube-search scrape. YouTube serves stripped-down /
# consent-wall HTML to non-browser agents (our setup UA gets degraded markup that lacks
# ytInitialData), so the search endpoint impersonates a desktop Chrome.
YT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


# ---------------------------------------------------------------------------
# Shared YouTube embed blocklist — reported by clients, filtered for everyone
# ---------------------------------------------------------------------------
_yt_blocklist: set[str] = set()
_yt_blocklist_lock = threading.Lock()
# A YouTube video id. Always test it with fullmatch: with match, "$" also matches before a
# trailing newline, so "abcdefghijk\n" passed (audit A13).
_YT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
YT_BLOCKLIST_MAX = 100_000                       # sanity cap so the file can't grow unbounded


def _load_yt_blocklist() -> None:
    global _yt_blocklist
    try:
        with open(_host.YOUTUBE_BLOCKLIST_PATH, encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, list):
            _yt_blocklist = {x for x in data if isinstance(x, str) and _YT_ID_RE.fullmatch(x)}
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        _yt_blocklist = set()


def _save_yt_blocklist() -> None:
    try:
        os.makedirs(_host.DATA_DIR, exist_ok=True)
        tmp = _host.YOUTUBE_BLOCKLIST_PATH + ".part"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(sorted(_yt_blocklist), fh)
        os.replace(tmp, _host.YOUTUBE_BLOCKLIST_PATH)
    except OSError as exc:  # noqa: BLE001
        print(f"  ! could not write youtube-blocklist.json: {exc}", file=sys.stderr)


# Per-IP rate limit on block reports. The endpoint is unauthenticated by design (self-hosted
# trust model), but a blocked id is PERSISTENT and shared with every user of the deployment,
# with no un-block UI — so an unthrottled reporter can quietly censor real karaoke videos for
# the whole house. A generous bucket still stops a script; a real client reports one id at a
# time when a video actually fails to embed.
_yt_block_rate: dict[str, list] = {}
YT_BLOCK_RATE_MAX = 30      # reports per window, per client
YT_BLOCK_RATE_WINDOW = 60.0  # seconds


def _yt_block_allowed(client: str) -> bool:
    """Token-bucket check for one block reporter. Call under no lock; takes its own."""
    now = time.time()
    with _yt_blocklist_lock:
        start, count = _yt_block_rate.get(client, [now, 0])
        if now - start >= YT_BLOCK_RATE_WINDOW:
            start, count = now, 0
        if count >= YT_BLOCK_RATE_MAX:
            _yt_block_rate[client] = [start, count]
            return False
        _yt_block_rate[client] = [start, count + 1]
        if len(_yt_block_rate) > 512:  # bound the table; stale windows are worthless anyway
            for key in [k for k, v in _yt_block_rate.items() if now - v[0] >= YT_BLOCK_RATE_WINDOW]:
                _yt_block_rate.pop(key, None)
        return True


def _add_yt_blocked(ids) -> int:
    """Add valid videoIds to the shared blocklist (persisting on change). Returns the new total."""
    with _yt_blocklist_lock:
        changed = False
        for vid in ids or []:
            if len(_yt_blocklist) >= YT_BLOCKLIST_MAX:
                break
            if isinstance(vid, str) and _YT_ID_RE.fullmatch(vid) and vid not in _yt_blocklist:
                _yt_blocklist.add(vid)
                changed = True
        if changed:
            _save_yt_blocklist()
        return len(_yt_blocklist)


# ---------------------------------------------------------------------------
# Keyless YouTube search (server-side scrape) — powers /api/youtube-search
# ---------------------------------------------------------------------------
def _runs_text(obj) -> str:
    """Text from a YouTube {runs:[{text}]} or {simpleText} node."""
    if not isinstance(obj, dict):
        return ""
    if "simpleText" in obj:
        return obj["simpleText"] or ""
    runs = obj.get("runs")
    if isinstance(runs, list):
        return "".join(r.get("text", "") for r in runs if isinstance(r, dict))
    return ""


def _iter_video_renderers(node):
    """Yield every videoRenderer dict anywhere in the parsed JSON, in document order.
    Walking the whole tree is robust to YouTube reshuffling the container structure."""
    if isinstance(node, dict):
        vr = node.get("videoRenderer")
        if isinstance(vr, dict):
            yield vr
        for v in node.values():
            yield from _iter_video_renderers(v)
    elif isinstance(node, list):
        for v in node:
            yield from _iter_video_renderers(v)


def _youtube_search(query: str, max_results: int = 20):
    """Keyless server-side YouTube search: fetch the public results page and parse the
    embedded ytInitialData JSON → [{videoId, title, channelTitle}]. Best-effort — any
    failure raises and the caller returns an empty set. No API key, no quota. BYOC-clean:
    live metadata only, nothing stored or redistributed (playback is the official embed)."""
    url = "https://www.youtube.com/results?" + urllib.parse.urlencode(
        {"search_query": query, "hl": "en", "gl": "US"}
    )
    req = urllib.request.Request(url, headers={
        "User-Agent": YT_USER_AGENT,
        "Accept-Language": "en-US,en;q=0.9",
        "Cookie": "CONSENT=YES+1",  # skip the EU consent interstitial so ytInitialData is present
    })
    with urllib.request.urlopen(req, timeout=12) as resp:
        html = resp.read().decode("utf-8", "replace")

    m = (re.search(r"ytInitialData\s*=\s*(\{.*?\})\s*;\s*</script>", html, re.DOTALL)
         or re.search(r'ytInitialData"\]\s*=\s*(\{.*?\})\s*;\s*</script>', html, re.DOTALL))
    if not m:
        return []
    data = json.loads(m.group(1))

    with _yt_blocklist_lock:
        blocked = frozenset(_yt_blocklist)  # snapshot: exclude videos already known un-embeddable

    out, seen = [], set()
    for vr in _iter_video_renderers(data):
        vid = vr.get("videoId")
        if not vid or vid in seen or vid in blocked:
            continue
        title = _runs_text(vr.get("title"))
        if not title:
            continue
        channel = _runs_text(vr.get("ownerText")) or _runs_text(vr.get("longBylineText"))
        seen.add(vid)
        out.append({"videoId": vid, "title": title, "channelTitle": channel})
        if len(out) >= max_results:
            break
    return out
