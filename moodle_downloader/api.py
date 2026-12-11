"""Minimal Moodle web-service (REST) client."""
import re

import requests

from .config import SITE


def strip_token(url: str) -> str:
    return re.sub(r"[?&]token=[^&]*", "", url)


class MoodleError(Exception):
    pass


class InvalidToken(MoodleError):
    pass


def _flatten(prefix, value, out):
    if isinstance(value, dict):
        for k, v in value.items():
            _flatten(f"{prefix}[{k}]" if prefix else k, v, out)
    elif isinstance(value, (list, tuple)):
        for i, v in enumerate(value):
            _flatten(f"{prefix}[{i}]", v, out)
    elif isinstance(value, bool):
        out[prefix] = int(value)
    else:
        out[prefix] = value


class MoodleClient:
    def __init__(self, token: str, site: str = SITE, key: str = "epfl"):
        self.token = token
        self.site = site.rstrip("/")
        self.key = key  # "epfl" or "unil"
        self.pluginfile_re = re.compile(re.escape(self.site) + r"/(?:webservice/)?pluginfile\.php/[^\s\"'<>]+")
        self.session = requests.Session()
        self.session.headers["User-Agent"] = "EPFL-Moodle-Downloader/1.0"

    def call(self, function: str, **params):
        data = {"wstoken": self.token, "wsfunction": function, "moodlewsrestformat": "json"}
        _flatten("", params, data)
        r = self.session.post(f"{self.site}/webservice/rest/server.php", data=data, timeout=60)
        r.raise_for_status()
        result = r.json()
        if isinstance(result, dict) and result.get("exception"):
            if result.get("errorcode") in ("invalidtoken", "accessexception"):
                raise InvalidToken(result.get("message", "invalid token"))
            raise MoodleError(f"{function}: {result.get('message')}")
        return result

    def site_info(self):
        return self.call("core_webservice_get_site_info")

    def courses(self, userid: int):
        return self.call("core_enrol_get_users_courses", userid=userid)

    def course_contents(self, courseid: int):
        return self.call("core_course_get_contents", courseid=courseid)

    def assignments(self, courseid: int) -> dict:
        """cmid -> assignment, for intro attachments that course contents omit."""
        try:
            data = self.call("mod_assign_get_assignments", courseids=[courseid])
        except MoodleError:
            return {}
        out = {}
        for c in data.get("courses", []):
            for a in c.get("assignments", []):
                out[a.get("cmid")] = a
        return out

    def file_url(self, url: str) -> str:
        """Turn any Moodle file link into one this token can download."""
        if "/webservice/pluginfile.php" not in url and "/pluginfile.php" in url:
            url = url.replace("/pluginfile.php", "/webservice/pluginfile.php", 1)
        if "token=" not in url:
            url += ("&" if "?" in url else "?") + f"token={self.token}"
        return url

    def web_url(self, url: str) -> str:
        """A Moodle file link for the browser (no token, normal login)."""
        return strip_token(url).replace("/webservice/pluginfile.php", "/pluginfile.php", 1)

    def pages(self, courseid: int) -> dict:
        """cmid -> page (with its HTML content) for every Page in a course."""
        try:
            data = self.call("mod_page_get_pages_by_courses", courseids=[courseid])
        except MoodleError:
            return {}
        return {p.get("coursemodule"): p for p in data.get("pages", [])}

    def submission_status(self, assignid: int) -> dict:
        return self.call("mod_assign_get_submission_status", assignid=assignid)

    def forums(self, courseid: int) -> list:
        return self.call("mod_forum_get_forums_by_courses", courseids=[courseid])

    def discussions(self, forumid: int) -> list:
        """All discussions of a forum, newest first."""
        out, page = [], 0
        while page < 20:
            try:
                data = self.call("mod_forum_get_forum_discussions", forumid=forumid,
                                 page=page, perpage=100)
            except MoodleError:
                data = self.call("mod_forum_get_forum_discussions_paginated", forumid=forumid,
                                 page=page, perpage=100)
            batch = data.get("discussions", [])
            out += batch
            if len(batch) < 100:
                break
            page += 1
        return out

    def posts(self, discussionid: int) -> list:
        """Posts of a discussion as dicts: subject, message, author, time, attachments."""
        try:
            data = self.call("mod_forum_get_discussion_posts", discussionid=discussionid)
            return [{"subject": p.get("subject"), "message": p.get("message"),
                     "author": (p.get("author") or {}).get("fullname", ""),
                     "time": p.get("timecreated"), "parent": p.get("parentid"),
                     "attachments": p.get("attachments") or []} for p in data.get("posts", [])]
        except MoodleError:
            data = self.call("mod_forum_get_forum_discussion_posts", discussionid=discussionid)
            return [{"subject": p.get("subject"), "message": p.get("message"),
                     "author": p.get("userfullname", ""), "time": p.get("created"),
                     "parent": p.get("parent"), "attachments": p.get("attachments") or []}
                    for p in data.get("posts", [])]
