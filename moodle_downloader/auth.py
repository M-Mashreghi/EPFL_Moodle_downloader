"""Getting a Moodle web-service token for an EPFL (SSO) account.

EPFL accounts log in through the EPFL single sign-on page, so Moodle's plain
username/password token endpoint usually refuses them. Instead we do what the
official Moodle mobile app does: open Moodle's "launch app" page in a real
browser (Edge, already on every Windows PC), sign in with the saved
credentials, and catch the redirect to our own URL scheme, which carries the
token.
"""
import base64
import hashlib
import os
import random
import re
import time

import requests

from .config import SITE

SCHEME = "epflmoodledl"
# We ask for our own scheme, but a site can force its own app's scheme
# (moodlemobile://, a branded app...), so take the token from any of them.
TOKEN_RE = re.compile(r"\b(?!https?://)[a-z][a-z0-9+.-]*://token=([A-Za-z0-9+/=_%-]+)", re.I)


class LoginError(Exception):
    pass


def token_via_password(username: str, password: str):
    """Moodle's direct token endpoint. Works only for non-SSO accounts."""
    try:
        r = requests.post(
            f"{SITE}/login/token.php",
            data={"username": username, "password": password, "service": "moodle_mobile_app"},
            timeout=30,
        )
        data = r.json()
    except (requests.RequestException, ValueError):
        return None
    return data.get("token")


def decode_launch_token(raw: str, passport: str, site: str = SITE) -> str:
    """The launch redirect carries base64("signature:::token[:::privatetoken]")."""
    raw = requests.utils.unquote(raw)
    raw += "=" * (-len(raw) % 4)
    decoded = base64.b64decode(raw).decode("utf-8", "replace")
    parts = decoded.split(":::")
    if len(parts) < 2:
        raise LoginError("Moodle returned an unexpected token format.")
    signature, token = parts[0], parts[1]
    expected = {hashlib.md5((site + passport).encode()).hexdigest(),
                hashlib.md5((site + "/" + passport).encode()).hexdigest()}
    if signature not in expected:
        # Not fatal: some sites sign with a slightly different wwwroot. The
        # token is still checked against the API right after this.
        pass
    return token


def _visible(page, selector: str) -> bool:
    try:
        loc = page.locator(selector).first
        return loc.count() > 0 and loc.is_visible()
    except Exception:
        return False


def _fill_if_empty(page, selector: str, value: str) -> bool:
    loc = page.locator(selector).first
    try:
        if loc.input_value() != value:
            loc.fill(value)
            return True
    except Exception:
        pass
    return False


def _click_first(page, selectors) -> bool:
    for sel in selectors:
        if _visible(page, sel):
            try:
                page.locator(sel).first.click(timeout=3000)
                return True
            except Exception:
                continue
    return False


# ---- Microsoft two-step sign-in (Authenticator) -------------------------
# The sign-in page shows a number that has to be typed into the Microsoft
# Authenticator app on the phone. The browser usually runs hidden, so we
# read that number from the page and show it to the person.
MFA_JS = r"""() => {
    const shown = e => e && e.offsetParent !== null && (e.textContent || '').trim();
    for (const sel of ['#idRichContext_DisplaySign', '.displaySign', '[data-testid*="displaySign" i]',
                       '[id*="DisplaySign" i]', '[class*="displaySign" i]']) {
        for (const e of document.querySelectorAll(sel)) {
            const t = shown(e);
            if (t && /^\d{1,3}$/.test(t)) return {number: t};
        }
    }
    const text = (document.body && document.body.innerText) || '';
    if (/enter the number|number shown|numbers? (?:displayed|you see)|entrez le (?:nombre|num[ée]ro)|saisissez le (?:nombre|num[ée]ro)|(?:nombre|num[ée]ro) affich[ée]|geben sie die (?:nummer|zahl)/i.test(text)) {
        for (const e of document.querySelectorAll('div, span, p, strong, b, h1, h2, h3, h4')) {
            const t = e.children.length === 0 && shown(e);
            if (t && /^\d{2,3}$/.test(t)) return {number: t};
        }
    }
    const otc = document.querySelector('input[name=otc], #idTxtBx_SAOTCC_OTC');
    if (otc && otc.offsetParent !== null) return {code: true};
    if (/approve sign.?in request|open your authenticator app|approuver la demande|ouvrez (?:votre )?(?:l.)?application authenticator|anmeldeanforderung genehmigen/i.test(text))
        return {approve: true};
    return null;
}"""

