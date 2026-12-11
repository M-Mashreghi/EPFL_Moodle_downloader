"""Settings file and Windows Credential Manager storage."""
import json
import os
from pathlib import Path

import keyring

APP_NAME = "EPFL Moodle Downloader"
SITE = os.environ.get("MOODLE_SITE", "https://moodle.epfl.ch").rstrip("/")
UNIL_SITE = os.environ.get("MOODLE_UNIL_SITE", "https://moodle.unil.ch").rstrip("/")
# Moodle sites we know: key -> (label, address). "epfl" is the main one.
SITES = {"epfl": ("EPFL", SITE), "unil": ("UNIL", UNIL_SITE)}
KEYRING_SERVICE = "epfl-moodle-downloader"
TOKEN_KEY = "__moodle_token__"


def site_url(key: str) -> str:
    return SITES[key][1]


def site_label(key: str) -> str:
    return SITES[key][0]


def is_moodle_url(url: str) -> bool:
    return any(url.startswith(addr) for _, addr in SITES.values())


def app_dir() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home() / ".config")
    d = Path(base) / "EPFLMoodleDownloader"
    d.mkdir(parents=True, exist_ok=True)
    return d


CONFIG_FILE = app_dir() / "config.json"


def load_config() -> dict:
    if CONFIG_FILE.exists():
        try:
            return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    return {}


def save_config(cfg: dict) -> None:
    CONFIG_FILE.write_text(json.dumps(cfg, indent=2), encoding="utf-8")


def is_configured(cfg: dict) -> bool:
    return bool(cfg.get("username") and cfg.get("destination") and get_password(cfg["username"]))


def get_password(username: str):
    return keyring.get_password(KEYRING_SERVICE, username)


def set_password(username: str, password: str) -> None:
    keyring.set_password(KEYRING_SERVICE, username, password)


def _token_key(site: str) -> str:
    return TOKEN_KEY if site == "epfl" else f"{TOKEN_KEY}:{site}"


def get_token(site: str = "epfl"):
    return keyring.get_password(KEYRING_SERVICE, _token_key(site))


def set_token(token: str, site: str = "epfl") -> None:
    keyring.set_password(KEYRING_SERVICE, _token_key(site), token)


def clear_token(site: str = "epfl") -> None:
    try:
        keyring.delete_password(KEYRING_SERVICE, _token_key(site))
    except keyring.errors.PasswordDeleteError:
        pass


# ---- Switch edu-ID (used by some video sites) ---------------------------
EDUID_PREFIX = "__eduid__:"


def get_eduid(cfg: dict):
    """(email, password) for Switch edu-ID, or (None, None) if not set."""
    user = cfg.get("eduid_username")
    if not user:
        return None, None
    return user, keyring.get_password(KEYRING_SERVICE, EDUID_PREFIX + user)


def set_eduid(cfg: dict, username: str, password: str) -> None:
    cfg["eduid_username"] = username
    keyring.set_password(KEYRING_SERVICE, EDUID_PREFIX + username, password)


def browser_profile_dir() -> Path:
    """Browser profile kept between runs, so video-site logins are remembered."""
    d = app_dir() / "browser-profile"
    d.mkdir(parents=True, exist_ok=True)
    return d
