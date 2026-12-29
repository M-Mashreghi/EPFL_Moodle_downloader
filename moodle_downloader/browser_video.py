"""Videos behind a login page (Switch edu-ID, EPFL sign-in, SAML/Shibboleth).

Some course videos live on sites that ask you to sign in through Switch
edu-ID ("You are signing in to the service EPFL") before they show the
video. yt-dlp alone can't get past that page. For those links we:

1. open the link in a real browser (Edge) with a profile that is kept
   between runs, so the login is remembered,
2. sign in with the saved Switch edu-ID (or EPFL) credentials, or let you
   finish the login in a visible window (2FA etc.),
3. watch the network traffic for the video stream (.m3u8 / .mpd / .mp4),
4. hand the stream URL, together with the browser's cookies, to yt-dlp.
"""
import re
import tempfile
import time
from pathlib import Path
from urllib.parse import urlparse

import requests

from .auth import LoginError, _click_first, _fill_if_empty, _visible, mfa_prompt, mfa_waiting
from .config import browser_profile_dir, is_moodle_url

# Pages that are a login step, not the video itself.
LOGIN_URL_RE = re.compile(
    r"https?://(?:[\w.-]+\.)?(?:eduid\.ch|wayf\.switch\.ch|aai-logon\.[\w.-]+|"
    r"tequila\.epfl\.ch|login\.microsoftonline\.com|login\.live\.com|"
    r"idp\.[\w.-]+|[\w.-]*\.?aai\.[\w.-]+)(?:[/:?#]|$)"
    r"|/Shibboleth\.sso/|/SWITCHaai/WAYF|/WAYF\?|/idp/profile/|/SAML2?/|SAMLRequest=|/saml/login|/simplesaml/", re.I)
EDUID_RE = re.compile(r"https?://(?:[\w.-]+\.)?(?:eduid\.ch|wayf\.switch\.ch)(?:[/:?#]|$)", re.I)
WAYF_RE = re.compile(r"https?://(?:wayf\.switch\.ch|[\w.-]*discovery[\w.-]*)/|/WAYF\b|/DS\b|/discovery", re.I)
# Sign-in pages we are willing to type the saved passwords into when archiving
# ordinary web pages (never a random site's own login form).
TRUSTED_LOGIN_RE = re.compile(r"https?://(?:[\w.-]+\.)?(?:eduid\.ch|wayf\.switch\.ch|tequila\.epfl\.ch|"
                              r"login\.microsoftonline\.com)(?:[/:?#]|$)", re.I)
MS_RE = re.compile(r"https?://(?:login\.microsoftonline\.com|tequila\.epfl\.ch|login\.live\.com)", re.I)

MANIFEST_RE = re.compile(r"\.(m3u8|mpd)(?:$|[?#])|/playManifest/(?!.*\.mp4)|/manifest(?:\.|/|$)|format=(?:m3u8|mpd)", re.I)
MEDIA_PATH_RE = re.compile(r"\.(mp4|m4v|webm|mov|mkv|mp3|m4a)(?:$|[?#])", re.I)
SEGMENT_RE = re.compile(r"\.(ts|m4s|aac)(?:$|[?#])|/seg[-_]?\d|/segment|/chunk|/frag", re.I)
BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0")

PLAY_BUTTONS = [".vjs-big-play-button", ".plyr__control--overlaid", "button.ytp-large-play-button",
                ".largePlayBtn", ".playkit-pre-playback-play-button", "button[aria-label*='Play' i]",
                "button[title*='Play' i]", "[class*='play-button' i]", "[class*='playButton' i]"]
LOGIN_LINKS = ["a[href*='Shibboleth.sso' i]", "a[href*='/login' i]", "a[href*='sign_in' i]",
               "a[href*='signin' i]", "button:has-text('Log in')", "button:has-text('Login')",
               "a:has-text('Log in')", "a:has-text('Login')", "a:has-text('Connexion')",
               "a:has-text('Anmelden')"]
SUBMIT = ["#idSIButton9", "button[name='_eventId_proceed']", "input[name='_eventId_proceed']",
          "#button-submit", "#button-proceed", "button[type=submit]", "input[type=submit]",
          "#loginbutton", "#kc-login"]


