"""Sorting files by type inside each week, and the index.html pages."""
import html
import re
import time
from pathlib import Path
from urllib.parse import quote

CATEGORIES = ["Slides", "Exercises", "Solutions", "Exams", "Videos", "Assignments",
              "Pages", "Links", "Websites", "Documents"]

SOLUTION_RE = re.compile(r"solution|corrig|l(?:ö|oe)sung|\bsols?\b|_sols?\b|answers?\b|r[ée]ponses?|correction", re.I)
EXAM_RE = re.compile(r"exam|midterm|final\b|quiz|partiel|pr(?:ü|ue)fung|\btest\b", re.I)
EXERCISE_RE = re.compile(r"exerci[cs]|s[ée]ries?\b|tutorial|\btd\s?\d*\b|\btp\s?\d*\b|homework|\bhw\s?\d|"
                         r"problem|pset|worksheet|\blab\b|(?:ü|ue)bung|serie\s?\d", re.I)
SLIDES_RE = re.compile(r"lecture|slide|\bcours\b|course notes|chapter|chapitre|\blec\s?\d|\bnotes?\b|kapitel|"
                       r"vorlesung|polycop|handout|transparent", re.I)
SLIDE_EXT = {".ppt", ".pptx", ".key", ".odp", ".pps", ".ppsx"}
MEDIA_EXT = {".mp4", ".webm", ".mov", ".m4v", ".mkv", ".avi", ".wmv", ".flv", ".ogv",
             ".mpg", ".mpeg", ".mp3", ".m4a", ".wav", ".ogg", ".aac", ".flac"}


def classify(*names: str) -> str:
    """Category for a file, from the activity name and the file name."""
    text = " ".join(n for n in names if n)
    ext = Path(names[-1] or "").suffix.lower() if names else ""
    if ext in MEDIA_EXT:
        return "Videos"
    if SOLUTION_RE.search(text):
        return "Solutions"
    if EXAM_RE.search(text):
        return "Exams"
    if EXERCISE_RE.search(text):
        return "Exercises"
    if ext in SLIDE_EXT or SLIDES_RE.search(text):
        return "Slides"
    return "Documents"


ICONS = {".pdf": "📄", ".url": "🔗", ".html": "🌐", ".zip": "🗜️", ".mp4": "🎬", ".webm": "🎬",
         ".mkv": "🎬", ".mp3": "🎧", ".m4a": "🎧", ".ipynb": "📓", ".py": "🐍", ".pptx": "📊",
         ".ppt": "📊", ".docx": "📝", ".doc": "📝", ".xlsx": "📈", ".csv": "📈",
         ".mhtml": "🗄️", ".md": "📃"}

STYLE = """<style>
body{font-family:Segoe UI,system-ui,sans-serif;margin:24px auto;max-width:980px;color:#222;padding:0 16px}
h1{font-size:24px;margin-bottom:4px} .muted{color:#777;font-size:13px}
details{border:1px solid #e3e3e3;border-radius:8px;margin:10px 0;padding:6px 12px;background:#fff}
summary{cursor:pointer;font-weight:600;font-size:16px;padding:4px 0}
h3{font-size:13px;text-transform:uppercase;letter-spacing:.05em;color:#c00;margin:12px 0 4px}
ul{margin:0 0 6px;padding-left:4px;list-style:none} li{padding:2px 0}
a{color:#0b57d0;text-decoration:none} a:hover{text-decoration:underline}
.size{color:#999;font-size:12px;margin-left:6px} input{padding:6px 10px;width:320px;border:1px solid #ccc;border-radius:6px}
</style>"""

SEARCH_JS = """<script>
function f(q){q=q.toLowerCase();document.querySelectorAll('li').forEach(li=>{
li.style.display=li.textContent.toLowerCase().includes(q)?'':'none'});
document.querySelectorAll('details').forEach(d=>{if(q)d.open=true})}
</script>"""


def _size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def _href(path: Path, base: Path) -> str:
    return "/".join(quote(p) for p in path.relative_to(base).parts)


def _files(folder: Path):
    return sorted((p for p in folder.rglob("*") if p.is_file() and not p.name.endswith(".part")),
                  key=lambda p: str(p.relative_to(folder)).lower())


