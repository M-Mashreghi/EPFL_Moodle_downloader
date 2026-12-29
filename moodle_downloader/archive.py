"""Saving a copy of the websites that courses link to, in case they go offline.

For each external link (a "URL" activity, or a link written in a label,
description or page) we keep, inside the week's "Websites" folder:

  <Name>/<Name>.mhtml   the page exactly as the browser showed it, with its
                        pictures and styles, in one file (opens in Edge/Chrome)
  <Name>/<Name>.md      the page's text, with headings, lists and links
  <Name>/pages/         up to a few sub-pages of the same site (same folder
                        on the same server), saved the same way
  <Name>/files/         documents those pages link to (PDF, slides, ...)

Bounded on purpose: never more than MAX_SUBPAGES sub-pages and MAX_FILES
documents per link, MAX_FILE_MB per document, and MAX_RENDERS pages per run.
A site is checked again at most once every RECHECK_DAYS days and its copy is
only replaced when the text changed and the new copy loaded fine, so a site
that has gone offline never overwrites the good copy.
"""
import base64
import hashlib
import html
import re
import time
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlparse, unquote

import requests

from .browser_video import BROWSER_UA
from .texts import html_to_markdown

MAX_SUBPAGES = 6
MAX_FILES = 40
MAX_FILE_MB = 300
MAX_RENDERS = 250
RECHECK_DAYS = 6
DOC_EXT = {".pdf", ".ppt", ".pptx", ".doc", ".docx", ".xls", ".xlsx", ".csv", ".zip", ".tar", ".gz",
           ".7z", ".ipynb", ".py", ".m", ".r", ".txt", ".odt", ".odp", ".ods", ".key", ".ps", ".djvu",
           ".epub", ".tex", ".bib", ".mat", ".json", ".c", ".cpp", ".h", ".java", ".jl", ".rmd"}
# Big general sites: save the linked page only, never its neighbours.
NO_SUBPAGES = re.compile(r"(?:^|\.)(?:wikipedia\.org|wikimedia\.org|github\.com|gitlab\.com|google\.\w+|"
                         r"youtube\.com|stackoverflow\.com|stackexchange\.com|microsoft\.com|apple\.com|"
                         r"amazon\.\w+|arxiv\.org|doi\.org|springer\.com|sciencedirect\.com|wiley\.com|"
                         r"ieee\.org|acm\.org|jstor\.org|nature\.com|medium\.com|reddit\.com|"
                         r"twitter\.com|x\.com|facebook\.com|linkedin\.com|instagram\.com)$", re.I)
# Links that are not documents to keep (meetings, forms, sign-in, mail).
SKIP_LINK = re.compile(r"^(?:mailto|tel|javascript|data):|//(?:[\w-]+\.)*zoom\.us/(?:j|w|my|s)/|"
                       r"//teams\.(?:microsoft|live)\.com/|//meet\.google\.com/|//(?:www\.)?doodle\.com/|"
                       r"//forms\.(?:office|gle)|//docs\.google\.com/forms/|//(?:[\w-]+\.)*eduid\.ch/|"
                       r"//tequila\.epfl\.ch/|//login\.", re.I)

# DOM -> Markdown, run inside the browser after the page has rendered.
TEXT_JS = r"""() => {
  const skip = new Set(['SCRIPT','STYLE','NOSCRIPT','SVG','TEMPLATE','IFRAME','CANVAS']);
  const out = [];
  const block = t => /^(P|DIV|SECTION|ARTICLE|MAIN|HEADER|FOOTER|NAV|ASIDE|TABLE|TR|UL|OL|DL|BLOCKQUOTE|PRE|FIGURE|FORM)$/.test(t);
  function walk(n, depth) {
    if (n.nodeType === 3) { const t = n.textContent.replace(/\s+/g, ' '); if (t.trim()) out.push(t); return; }
    if (n.nodeType !== 1 || skip.has(n.tagName)) return;
    const st = getComputedStyle(n);
    if (st.display === 'none' || st.visibility === 'hidden') return;
    const t = n.tagName;
    if (/^H[1-6]$/.test(t)) { out.push('\n\n' + '#'.repeat(+t[1]) + ' ' + n.innerText.trim() + '\n\n'); return; }
    if (t === 'BR') { out.push('\n'); return; }
    if (t === 'IMG') { if (n.alt) out.push(' ![' + n.alt + '](' + n.src + ') '); return; }
    if (t === 'A' && n.href && !n.href.startsWith('javascript:')) {
      const txt = n.innerText.replace(/\s+/g, ' ').trim();
      if (txt) out.push('[' + txt + '](' + n.href + ')');
      return;
    }
    if (t === 'LI') out.push('\n' + '  '.repeat(depth) + '- ');
    else if (t === 'TD' || t === 'TH') out.push(' | ');
    else if (block(t)) out.push('\n\n');
    for (const c of n.childNodes) walk(c, depth + (t === 'UL' || t === 'OL' ? 1 : 0));
    if (block(t)) out.push('\n\n');
  }
  walk(document.body, -1);
  return out.join('').replace(/[ \t]+\n/g, '\n').replace(/\n{3,}/g, '\n\n').trim();
}"""

