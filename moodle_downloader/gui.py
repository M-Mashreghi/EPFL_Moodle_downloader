"""Course picker window shown when the program starts.

The choice is saved in config.json and reused by the weekly run:
  selected_courses  ids of the ticked courses
  known_courses     ids of every course seen in the picker
  include_new       tick courses that appear later (new semester) by default
  update_sites      {"epfl": bool, "unil": bool}: which Moodle sites to update
                    (unticking one keeps its course choice, it's just skipped)
EPFL courses are saved by their Moodle id, courses of other sites as
"unil:<id>" (course["_site"] says which Moodle a course comes from).
"""
import time

SITE_ORDER = {"epfl": 0, "unil": 1}
SITE_HEADINGS = {"epfl": "EPFL Moodle", "unil": "UNIL Moodle (moodle.unil.ch)"}


def course_site(c: dict) -> str:
    return c.get("_site") or "epfl"


def course_key(c: dict):
    site = course_site(c)
    return c.get("id") if site == "epfl" else f"{site}:{c.get('id')}"


def course_title(c: dict) -> str:
    return c.get("fullname") or c.get("shortname") or str(c.get("id"))


def is_selected(course: dict, cfg: dict) -> bool:
    """The saved choice for one course. With no saved choice, every course is in."""
    if "selected_courses" not in cfg:
        return True
    cid = course_key(course)
    if cid in cfg.get("selected_courses", []):
        return True
    return cid not in cfg.get("known_courses", []) and cfg.get("include_new", True)


def site_enabled(site: str, cfg: dict) -> bool:
    return (cfg.get("update_sites") or {}).get(site, True)


def filter_courses(courses, cfg):
    return [c for c in courses if is_selected(c, cfg) and site_enabled(course_site(c), cfg)]


def is_past(course: dict) -> bool:
    end = course.get("enddate") or 0
    return bool(end) and end < time.time() - 14 * 86400