# "Verify your identity" list: pick the Authenticator app notification.
MFA_CHOICES = ["div[data-value='PhoneAppNotification']", "[data-value='PhoneAppNotification']"]


def _popup(title: str, text: str) -> None:
    """Small always-on-top window on Windows, so the number is seen even
    when the console is behind other windows. Does not block the run."""
    if os.name != "nt":
        return
    import threading

    def show():
        try:
            import ctypes
            # MB_OK | MB_ICONINFORMATION | MB_SETFOREGROUND | MB_TOPMOST
            ctypes.windll.user32.MessageBoxW(None, text, title, 0x0 | 0x40 | 0x10000 | 0x40000)
        except Exception:
            pass

    threading.Thread(target=show, daemon=True).start()


def mfa_prompt(page, state: dict, log=print):
    """If the page is a Microsoft two-step sign-in step, tell the person what
    to do (once per number) and return "number", "approve" or "code".
    Returns None on any other page."""
    try:
        info = page.evaluate(MFA_JS)
    except Exception:
        info = None
    if info:
        state["mfa_seen"] = time.time()
    if not info:
        if state.get("mfa_choice", 0) < 2 and _click_first(page, MFA_CHOICES):
            state["mfa_choice"] = state.get("mfa_choice", 0) + 1
            return "approve"
        return None
    if info.get("number"):
        number = info["number"]
        if state.get("mfa_number") != number:
            state["mfa_number"] = number
            log("")
            log("    " + "=" * 58)
            log(f"    MICROSOFT SIGN-IN: open Microsoft Authenticator on your phone")
            log(f"    and type this number:   {number}")
            log("    " + "=" * 58)
            log("")
            _popup("Moodle Downloader - Microsoft sign-in",
                   f"Open Microsoft Authenticator on your phone and enter this number:\n\n"
                   f"            {number}\n\nThe download continues by itself once you approve.")
        return "number"
    if info.get("code"):
        if not state.get("mfa_code_told"):
            state["mfa_code_told"] = True
            log("    Microsoft asks for the code from your Authenticator app: type it in the browser window.")
        return "code"
    if not state.get("mfa_approve_told"):
        state["mfa_approve_told"] = True
        log("    MICROSOFT SIGN-IN: approve the sign-in request in Microsoft Authenticator on your phone.")
        _popup("Moodle Downloader - Microsoft sign-in",
               "Approve the sign-in request in Microsoft Authenticator on your phone.\n\n"
               "The download continues by itself once you approve.")
    return "approve"


def mfa_waiting(state: dict) -> bool:
    """True while a two-step sign-in prompt is on screen (keep waiting)."""
    return time.time() - state.get("mfa_seen", 0) < 5


SUBMIT = ["#idSIButton9", "#loginbutton", "button[type=submit]", "input[type=submit]", "#kc-login"]