LINKS_JS = """() => Array.from(document.querySelectorAll('a[href]')).map(a => [a.href, (a.innerText || a.title || '').trim()])"""

SCROLL_JS = """async () => { for (let y = 0; y < document.body.scrollHeight && y < 30000; y += 800) {
  window.scrollTo(0, y); await new Promise(r => setTimeout(r, 120)); } window.scrollTo(0, 0); }"""


def site_key(url: str) -> str:
    return "site:" + url.split("#")[0]


def is_archivable(url: str) -> bool:
    return url.startswith(("http://", "https://")) and not SKIP_LINK.search(url)


def doc_ext(url: str) -> str:
    ext = Path(unquote(urlparse(url).path)).suffix.lower()
    return ext if ext in DOC_EXT else ""


def _same_area(base: str, url: str) -> bool:
    """A sub-page of the linked page: same server, inside the same folder."""
    b, u = urlparse(base), urlparse(url)
    if b.netloc.lower() != u.netloc.lower() or NO_SUBPAGES.search(b.hostname or ""):
        return False
    folder = b.path if b.path.endswith("/") else b.path.rsplit("/", 1)[0] + "/"
    return u.path.startswith(folder) and (u.path, u.query) != (b.path, b.query)


class Archiver:
    """save(url, folder, name) keeps a copy of one website.

    browser: the shared VideoBrowser (Edge), or None. Without a browser the
    page is saved as a plain .html file with its pictures and styles inlined.
    download(url, folder, name, key) saves one document; returns its path."""

    def __init__(self, state, browser, log=print, download=None, safe_name=None):
        self.state = state
        self.browser = browser
        self.log = log
        self.download = download
        self.safe_name = safe_name or (lambda s, n=80: re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", s)[:n])
        self.renders = 0
        self.seen = {}  # url -> path, this run
        self.no_browser = browser is None
        self.saved = 0
        self.problems = 0

    # ---- public --------------------------------------------------------
    def save(self, url: str, folder: Path, name: str = None, doc_folder: Path = None):
        """folder: where the site's own folder goes (a "Websites" folder).
        doc_folder: where a link that is a document (PDF...) is saved.
        Returns the main saved file (or None)."""
        url = url.split("#")[0]
        if url in self.seen:
            return self.seen[url]
        key = site_key(url)
        item = self.state.items.get(key) or {}
        prev = Path(item["path"]) if item.get("path") else None
        fresh = time.time() - (item.get("checked") or 0) < RECHECK_DAYS * 86400
        if prev and prev.exists() and fresh:
            self.seen[url] = prev
            return prev
        if item and not prev and fresh:
            self.seen[url] = None  # failed or not a web page recently; try again later
            return None
        if self.renders >= MAX_RENDERS:
            return prev if prev and prev.exists() else None

        # A document behind the link (PDF, slides...) is just downloaded.
        ext = doc_ext(url)
        ctype = ""
        if not ext:
            ctype = self._content_type(url)
        if ext or (ctype and "html" not in ctype and "xml" not in ctype and not ctype.startswith("text/plain")):
            path = None
            if self.download:
                fname = unquote(urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]) or (name or "file")
                path = self.download(url, doc_folder or folder, fname, "extdoc:" + url)
            self.seen[url] = path
            return path

        # The page is saved as <folder>/<title>/<title>.mhtml: keep that under
        # Windows' 260-character path limit.
        room = (250 - len(str(folder)) - 16) // 2
        title = self.safe_name(name or urlparse(url).netloc, max(20, min(70, room)))
        site_dir = self._dir_for(key, folder / title)
        self.renders += 1
        try:
            result = self._snapshot(url, site_dir, title)
        except Exception as e:
            result = None
            reason = re.sub(r"\s+", " ", str(e))[:200]
            self.log(f"    ! could not save website {url}: {reason}")
        if result is None:
            self.problems += 1
            self.state.items[key] = {**item, "checked": time.time()}
            if not item:
                self.state.items[key].update({"version": None, "path": None,
                                              "at": time.strftime("%Y-%m-%d %H:%M")})
            self.seen[url] = prev if prev and prev.exists() else None
            return self.seen[url]
        main, digest, links = result
        changed = digest != item.get("version") or not (prev and prev.exists())
        if changed:
            self.state.mark(key, digest, main)
            self.saved += 1
            self.log(f"    {'~' if item.get('version') else '+'} saved website {url}")
            self._subpages(url, links, site_dir)
        self.state.items[key]["checked"] = time.time()
        self.seen[url] = main
        return main

    # ---- helpers -------------------------------------------------------
    def _dir_for(self, key: str, wanted: Path) -> Path:
        prev = self.state.path_for(key)
        if prev and prev.parent.exists():
            return prev.parent
        d, n = wanted, 2
        while d.exists() and any(d.iterdir()):
            d = wanted.with_name(f"{wanted.name} ({n})")
            n += 1
        return d

    @staticmethod
    def _content_type(url: str) -> str:
        try:
            with requests.get(url, stream=True, timeout=25, allow_redirects=True,
                              headers={"User-Agent": BROWSER_UA}) as r:
                return (r.headers.get("content-type") or "").lower() if r.ok else ""
        except requests.RequestException:
            return ""

    def _snapshot(self, url: str, folder: Path, title: str):
        """Save one page. Returns (main file, text hash, links on the page)."""
        if not self.no_browser:
            try:
                return self._snapshot_browser(url, folder, title)
            except ImportError:
                self.no_browser = True
            except Exception as e:
                if "Could not start a browser" in str(e) or "Executable doesn't exist" in str(e):
                    self.no_browser = True
                    self.log("    (no browser available: websites are saved as plain HTML)")
                else:
                    raise
        return self._snapshot_plain(url, folder, title)

    def _snapshot_browser(self, url: str, folder: Path, title: str):
        page = self.browser.open_page(url)
        if page is None:
            raise RuntimeError("the site asks for a login that did not finish")
        status = getattr(self.browser, "last_status", 0)
        if status >= 400:
            page.close()
            raise RuntimeError(f"the site answered HTTP {status} (offline or moved?)")
        try:
            try:
                page.evaluate(SCROLL_JS)
                page.wait_for_timeout(600)
            except Exception:
                pass
            text = page.evaluate(TEXT_JS) or ""
            if len(text.strip()) < 20 and not page.locator("img").count():
                raise RuntimeError("the page is empty")
            links = page.evaluate(LINKS_JS) or []
            page_title = page.title() or title
            final = page.url
            digest = hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()
            prev = self.state.items.get(site_key(url)) or {}
            main = folder / (title + ".mhtml")
            if prev.get("version") == digest and main.exists():
                return main, digest, links
            cdp = page.context.new_cdp_session(page)
            try:
                mhtml = cdp.send("Page.captureSnapshot", {"format": "mhtml"})["data"]
            finally:
                try:
                    cdp.detach()
                except Exception:
                    pass
        finally:
            try:
                page.close()
            except Exception:
                pass
        folder.mkdir(parents=True, exist_ok=True)
        self._write(main, mhtml.encode("utf-8") if isinstance(mhtml, str) else mhtml)
        self._write(folder / (title + ".md"), self._md_header(page_title, url, final, text))
        return main, digest, links

    def _snapshot_plain(self, url: str, folder: Path, title: str):
        r = requests.get(url, timeout=45, headers={"User-Agent": BROWSER_UA})
        r.raise_for_status()
        r.encoding = r.encoding or r.apparent_encoding
        page = r.text
        text = html_to_markdown(page)
        if len(text.strip()) < 20:
            raise RuntimeError("the page is empty (it may need JavaScript)")
        digest = hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()
        links = [[urljoin(r.url, h), ""] for h in re.findall(r"""<a\b[^>]*?href\s*=\s*["']([^"'#]+)""", page, re.I)]
        main = folder / (title + ".html")
        prev = self.state.items.get(site_key(url)) or {}
        if prev.get("version") == digest and main.exists():
            return main, digest, links
        folder.mkdir(parents=True, exist_ok=True)
        self._write(main, _inline_assets(page, r.url).encode("utf-8"))
        m = re.search(r"<title[^>]*>(.*?)</title>", page, re.I | re.S)
        self._write(folder / (title + ".md"),
                    self._md_header((m.group(1).strip() if m else title), url, r.url, text))
        return main, digest, links

    @staticmethod
    def _md_header(page_title, url, final, text) -> bytes:
        head = f"# {page_title}\n\nSource: {url}\n"
        if final and final != url:
            head += f"Opened as: {final}\n"
        head += f"Saved: {time.strftime('%Y-%m-%d %H:%M')}\n\n---\n\n"
        return (head + text + "\n").encode("utf-8")

    @staticmethod
    def _write(path: Path, data: bytes) -> None:
        tmp = path.with_name(path.name + ".part")
        tmp.write_bytes(data)
        tmp.replace(path)

    def _subpages(self, base: str, links, site_dir: Path) -> None:
        pages, docs = [], []
        for href, label in links:
            href = (href or "").split("#")[0]
            if not href.startswith(("http://", "https://")) or SKIP_LINK.search(href):
                continue
            if doc_ext(href):
                same_host = urlparse(href).netloc.lower() == urlparse(base).netloc.lower()
                if same_host and href not in docs:
                    docs.append(href)
            elif _same_area(base, href) and href not in pages:
                pages.append(href)
        for href in pages[:MAX_SUBPAGES]:
            if self.renders >= MAX_RENDERS:
                break
            name = self.safe_name(unquote(urlparse(href).path.rstrip("/").rsplit("/", 1)[-1]) or "page", 60)
            name = re.sub(r"\.(html?|php|aspx?|jsp)$", "", name, flags=re.I) or "page"
            key = site_key(href)
            item = self.state.items.get(key) or {}
            if item.get("path") and Path(item["path"]).exists() and \
                    time.time() - (item.get("checked") or 0) < RECHECK_DAYS * 86400:
                continue
            self.renders += 1
            try:
                main, digest, sublinks = self._snapshot(href, site_dir / "pages", name)
            except Exception as e:
                self.log(f"      ! could not save {href}: {str(e)[:150]}")
                continue
            if digest != item.get("version"):
                self.state.mark(key, digest, main)
                self.log(f"      + page {href}")
            self.state.items[key]["checked"] = time.time()
            for h, _ in sublinks:
                h = (h or "").split("#")[0]
                if doc_ext(h) and urlparse(h).netloc.lower() == urlparse(base).netloc.lower() and h not in docs:
                    docs.append(h)
        if self.download:
            for href in docs[:MAX_FILES]:
                fname = unquote(urlparse(href).path.rsplit("/", 1)[-1]) or "file"
                self.download(href, site_dir / "files", fname, "extdoc:" + href)


