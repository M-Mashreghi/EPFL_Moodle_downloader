"""Walks every course and downloads files, folders, pages, links and videos.

Layout:  <destination>/<Course name>/<NN - Section name>/<files>
A state file in <destination>/.moodle-downloader/ remembers what was already
downloaded, so each run only fetches new or changed items.
"""
import hashlib
import html
import json
import re
import time
from pathlib import Path
from urllib.parse import quote, urlparse, unquote

import requests

from .api import MoodleClient, MoodleError
from .archive import Archiver, doc_ext, is_archivable, MAX_FILE_MB
from .browser_video import BROWSER_UA, needs_login
from .config import is_moodle_url, site_label
from .organize import classify, write_course_index, write_root_index
from .texts import CoursePage, has_text, text_hash
from .tools import ffmpeg_path, js_runtimes
from .kaltura import KalturaError, channel_name, clean_channel_url, entry_id, is_channel, media_info
from .zoom import ZoomError, is_zoom_recording, recording_info

INVALID = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}

YOUTUBE_RE = re.compile(
    r"(?:https?:)?//(?:www\.|m\.)?(?:youtube\.com/(?:watch\?(?:[^\"'<>\s]*&)?v=|embed/|shorts/|live/)"
    r"|youtube-nocookie\.com/embed/|youtu\.be/)([A-Za-z0-9_-]{11})")
LINK_RE = re.compile(r"""(?:href|src|data-src)\s*=\s*["'](https?://[^"'<>\s]+)["']""", re.I)
A_TAG_RE = re.compile(r"""<a\b[^>]*?href\s*=\s*["'](https?://[^"'<>\s]+)["'][^>]*>(.*?)</a>""", re.I | re.S)
IFRAME_RE = re.compile(r"""<iframe[^>]+?src\s*=\s*["'](https?://[^"'<>\s]+)["']""", re.I)
MEDIA_EXT = {".mp4", ".webm", ".mov", ".m4v", ".mkv", ".avi", ".wmv", ".flv", ".ogv",
             ".mpg", ".mpeg", ".mp3", ".m4a", ".wav", ".ogg", ".aac", ".flac"}
# yt-dlp errors that just mean "this page has no video", not a real failure.
NO_VIDEO_RE = re.compile(r"Unsupported URL|No video formats found|does not contain|not a video|"
                         r"no suitable|Unable to extract|No video metadata|no video found|"
                         r"unusual and will be skipped", re.I)
# Sites that only host videos: a link there is a video, and a failure is worth
# reporting. Links to any other site (a shop, a newspaper, a cloud folder) are
# only checked quietly for a video, and otherwise kept as a website copy.
VIDEO_HOST_RE = re.compile(
    r"^https?://(?:[\w-]+\.)*(?:youtube\.com|youtu\.be|youtube-nocookie\.com|vimeo\.com|"
    r"zoom\.us/rec|tube\.switch\.ch|switchtube\.ch|mediaspace\.[\w.-]+|kaltura\.com|"
    r"panopto\.(?:com|eu)|dailymotion\.com|loom\.com|streamable\.com|wistia\.(?:com|net)|"
    r"twitch\.tv|ted\.com/talks|mediaserver\.[\w.-]+|video\.[\w-]+\.ch)", re.I)
DRIVE_FOLDER_RE = re.compile(r"^https?://drive\.google\.com/drive/(?:u/\d+/)?folders/", re.I)
TOKEN_IN_TEXT = re.compile(r"[?&]token=[0-9a-zA-Z]+")
# Errors that may mean "you must sign in first".
AUTH_RE = re.compile(r"HTTP Error 40[13]|login|log in|sign in|signin|authenticat|Unsupported URL|"
                     r"Unable to extract|No video formats|Unable to download webpage", re.I)
AUTH_HTTP_RE = re.compile(r"HTTP Error 40[13]|login required|requires? (?:a )?log", re.I)
NOVIDEO_VERSION = 2

SKIP_MODULES = {"forum", "quiz", "choice", "feedback", "chat", "survey", "lti", "workshop",
                "data", "glossary", "wiki", "attendance", "questionnaire", "bigbluebuttonbn"}


def safe_name(name: str, limit: int = 80) -> str:
    name = html.unescape(name or "").strip()
    name = name.replace(": ", " - ").replace(" / ", " - ").replace("/", "-")
    name = INVALID.sub("_", name)
    name = re.sub(r"\s+", " ", name).strip(" .")
    if len(name) > limit:
        stem, dot, ext = name.rpartition(".")
        if dot and 0 < len(ext) <= 8:
            name = stem[: limit - len(ext) - 1].rstrip(" .") + "." + ext
        else:
            name = name[:limit].rstrip(" .")
    if name.split(".")[0].upper() in RESERVED:
        name = "_" + name
    return name or "untitled"


def strip_token(url: str) -> str:
    return re.sub(r"[?&]token=[^&]*", "", url)


def is_media_file(url: str) -> bool:
    return Path(urlparse(url).path).suffix.lower() in MEDIA_EXT


_extractors = None


def is_video_site(url: str) -> bool:
    """True when yt-dlp has a dedicated extractor for this link (YouTube,
    Vimeo, SwitchTube, Kaltura, Zoom, Panopto, ~1800 sites in total)."""
    global _extractors
    if _extractors is None:
        try:
            from yt_dlp.extractor import gen_extractor_classes
            _extractors = [ie for ie in gen_extractor_classes()
                           if ie.ie_key() != "Generic" and ie.working()]
        except ImportError:
            _extractors = []
    return any(ie.suitable(url) for ie in _extractors)


def is_video_host(url: str) -> bool:
    return bool(VIDEO_HOST_RE.match(url) or YOUTUBE_RE.search(url))


def is_drive_folder(url: str) -> bool:
    return bool(DRIVE_FOLDER_RE.match(url))


def direct_doc_url(url: str) -> str:
    """A Dropbox share link shows a preview page; dl=1 gives the file itself."""
    if re.match(r"https?://(?:www\.)?dropbox\.com/", url, re.I):
        if re.search(r"[?&]dl=0", url):
            return re.sub(r"([?&])dl=0", r"\1dl=1", url)
        if "dl=1" not in url:
            return url + ("&" if "?" in url else "?") + "dl=1"
    return url