def is_login_url(url: str) -> bool:
    return bool(url) and bool(LOGIN_URL_RE.search(url)) and not is_moodle_url(url)


def needs_login(url: str) -> bool:
    """Quick check without a browser: does this link send us to a login page?"""
    try:
        r = requests.get(url, headers={"User-Agent": BROWSER_UA}, timeout=25,
                         allow_redirects=True, stream=True)
        chain = [h.headers.get("location", "") for h in r.history] + [h.url for h in r.history] + [r.url]
        if any(is_login_url(u) for u in chain):
            return True
        if r.status_code in (401, 403):
            return True
        ctype = r.headers.get("content-type", "")
        if "html" in ctype:
            body = r.raw.read(200_000, decode_content=True).decode("utf-8", "replace")
            if re.search(r"SAMLRequest|eduid\.ch|Shibboleth\.sso|wayf\.switch\.ch", body, re.I):
                return True
        r.close()
    except requests.RequestException:
        return False
    return False


def write_cookie_file(cookies, path: Path) -> None:
    """Netscape cookies.txt, the format yt-dlp reads."""
    lines = ["# Netscape HTTP Cookie File"]
    for c in cookies:
        domain = c.get("domain", "")
        sub = "TRUE" if domain.startswith(".") else "FALSE"
        expires = int(c.get("expires") or 0)
        if expires < 0:
            expires = 0
        lines.append("\t".join([domain, sub, c.get("path", "/"), "TRUE" if c.get("secure") else "FALSE",
                                str(expires), c.get("name", ""), c.get("value", "")]))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


class Capture:
    def __init__(self, url):
        self.url = url
        self.final_url = url
        self.title = ""
        self.manifests = []  # stream manifests, in the order seen
        self.files = {}  # direct media url -> size
        self.cookie_file = None
        self.login_failed = False
        self.entries = []  # [(url, title)] of the videos listed on a MediaSpace channel page

    def candidates(self):
        """URLs to try with yt-dlp, best first."""
        out = []
        masters = [m for m in self.manifests if not re.search(r"chunklist|/index_\d|_\d{3,4}p?\.m3u8", m, re.I)]
        for m in masters + self.manifests:
            if m not in out:
                out.append(m)
        for u, _ in sorted(self.files.items(), key=lambda kv: -(kv[1] or 0)):
            if u not in out:
                out.append(u)
        return out