# ---- plain HTML fallback: inline styles and pictures --------------------------
class _Assets(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.css, self.img = [], []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "link" and "stylesheet" in (a.get("rel") or "").lower() and a.get("href"):
            self.css.append(a["href"])
        elif tag == "img" and a.get("src") and not a["src"].startswith("data:"):
            self.img.append(a["src"])


def _inline_assets(page: str, base: str, budget: int = 25 << 20) -> str:
    p = _Assets()
    try:
        p.feed(page)
    except Exception:
        return page
    s = requests.Session()
    s.headers["User-Agent"] = BROWSER_UA
    used = 0

    def get(u):
        nonlocal used
        try:
            r = s.get(urljoin(base, u), timeout=20)
            if r.ok and used + len(r.content) < budget:
                used += len(r.content)
                return r
        except requests.RequestException:
            pass
        return None

    for href in dict.fromkeys(p.css):
        r = get(href)
        if r is None:
            continue
        css = r.text.replace("</style", "<\\/style")
        page = re.sub(r"<link\b[^>]*href\s*=\s*[\"']" + re.escape(href) + r"[\"'][^>]*>",
                      lambda _m: f"<style>/* {href} */\n{css}</style>", page, count=1)
    for src in dict.fromkeys(p.img[:200]):
        r = get(src)
        if r is None:
            continue
        mime = (r.headers.get("content-type") or "image/png").split(";")[0]
        data = "data:" + mime + ";base64," + base64.b64encode(r.content).decode()
        page = page.replace(f'"{src}"', f'"{data}"').replace(f"'{src}'", f"'{data}'")
    # Scripts would try to load the live site again; the saved copy is static.
    page = re.sub(r"<script\b[^>]*>.*?</script>", "", page, flags=re.I | re.S)
    base_tag = f'<base href="{html.escape(base)}">'
    if re.search(r"<head[^>]*>", page, re.I):
        return re.sub(r"<head[^>]*>", lambda m: m.group(0) + base_tag, page, count=1, flags=re.I)
    return base_tag + page