DAYS = ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"]
DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def pick_courses(courses, cfg: dict, schedule_active: bool = None, unil_status: str = "ok"):
    """Show the window. Returns the chosen courses (and updates cfg), or
    None when the window is closed with Cancel, or "unil" when the person
    asks to (re)connect UNIL Moodle (then the caller signs in and calls again). cfg["schedule"] holds the
    weekly-run choice: {"enabled", "day", "at"}."""
    import tkinter as tk
    from tkinter import ttk

    courses = sorted(courses, key=lambda c: (SITE_ORDER.get(course_site(c), 9), is_past(c),
                                             course_title(c).lower()))
    sites = []
    for c in courses:
        if course_site(c) not in sites:
            sites.append(course_site(c))
    result = {"ok": False}

    root = tk.Tk()
    root.title("Moodle Downloader: choose courses")
    root.geometry("660x720")
    root.minsize(480, 400)
    try:
        root.attributes("-topmost", True)
        root.after(800, lambda: root.attributes("-topmost", False))
    except Exception:
        pass

    style = ttk.Style(root)
    try:
        style.theme_use("vista")
    except Exception:
        pass

    top = ttk.Frame(root, padding=(12, 12, 12, 4))
    top.pack(fill="x")
    ttk.Label(top, text="Which courses should be downloaded / updated?",
              font=("Segoe UI", 11, "bold")).pack(anchor="w")
    ttk.Label(top, text="Your choice is remembered and used by the weekly automatic run.",
              foreground="#555").pack(anchor="w", pady=(2, 8))

    site_on = {site: tk.BooleanVar(value=site_enabled(site, cfg)) for site in sites}
    if len(sites) > 1:
        site_row = ttk.Frame(top)
        site_row.pack(fill="x", pady=(0, 8))
        ttk.Label(site_row, text="Update:", font=("Segoe UI", 10, "bold")).pack(side="left")
        for site in sites:
            ttk.Checkbutton(site_row, text=f"{SITE_HEADINGS.get(site, site.upper()).split(' (')[0]} courses",
                            variable=site_on[site], command=lambda: refresh()).pack(side="left", padx=(8, 0))

    search_row = ttk.Frame(top)
    search_row.pack(fill="x")
    ttk.Label(search_row, text="Search:").pack(side="left")
    query = tk.StringVar()
    search = ttk.Entry(search_row, textvariable=query)
    search.pack(side="left", fill="x", expand=True, padx=(6, 0))

    # Scrollable list of check boxes.
    mid = ttk.Frame(root, padding=(12, 4))
    mid.pack(fill="both", expand=True)
    canvas = tk.Canvas(mid, highlightthickness=1, highlightbackground="#ccc", background="white")
    bar = ttk.Scrollbar(mid, orient="vertical", command=canvas.yview)
    inner = tk.Frame(canvas, background="white")
    inner.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
    win = canvas.create_window((0, 0), window=inner, anchor="nw")
    canvas.bind("<Configure>", lambda e: canvas.itemconfigure(win, width=e.width))
    canvas.configure(yscrollcommand=bar.set)
    canvas.pack(side="left", fill="both", expand=True)
    bar.pack(side="right", fill="y")
    canvas.bind_all("<MouseWheel>", lambda e: canvas.yview_scroll(int(-e.delta / 120), "units"))
    canvas.bind_all("<Button-4>", lambda e: canvas.yview_scroll(-1, "units"))
    canvas.bind_all("<Button-5>", lambda e: canvas.yview_scroll(1, "units"))

    rows = []  # (course, var, widget)
    headers = {}
    for site in sites:
        headers[site] = tk.Label(inner, text=SITE_HEADINGS.get(site, site.upper()), anchor="w",
                                 background="#eef3fb", foreground="#123", font=("Segoe UI", 10, "bold"),
                                 padx=6, pady=3)
    for c in courses:
        var = tk.BooleanVar(value=is_selected(c, cfg))
        label = course_title(c)
        short = c.get("shortname")
        if short and short.lower() not in label.lower():
            label += f"  ({short})"
        if is_past(c):
            label += "   [ended]"
        cb = tk.Checkbutton(inner, text=label, variable=var, anchor="w", justify="left",
                            background="white", activebackground="#eef3fb",
                            foreground="#888" if is_past(c) else "black",
                            font=("Segoe UI", 10), wraplength=560)
        rows.append((c, var, cb))

    def refresh(*_):
        q = query.get().strip().lower()
        for c, var, cb in rows:
            cb.pack_forget()
        for h in headers.values():
            h.pack_forget()
        for c, var, cb in rows:
            on = site_on[course_site(c)].get()
            cb.configure(state="normal" if on else "disabled")
            if not q or q in (course_title(c) + " " + (c.get("shortname") or "")).lower():
                h = headers.get(course_site(c))
                if len(sites) > 1 and h is not None and not h.winfo_manager():
                    h.configure(text=SITE_HEADINGS.get(course_site(c), course_site(c).upper())
                                + ("" if on else "   (not updated this time)"))
                    h.pack(fill="x", padx=2, pady=(8, 2))
                cb.pack(fill="x", padx=6, pady=1)
        update_count()

    count = tk.StringVar()
    query.trace_add("write", refresh)

    def update_count():
        n = sum(v.get() for c, v, _ in rows if site_on[course_site(c)].get())
        count.set(f"{n} of {len(rows)} selected")

    def set_all(value, only_current=False):
        q = query.get().strip().lower()
        for c, var, cb in rows:
            if q and q not in (course_title(c) + " " + (c.get("shortname") or "")).lower():
                continue
            var.set(value and not (only_current and is_past(c)))
        refresh()

    for _, var, _ in rows:
        var.trace_add("write", lambda *a: update_count())

    if unil_status != "ok":
        # UNIL Moodle is off or its sign-in failed: say so, with a button.
        ubox = ttk.Frame(root, padding=(12, 2))
        ubox.pack(fill="x")
        off = unil_status == "off"
        text = ("UNIL Moodle (moodle.unil.ch) is not connected." if off
                else "UNIL Moodle: " + unil_status)
        ttk.Label(ubox, text=text, foreground="#555" if off else "#b00", wraplength=440,
                  justify="left").pack(side="left", fill="x", expand=True)

        def add_unil():
            result["unil"] = True
            root.destroy()
        ttk.Button(ubox, text="Add UNIL courses" if off else "Sign in to UNIL again",
                   command=add_unil).pack(side="right")

    tools = ttk.Frame(root, padding=(12, 2))
    tools.pack(fill="x")
    ttk.Button(tools, text="Select all", command=lambda: set_all(True)).pack(side="left")
    ttk.Button(tools, text="Select none", command=lambda: set_all(False)).pack(side="left", padx=6)
    ttk.Button(tools, text="Only current courses", command=lambda: set_all(True, True)).pack(side="left")
    ttk.Label(tools, textvariable=count, foreground="#555").pack(side="right")

    opts = ttk.Frame(root, padding=(12, 6))
    opts.pack(fill="x")
    include_new = tk.BooleanVar(value=cfg.get("include_new", True))
    videos = tk.BooleanVar(value=cfg.get("videos", True))
    ttk.Checkbutton(opts, text="Also download courses I'm added to later (new semester)",
                    variable=include_new).pack(anchor="w")
    by_type = tk.BooleanVar(value=cfg.get("by_type", True))
    forums = tk.BooleanVar(value=cfg.get("forums", True))
    ttk.Checkbutton(opts, text="Download videos", variable=videos).pack(anchor="w")
    ttk.Checkbutton(opts, text="Download announcements and forum posts (saved as HTML)",
                    variable=forums).pack(anchor="w")
    ttk.Checkbutton(opts, text="Sort files in each week by type (Slides, Exercises, Solutions, Videos...)",
                    variable=by_type).pack(anchor="w")
    texts = tk.BooleanVar(value=cfg.get("texts", True))
    websites = tk.BooleanVar(value=cfg.get("websites", True))
    ttk.Checkbutton(opts, text="Save the text of each course page (labels, descriptions, pages)",
                    variable=texts).pack(anchor="w")
    ttk.Checkbutton(opts, text="Save a copy of linked websites (text and layout, in case they go offline)",
                    variable=websites).pack(anchor="w")

    sched = dict(cfg.get("schedule") or {})
    if "enabled" not in sched:
        # First time: on by default; after an older version: on if the task exists.
        sched["enabled"] = bool(schedule_active) or "selected_courses" not in cfg
    sched_row = ttk.Frame(root, padding=(12, 2))
    sched_row.pack(fill="x")
    sched_on = tk.BooleanVar(value=sched.get("enabled", True))
    ttk.Checkbutton(sched_row, text="Run automatically every", variable=sched_on).pack(side="left")
    day = tk.StringVar(value=DAY_NAMES[DAYS.index(sched.get("day", "MON"))] if sched.get("day", "MON") in DAYS
                       else "Monday")
    ttk.Combobox(sched_row, textvariable=day, values=DAY_NAMES, width=11, state="readonly").pack(side="left", padx=4)
    ttk.Label(sched_row, text="at").pack(side="left")
    at = tk.StringVar(value=sched.get("at", "12:00"))
    ttk.Entry(sched_row, textvariable=at, width=6).pack(side="left", padx=4)
    ttk.Label(sched_row, text="(Windows Task Scheduler)", foreground="#777").pack(side="left")

    bottom = ttk.Frame(root, padding=12)
    bottom.pack(fill="x")

    def start(*_):
        result["ok"] = True
        root.destroy()

    ttk.Button(bottom, text="Cancel", command=root.destroy).pack(side="right")
    go = ttk.Button(bottom, text="Start download", command=start)
    go.pack(side="right", padx=8)
    root.bind("<Return>", start)
    root.bind("<Escape>", lambda e: root.destroy())

    refresh()
    go.focus_set()
    root.mainloop()

    if result.get("unil"):
        return "unil"
    if not result["ok"]:
        return None
    ticked = [c for c, var, _ in rows if var.get()]
    cfg["selected_courses"] = [course_key(c) for c in ticked]
    cfg["update_sites"] = {**(cfg.get("update_sites") or {}), **{s: v.get() for s, v in site_on.items()}}
    chosen = [c for c in ticked if site_on[course_site(c)].get()]
    cfg["known_courses"] = sorted({*cfg.get("known_courses", []), *(course_key(c) for c in courses)}, key=str)
    cfg["include_new"] = include_new.get()
    cfg["videos"] = videos.get()
    cfg["by_type"] = by_type.get()
    cfg["forums"] = forums.get()
    cfg["texts"] = texts.get()
    cfg["websites"] = websites.get()
    t = at.get().strip()
    try:
        hh, mm = (int(x) for x in t.split(":"))
        t = f"{hh:02d}:{mm:02d}" if 0 <= hh < 24 and 0 <= mm < 60 else "12:00"
    except ValueError:
        t = "12:00"
    cfg["schedule"] = {"enabled": sched_on.get(), "day": DAYS[DAY_NAMES.index(day.get())], "at": t}
    return chosen
