"""Kaltura MediaSpace videos (mediaspace.epfl.ch and other Kaltura sites).

A MediaSpace link like https://mediaspace.epfl.ch/media/<name>/0_129ottqf/30529
names a Kaltura "entry" (0_129ottqf). yt-dlp doesn't know MediaSpace pages
("Unsupported URL"), but Kaltura's own API does, and for most course videos
it works without signing in:

1. start an anonymous "widget" session for the site's partner (EPFL: 113 on
   SWITCH's Kaltura, api.cast.switch.ch),
2. list the entry's encodings (flavors) and pick the best one up to 1080p,
3. download it through playManifest (format/url), which redirects to the file.

Channels (https://mediaspace.epfl.ch/channel/<name>/<id>) only list their
videos to signed-in users, so the browser reads the list (see
browser_video.Capture.entries) and each video is then fetched like above.
"""
import re
from urllib.parse import unquote, urlparse

import requests

# Kaltura sites we know: host -> (API address, partner id).
KNOWN = {
    "mediaspace.epfl.ch": ("https://api.cast.switch.ch", 113),
    "mediaspace.kaltura.switch.ch": ("https://api.cast.switch.ch", 113),
}
ENTRY_RE = re.compile(r"(?:/|entry_?id[=/:]|entryId[=/:])([01]_[a-z0-9]{8})(?=$|[/?#&])", re.I)
MEDIASPACE_RE = re.compile(r"^https?://(?:mediaspace\.[\w.-]+|[\w.-]*kaltura[\w.-]*|api\.cast\.switch\.ch)/", re.I)
CHANNEL_RE = re.compile(r"/(?:channel|category)/", re.I)
SERVICE_RE = re.compile(r"""serviceUrl\\?["']\s*:\s*\\?["'](https?:[^"'\\]*(?:\\/[^"'\\]*)*)""")
PARTNER_RE = re.compile(r"""partnerId\\?["']?\s*:\s*\\?["']?(\d+)""")
MAX_HEIGHT = 1080


class KalturaError(Exception):
    """A video Kaltura says is gone."""


def is_mediaspace(url: str) -> bool:
    return bool(MEDIASPACE_RE.match(url or ""))


def entry_id(url: str):
    if not is_mediaspace(url):
        return None
    m = ENTRY_RE.search(urlparse(url).path + "?" + urlparse(url).query)
    return m.group(1) if m else None


def is_channel(url: str) -> bool:
    return is_mediaspace(url) and not entry_id(url) and bool(CHANNEL_RE.search(urlparse(url).path))


def clean_channel_url(url: str) -> str:
    """Opening .../subscribe subscribes you to the channel: never open that."""
    return re.sub(r"/(?:subscribe|unsubscribe|join)/?(?=$|[?#])", "", url, flags=re.I)


def _service(url: str, s: requests.Session):
    host = (urlparse(url).hostname or "").lower()
    if host in KNOWN:
        return KNOWN[host]
    try:
        page = s.get(url, timeout=45).text
    except requests.RequestException:
        return None
    svc, pid = SERVICE_RE.search(page), PARTNER_RE.search(page)
    if not (svc and pid):
        return None
    return svc.group(1).replace("\\/", "/").rstrip("/"), int(pid.group(1))


def _api(s, svc, service, action, **params):
    params["format"] = 1
    r = s.get(f"{svc}/api_v3/service/{service}/action/{action}", params=params, timeout=60)
    return r.json()


def media_info(url: str, user_agent: str):
    """{"title", "url", "ext", "height"} for one Kaltura video, or None when
    the API can't give it without signing in (the browser can still try).
    Raises KalturaError when the video was deleted."""
    eid = entry_id(url)
    if not eid:
        return None
    s = requests.Session()
    s.headers["User-Agent"] = user_agent
    found = _service(url, s)
    if not found:
        return None
    svc, pid = found
    try:
        ks = _api(s, svc, "session", "startWidgetSession", widgetId=f"_{pid}").get("ks")
        if not ks:
            return None
        entry = _api(s, svc, "baseEntry", "get", entryId=eid, ks=ks)
        if entry.get("objectType") == "KalturaAPIException":
            if entry.get("code") == "ENTRY_ID_NOT_FOUND":
                raise KalturaError("this MediaSpace video no longer exists (deleted by its owner)")
            return None
        flavors = _api(s, svc, "flavorAsset", "getByEntryId", entryId=eid, ks=ks)
    except (requests.RequestException, ValueError):
        return None
    if not isinstance(flavors, list):
        return None
    ready = [f for f in flavors if f.get("status") == 2 and (f.get("height") or 0) > 0]
    if not ready:
        return None
    usable = [f for f in ready if f["height"] <= MAX_HEIGHT] or ready

    def rank(f):  # highest picture, then a normal .mp4 over the (huge) original upload
        return (f["height"], (f.get("fileExt") or "") == "mp4", not f.get("isOriginal"), f.get("size") or 0)
    best = max(usable, key=rank)
    ext = (best.get("fileExt") or "mp4").lower()
    return {
        "title": entry.get("name") or eid,
        "height": best["height"],
        "ext": ext,
        "url": f"{svc}/p/{pid}/sp/{pid}00/playManifest/entryId/{eid}/flavorId/{best['id']}"
               f"/format/url/protocol/https/a.{ext}",
    }


def channel_name(title: str, url: str) -> str:
    """'FIN-525 Financial big data - EPFL - Ecole ...' -> 'FIN-525 Financial big data'."""
    name = re.split(r"\s+-\s+(?:EPFL|Kaltura|MediaSpace)\b", title or "", maxsplit=1)[0].strip()
    if not name:
        parts = [p for p in urlparse(url).path.split("/") if p]
        name = unquote(parts[1]).replace("+", " ") if len(parts) > 1 else "MediaSpace channel"
    return name