class VideoBrowser:
    """One browser for the whole run, opened only when a protected video
    shows up. get_credentials(kind) returns (username, password) for
    kind "eduid" or "epfl", or (None, None)."""

    def __init__(self, get_credentials, log=print, show=False):
        self.get_credentials = get_credentials
        self.log = log
        self.show = show
        self._pw = None
        self._ctx = None
        self._headless = None
        self.gave_up = False  # login failed even in a visible window: stop trying this run
        self.prefer_eduid = False  # on "choose your organisation" pages, pick edu-ID before EPFL
        self.last_status = 0  # HTTP status of the last open_page()
        self.tmp = Path(tempfile.mkdtemp(prefix="moodle-dl-"))

    # ---- browser lifecycle -------------------------------------------
    def _open(self, headless: bool):
        if self._ctx is not None and self._headless == headless:
            try:
                self._ctx.pages  # noqa: B018  (raises when the browser died)
                return self._ctx
            except Exception:
                self._ctx = None
        self.close()
        from playwright.sync_api import sync_playwright
        import os
        self._pw = sync_playwright().start()
        profile = str(browser_profile_dir())
        kwargs = dict(headless=headless, accept_downloads=True, viewport={"width": 1280, "height": 800})
        custom = os.environ.get("MOODLE_DL_BROWSER")
        errors = []
        attempts = [{"executable_path": custom}] if custom else \
            [{"channel": "msedge"}, {"channel": "chrome"}, {}]
        for extra in attempts:
            try:
                self._ctx = self._pw.chromium.launch_persistent_context(profile, **kwargs, **extra)
                # Closed window or crashed browser: open a new one next time.
                self._ctx.on("close", lambda *_: setattr(self, "_ctx", None))
                break
            except Exception as e:
                errors.append(f"{extra or 'chromium'}: {str(e).splitlines()[0]}")
        if self._ctx is None:
            self.close()
            raise LoginError("Could not start a browser (Edge or Chrome).\n" + "\n".join(errors))
        self._headless = headless
        return self._ctx

    def close(self):
        try:
            if self._ctx is not None:
                self._ctx.close()
        except Exception:
            pass
        try:
            if self._pw is not None:
                self._pw.stop()
        except Exception:
            pass
        self._ctx = self._pw = None

    # ---- login ---------------------------------------------------------
    def _choose_organisation(self, page, state: dict) -> bool:
        """SWITCHaai WAYF / discovery page ("Select your organisation"): pick
        EPFL, or Switch edu-ID when EPFL isn't listed, and continue."""
        if not WAYF_RE.search(page.url):
            return False
        key = ("wayf", page.url.split("?")[0])
        tries = state.get(key, 0)
        if tries >= 5:
            return True
        state[key] = tries + 1
        js = r"""() => {
            const prefer = PREFER;
            for (const sel of document.querySelectorAll('select')) {
                const opts = Array.from(sel.options).filter(o => o.value && !/^-/.test(o.value));
                for (const re of prefer) {
                    const o = opts.find(o => re.test(o.text) || re.test(o.value));
                    if (o) {
                        sel.value = o.value;
                        sel.dispatchEvent(new Event('change', {bubbles: true}));
                        for (const id of ['rememberForSession', 'rememberPermanent', 'rememberPermanently']) {
                            const c = document.getElementById(id); if (c) c.checked = true;
                        }
                        const form = sel.form;
                        const btn = form && (form.querySelector('[name=Select]') ||
                                             form.querySelector('input[type=submit],button[type=submit],button:not([type])'));
                        if (btn) { btn.click(); } else if (form) { form.submit(); }
                        return o.text;
                    }
                }
            }
            // Newer discovery pages: a list of clickable organisations.
            // Take the smallest matching element (one entry, not a whole group).
            for (const re of PREFER) {
                const els = Array.from(document.querySelectorAll('a, button, li, [role=option], .option, [data-value]'))
                                 .filter(e => re.test((e.textContent || '').trim()) && (e.textContent || '').trim().length < 60)
                                 .sort((a, b) => a.textContent.trim().length - b.textContent.trim().length);
                if (els.length) { els[0].click(); return els[0].textContent.trim(); }
            }
            return null;
        }"""
        order = [r"/edu-?id/i", r"/epfl|polytechnique f.d.rale de lausanne/i"]
        if not self.prefer_eduid:
            order.reverse()
        js = js.replace("PREFER", "[" + ", ".join(order) + "]")
        picked = None
        if tries < 2:
            try:
                picked = page.evaluate(js)
            except Exception:
                picked = None
        if picked:
            self.log(f"    (organisation: {picked.strip()})")
        else:
            # A search box: type the organisation and take the first suggestion.
            org = "Switch edu-ID" if self.prefer_eduid else "EPFL"
            for sel in ["input[role=combobox]", "input[type=search]", "input[type=text]"]:
                if _visible(page, sel):
                    try:
                        page.locator(sel).first.click()
                        page.locator(sel).first.fill(org)
                        page.wait_for_timeout(800)
                        page.keyboard.press("ArrowDown")
                        page.keyboard.press("Enter")
                    except Exception:
                        pass
                    break
        page.wait_for_timeout(1500)
        return True

    def _login_step(self, page, state: dict) -> str:
        if self._choose_organisation(page, state):
            return None
        # Two-step sign-in: show the Authenticator number, then just wait.
        mfa = mfa_prompt(page, state, self.log)
        if mfa:
            return mfa
        url = page.url
        kind = "epfl" if MS_RE.search(url) else "eduid"
        user, password = self.get_credentials(kind)

        # Microsoft "Stay signed in?" and SAML consent pages.
        if _visible(page, "#KmsiCheckboxField") or _visible(page, "#KmsiDescription"):
            _click_first(page, ["#idSIButton9"])
            return
        user_sel = next((s for s in ["input[name=loginfmt]", "input#username", "input[name=username]",
                                     "input[name=j_username]", "input[type=email]"] if _visible(page, s)), None)
        pass_sel = next((s for s in ["input[name=passwd]", "input#password", "input[name=password]",
                                     "input[name=j_password]", "input[type=password]"] if _visible(page, s)), None)
        if (user_sel or pass_sel) and not user:
            return  # nothing saved: the person types it in the visible window
        if user_sel:
            _fill_if_empty(page, user_sel, user)
        if pass_sel and password:
            _fill_if_empty(page, pass_sel, password)
        key = (bool(user_sel), bool(pass_sel), url.split("?")[0])
        if user_sel or pass_sel or state.get(key, 0) < 1:
            if state.get(key, 0) < 2:
                state[key] = state.get(key, 0) + 1
                # "Remember me" boxes keep the edu-ID login for the next weekly run.
                for box in ["input[name*='remember' i]", "input#rememberMe", "input[name='donotcache']"]:
                    try:
                        if _visible(page, box) and box != "input[name='donotcache']":
                            page.locator(box).first.check(timeout=1000)
                    except Exception:
                        pass
                _click_first(page, SUBMIT)

    def _on_login_page(self, page) -> bool:
        try:
            if is_login_url(page.url):
                return True
            return _visible(page, "input[type=password]")
        except Exception:
            return False

    # ---- capture -------------------------------------------------------
    def capture(self, url: str, headless=None, timeout: int = 75) -> Capture:
        if headless is None:
            headless = not self.show
        cap = Capture(url)
        ctx = self._open(headless)
        page = ctx.new_page()

        def on_response(resp):
            try:
                u = resp.url
                if u.startswith("blob:") or u.startswith("data:"):
                    return
                ctype = (resp.headers.get("content-type") or "").lower()
                if MANIFEST_RE.search(u) or "mpegurl" in ctype or "dash+xml" in ctype:
                    if u not in cap.manifests:
                        cap.manifests.append(u)
                elif (ctype.startswith("video/") or ctype.startswith("audio/") or MEDIA_PATH_RE.search(u)) \
                        and not SEGMENT_RE.search(u) and "mp2t" not in ctype:
                    size = 0
                    rng = resp.headers.get("content-range", "")
                    if "/" in rng and rng.rsplit("/", 1)[1].isdigit():
                        size = int(rng.rsplit("/", 1)[1])
                    elif (resp.headers.get("content-length") or "").isdigit():
                        size = int(resp.headers["content-length"])
                    base = re.sub(r"([?&])(range|bytes)=[^&]*", r"\1", u)
                    cap.files[base] = max(size, cap.files.get(base, 0))
            except Exception:
                pass

        page.on("response", on_response)
        try:
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=60000)
            except Exception:
                pass
            state = {}
            deadline = time.time() + timeout
            landed = None  # time we reached a non-login page
            played = clicked_login = 0
            while time.time() < deadline:
                if page.is_closed():
                    break
                if self._on_login_page(page):
                    landed = None
                    mfa = None
                    try:
                        mfa = self._login_step(page, state)
                    except Exception:
                        pass
                    if mfa == "code" and headless:
                        break  # a code has to be typed: go to the visible window
                    if mfa_waiting(state):
                        deadline = max(deadline, time.time() + 60)
                    page.wait_for_timeout(800)
                    continue
                if landed is None:
                    landed = time.time()
                    try:
                        page.wait_for_load_state("load", timeout=15000)
                    except Exception:
                        pass
                self._collect_dom(page, cap)
                waited = time.time() - landed
                if cap.manifests or cap.files:
                    if waited > 3:
                        break
                elif waited > 4 and played < 3:
                    played += 1
                    self._press_play(page)
                elif waited > 10 and not clicked_login:
                    clicked_login = 1
                    _click_first(page, LOGIN_LINKS)  # a "log in to watch" button
                    landed = None
                elif waited > 25:
                    break
                page.wait_for_timeout(1000)

            cap.final_url = page.url if not page.is_closed() else url
            cap.login_failed = page.is_closed() or self._on_login_page(page)
            if not cap.login_failed and not cap.manifests and not cap.files:
                cap.entries = self._list_entries(page)
            try:
                cap.title = page.title()
            except Exception:
                pass
        finally:
            try:
                cookies = ctx.cookies()
                cap.cookie_file = self.tmp / f"cookies-{int(time.time() * 1000)}.txt"
                write_cookie_file(cookies, cap.cookie_file)
            except Exception:
                cap.cookie_file = None
            try:
                page.close()
            except Exception:
                pass
        return cap

    def _list_entries(self, page) -> list:
        """The videos a MediaSpace channel / category page lists, after
        pressing its "Load More" button until nothing new appears."""
        js = r"""() => { const m = {};
          for (const a of document.querySelectorAll('a[href*="/media/"]')) {
            const id = (a.href.match(/\/([01]_[a-z0-9]{8})(?:[\/?#]|$)/) || [])[1];
            if (!id) continue;
            const t = (a.getAttribute('aria-label') || a.title || a.innerText || '').trim().replace(/\s+/g, ' ');
            if (!m[id]) m[id] = [a.href.split('?')[0], t];
            else if (t.length > 2 && (!m[id][1] || t.length < m[id][1].length)) m[id][1] = t;
          }
          return Object.values(m); }"""
        if not re.search(r"/(?:channel|category|playlist)/", page.url, re.I):
            return []
        found = []
        try:
            for _ in range(40):
                found = page.evaluate(js) or []
                more = page.locator("button:has-text('Load More'), a:has-text('Load More')").first
                if not (more.count() and more.is_visible()):
                    break
                more.click(timeout=3000)
                page.wait_for_timeout(2000)
                if len(page.evaluate(js) or []) == len(found):
                    break
            found = page.evaluate(js) or found
        except Exception:
            pass
        return [(u, t) for u, t in found]

    def _collect_dom(self, page, cap: Capture) -> None:
        js = """() => Array.from(document.querySelectorAll('video, video source, audio, audio source'))
                     .map(v => v.currentSrc || v.src).filter(s => s && /^https?:/.test(s))"""
        for frame in page.frames:
            try:
                for u in frame.evaluate(js) or []:
                    if MANIFEST_RE.search(u):
                        if u not in cap.manifests:
                            cap.manifests.append(u)
                    else:
                        cap.files.setdefault(u, 0)
            except Exception:
                continue

    def _press_play(self, page) -> None:
        for frame in page.frames:
            try:
                frame.evaluate("""() => { for (const v of document.querySelectorAll('video')) {
                                     v.muted = true; const p = v.play(); if (p) p.catch(() => {}); } }""")
            except Exception:
                pass
            for sel in PLAY_BUTTONS:
                try:
                    loc = frame.locator(sel).first
                    if loc.count() and loc.is_visible():
                        loc.click(timeout=1500)
                        break
                except Exception:
                    continue

    def fetch(self, url: str) -> Capture:
        """Open the link, signing in if needed. Tries a hidden window first,
        then a visible one where you can finish the login yourself."""
        if self.gave_up:
            cap = Capture(url)
            cap.login_failed = True
            return cap
        cap = self.capture(url)
        if cap.login_failed and self._headless:
            self.log("    The video site needs a Switch edu-ID / EPFL login. Opening a browser window:")
            self.log("    finish signing in there if it asks you anything (waiting up to 5 minutes).")
            cap = self.capture(url, headless=False, timeout=300)
            if cap.login_failed:
                self.gave_up = True
            else:
                self.close()  # back to a hidden window for the next videos
        return cap

    def _new_page(self, headless: bool):
        """A new tab; reopens the browser once if it was closed meanwhile."""
        try:
            return self._open(headless).new_page()
        except Exception as e:
            if "closed" not in str(e).lower():
                raise
            self.close()
            return self._open(headless).new_page()

    # ---- documents a site refuses to plain downloads ---------------------
    def download(self, url: str, target: Path, timeout: int = 180) -> None:
        """Download a file the way a person would: open the site first (some
        sites only serve files to a real browser that has visited them), then
        click a link to the file. Raises when it doesn't work."""
        import base64
        page = self._new_page(not self.show if self._headless is None else self._headless)
        try:
            p = urlparse(url)
            try:
                page.goto(f"{p.scheme}://{p.netloc}/", wait_until="domcontentloaded", timeout=45000)
                page.wait_for_timeout(2000)
            except Exception:
                pass
            try:
                with page.expect_download(timeout=timeout * 1000) as d:
                    page.evaluate("""u => { const a = document.createElement('a'); a.href = u;
                                            a.download = ''; document.body.appendChild(a); a.click(); }""", url)
                dl = d.value
                if dl.failure():
                    raise RuntimeError(dl.failure())
                dl.save_as(str(target))
                return
            except Exception as first:
                if page.is_closed():
                    raise
                # The link opened in the page instead: fetch it from the page.
                data = page.evaluate("""async u => { const r = await fetch(u, {credentials: 'include'});
                    if (!r.ok) return 'HTTP ' + r.status;
                    const b = new Uint8Array(await r.arrayBuffer());
                    if (b.length > 200 * 1024 * 1024) return 'too large';
                    let s = ''; for (let i = 0; i < b.length; i += 32768)
                        s += String.fromCharCode.apply(null, b.subarray(i, i + 32768));
                    return {b64: btoa(s)}; }""", url)
                if not isinstance(data, dict):
                    raise RuntimeError(f"browser download failed ({data}; {str(first).splitlines()[0][:120]})")
                target.write_bytes(base64.b64decode(data["b64"]))
        finally:
            try:
                page.close()
            except Exception:
                pass

    # ---- plain pages (website archive) -----------------------------------
    def open_page(self, url: str, timeout: int = 45):
        """Open a web page in the hidden browser, signing in when it lands on
        a Switch edu-ID / EPFL login page. Returns the page (close it after),
        or None when the login did not finish."""
        page = self._new_page(not self.show if self._headless is None else self._headless)
        self.last_status = 0
        try:
            resp = page.goto(url, wait_until="domcontentloaded", timeout=45000)
            self.last_status = resp.status if resp is not None else 0
        except Exception as e:
            if "ERR_ABORTED" not in str(e) and page.url in ("about:blank", ""):
                page.close()
                raise
        state = {}
        deadline = time.time() + timeout
        while not page.is_closed() and TRUSTED_LOGIN_RE.search(page.url) and time.time() < deadline:
            try:
                self._login_step(page, state)
            except Exception:
                pass
            if mfa_waiting(state):
                deadline = max(deadline, time.time() + 60)
            page.wait_for_timeout(800)
        if page.is_closed():
            return None
        if is_login_url(page.url):
            page.close()
            return None
        try:
            page.wait_for_load_state("load", timeout=20000)
        except Exception:
            pass
        try:
            page.wait_for_load_state("networkidle", timeout=8000)
        except Exception:
            pass
        return page

    # ---- Moodle sign-in through Switch edu-ID (UNIL) ----------------------
    def moodle_token(self, site: str, timeout: int = 120, headless: bool = None) -> str:
        """Moodle mobile-app token for a site whose login goes through
        Shibboleth / Switch (moodle.unil.ch). On the Switch "choose your
        organisation" page EPFL is picked, then the EPFL (Microsoft) login is
        filled in with the saved EPFL username and password. Uses the kept
        browser profile, so the login is remembered between runs."""
        import random
        from .auth import SCHEME, TOKEN_RE, decode_launch_token

        if headless is None:
            headless = not self.show
        passport = str(random.randint(10**8, 10**9))
        launch = (f"{site}/admin/tool/mobile/launch.php?service=moodle_mobile_app"
                  f"&passport={passport}&urlscheme={SCHEME}")
        found = {}

        def check(text):
            if text and "raw" not in found:
                m = TOKEN_RE.search(text)
                if m:
                    found["raw"] = m.group(1)
                    debug("    [unil] got the app token (" + m.group(0).split("://")[0] + "://)")

        debug = getattr(self.log, "debug", None) or (lambda m: None)
        ctx = self._open(headless)
        page = ctx.new_page()
        page.on("request", lambda r: check(r.url))
        page.on("requestfailed", lambda r: check(r.url))
        page.on("response", lambda r: check(r.headers.get("location")))
        page.on("framenavigated", lambda f: check(f.url))
        self.prefer_eduid = False  # pick EPFL, not Switch edu-ID

        def probe():
            """Ask Moodle for the app link directly, with the browser's cookies,
            and read where it redirects: works even when the browser does not
            report the final jump to the app."""
            try:
                r = ctx.request.get(launch, max_redirects=0, timeout=20000)
                loc = r.headers.get("location") or ""
                check(loc)
                if "raw" not in found and "html" in (r.headers.get("content-type") or ""):
                    check(r.text())
                debug(f"    [unil] direct check: {r.status} -> {re.sub(r'token=.*', 'token=...', loc)[:80]}")
            except Exception as e:
                debug(f"    [unil] direct check failed: {e}")

        def reopen(why):
            debug(f"    [unil] {why}: opening the Moodle app link again")
            try:
                page.goto(launch, timeout=60000)
            except Exception:
                pass  # the final redirect to our own scheme aborts the load

        try:
            reopen("start")
            state = {}
            deadline = time.time() + timeout
            last_url, since, reopened, probed = None, time.time(), 0, 0.0
            while "raw" not in found and time.time() < deadline and not page.is_closed():
                if mfa_waiting(state):
                    deadline = max(deadline, time.time() + 60)
                try:
                    url = page.url
                    if url != last_url:
                        debug("    [unil] page: " + re.sub(r"[?#].*", "", url))
                        last_url, since = url, time.time()
                    stuck = time.time() - since
                    if stuck > 6 and time.time() - probed > 6 and not (
                            WAYF_RE.search(url) or _visible(page, "input[type=password]")
                            or _visible(page, "input[type=email]")):
                        probed = time.time()
                        probe()
                        if "raw" in found:
                            break
                    if url.startswith(site) and "/login/" in url:
                        # Moodle's own login page: the "AAI | SWITCH edu-ID" button.
                        key = ("moodle-login", url.split("?")[0])
                        if state.get(key, 0) < 3:
                            state[key] = state.get(key, 0) + 1
                            _click_first(page, ["a[href*='auth/shibboleth']", "a[href*='Shibboleth.sso']",
                                                "a[href*='auth/saml']", "a.login-identityprovider-btn",
                                                "a:has(img[src*='switch' i])", "a:has-text('edu-ID')"])
                    elif self._on_login_page(page) or WAYF_RE.search(url):
                        typing = _visible(page, "input[type=password]") or _visible(page, "input[type=email]") \
                            or _visible(page, "input[type=text]") or _visible(page, "input[inputmode=numeric]")
                        if not typing and stuck > 30 and reopened < 3 and not mfa_waiting(state):
                            # Still stuck after the password: the sign-in itself is
                            # done (the Switch session exists), so start over from
                            # the app link; it now goes straight through.
                            reopened += 1
                            reopen(f"stuck {int(stuck)}s on {re.sub(r'[?#].*', '', url)}")
                            last_url = None
                        else:
                            self._login_step(page, state)
                    elif url.startswith(site) and "launch.php" not in url and stuck > 6 and reopened < 3:
                        # Signed in, but Moodle sent us to its home page instead of
                        # the app link (it forgot where we were going).
                        if not _click_first(page, [f"a[href^='{SCHEME}://']", "a[href*='://token=']",
                                                   "a[href*='launch.php'][href*='confirmed']"]):
                            reopened += 1
                            reopen("landed on Moodle")
                            last_url = None
                    else:
                        _click_first(page, [f"a[href^='{SCHEME}://']", "a[href*='://token=']", "a[href*='launch.php'][href*='confirmed']"])
                except Exception:
                    pass
                try:
                    page.wait_for_timeout(700)
                    check(page.content())
                except Exception:
                    time.sleep(0.7)
        finally:
            self.prefer_eduid = False
            try:
                page.close()
            except Exception:
                pass
        if "raw" not in found:
            raise LoginError("UNIL Moodle sign-in did not finish.")
        return decode_launch_token(found["raw"], passport, site)
