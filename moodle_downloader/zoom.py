"""Zoom cloud recordings (https://<org>.zoom.us/rec/share/... and /rec/play/...).

Zoom moved its recordings to a new player page in 2026. yt-dlp's Zoom
extractor still looks for the old `window.__data__` block and fails with
"Unable to extract data" (or "'NoneType' object is not subscriptable"). The
new page names a JSON endpoint (`playInfoApi`) that returns the topic and a
signed .mp4 link, which we can download directly.
"""
import html
import json
import re
from urllib.parse import urljoin, urlparse

import requests

ZOOM_REC_RE = re.compile(r"https?://(?:[\w-]+\.)?zoom\.us/rec(?:ording)?/(?:play|share)/[\w.-]+", re.I)
PLAY_INFO_RE = re.compile(r"""playInfoApi\s*:\s*["']([^"']+)["']""")
API_DOMAIN_RE = re.compile(r"""apiDomain\s*:\s*["']([^"']+)["']""")
MEETING_ID_RE = re.compile(r"""meetingId\s*:\s*["']([^"']+)["']""")


class ZoomError(Exception):
    """A Zoom recording that can't be downloaded (deleted, passcode...)."""


def is_zoom_recording(url: str) -> bool:
    return bool(ZOOM_REC_RE.match(url or ""))


def _unescape(s: str) -> str:
    return html.unescape(s.replace("\\/", "/"))


def recording_info(url: str, user_agent: str, session: requests.Session = None) -> dict:
    """{"title", "play_url", "referer", "session"} for a Zoom recording link.

    Raises ZoomError when Zoom says the recording is gone or locked, and
    returns None when the page has an unknown layout (then yt-dlp or the
    browser can still try)."""
    s = session or requests.Session()
    s.headers.update({"User-Agent": user_agent, "Accept-Language": "en-US,en;q=0.8"})
    r = s.get(url, timeout=60)
    page = r.text
    if r.status_code == 404 or re.search(r"This recording does not exist|recording has expired|"
                                         r"has been deleted|no longer available", page, re.I):
        raise ZoomError("this Zoom recording no longer exists (the teacher deleted it or it expired)")
    if r.status_code >= 400:
        raise ZoomError(f"Zoom answered HTTP {r.status_code}")
    if re.search(r"""id=["']password_form["']|passcode_input|enter the passcode""", page, re.I):
        raise ZoomError("this Zoom recording is protected by a passcode")
    base = urlparse(r.url)
    origin = f"{base.scheme}://{base.netloc}/"
    m = PLAY_INFO_RE.search(page)
    if not m:
        # Old page layout: ask Zoom about the meeting, to tell a deleted
        # recording apart from one yt-dlp can still read.
        mid = MEETING_ID_RE.search(page)
        if mid and "/share/" in base.path:
            try:
                info = s.get(urljoin(origin, "nws/recording/1.0/play/share-info/" + mid.group(1)),
                             timeout=60, headers={"Referer": r.url}).json()
            except (requests.RequestException, ValueError):
                return None
            if not info.get("status"):
                msg = info.get("errorMessage") or f"error {info.get('errorCode')}"
                if re.search(r"does not exist|expired|deleted", msg, re.I):
                    raise ZoomError("this Zoom recording no longer exists (the teacher deleted it or it expired)")
                raise ZoomError(f"Zoom: {msg}")
        return None
    d = API_DOMAIN_RE.search(page)
    api = urljoin(_unescape(d.group(1)) + "/" if d else origin, _unescape(m.group(1)))
    j = s.get(api, timeout=60, headers={"Referer": r.url, "Accept": "application/json"})
    try:
        data = j.json()
    except ValueError:
        raise ZoomError(f"Zoom answered HTTP {j.status_code} without recording data")
    if not data.get("status"):
        msg = data.get("errorMessage") or f"error {data.get('errorCode')}"
        raise ZoomError(f"Zoom: {msg}")
    media = (data.get("result") or {}).get("mediaInfo") or {}
    play = media.get("playUrl")
    if not play:
        multi = media.get("multipleSourceInfo") or {}
        for v in multi.values():
            if isinstance(v, dict) and v.get("playUrl"):
                play = v["playUrl"]
                break
    if not play:
        raise ZoomError("Zoom did not give a video link for this recording")
    return {"title": media.get("mediaTopic") or "", "play_url": play, "referer": r.url, "session": s}


if __name__ == "__main__":  # quick manual check: python -m moodle_downloader.zoom URL
    import sys
    info = recording_info(sys.argv[1], "Mozilla/5.0")
    print(json.dumps({k: v for k, v in (info or {}).items() if k != "session"}, indent=1))