def write_course_index(course_dir: Path, title: str, url: str, root: str = "../index.html") -> None:
    if not course_dir.is_dir():
        return
    e = html.escape
    parts = [f"<!doctype html><meta charset=utf-8><title>{e(title)}</title>{STYLE}{SEARCH_JS}",
             f"<h1>{e(title)}</h1><p class=muted><a href=\"{e(url)}\">Open on Moodle</a> · "
             f"updated {time.strftime('%Y-%m-%d %H:%M')} · "
             f"<a href=\"{root}\">all courses</a></p>",
             "<input placeholder=\"Search files…\" oninput=\"f(this.value)\">"]
    if (course_dir / "Course page.html").exists():
        parts.insert(2, "<p>📃 <a href=\"Course page.html\"><b>Course page</b></a> "
                        "<span class=muted>all the text written on the Moodle page, week by week</span></p>")
    sections = sorted(d for d in course_dir.iterdir() if d.is_dir() and not d.name.startswith("."))
    loose = [p for p in course_dir.iterdir() if p.is_file() and p.name != "index.html"]
    for i, sec in enumerate(sections):
        files = _files(sec)
        if not files:
            continue
        parts.append(f"<details{' open' if i < 3 or len(sections) <= 4 else ''}>"
                     f"<summary>{e(sec.name)} <span class=size>{len(files)} files</span></summary>")
        groups = {}
        for f in files:
            rel = f.relative_to(sec).parts
            group = rel[0] if len(rel) > 1 else ""
            groups.setdefault(group, []).append(f)
        order = sorted(groups, key=lambda g: (CATEGORIES.index(g) if g in CATEGORIES else 99, g.lower()))
        for g in order:
            if g:
                parts.append(f"<h3>{e(g)}</h3>")
            parts.append("<ul>")
            for f in groups[g]:
                label = str(Path(*f.relative_to(sec / g if g else sec).parts))
                icon = ICONS.get(f.suffix.lower(), "📎")
                parts.append(f"<li>{icon} <a href=\"{_href(f, course_dir)}\">{e(label)}</a>"
                             f"<span class=size>{_size(f.stat().st_size)}</span></li>")
            parts.append("</ul>")
        parts.append("</details>")
    if loose:
        parts.append("<details open><summary>Other</summary><ul>")
        for f in sorted(loose):
            parts.append(f"<li><a href=\"{_href(f, course_dir)}\">{e(f.name)}</a></li>")
        parts.append("</ul></details>")
    (course_dir / "index.html").write_text("\n".join(parts), encoding="utf-8")


def _course_list(folder: Path, found: dict, prefix: str = "") -> list:
    out = []
    for d in sorted(folder.iterdir(), key=lambda d: found.get(d, d.name).lower()):
        if d.is_dir() and (d / "index.html").exists():
            n = sum(1 for p in d.rglob("*") if p.is_file()) - 1
            out.append(f"<li>📚 <a href=\"{prefix}{quote(d.name)}/index.html\">{html.escape(found.get(d, d.name))}</a>"
                       f"<span class=size>{n} files</span></li>")
    return out


def write_root_index(dest: Path, courses, groups=(("UNIL", "UNIL"),)) -> None:
    """courses: list of (title, folder). Courses of other Moodle sites live
    in a subfolder (e.g. UNIL) and get their own heading."""
    e = html.escape
    parts = [f"<!doctype html><meta charset=utf-8><title>My courses</title>{STYLE}",
             f"<h1>My courses</h1><p class=muted>updated {time.strftime('%Y-%m-%d %H:%M')}</p>"]
    found = {folder: title for title, folder in courses}
    extra = [(label, dest / sub) for label, sub in groups if (dest / sub).is_dir()]
    main = _course_list(dest, found)
    if extra:
        parts.append("<h2>EPFL</h2>")
    parts += ["<ul>", *main, "</ul>"]
    for label, folder in extra:
        items = _course_list(folder, found, quote(folder.name) + "/")
        if items:
            parts += [f"<h2>{e(label)}</h2>", "<ul>", *items, "</ul>"]
    report = dest / "_Could not download.html"
    if report.exists():
        parts.append(f"<p>⚠️ <a href=\"{quote(report.name)}\">Some items could not be downloaded</a></p>")
    (dest / "index.html").write_text("\n".join(parts), encoding="utf-8")
