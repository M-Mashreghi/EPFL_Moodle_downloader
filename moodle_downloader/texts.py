"""Text written on the course page itself: section summaries, labels,
activity descriptions, Page resources, link targets.

Everything is collected while the course is walked and saved, in the same
order as on Moodle, as  <Course>/Course page.html  (formatted, with images
and links pointing to the downloaded copies) and  <Course>/Course page.md
(plain text, easy to search).
"""
import hashlib
import html
import re
import time
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote

KIND_NAMES = {"resource": "File", "folder": "Folder", "url": "Link", "page": "Page", "label": "Text",
              "assign": "Assignment", "quiz": "Quiz", "forum": "Forum", "book": "Book",
              "lesson": "Lesson", "choice": "Choice", "feedback": "Feedback", "glossary": "Glossary",
              "wiki": "Wiki", "workshop": "Workshop", "lti": "External tool", "h5pactivity": "H5P",
              "scorm": "SCORM", "data": "Database", "questionnaire": "Questionnaire"}

STYLE = """<style>
body{font-family:Segoe UI,system-ui,sans-serif;margin:24px auto;max-width:960px;color:#222;padding:0 16px;line-height:1.5}
h1{font-size:26px;margin-bottom:4px} .muted{color:#777;font-size:13px}
section{border-top:2px solid #e5e5e5;margin-top:26px;padding-top:6px}
h2{font-size:20px;margin:10px 0} .item{margin:12px 0 12px 4px;padding-left:12px;border-left:3px solid #e3e8f0}
.item h3{font-size:15px;margin:0 0 4px} .kind{color:#888;font-size:12px;font-weight:normal;margin-left:6px}
img{max-width:100%;height:auto} a{color:#0b57d0} .local{font-size:13px;margin-left:8px}
nav a{margin-right:10px;font-size:13px}
</style>"""


# ---- HTML -> Markdown --------------------------------------------------------
class _MD(HTMLParser):
    BLOCK = {"p", "div", "section", "article", "table", "tr", "blockquote", "pre", "ul", "ol",
             "h1", "h2", "h3", "h4", "h5", "h6", "figure", "header", "footer", "dl"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out = []
        self.links = []  # stack of hrefs
        self.lists = []  # "ul"/"ol" counters
        self.skip = 0
        self.pre = 0

    def nl(self, n=1):
        text = "".join(self.out)
        have = len(text) - len(text.rstrip("\n"))
        if text and have < n:
            self.out.append("\n" * (n - have))

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in ("script", "style", "noscript", "svg", "head"):
            self.skip += 1
        elif tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self.nl(2)
            self.out.append("#" * int(tag[1]) + " ")
        elif tag == "br":
            self.out.append("  \n")
        elif tag in ("ul", "ol"):
            self.nl()
            self.lists.append([tag, 0])
        elif tag == "li":
            self.nl()
            depth = max(len(self.lists) - 1, 0)
            if self.lists and self.lists[-1][0] == "ol":
                self.lists[-1][1] += 1
                self.out.append("   " * depth + f"{self.lists[-1][1]}. ")
            else:
                self.out.append("   " * depth + "- ")
        elif tag == "a":
            self.links.append(a.get("href") or "")
            self.out.append("[")
        elif tag == "img":
            alt = (a.get("alt") or "").replace("]", "").strip() or "image"
            if a.get("src"):
                self.out.append(f"![{alt}]({a['src']})")
        elif tag in ("strong", "b"):
            self.out.append("**")
        elif tag in ("em", "i"):
            self.out.append("*")
        elif tag == "pre":
            self.nl(2)
            self.out.append("```\n")
            self.pre += 1
        elif tag in ("td", "th"):
            self.out.append(" | ")
        elif tag == "hr":
            self.nl(2)
            self.out.append("---")
            self.nl(2)
        elif tag in self.BLOCK:
            self.nl(2)

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "svg", "head"):
            self.skip = max(self.skip - 1, 0)
        elif tag == "a":
            href = self.links.pop() if self.links else ""
            if self.out and self.out[-1] == "[":
                self.out.pop()  # empty link text
            elif href and not href.startswith(("#", "javascript:")):
                self.out.append(f"]({href})")
            else:
                self.out.append("]")
        elif tag in ("strong", "b"):
            self.out.append("**")
        elif tag in ("em", "i"):
            self.out.append("*")
        elif tag in ("ul", "ol"):
            if self.lists:
                self.lists.pop()
            self.nl(2)
        elif tag == "pre":
            self.pre = max(self.pre - 1, 0)
            self.nl()
            self.out.append("```")
            self.nl(2)
        elif tag in self.BLOCK:
            self.nl(2)

    def handle_data(self, data):
        if self.skip:
            return
        if not self.pre:
            data = re.sub(r"\s+", " ", data)
            text = "".join(self.out[-3:])
            if not text or text.endswith(("\n", " ", "[", "- ")):
                data = data.lstrip()
        self.out.append(data)


