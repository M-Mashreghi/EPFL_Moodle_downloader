"""Entry point: first-run setup, login, download, weekly schedule."""
import argparse
import getpass
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import config
from .api import MoodleClient, InvalidToken
from .auth import LoginError, token_via_browser, token_via_password
from .browser_video import VideoBrowser
from .downloader import Downloader
from .gui import filter_courses, pick_courses, site_enabled

TASK_NAME = "EPFL Moodle Downloader"


class Logger:
    def __init__(self):
        self.file = None

    def open(self, dest: Path):
        d = dest / ".moodle-downloader"
        d.mkdir(parents=True, exist_ok=True)
        self.file = open(d / "log.txt", "a", encoding="utf-8")
        self.file.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} =====\n")

    def __call__(self, msg=""):
        try:
            print(msg, flush=True)
        except UnicodeEncodeError:
            print(msg.encode("ascii", "replace").decode(), flush=True)
        if self.file:
            self.file.write(msg + "\n")
            self.file.flush()

    def debug(self, msg=""):
        """Only in the log file (details for finding sign-in problems)."""
        if self.file:
            self.file.write(f"{time.strftime('%H:%M:%S')} {msg}\n")
            self.file.flush()


log = Logger()


def ask_folder(current=None) -> str:
    print("\nChoose the folder where your courses will be saved.")
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        path = filedialog.askdirectory(title="Where should Moodle files be saved?",
                                       initialdir=current or str(Path.home()))
        root.destroy()
        if path:
            print(f"Folder: {path}")
            return str(Path(path))
    except Exception:
        pass
    while True:
        path = input(f"Folder path{f' [{current}]' if current else ''}: ").strip().strip('"') or current
        if path:
            Path(path).mkdir(parents=True, exist_ok=True)
            return str(Path(path))


def setup(cfg: dict) -> dict:
    print(f"=== {config.APP_NAME}: setup ===")
    print("Your password is stored in Windows Credential Manager, never in a plain file.\n")
    default_user = cfg.get("username", "")
    username = input(f"EPFL username (e.g. jdoe){f' [{default_user}]' if default_user else ''}: ").strip() or default_user
    password = getpass.getpass("EPFL password (hidden while typing): ")
    cfg["username"] = username
    config.set_password(username, password)
    config.clear_token()
    cfg["destination"] = ask_folder(cfg.get("destination"))
    ans = input("\nDownload YouTube and other videos too? [Y/n]: ").strip().lower()
    cfg["videos"] = ans not in ("n", "no")
    ask_unil(cfg)
    if cfg["videos"] and not cfg.get("eduid_asked"):
        ask_eduid(cfg)
    config.save_config(cfg)
    return cfg


def ask_unil(cfg: dict) -> None:
    """UNIL Moodle (moodle.unil.ch). Its "AAI | SWITCH edu-ID" button leads to
    the Switch organisation list, where we pick EPFL and sign in with the
    saved EPFL username and password."""
    print("\nDo you also have courses on UNIL Moodle (moodle.unil.ch)?")
    ans = input("Download UNIL courses too? [y/N]: ").strip().lower()
    cfg["unil_asked"] = True
    cfg["unil"] = ans in ("y", "yes", "o", "oui", "j", "ja")
    if cfg["unil"]:
        print("UNIL Moodle will sign you in with your EPFL account (EPFL is chosen on the Switch page).")


def get_unil_client(cfg: dict, browser) -> MoodleClient:
    """Sign in to UNIL Moodle through Switch edu-ID in the kept browser profile."""
    site = config.site_url("unil")
    token = config.get_token("unil")
    if token:
        client = MoodleClient(token, site, "unil")
        try:
            client.site_info()
            return client
        except InvalidToken:
            log("Saved UNIL login expired, signing in again...")
            config.clear_token("unil")
    log("Signing in to UNIL Moodle (Switch, organisation EPFL)...")
    try:
        token = browser.moodle_token(site, timeout=300 if browser.show else 120)
    except LoginError:
        if not browser.show:
            log("The hidden sign-in did not finish. Opening a browser window: finish signing in")
            log("there if it asks you anything (for example the edu-ID two-step code). Waiting up to 5 minutes.")
            token = browser.moodle_token(site, timeout=300, headless=False)
        else:
            raise
    finally:
        browser.close()  # back to a hidden window afterwards
    client = MoodleClient(token, site, "unil")
    client.site_info()
    config.set_token(token, "unil")
    return client