def canonical_file(url: str) -> str:
    """One name for the different spellings of the same Moodle file link."""
    url = strip_token(url)
    url = re.sub(r"[?&]forcedownload=1\b", "", url)
    return url.replace("/webservice/pluginfile.php", "/pluginfile.php", 1)


MAX_PATH = 250  # Windows can't open longer paths in most programs


def fit_path(path: Path, reserve: int = 5) -> Path:
    """Shorten the file name so the full path stays under Windows' limit
    (reserve: room for ".part" or " (2)")."""
    over = len(str(path)) + reserve - MAX_PATH
    if over <= 0:
        return path
    stem, suffix = path.stem, path.suffix
    keep = max(20, len(stem) - over)
    return path.with_name(stem[:keep].rstrip(" .") + suffix)


def short_error(e) -> str:
    msg = re.sub(r"\x1b\[[0-9;]*m", "", str(e)).replace("ERROR: ", "").strip()
    msg = TOKEN_IN_TEXT.sub("", msg)  # never show the private Moodle token
    msg = msg.split("; please report")[0].split("\n")[0]
    msg = re.sub(r"^\[[\w:]+\] [\w-]+: ", "", msg)  # "[youtube] abc123: "
    msg = re.sub(r" \(caused by .*$", "", msg)
    return msg[:300]


class _QuietLogger:
    def debug(self, msg): pass
    def info(self, msg): pass
    def warning(self, msg): pass
    def error(self, msg): pass


class State:
    def __init__(self, dest: Path):
        self.dir = dest / ".moodle-downloader"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.file = self.dir / "state.json"
        try:
            self.items = json.loads(self.file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.items = {}

    @staticmethod
    def _norm(version):
        return json.loads(json.dumps(version))

    def done(self, key: str, version) -> bool:
        version = self._norm(version)
        item = self.items.get(key)
        if not item or item.get("version") != version:
            return False
        path = item.get("path")
        return not path or Path(path).exists()

    def mark(self, key: str, version, path) -> None:
        self.items[key] = {"version": self._norm(version), "path": str(path) if path else None,
                           "at": time.strftime("%Y-%m-%d %H:%M")}

    def path_for(self, key: str):
        item = self.items.get(key)
        return Path(item["path"]) if item and item.get("path") else None

    def save(self) -> None:
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.items, indent=1, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.file)