def html_to_markdown(text: str) -> str:
    if not text:
        return ""
    p = _MD()
    try:
        p.feed(text)
        p.close()
    except Exception:
        return re.sub(r"<[^>]+>", " ", text)
    md = "".join(p.out)
    md = re.sub(r"\*\*\s*\*\*|\[\]\([^)]*\)", "", md)
    md = re.sub(r"[ \t]+\n", "\n", md)
    md = re.sub(r"\n{3,}", "\n\n", md)
    return md.strip()


def has_text(fragment: str) -> bool:
    """True when an HTML fragment holds words or pictures, not just empty tags."""
    if not fragment:
        return False
    if re.search(r"<(img|iframe|video|table)\b", fragment, re.I):
        return True
    return bool(re.sub(r"<[^>]+>|&nbsp;|\s", "", fragment))


# ---- the course page ---------------------------------------------------------
class CoursePage:
    """Collects the text of one course while it is walked."""

    def __init__(self, title: str, url: str):
        self.title = title
        self.url = url
        self.sections = []  # [name, summary_html, [items]]

    def section(self, name: str, summary: str) -> None:
        self.sections.append([name, summary or "", []])

    def item(self, kind: str, name: str, url: str = "", body: str = "", link: str = "",
             local: Path = None, archived: Path = None) -> None:
        if not self.sections:
            self.section("General", "")
        self.sections[-1][2].append({"kind": kind, "name": name or "", "url": url or "", "body": body or "",
                                     "link": link or "", "local": local, "archived": archived})

    def empty(self) -> bool:
        return not any(has_text(s[1]) or any(has_text(i["body"]) or i["link"] for i in s[2])
                       for s in self.sections)

    def write(self, course_dir: Path, localize) -> tuple:
        """Returns (html, markdown). localize(html, base_dir) rewrites Moodle
        file links to the downloaded copies."""
        e = html.escape

        def rel(p: Path):
            try:
                return "/".join(quote(x) for x in Path(p).relative_to(course_dir).parts)
            except ValueError:
                return Path(p).as_uri()

        doc = [f"<!doctype html><meta charset=utf-8><title>{e(self.title)}</title>{STYLE}",
               f"<h1>{e(self.title)}</h1><p class=muted><a href=\"{e(self.url)}\">Open on Moodle</a> · "
               f"saved {time.strftime('%Y-%m-%d %H:%M')} · <a href=\"index.html\">all files of this course</a></p>"]
        md = [f"# {self.title}", "", f"Moodle: {self.url}", ""]
        nav = []
        body = []
        for n, (name, summary, items) in enumerate(self.sections):
            if not has_text(summary) and not items:
                continue
            nav.append(f"<a href=\"#s{n}\">{e(name)}</a>")
            body.append(f"<section id=s{n}><h2>{e(name)}</h2>")
            md += ["", f"## {name}", ""]
            if has_text(summary):
                local = localize(summary, course_dir)
                body.append(f"<div>{local}</div>")
                md.append(html_to_markdown(local))
            for it in items:
                kind = KIND_NAMES.get(it["kind"], it["kind"] or "")
                head = e(it["name"])
                if it["url"] and it["kind"] != "label":
                    head = f"<a href=\"{e(it['url'])}\">{head}</a>"
                extra = ""
                if it["local"]:
                    extra += f"<a class=local href=\"{rel(it['local'])}\">📁 downloaded copy</a>"
                if it["archived"]:
                    site = Path(it["archived"]).suffix.lower() in (".mhtml", ".html")
                    extra += (f"<a class=local href=\"{rel(it['archived'])}\">"
                              f"{'🗄️ saved copy of the website' if site else '📁 downloaded copy'}</a>")
                body.append("<div class=item>")
                md.append("")
                if it["kind"] != "label" or not has_text(it["body"]):
                    body.append(f"<h3>{head}<span class=kind>{e(kind)}</span>{extra}</h3>")
                    md.append(f"### {it['name']} ({kind})")
                if it["link"]:
                    body.append(f"<p>🔗 <a href=\"{e(it['link'])}\">{e(it['link'])}</a></p>")
                    md.append(f"Link: {it['link']}")
                if has_text(it["body"]):
                    local = localize(it["body"], course_dir)
                    body.append(f"<div>{local}</div>")
                    md.append(html_to_markdown(local))
                md.append("")
                body.append("</div>")
            body.append("</section>")
        doc.append("<nav>" + "".join(nav) + "</nav>")
        doc += body
        return "\n".join(doc), re.sub(r"\n{3,}", "\n\n", "\n".join(md)).strip() + "\n"


def text_hash(*parts: str) -> str:
    h = hashlib.sha1()
    for p in parts:
        h.update((p or "").encode("utf-8", "replace"))
        h.update(b"\0")
    return h.hexdigest()