def ask_eduid(cfg: dict) -> None:
    """Switch edu-ID login, for videos on sites that ask for it."""
    print("\nSome course videos are on sites that ask you to sign in with Switch edu-ID.")
    print("Save your edu-ID login so they download on their own? (Press Enter to skip;")
    print("a browser window will then ask you to sign in when such a video appears.)")
    current = cfg.get("eduid_username", "")
    email = input(f"Switch edu-ID email{f' [{current}]' if current else ''}: ").strip() or current
    cfg["eduid_asked"] = True
    if not email:
        return
    password = getpass.getpass("Switch edu-ID password (hidden while typing; "
                               "Enter = same as EPFL password): ")
    if not password:
        password = config.get_password(cfg.get("username", "")) or ""
    config.set_eduid(cfg, email, password)
    print("Saved.")


def get_client(cfg: dict, show_browser: bool = False) -> MoodleClient:
    token = config.get_token()
    if token:
        client = MoodleClient(token)
        try:
            client.site_info()
            return client
        except InvalidToken:
            log("Saved login expired, signing in again...")
            config.clear_token()

    username = cfg["username"]
    password = config.get_password(username)
    log("Signing in to EPFL Moodle...")
    token = token_via_password(username, password)
    if not token:
        try:
            token = token_via_browser(username, password, headless=not show_browser, log=log)
        except LoginError as e:
            if show_browser:
                raise
            log(f"Automatic sign-in did not work ({e}).")
            log("Opening a browser window: finish signing in there if it asks you anything.")
            token = token_via_browser(username, password, headless=False, timeout=300, log=log)
    client = MoodleClient(token)
    client.site_info()  # raises if the token is bad
    config.set_token(token)
    return client


def install_schedule(day: str = "MON", at: str = "12:00") -> None:
    exe = sys.executable
    args = "--auto"
    if not getattr(sys, "frozen", False):
        args = "-m moodle_downloader --auto"
    if getattr(sys, "frozen", False):
        workdir = str(Path(sys.executable).parent)
    else:
        workdir = str(Path(__file__).resolve().parent.parent)
    days = {"MON": "Monday", "TUE": "Tuesday", "WED": "Wednesday", "THU": "Thursday",
            "FRI": "Friday", "SAT": "Saturday", "SUN": "Sunday"}
    start = time.strftime("%Y-%m-%d") + f"T{at}:00"
    # StartWhenAvailable: if the PC was off at that time, run at next start-up.
    xml = f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>Weekly download of new EPFL Moodle files</Description></RegistrationInfo>
  <Triggers>
    <CalendarTrigger>
      <StartBoundary>{start}</StartBoundary>
      <Enabled>true</Enabled>
      <ScheduleByWeek><DaysOfWeek><{days[day]} /></DaysOfWeek><WeeksInterval>1</WeeksInterval></ScheduleByWeek>
    </CalendarTrigger>
  </Triggers>
  <Principals><Principal id="Author"><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>true</RunOnlyIfNetworkAvailable>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <ExecutionTimeLimit>PT12H</ExecutionTimeLimit>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
  </Settings>
  <Actions Context="Author">
    <Exec><Command>{exe}</Command><Arguments>{args}</Arguments><WorkingDirectory>{workdir}</WorkingDirectory></Exec>
  </Actions>