def _login_step(page, username: str, password: str, state: dict, log=print) -> None:
    """Fill whatever login form is on screen right now (EPFL Tequila,
    Microsoft Entra ID, or Moodle's own page). Safe to call repeatedly."""
    url = page.url

    # Two-step sign-in: show the Authenticator number, then just wait.
    if mfa_prompt(page, state, log):
        return

    # Moodle's own login page: follow the EPFL single sign-on button.
    if url.startswith(SITE) and "/login/" in url:
        if _click_first(page, ["a[href*='auth/tequila']", "a[href*='auth/oauth2']",
                               "a[href*='auth/saml']", "a[href*='auth/shibboleth']",
                               "a.login-identityprovider-btn"]):
            return

    # Microsoft "Stay signed in?" page.
    if _visible(page, "#KmsiCheckboxField") or _visible(page, "#KmsiDescription"):
        _click_first(page, ["#idSIButton9"])
        return

    user_sel = next((s for s in ["input[name=loginfmt]", "input#username", "input[name=username]",
                                 "input[type=email]"] if _visible(page, s)), None)
    pass_sel = next((s for s in ["input[name=passwd]", "input#password", "input[name=password]",
                                 "input[type=password]"] if _visible(page, s)), None)

    if user_sel and pass_sel:
        _fill_if_empty(page, user_sel, username)
        _fill_if_empty(page, pass_sel, password)
        key = ("both", url)
        if state.get(key, 0) < 2:
            state[key] = state.get(key, 0) + 1
            _click_first(page, SUBMIT)
        return
    if user_sel:
        _fill_if_empty(page, user_sel, username)
        key = ("user", url)
        if state.get(key, 0) < 2:
            state[key] = state.get(key, 0) + 1
            _click_first(page, SUBMIT)
        return
    if pass_sel:
        _fill_if_empty(page, pass_sel, password)
        key = ("pass", url)
        if state.get(key, 0) < 2:
            state[key] = state.get(key, 0) + 1
            _click_first(page, SUBMIT)
        return

    # Moodle may ask to confirm opening the app; the link itself has the token.
    _click_first(page, [f"a[href^='{SCHEME}://']", "a[href*='://token=']", "a[href*='launch.php'][href*='confirmed']"])


def _launch_browser(p, headless: bool):
    errors = []
    custom = os.environ.get("MOODLE_DL_BROWSER")
    if custom:
        return p.chromium.launch(executable_path=custom, headless=headless)
    for channel in ("msedge", "chrome", None):
        try:
            if channel:
                return p.chromium.launch(channel=channel, headless=headless)
            return p.chromium.launch(headless=headless)
        except Exception as e:  # browser not installed
            errors.append(f"{channel or 'chromium'}: {e}")
    raise LoginError("Could not start a browser (Edge or Chrome).\n" + "\n".join(errors))


def token_via_browser(username: str, password: str, headless: bool = True,
                      timeout: int = 120, log=print) -> str:
    from playwright.sync_api import sync_playwright

    passport = str(random.randint(10**8, 10**9))
    launch_url = (f"{SITE}/admin/tool/mobile/launch.php?service=moodle_mobile_app"
                  f"&passport={passport}&urlscheme={SCHEME}")
    found = {}

    def check(text):
        if text and "raw" not in found:
            m = TOKEN_RE.search(text)
            if m:
                found["raw"] = m.group(1)

    with sync_playwright() as p:
        browser = _launch_browser(p, headless)
        try:
            ctx = browser.new_context()
            page = ctx.new_page()
            page.on("request", lambda r: check(r.url))
            page.on("response", lambda r: check(r.headers.get("location")))
            page.on("framenavigated", lambda f: check(f.url))
            try:
                page.goto(launch_url, timeout=60000)
            except Exception:
                pass  # navigating to the custom scheme aborts the page load

            state = {}
            deadline = time.time() + timeout
            while "raw" not in found and time.time() < deadline:
                try:
                    _login_step(page, username, password, state, log)
                except Exception:
                    pass
                try:
                    page.wait_for_timeout(700)
                    check(page.content())
                except Exception:
                    time.sleep(0.7)
                if not headless and page.is_closed():
                    break
                if mfa_waiting(state):
                    deadline = max(deadline, time.time() + 60)
        finally:
            browser.close()

    if "raw" not in found:
        raise LoginError("Login did not finish. Check your username and password, "
                         "or run with --show-browser to see what happens.")
    return decode_launch_token(found["raw"], passport)