class Downloader:
    def __init__(self, client: MoodleClient, dest: Path, log=print, videos: bool = True, browser=None,
                 by_type: bool = True, forums: bool = True, texts: bool = True, websites: bool = True):
        self.client = client
        self.texts = texts  # save the text of each course page (labels, descriptions, pages)
        self.course_page = None  # CoursePage being filled, when texts is on
        self.archiver = None  # Archiver for linked websites, when websites is on
        self.by_type = by_type  # Slides / Exercises / Solutions / ... folders inside each week
        self.forums = forums  # announcements and forum discussions as HTML
        self.section_dirs = set()
        self.course_dirs = []  # (title, folder) for the index pages
        self.browser = browser  # VideoBrowser for videos behind Switch edu-ID, or None
        self.dest = Path(dest)
        self.log = log
        self.videos = videos
        self.state = State(self.dest)
        self.stats = {"new": 0, "updated": 0, "videos": 0, "links": 0, "failed": 0}
        self.claimed = {}  # path -> key, to avoid two items overwriting one file
        self.where = ("", "", "")  # current (course, section, item), for the failure report
        self.failures = {}  # url -> (course, section, name, reason)
        self.tried = set()  # video keys attempted in this run
        self.pages = {}  # cmid -> Page content, for the current course
        # Moodle files already saved, by canonical link: a page's video is
        # listed once as a page file and once inside the page's text.
        self.saved_files = {}
        for k, v in self.state.items.items():
            if k.startswith("http") and v.get("path"):
                self.saved_files[canonical_file(k)] = v["path"]
        if websites:
            self.archiver = Archiver(self.state, browser, log=log, download=self.download_external,
                                     safe_name=safe_name)

    def fail(self, url: str, name: str, reason: str) -> None:
        url = strip_token(url)
        if url in self.failures:
            return
        self.stats["failed"] += 1
        name = name or self.where[2] or "item"
        reason = TOKEN_IN_TEXT.sub("", reason)
        self.failures[url] = (self.where[0], self.where[1], name, reason)
        self.log(f"    ! could not download {name}: {reason}\n      {url}")

    # ---- helpers -------------------------------------------------------
    def typed(self, folder: Path, *names, kind: str = None) -> Path:
        """The type folder (Slides, Exercises, ...) inside a week folder."""
        if not self.by_type or folder not in self.section_dirs:
            return folder
        return folder / (kind or classify(*names))

    def _relocate(self, key: str, folder: Path) -> None:
        """Move an already-downloaded file to where it belongs now (e.g. after
        switching to type folders), instead of downloading it again."""
        prev = self.state.path_for(key)
        if not prev or prev.parent == folder or not prev.exists():
            return
        try:
            folder.mkdir(parents=True, exist_ok=True)
            target = self._unique_path(folder / prev.name, key)
            prev.replace(target)
        except OSError:
            return
        self.state.items[key]["path"] = str(target)
        for d in (prev.parent, prev.parent.parent):
            try:
                if d != self.dest and d.is_relative_to(self.dest):
                    d.rmdir()  # only if empty
            except OSError:
                break
        self.log(f"    > {target.relative_to(self.dest)}")

    def _unique_path(self, path: Path, key: str) -> Path:
        path = fit_path(path, reserve=10)
        previous = self.state.path_for(key)
        if previous and previous.parent == path.parent:
            return previous
        candidate, n = path, 2
        while True:
            owner = self.claimed.get(str(candidate).lower())
            taken_on_disk = candidate.exists() and not self._owned_by_us(candidate, key)
            if (owner is None or owner == key) and not taken_on_disk:
                break
            candidate = path.with_name(f"{path.stem} ({n}){path.suffix}")
            n += 1
        self.claimed[str(candidate).lower()] = key
        return candidate

    def _owned_by_us(self, path: Path, key: str) -> bool:
        p = self.state.path_for(key)
        if p and p == path:
            return True
        # A file we downloaded under another key is someone else's; an
        # unknown file already on disk (e.g. from an earlier run whose state
        # was lost) is treated as ours and overwritten with the same content.
        return not any(v.get("path") == str(path) for v in self.state.items.values())

    def download_file(self, url: str, folder: Path, filename: str, version) -> None:
        key = strip_token(url)
        if self.state.done(key, version):
            self._relocate(key, folder)
            return
        if key in self.failures:
            return
        if version == "embedded" and key not in self.state.items:
            other = self.saved_files.get(canonical_file(key))
            if other and Path(other).exists():
                return  # the same file, already saved under its other link
        existed = key in self.state.items
        folder.mkdir(parents=True, exist_ok=True)
        target = self._unique_path(folder / safe_name(filename, 120), key)
        part = target.with_name(target.name + ".part")
        try:
            with self.client.session.get(self.client.file_url(url), stream=True, timeout=120) as r:
                if r.status_code == 404:
                    raise MoodleError("the file is no longer on Moodle (the course page links to a "
                                      "file that was deleted or renamed)")
                r.raise_for_status()
                ctype = r.headers.get("content-type", "")
                if "application/json" in ctype:
                    # Either a Moodle error, or a file that is JSON (a notebook...).
                    body = r.content
                    try:
                        err = json.loads(body)
                    except ValueError:
                        err = None
                    if isinstance(err, dict) and ("exception" in err or "errorcode" in err):
                        raise MoodleError(err.get("message") or err.get("errorcode"))
                    with open(part, "wb") as f:
                        f.write(body)
                else:
                    with open(part, "wb") as f:
                        for chunk in r.iter_content(1 << 16):
                            f.write(chunk)
            part.replace(target)
        except Exception as e:
            self.fail(url, filename, short_error(e))
            part.unlink(missing_ok=True)
            return
        self.saved_files[canonical_file(key)] = str(target)
        self.state.mark(key, version, target)
        self.stats["updated" if existed else "new"] += 1
        self.log(f"    {'~' if existed else '+'} {target.relative_to(self.dest)}")

    def save_link(self, url: str, folder: Path, name: str) -> None:
        key = "link:" + url
        folder = self.typed(folder, kind="Links")
        if self.state.done(key, 1):
            self._relocate(key, folder)
            return
        folder.mkdir(parents=True, exist_ok=True)
        target = self._unique_path(folder / (safe_name(name, 100) + ".url"), key)
        target.write_text(f"[InternetShortcut]\nURL={url}\n", encoding="utf-8")
        self.state.mark(key, 1, target)
        self.stats["links"] += 1
        self.log(f"    + {target.relative_to(self.dest)}")

    def download_direct(self, url: str, folder: Path) -> None:
        """A plain link to a video/audio file on another website."""
        key = "direct:" + url
        folder = self.typed(folder, kind="Videos")
        if self.state.done(key, 1):
            self._relocate(key, folder)
            return
        if not self.videos:
            return
        folder.mkdir(parents=True, exist_ok=True)
        name = unquote(urlparse(url).path.rsplit("/", 1)[-1]) or "video"
        target = self._unique_path(folder / safe_name(name, 120), key)
        part = target.with_name(target.name + ".part")
        self.log(f"    downloading video {url}")
        try:
            with requests.get(url, stream=True, timeout=120,
                              headers={"User-Agent": "Mozilla/5.0"}) as r:
                r.raise_for_status()
                with open(part, "wb") as f:
                    for chunk in r.iter_content(1 << 16):
                        f.write(chunk)
            part.replace(target)
        except Exception as e:
            part.unlink(missing_ok=True)
            if self.browser is not None and needs_login(url):
                self.protected_video(url, folder, None, key, probe=False)
                return
            self.fail(url, None, short_error(e))
            return
        self.state.mark(key, 1, target)
        self.stats["videos"] += 1
        self.log(f"    + {target.relative_to(self.dest)}")

    def download_external(self, url: str, folder: Path, filename: str, key: str):
        """A document on another website (PDF, slides...). Downloaded once.
        Returns the saved path, or None."""
        if self.state.done(key, 1):
            return self.state.path_for(key)
        if key in self.failures:
            return None
        folder.mkdir(parents=True, exist_ok=True)
        target = self._unique_path(folder / safe_name(filename, 120), key)
        part = target.with_name(target.name + ".part")
        try:
            with requests.get(url, stream=True, timeout=120, headers={"User-Agent": BROWSER_UA}) as r:
                r.raise_for_status()
                size = 0
                with open(part, "wb") as f:
                    for chunk in r.iter_content(1 << 16):
                        size += len(chunk)
                        if size > MAX_FILE_MB << 20:
                            raise RuntimeError(f"larger than {MAX_FILE_MB} MB, skipped")
                        f.write(chunk)
            part.replace(target)
        except Exception as e:
            part.unlink(missing_ok=True)
            if self.browser is None or "larger than" in str(e) or not self._browser_download(url, part):
                self.log(f"    ! could not download {url}: {short_error(e)}")
                self.state.mark(key, 0, None)  # tried; retried on a later run
                return None
            part.replace(target)
        self.state.mark(key, 1, target)
        self.stats["new"] += 1
        self.log(f"    + {target.relative_to(self.dest)}")
        return target

    def _browser_download(self, url: str, part: Path) -> bool:
        """Second try for a document the site refused to the program (403,
        no answer...): download it through the browser, like a person would."""
        self.log(f"    the site refused the download, trying through the browser: {url}")
        try:
            self.browser.download(url, part)
        except Exception as e:
            part.unlink(missing_ok=True)
            self.log(f"    (browser download failed too: {short_error(e)})")
            return False
        head = part.read_bytes()[:512].lower() if part.exists() else b""
        if not head or b"<html" in head or b"<!doctype html" in head:
            part.unlink(missing_ok=True)  # a block page, not the document
            self.log("    (the browser only got a web page, not the document)")
            return False
        return True

    def archive_site(self, url: str, folder: Path, name: str = None):
        """Keep a copy of a linked website (see archive.py). Returns the path."""
        if self.archiver is None or not is_archivable(url) or is_moodle_url(url):
            return None
        web = self.typed(folder, kind="Websites")
        if web == folder:
            web = folder / "Websites"
        try:
            return self.archiver.save(url, web, name, doc_folder=self.typed(folder, name or "", url))
        except Exception as e:
            self.log(f"    ! could not save website {url}: {short_error(e)}")
            return None

    # ---- course page text ---------------------------------------------
    def localize(self, text: str, base: Path) -> str:
        """Point Moodle file links in a text to the downloaded copies (or to
        Moodle without the private token when there is no copy)."""
        def fix(m):
            raw = m.group(0)
            url = html.unescape(raw).split("#")[0]
            clean = strip_token(url)
            variants = {clean, clean.replace("/webservice/pluginfile.php", "/pluginfile.php", 1),
                        clean.replace("/pluginfile.php", "/webservice/pluginfile.php", 1).replace(
                            "/webservice/webservice/", "/webservice/")}
            for v in variants:
                p = self.state.path_for(v)
                if p and p.exists():
                    try:
                        return "/".join(quote(x) for x in p.relative_to(base).parts)
                    except ValueError:
                        return p.as_uri()
            return html.escape(self.client.web_url(url))
        text = self.client.pluginfile_re.sub(fix, text or "")
        # Never write a private Moodle token into a saved page.
        return re.sub(r"(?:\?|&amp;|&)token=[A-Za-z0-9]{6,}", "", text)

    def note(self, mod: dict, body: str = "", link: str = "", local=None, archived=None) -> None:
        if self.course_page is None:
            return
        self.course_page.item(mod.get("modname") or "", mod.get("name") or "", mod.get("url") or "",
                              body, link, local, archived)

    def save_course_page(self, course: dict, course_dir: Path) -> None:
        cp, self.course_page = self.course_page, None
        if cp is None or cp.empty():
            return
        doc, md = cp.write(course_dir, self.localize)
        key = f"text:{self.client.key}:{course['id']}"
        version = text_hash(md, *(str(i.get("local") or "") + str(i.get("archived") or "")
                                  for s in cp.sections for i in s[2]))
        target = course_dir / "Course page.html"
        if self.state.done(key, version) and target.exists():
            return
        course_dir.mkdir(parents=True, exist_ok=True)
        target.write_text(doc, encoding="utf-8")
        (course_dir / "Course page.md").write_text(md, encoding="utf-8")
        existed = key in self.state.items
        self.state.mark(key, version, target)
        self.stats["updated" if existed else "new"] += 1
        self.log(f"    {'~' if existed else '+'} {target.relative_to(self.dest)} (text of the course page)")

    def _ytdlp(self, url: str, folder: Path, outname: str, extra: dict = None) -> str:
        """Run yt-dlp on one URL. Returns the saved file path, or raises."""
        from yt_dlp import YoutubeDL
        ffmpeg = ffmpeg_path()
        opts = {
            # Without ffmpeg, only single-file formats can be saved (often 360p on YouTube).
            "format": "bv*[height<=1080]+ba/b" if ffmpeg else "b[ext=mp4]/b",
            "outtmpl": str(folder / outname),
            "quiet": True, "no_warnings": True, "noprogress": True, "logger": _QuietLogger(),
            "noplaylist": True, "windowsfilenames": True,
            "merge_output_format": "mp4",
            "js_runtimes": js_runtimes(self.log),
            "remote_components": ["ejs:github"],
            "retries": 5, "fragment_retries": 5,
        }
        if ffmpeg:
            opts["ffmpeg_location"] = ffmpeg
        room = MAX_PATH - 15 - len(str(folder))
        if room < 160:
            opts["trim_file_name"] = max(30, room)  # keep the full path under Windows' limit
        opts.update(extra or {})
        folder.mkdir(parents=True, exist_ok=True)
        with YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
            if info is None:
                raise RuntimeError("no video found")
            if info.get("_type") == "playlist":
                entries = [e for e in info.get("entries") or [] if e]
                if not entries:
                    raise RuntimeError("No video formats found")
                info = entries[0]
            path = ydl.prepare_filename(info)
            if not Path(path).exists():
                path = str(Path(path).with_suffix(".mp4"))
        return path

    def download_video(self, url: str, folder: Path, name: str = None, probe: bool = False) -> str:
        """Download with yt-dlp. Returns "ok", "skipped", "novideo" or "failed".

        probe=True is for links that may or may not contain a video: when
        yt-dlp finds none, that is not reported as a failure. Links that
        land on a login page (Switch edu-ID, EPFL) go through the browser."""
        if not self.videos:
            return "skipped"
        m = YOUTUBE_RE.search(url)
        if m:
            url = f"https://www.youtube.com/watch?v={m.group(1)}"
        key = f"yt:{m.group(1)}" if m else "video:" + url
        folder = self.typed(folder, kind="Videos")
        if self.state.done(key, 1):
            self._relocate(key, folder)
            return "ok"
        if key in self.tried:
            return "failed"
        self.tried.add(key)
        # Version 2: links checked before login support existed are checked once more.
        if probe and self.state.done("novideo:" + url, NOVIDEO_VERSION):
            return "novideo"
        try:
            import yt_dlp  # noqa: F401
        except ImportError:
            self.log("    ! yt-dlp is not installed, skipping video " + url)
            return "skipped"
        if not probe:
            self.log(f"    downloading video {url}")
        if is_zoom_recording(url):
            result = self.zoom_video(url, folder, name, key)
            if result:
                return result
        if entry_id(url):
            result = self.kaltura_video(url, folder, name, key)
            if result:
                return result
        elif is_channel(url):
            if self.browser is None:
                self.fail(url, name, "a MediaSpace channel: needs the browser to list its videos")
                return "failed"
            return self.protected_video(clean_channel_url(url), folder, name, key, probe)
        outname = ((safe_name(name, 80).replace("%", "%%") if name else "%(title).80B") + " [%(id)s].%(ext)s")
        try:
            try:
                path = self._ytdlp(url, folder, outname)
            except Exception as e:
                if not (m and "403" in str(e)):
                    raise
                # YouTube sometimes refuses one player's stream links: ask as other players.
                path = self._ytdlp(url, folder, outname, {"extractor_args": {
                    "youtube": {"player_client": ["tv_simply", "web_safari", "mweb"]}}})
        except Exception as e:
            reason = short_error(e)
            no_video = probe and (NO_VIDEO_RE.search(reason) or
                                  re.search(r"HTTP Error 4\d\d|Unable to download webpage", reason))
            if not m and self.browser is not None and (AUTH_RE.search(reason) or no_video) \
                    and (AUTH_HTTP_RE.search(reason) or needs_login(url)):
                return self.protected_video(url, folder, name, key, probe)
            if no_video:
                self.state.mark("novideo:" + url, NOVIDEO_VERSION, None)
                return "novideo"
            self.fail(url, name, reason)
            return "failed"
        self.state.mark(key, 1, path if Path(path).exists() else None)
        self.stats["videos"] += 1
        self.log(f"    + {Path(path).name}")
        return "ok"

    def zoom_video(self, url: str, folder: Path, name, key: str):
        """A Zoom cloud recording, read from Zoom's new player page (yt-dlp
        can't read that page yet). Returns "ok" or "failed", or None to let
        yt-dlp try."""
        try:
            info = recording_info(url, BROWSER_UA)
        except ZoomError as e:
            if self.browser is not None and re.search(r"sign.?in|log.?in|authenticat", str(e), re.I):
                return self.protected_video(url, folder, name, key, probe=False)
            self.fail(url, name, str(e))
            return "failed"
        except requests.RequestException:
            return None
        if not info:
            return None
        title = name or info["title"] or "Zoom recording"
        if info["title"] and name and info["title"].lower() not in name.lower():
            title = f"{name} - {info['title']}"
        tag = hashlib.md5(url.encode()).hexdigest()[:8]
        folder.mkdir(parents=True, exist_ok=True)
        target = self._unique_path(folder / (safe_name(title, 80) + f" [{tag}].mp4"), key)
        part = target.with_name(target.name + ".part")
        try:
            with info["session"].get(info["play_url"], stream=True, timeout=120,
                                     headers={"Referer": info["referer"]}) as r:
                r.raise_for_status()
                with open(part, "wb") as f:
                    for chunk in r.iter_content(1 << 20):
                        f.write(chunk)
            part.replace(target)
        except Exception as e:
            part.unlink(missing_ok=True)
            self.fail(url, name, "Zoom video download failed: " + short_error(e))
            return "failed"
        self.state.mark(key, 1, target)
        self.stats["videos"] += 1
        self.log(f"    + {target.name}")
        return "ok"

    def kaltura_video(self, url: str, folder: Path, name, key: str):
        """A MediaSpace (Kaltura) video, through Kaltura's API. Returns "ok",
        "failed", or None to let yt-dlp / the browser try."""
        try:
            info = media_info(url, BROWSER_UA)
        except KalturaError as e:
            self.fail(url, name, str(e))
            return "failed"
        except requests.RequestException:
            return None
        if not info:
            return None
        title = name or info["title"]
        def norm(t):
            return re.sub(r"[^a-z0-9]", "", t.lower())
        if info["title"] and name and norm(info["title"]) not in norm(name) \
                and norm(name) not in norm(info["title"]):
            title = f"{name} - {info['title']}"
        eid = entry_id(url)
        folder.mkdir(parents=True, exist_ok=True)
        target = self._unique_path(folder / (safe_name(title, 80) + f" [{eid}].{info['ext']}"), key)
        part = target.with_name(target.name + ".part")
        self.log(f"    downloading MediaSpace video {title} ({info['height']}p)")
        try:
            with requests.get(info["url"], stream=True, timeout=120, headers={"User-Agent": BROWSER_UA}) as r:
                r.raise_for_status()
                with open(part, "wb") as f:
                    for chunk in r.iter_content(1 << 20):
                        f.write(chunk)
            part.replace(target)
        except Exception as e:
            part.unlink(missing_ok=True)
            self.fail(url, name, "MediaSpace video download failed: " + short_error(e))
            return "failed"
        self.state.mark(key, 1, target)
        self.stats["videos"] += 1
        self.log(f"    + {target.name}")
        return "ok"

    def channel_videos(self, url: str, entries, folder: Path, title: str) -> str:
        """Every video of a MediaSpace channel, in a folder named after it.
        The channel itself is not marked done, so new videos come next week."""
        chan_dir = folder / safe_name(channel_name(title, url), 70)
        self.log(f"    MediaSpace channel with {len(entries)} video(s): {chan_dir.name}")
        results = []
        for href, vtitle in entries:
            key = "video:" + href
            if self.state.done(key, 1):
                self._relocate(key, chan_dir)
                results.append("ok")
                continue
            results.append(self.kaltura_video(href, chan_dir, vtitle or None, key) or "failed")
            if results[-1] == "failed" and href not in self.failures:
                self.fail(href, vtitle, "MediaSpace did not give a video file for this entry")
        return "ok" if results and all(r == "ok" for r in results) else ("failed" if results else "novideo")

    def protected_video(self, url: str, folder: Path, name, key: str, probe: bool) -> str:
        """A video behind Switch edu-ID / EPFL login: open it in the browser,
        sign in, catch the video stream and download it with the cookies."""
        self.log(f"    video behind a login page, opening it in the browser: {url}")
        try:
            cap = self.browser.fetch(url)
        except Exception as e:
            self.fail(url, name, f"could not open the browser: {short_error(e)}")
            return "failed"
        if cap.login_failed:
            self.fail(url, name, "needs a Switch edu-ID login that didn't finish. Double-click the "
                                 "program and sign in in the browser window that opens "
                                 "(or run --eduid to save your edu-ID email and password).")
            return "failed"
        extra = {"http_headers": {"Referer": cap.final_url, "User-Agent": BROWSER_UA}}
        if cap.cookie_file:
            extra["cookiefile"] = str(cap.cookie_file)
        title = name or cap.title or "video"
        tag = hashlib.md5(url.encode()).hexdigest()[:8]
        page_name = (safe_name(name, 80).replace("%", "%%") if name else "%(title).80B") + " [%(id)s].%(ext)s"
        stream_name = safe_name(title, 80).replace("%", "%%") + f" [{tag}].%(ext)s"
        tries = []
        if cap.final_url != url and is_video_site(cap.final_url):
            tries.append((cap.final_url, page_name))
        tries += [(u, stream_name) for u in cap.candidates()]
        last = "no video found on the page after signing in"
        for u, outname in tries:
            try:
                path = self._ytdlp(u, folder, outname, extra)
            except Exception as e:
                last = short_error(e)
                continue
            self.state.mark(key, 1, path if Path(path).exists() else None)
            self.stats["videos"] += 1
            self.log(f"    + {Path(path).name}")
            return "ok"
        if cap.entries:
            return self.channel_videos(cap.final_url, cap.entries, folder, cap.title or name or "")
        if probe and (not tries or NO_VIDEO_RE.search(last)):
            self.state.mark("novideo:" + url, NOVIDEO_VERSION, None)
            return "novideo"
        self.fail(url, name, last)
        return "failed"

    def from_html(self, text: str, folder: Path) -> None:
        """Videos and files embedded in descriptions, labels and pages."""
        if not text:
            return
        text = html.unescape(text)
        done = set()
        for m in YOUTUBE_RE.finditer(text):
            if m.group(1) not in done:
                done.add(m.group(1))
                self.download_video(m.group(0), folder)
        for m in self.client.pluginfile_re.finditer(text):
            url = m.group(0).split("#")[0]
            if url not in done:
                done.add(url)
                name = unquote(urlparse(url).path.rsplit("/", 1)[-1]) or "file"
                self.download_file(url, self.typed(folder, name), name, version="embedded")
        iframes = {u for u in IFRAME_RE.findall(text)}
        labels = {}
        for url, label in A_TAG_RE.findall(text):
            label = re.sub(r"<[^>]+>|\s+", " ", label).strip()
            if len(label) < 3 or label.startswith("http"):
                label = urlparse(url).netloc + urlparse(url).path.rstrip("/")
            labels.setdefault(url.split("#")[0], label)
        videos = set()  # links that are (or were tried as) videos, not web pages
        for url in LINK_RE.findall(text):
            url = url.split("#")[0]
            if url in done or is_moodle_url(url) or YOUTUBE_RE.search(url):
                continue
            done.add(url)
            if is_media_file(url):
                self.download_direct(url, folder)
                videos.add(url)
            elif is_drive_folder(url):
                # A shared Google Drive folder (often for uploading work): keep the link.
                self.save_link(url, folder, labels.get(url) or "Google Drive folder")
                videos.add(url)
            elif doc_ext(url):
                continue  # a document (PDF...): saved with the website copies below
            elif is_video_host(url):
                self.download_video(url, folder)
                videos.add(url)
            elif is_video_site(url) or url in iframes:
                # A page that may hold a video (news site, embedded player...):
                # try it quietly, and keep a copy of the page if it has none.
                if self.download_video(url, folder, probe=True) == "ok" or url in iframes:
                    videos.add(url)
        # Ordinary links to other websites: keep a copy of the page.
        if self.archiver is not None:
            for url, label in labels.items():
                if is_moodle_url(url) or YOUTUBE_RE.search(url) or url in videos or is_video_host(url):
                    continue
                self.archive_site(direct_doc_url(url), folder, label)

    # ---- modules -------------------------------------------------------
    def handle_files(self, contents, folder: Path, sort_names=None) -> None:
        """sort_names: activity name, to put each file in its type folder."""
        for c in contents or []:
            if c.get("type", "file") != "file" or not c.get("fileurl"):
                continue
            sub = folder
            if sort_names is not None:
                sub = self.typed(folder, *sort_names, c.get("filename") or "")
            for part in (c.get("filepath") or "/").strip("/").split("/"):
                if part:
                    sub = sub / safe_name(part)
            self.download_file(c["fileurl"], sub, c.get("filename") or "file",
                               (c.get("timemodified"), c.get("filesize")))

    def handle_module(self, mod: dict, section_dir: Path, assignments: dict) -> None:
        kind = mod.get("modname")
        name = mod.get("name") or kind
        if mod.get("uservisible") is False:
            return
        contents = mod.get("contents") or []
        description = mod.get("description") or ""
        if kind in SKIP_MODULES:
            self.note(mod, description)
            if kind in ("forum", "quiz", "lti", "feedback", "choice", "workshop", "glossary", "wiki"):
                self.from_html(description, section_dir)  # files and links in the intro
            return

        if kind == "resource":
            self.handle_files(contents, section_dir, sort_names=(name,))
            self.from_html(description, section_dir)
            first = next((c for c in contents if c.get("fileurl")), None)
            self.note(mod, description, local=first and self.state.path_for(strip_token(first["fileurl"])))
        elif kind == "folder":
            fdir = self.typed(section_dir, name) / safe_name(name)
            self.handle_files(contents, fdir)
            self.note(mod, description, local=fdir if fdir.exists() else None)
        elif kind == "url":
            archived = None
            for c in contents:
                link = c.get("fileurl")
                if not link:
                    continue
                if is_moodle_url(link):
                    if "pluginfile.php" in link:
                        self.from_html(link, section_dir)
                    else:
                        self.save_link(link, section_dir, name)
                elif is_media_file(link):
                    self.download_direct(link, section_dir)
                elif is_drive_folder(link):
                    self.save_link(link, section_dir, name)
                else:
                    # Any external link might hold a video: let yt-dlp try,
                    # and keep a shortcut whenever no video was saved.
                    known = is_video_host(link)
                    suffix = Path(urlparse(link).path).suffix.lower()
                    if not known and suffix not in ("", ".html", ".htm", ".php", ".aspx", ".jsp"):
                        result = "novideo"  # a document link, e.g. .pdf
                    else:
                        result = self.download_video(link, section_dir, name=name, probe=not known)
                    if result != "ok":
                        self.save_link(link, section_dir, name)
                        if not known:
                            archived = self.archive_site(direct_doc_url(link), section_dir, name)
            links = [c.get("fileurl") for c in contents if c.get("fileurl")]
            self.note(mod, description, link=links[0] if links else "", archived=archived)
            self.from_html(description, section_dir)
        elif kind == "page":
            page_dir = self.typed(section_dir, kind="Pages") / safe_name(name)
            for c in contents:
                if c.get("filename") == "index.html" and c.get("fileurl"):
                    self.download_file(c["fileurl"], page_dir, safe_name(name) + ".html",
                                       (c.get("timemodified"), c.get("filesize")))
                    self.page_videos(c["fileurl"], page_dir, c.get("timemodified"))
            self.handle_files([c for c in contents if c.get("filename") != "index.html"], page_dir)
            self.from_html(description, page_dir)
            content = (self.pages.get(mod.get("id")) or {}).get("content") or ""
            if content:
                self.from_html(content, page_dir)
            html_file = page_dir / (safe_name(name) + ".html")
            self.note(mod, (description if has_text(description) else "") + content,
                      local=html_file if html_file.exists() else None)
        elif kind == "label":
            self.from_html(description, section_dir)
            self.note(mod, description)
        elif kind == "assign":
            a = assignments.get(mod.get("id"), {})
            adir = self.typed(section_dir, kind="Assignments") / safe_name(name)
            self.handle_files(a.get("introattachments"), adir)
            self.handle_files(contents, adir)
            self.from_html(a.get("intro") or description, adir)
            if a.get("id"):
                self.assignment_feedback(a, adir)
            self.note(mod, a.get("intro") or description, local=adir if adir.exists() else None)
        else:
            # Anything else that exposes files (e.g. video plugins, books).
            if any(c.get("type") == "file" for c in contents):
                self.handle_files(contents, self.typed(section_dir, name) / safe_name(name))
            self.from_html(description, section_dir)
            self.note(mod, description)

    # ---- assignments: own submission and teacher feedback --------------
    def assignment_feedback(self, assignment: dict, adir: Path) -> None:
        try:
            status = self.client.submission_status(assignment["id"])
        except Exception:
            return
        attempt = status.get("lastattempt") or {}
        sub = attempt.get("submission") or attempt.get("teamsubmission") or {}
        for plugin in sub.get("plugins") or []:
            for area in plugin.get("fileareas") or []:
                self.handle_files(area.get("files"), adir / "My submission")
        fb = status.get("feedback") or {}
        if not fb:
            return
        comments = []
        for plugin in fb.get("plugins") or []:
            for area in plugin.get("fileareas") or []:
                self.handle_files(area.get("files"), adir / "Feedback")
            for field in plugin.get("editorfields") or []:
                if (field.get("text") or "").strip():
                    comments.append(field["text"])
        grade = fb.get("gradefordisplay") or (fb.get("grade") or {}).get("grade")
        version = (fb.get("gradeddate") or (fb.get("grade") or {}).get("timemodified"), grade, len(comments))
        key = f"feedback:{assignment['id']}"
        target = adir / "Feedback" / "Feedback.html"
        if self.state.done(key, version):
            self._relocate(key, target.parent)
            return
        if not grade and not comments:
            return
        e = html.escape
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(fb.get("gradeddate") or time.time()))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            f"<!doctype html><meta charset=utf-8><title>Feedback</title>"
            f"<body style=\"font-family:Segoe UI,sans-serif;max-width:860px;margin:24px auto\">"
            f"<h2>{e(assignment.get('name') or 'Assignment')}</h2><p><b>Grade:</b> {grade or '-'}</p>"
            f"<p style=color:#777>Graded {when}</p>" + "".join(f"<div>{c}</div><hr>" for c in comments),
            encoding="utf-8")
        existed = key in self.state.items
        self.state.mark(key, version, target)
        self.stats["updated" if existed else "new"] += 1
        self.log(f"    {'~' if existed else '+'} {target.relative_to(self.dest)}")

    # ---- forums and announcements --------------------------------------
    def download_forums(self, courseid: int, course_dir: Path) -> None:
        for forum in self.client.forums(courseid):
            news = forum.get("type") == "news"
            fname = forum.get("name") or "Forum"
            fdir = course_dir / "Announcements" if news else course_dir / "Forums" / safe_name(fname, 60)
            try:
                discussions = self.client.discussions(forum["id"])
            except MoodleError as e:
                self.log(f"    ! could not read forum {fname}: {short_error(e)}")
                continue
            for d in discussions:
                did = d.get("discussion") or d.get("id")
                version = d.get("timemodified") or d.get("modified")
                key = f"forum:{did}"
                if self.state.done(key, version):
                    continue
                self.where = (self.where[0], fname, d.get("name") or d.get("subject") or "")
                try:
                    posts = self.client.posts(did)
                except MoodleError as e:
                    self.log(f"    ! could not read discussion {d.get('name')}: {short_error(e)}")
                    continue
                self.save_discussion(d, posts, fdir, key, version)

    def save_discussion(self, d: dict, posts: list, fdir: Path, key: str, version) -> None:
        e = html.escape
        posts = sorted(posts, key=lambda p: p.get("time") or 0)
        started = posts[0].get("time") if posts else d.get("created") or 0
        subject = d.get("name") or d.get("subject") or "Discussion"
        stem = safe_name(f"{time.strftime('%Y-%m-%d', time.localtime(started or 0))} - {subject}", 90)
        att_dir = fdir / (stem + " files")
        body = []
        for p in posts:
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(p.get("time") or 0))
            atts = []
            for a in p.get("attachments") or []:
                if a.get("fileurl"):
                    self.download_file(a["fileurl"], att_dir, a.get("filename") or "file",
                                       (a.get("timemodified"), a.get("filesize")))
                    atts.append(f"<li><a href=\"{quote(att_dir.name)}/{quote(safe_name(a.get('filename') or 'file', 120))}\">"
                                f"{e(a.get('filename') or 'file')}</a></li>")
            indent = "margin-left:28px;" if p.get("parent") else ""
            body.append(f"<div style=\"{indent}border:1px solid #ddd;border-radius:8px;padding:10px 14px;margin:10px 0\">"
                        f"<div style=\"color:#666;font-size:13px\"><b>{e(p.get('author') or '')}</b> · {when}</div>"
                        f"<h3 style=\"margin:6px 0\">{e(p.get('subject') or '')}</h3>"
                        f"<div>{p.get('message') or ''}</div>"
                        + (f"<ul>{''.join(atts)}</ul>" if atts else "") + "</div>")
        fdir.mkdir(parents=True, exist_ok=True)
        target = self._unique_path(fdir / (stem + ".html"), key)
        target.write_text(f"<!doctype html><meta charset=utf-8><title>{e(subject)}</title>"
                          f"<body style=\"font-family:Segoe UI,sans-serif;max-width:900px;margin:24px auto\">"
                          f"<h2>{e(subject)}</h2>" + "".join(body), encoding="utf-8")
        existed = key in self.state.items
        self.state.mark(key, version, target)
        self.stats["updated" if existed else "new"] += 1
        self.log(f"    {'~' if existed else '+'} {target.relative_to(self.dest)}")

    def page_videos(self, url: str, folder: Path, version) -> None:
        key = "pagescan:" + strip_token(url)
        if self.state.done(key, version):
            return
        try:
            r = self.client.session.get(self.client.file_url(url), timeout=60)
            r.raise_for_status()
            self.from_html(r.text, folder)
            self.state.mark(key, version, None)
        except Exception as e:
            self.log(f"    ! could not read page {strip_token(url)}: {short_error(e)}")

    # ---- top level -----------------------------------------------------
    def run(self, only=None, courses=None, groups=None) -> dict:
        """only: name filters (--course). courses: the course list to walk
        (already filtered by the course picker); default is all courses.
        groups: [(client, courses, subfolder)] to walk several Moodle sites
        (EPFL in the main folder, UNIL in "UNIL")."""
        if groups is None:
            if courses is None:
                info = self.client.site_info()
                self.log(f"Signed in as {info.get('fullname')}.")
                courses = self.client.courses(info["userid"])
                self.log(f"Found {len(courses)} courses.\n")
            groups = [(self.client, courses, "")]
        try:
            for client, group_courses, sub in groups:
                self.client = client
                if sub and group_courses:
                    self.log(f"\n===== {site_label(client.key)} Moodle ({client.site}) =====")
                self._walk(sorted(group_courses, key=lambda c: c.get("fullname", "")), only,
                           self.dest / sub if sub else self.dest)
        finally:
            if self.browser is not None:
                self.browser.close()
        self.state.save()
        self.write_report()
        try:
            write_root_index(self.dest, self.course_dirs)
        except OSError:
            pass
        if self.archiver is not None and (self.archiver.saved or self.archiver.problems):
            self.log(f"Websites: {self.archiver.saved} saved or updated, "
                     f"{self.archiver.problems} could not be saved.")
        return self.stats

    def _walk(self, courses, only, base: Path = None) -> None:
        base = base or self.dest
        site = self.client.site
        for course in courses:
            title = course.get("fullname") or course.get("shortname") or str(course["id"])
            if only and not any(o.lower() in title.lower() for o in only):
                continue
            self.log(f"[{title}]")
            self.where = (title, "", "")
            course_dir = base / safe_name(title, 70)
            course_url = f"{site}/course/view.php?id={course['id']}"
            try:
                sections = self.client.course_contents(course["id"])
                assignments = self.client.assignments(course["id"])
            except MoodleError as e:
                self.fail(course_url, title, f"could not read course: {e}")
                continue
            self.pages = self.client.pages(course["id"]) if self.texts else {}
            self.course_page = CoursePage(title, course_url) if self.texts else None
            for i, section in enumerate(sections):
                number = section.get("section", i)
                sname = section.get("name") or ("General" if number == 0 else f"Week {number}")
                section_dir = course_dir / safe_name(f"{number:02d} - {sname}", 70)
                self.section_dirs.add(section_dir)
                self.where = (title, sname, "Section description")
                if self.course_page is not None:
                    self.course_page.section(sname, section.get("summary"))
                self.from_html(section.get("summary"), section_dir)
                for mod in section.get("modules", []):
                    self.where = (title, sname, mod.get("name") or "")
                    try:
                        self.handle_module(mod, section_dir, assignments)
                    except Exception as e:
                        self.fail(mod.get("url") or course_url, mod.get("name") or "item", short_error(e))
                self.state.save()
            if self.forums:
                self.where = (title, "Forums", "")
                try:
                    self.download_forums(course["id"], course_dir)
                except Exception as e:
                    self.log(f"    ! could not read forums: {short_error(e)}")
                self.state.save()
            try:
                self.save_course_page(course, course_dir)
            except Exception as e:
                self.log(f"    ! could not save the course page text: {short_error(e)}")
            self.course_page = None
            self.state.save()
            try:
                write_course_index(course_dir, title, course_url,
                                   root="../" * len(course_dir.relative_to(self.dest).parts) + "index.html")
                self.course_dirs.append((title, course_dir))
            except OSError as e:
                self.log(f"    ! could not write index.html: {e}")

    REPORT = "_Could not download.html"

    def write_report(self) -> None:
        report = self.dest / self.REPORT
        if not self.failures:
            report.unlink(missing_ok=True)
            return
        self.log(f"\nCould not download {len(self.failures)} item(s):")
        rows = []
        for url, (course, section, name, reason) in sorted(self.failures.items(), key=lambda kv: kv[1][:3]):
            self.log(f"  - {course} / {section} / {name}\n      {url}\n      reason: {reason}")
            e = html.escape
            rows.append(f"<tr><td>{e(course)}</td><td>{e(section)}</td><td>{e(name)}</td>"
                        f"<td><a href=\"{e(url)}\">{e(url)}</a></td><td>{e(reason)}</td></tr>")
        report.write_text(
            "<!doctype html><meta charset=utf-8><title>Could not download</title>"
            "<style>body{font-family:Segoe UI,sans-serif;margin:24px}table{border-collapse:collapse}"
            "td,th{border:1px solid #ccc;padding:6px 8px;text-align:left;vertical-align:top}"
            "td:nth-child(4){word-break:break-all;max-width:420px}</style>"
            f"<h2>Could not download ({len(self.failures)})</h2>"
            f"<p>Last run: {time.strftime('%Y-%m-%d %H:%M')}. These are retried on every run.</p>"
            "<table><tr><th>Course</th><th>Section</th><th>Item</th><th>Link</th><th>Reason</th></tr>"
            + "".join(rows) + "</table>", encoding="utf-8")
        self.log(f"\nThe list is also saved in {report}")