</Task>"""
    with tempfile.NamedTemporaryFile("w", suffix=".xml", delete=False, encoding="utf-16") as f:
        f.write(xml)
        xml_path = f.name
    result = subprocess.run(["schtasks", "/Create", "/F", "/TN", TASK_NAME, "/XML", xml_path],
                            capture_output=True, text=True)
    Path(xml_path).unlink(missing_ok=True)
    if result.returncode == 0:
        print(f"Scheduled: runs every {days[day]} at {at} "
              "(or at the next start-up if the PC was off).")
    else:
        print("Could not create the weekly task:", (result.stderr or result.stdout).strip())


def schedule_exists() -> bool:
    try:
        r = subprocess.run(["schtasks", "/Query", "/TN", TASK_NAME], capture_output=True, text=True)
        return r.returncode == 0
    except OSError:
        return False


def apply_schedule(cfg: dict, before: dict) -> None:
    """Create, change or remove the weekly task to match the picker."""
    s = cfg.get("schedule") or {}
    if s.get("enabled"):
        if s != before or not schedule_exists():
            install_schedule(s.get("day", "MON"), s.get("at", "12:00"))
    elif before.get("enabled", True) and schedule_exists():
        remove_schedule()


def remove_schedule() -> None:
    r = subprocess.run(["schtasks", "/Delete", "/F", "/TN", TASK_NAME], capture_output=True, text=True)
    print("Weekly task removed." if r.returncode == 0 else (r.stderr or r.stdout).strip())


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="EPFL-Moodle-Downloader",
                                description="Download all files and videos from your EPFL Moodle courses.")
    p.add_argument("--setup", action="store_true", help="change username, password or folder")
    p.add_argument("--auto", action="store_true", help="run without questions (used by the weekly task)")
    p.add_argument("--schedule", nargs="?", const="MON", metavar="DAY",
                   help="run automatically every week (MON..SUN, default MON)")
    p.add_argument("--at", default="12:00", help="time for --schedule, e.g. 18:30")
    p.add_argument("--unschedule", action="store_true", help="remove the weekly task")
    p.add_argument("--course", action="append", help="only courses whose name contains this text")
    p.add_argument("--no-videos", action="store_true", help="skip YouTube and other videos")
    p.add_argument("--show-browser", action="store_true", help="show the login browser window")
    p.add_argument("--no-gui", action="store_true", help="don't show the course picker window")
    p.add_argument("--eduid", action="store_true", help="save or change your Switch edu-ID login")
    p.add_argument("--unil", action="store_true", help="also download UNIL Moodle courses (moodle.unil.ch)")
    p.add_argument("--no-unil", action="store_true", help="stop downloading UNIL Moodle courses")
    p.add_argument("--no-texts", action="store_true", help="don't save the text of the course pages")
    p.add_argument("--no-websites", action="store_true", help="don't save copies of linked websites")
    args = p.parse_args(argv)

    interactive = not args.auto
    cfg = config.load_config()

    try:
        if args.unschedule:
            remove_schedule()
            cfg["schedule"] = {**(cfg.get("schedule") or {}), "enabled": False}
            config.save_config(cfg)
            return 0
        if args.schedule:
            install_schedule(args.schedule.upper()[:3], args.at)
            cfg["schedule"] = {"enabled": True, "day": args.schedule.upper()[:3], "at": args.at}
            config.save_config(cfg)
            return 0

        if args.eduid:
            ask_eduid(cfg)
            config.save_config(cfg)
            return 0
        if args.no_unil:
            cfg["unil"], cfg["unil_asked"] = False, True
            config.save_config(cfg)
            print("UNIL Moodle courses will no longer be downloaded.")
            return 0
        if args.unil:
            cfg["unil"], cfg["unil_asked"] = True, True
            config.save_config(cfg)

        first_run = not config.is_configured(cfg)
        if args.setup or first_run:
            if not interactive:
                print("Not set up yet. Run the program once by double-clicking it.")
                return 2
            cfg = setup(cfg)
        else:
            if interactive and not cfg.get("unil_asked"):
                ask_unil(cfg)  # once, for people who set up before UNIL support
                config.save_config(cfg)
            if interactive and cfg.get("videos", True) and not cfg.get("eduid_asked"):
                ask_eduid(cfg)  # once, for people who set up before edu-ID support
                config.save_config(cfg)

        dest = Path(cfg["destination"])
        dest.mkdir(parents=True, exist_ok=True)
        log.open(dest)
        client = get_client(cfg, show_browser=args.show_browser)

        info = client.site_info()
        log(f"Signed in as {info.get('fullname')}.")
        courses = client.courses(info["userid"])
        for c in courses:
            c["_site"] = "epfl"

        def credentials(kind):
            if kind == "epfl":
                return cfg["username"], config.get_password(cfg["username"])
            user, pw = config.get_eduid(cfg)
            if not user:  # no edu-ID saved: the person types it in the window
                return None, None
            return user, pw

        browser = VideoBrowser(credentials, log=log, show=args.show_browser)
        unil = None
        unil_status = "off"  # shown in the course picker

        def load_unil(visible=False):
            nonlocal unil, courses, unil_status
            try:
                if visible:
                    browser.show = True
                unil = get_unil_client(cfg, browser)
                uinfo = unil.site_info()
                ucourses = unil.courses(uinfo["userid"])
                for c in ucourses:
                    c["_site"] = "unil"
                log(f"UNIL Moodle: signed in as {uinfo.get('fullname')}, {len(ucourses)} courses.")
                courses = [c for c in courses if c.get("_site") != "unil"] + ucourses
                unil_status = "ok" if ucourses else "UNIL Moodle shows no courses for this account."
            except Exception as e:
                log(f"! Could not sign in to UNIL Moodle ({e}). EPFL courses are downloaded anyway;")
                log("  UNIL is tried again on the next run (run with --show-browser to watch the sign-in).")
                unil = None
                unil_status = f"Sign-in failed: {e}"
            finally:
                browser.show = args.show_browser

        if cfg.get("unil") and (interactive or site_enabled("unil", cfg)):
            load_unil()  # the weekly run skips the UNIL sign-in when UNIL is unticked
        gui_done = False
        if interactive and not args.no_gui and not args.course:
            before = dict(cfg.get("schedule") or {})
            try:
                while True:
                    chosen = pick_courses(courses, cfg, schedule_active=schedule_exists(),
                                          unil_status=unil_status)
                    if chosen != "unil":
                        break
                    # "Add UNIL courses" / "Sign in again" in the picker.
                    cfg["unil"], cfg["unil_asked"] = True, True
                    config.save_config(cfg)
                    config.clear_token("unil")
                    log("Opening a browser window to sign in to UNIL Moodle (AAI | SWITCH edu-ID, then EPFL)...")
                    load_unil(visible=True)
                gui_done = True
            except Exception as e:  # no display / Tk missing: fall back to the saved choice
                log(f"(Course picker unavailable: {e}; using the saved choice.)")
                chosen = filter_courses(courses, cfg)
            else:
                if chosen is None:
                    log("Cancelled.")
                    return 0
                config.save_config(cfg)
                apply_schedule(cfg, before)
        elif args.course:
            chosen = courses  # --course does its own filtering
        else:
            chosen = filter_courses(courses, cfg)
        if first_run and interactive and not gui_done:
            ans = input("\nRun automatically every week (Monday 12:00)? [Y/n]: ").strip().lower()
            if ans not in ("n", "no"):
                install_schedule()
        log(f"Found {len(courses)} courses, downloading {len(chosen)}.\n")

        videos = cfg.get("videos", True) and not args.no_videos
        groups = [(client, [c for c in chosen if c.get("_site") != "unil"], "")]
        if unil is not None:
            groups.append((unil, [c for c in chosen if c.get("_site") == "unil"], "UNIL"))
        stats = Downloader(client, dest, log=log, videos=videos, browser=browser,
                           by_type=cfg.get("by_type", True), forums=cfg.get("forums", True),
                           texts=cfg.get("texts", True) and not args.no_texts,
                           websites=cfg.get("websites", True) and not args.no_websites).run(
            only=args.course, groups=groups)
        log(f"\nDone: {stats['new']} new files, {stats['updated']} updated, "
            f"{stats['videos']} videos, {stats['links']} links, {stats['failed']} failed.")
        log(f"Saved in {dest}")
        return 0 if stats["failed"] == 0 else 1
    except KeyboardInterrupt:
        log("\nStopped.")
        return 130
    except Exception as e:
        log(f"\nError: {e}")
        return 1
    finally:
        if interactive and getattr(sys, "frozen", False):
            input("\nPress Enter to close...")
