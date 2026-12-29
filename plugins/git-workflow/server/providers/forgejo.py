"""Forgejo provider — talks to the Forgejo (Gitea-compatible) REST API v1.

Configuration, like `gh auth login` stores its token: one macOS keychain item
    security add-generic-password -s FORGEJO_TOKEN -a <host> -w
whose account is the instance's host and whose password is a personal access
token (repository and issue read/write, user read). The environment overrides
or replaces it anywhere:
    FORGEJO_URL    e.g. https://git.example.org (also sets the host detected)
    FORGEJO_TOKEN  the token

Field mapping notes:
- `mergeable` maps to CLEAN/DIRTY; Forgejo has no BLOCKED/UNSTABLE composite,
  the branch-protection gate stays with the reviews.
- review states arrive as APPROVED / REQUEST_CHANGES / COMMENT and are
  normalized to the GitHub vocabulary the verdict engine speaks.
- unresolved review threads are not exposed by the API; `unresolved` is
  reported as 0 and `threads` counts review comments.
- `requested_reviewers` is stale: Forgejo leaves a review request standing
  after the review lands. `_pending_req` reads the reviews instead, so `req`
  means what it means everywhere else — who still owes an answer.
"""

import json
import os
import re
import socket
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

from .base import (Provider, REVIEW_STATES, brief_row, checks_state, closes_from_body, diff_patches,
                   decision_from, detail_row, file_row, issue_row, last_comment_of,
                   link_row, login, logins, measure_code, milestone_order,
                   milestone_row, refs_from_body, review_row,
                   verification_result)

STATE_MAP = {"REQUEST_CHANGES": "CHANGES_REQUESTED", "COMMENT": "COMMENTED"}
KEYCHAIN_SERVICE = "FORGEJO_TOKEN"
ACCOUNT = re.compile(r'"acct"<blob>="([^"]+)"')


def _keychain(*args):
    if sys.platform != "darwin":
        return ""
    try:
        out = subprocess.run(("security", "find-generic-password", "-s", KEYCHAIN_SERVICE) + args,
                             capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return out.stdout if out.returncode == 0 else ""


def keychain_host():
    match = ACCOUNT.search(_keychain())
    return match.group(1).lower() if match else ""


def keychain_token(host):
    return _keychain("-a", host, "-w").strip()


def configured_url():
    url = os.environ.get("FORGEJO_URL", "")
    if not url and keychain_host():
        url = "https://%s" % keychain_host()
    return url.rstrip("/")
PAGE = 50
DRAFT_PREFIX = "WIP: "


def _review_state(review):
    if review.get("dismissed"):
        return "DISMISSED"
    state = review.get("state", "")
    return STATE_MAP.get(state, state)


def _pending_req(pr, revs):
    """Who of the requested reviewers still owes an answer.

    GitHub drops a review request the moment that person reviews; Forgejo
    keeps it for ever, so an approved PR would read as waiting on its
    reviewer until the end of time. The reviews list carries the truth: a
    person's LAST record is REQUEST_REVIEW while the ask is open and the
    review itself once answered, and a re-request files a fresh
    REQUEST_REVIEW, so a second round survives this. Somebody requested with
    no record at all stays pending.
    """
    last = {}
    for review in sorted(revs, key=lambda r: r.get("submitted_at") or ""):
        last[login(review.get("user"))] = _review_state(review)
    return [who for who in logins(pr.get("requested_reviewers"))
            if last.get(who, "REQUEST_REVIEW") == "REQUEST_REVIEW"]


class ForgejoProvider(Provider):
    name = "forgejo"

    @classmethod
    def hosts(cls):
        host = (urlparse(configured_url()).hostname or "").lower()
        return [host] if host else []

    def __init__(self, host=None):
        super().__init__(host)
        url = configured_url()
        if host and host not in self.hosts():
            url = "https://%s" % host
        self.base = url.rstrip("/")
        self.token = os.environ.get("FORGEJO_TOKEN", "")
        if not self.token and self.base:
            self.token = keychain_token(urlparse(self.base).hostname or "")
        if not self.base or not self.token:
            raise SystemExit(
                "forgejo provider needs a token: FORGEJO_URL and FORGEJO_TOKEN in the environment, "
                "or a macOS keychain item (security add-generic-password -s FORGEJO_TOKEN -a <host> -w)")

    def _request(self, path, method="GET", params=None, fields=None, accept="application/json"):
        url = "%s/api/v1%s" % (self.base, path)
        if method == "GET" and fields:
            params = dict(params or {}, **fields)
            fields = None
        if params:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
        data = json.dumps(fields).encode() if fields else None
        headers = {"Authorization": "token %s" % self.token, "Accept": accept}
        if data:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.read().decode()
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")[:400]
            raise RuntimeError("forgejo %s %s failed: HTTP %s %s" % (method, path, exc.code, detail))
        except (urllib.error.URLError, socket.timeout, OSError) as exc:
            raise RuntimeError("forgejo %s %s failed: %s" % (method, path, getattr(exc, "reason", exc)))

    def _get(self, path, **params):
        body = self._request(path, params=params)
        try:
            return json.loads(body or "null")
        except json.JSONDecodeError:
            raise RuntimeError("forgejo GET %s returned no JSON: %s" % (path, body[:200]))

    def _get_all(self, path, **params):
        rows, page = [], 1
        while True:
            batch = self._get(path, **dict(params, page=page, limit=PAGE)) or []
            rows.extend(batch)
            if len(batch) < PAGE:
                return rows
            page += 1

    def _get_text(self, path):
        return self._request(path, accept="text/plain")

    def _send(self, method, path, fields):
        body = self._request(path, method=method, fields=fields)
        return json.loads(body) if body.strip() else None

    def whoami(self):
        return self._get("/user")["login"]

    def default_branch(self, repo):
        return self._get("/repos/%s" % repo).get("default_branch") or "main"

    def can_land(self, repo, me, branch):
        return self._get("/repos/%s/branches/%s"
                         % (repo, urllib.parse.quote(branch, safe=""))).get("user_can_merge")

    def queue(self, repo, me):
        pulls = self._get("/repos/%s/pulls" % repo, state="open", limit=50)
        permissions = self._get("/repos/%s" % repo).get("permissions") or {}
        maintainer = bool(permissions.get("admin"))
        with ThreadPoolExecutor(max_workers=6) as pool:
            reviews = list(pool.map(
                lambda pr: self._get("/repos/%s/pulls/%s/reviews" % (repo, pr["number"])), pulls))
        rows = []
        for pr, revs in zip(pulls, reviews):
            row = self._row(repo, pr, revs or [])
            row["maintainer_review"] = (maintainer and row["author"] != me
                                        and not pr.get("requested_reviewers")
                                        and not row["reviews"])
            if self._involves(row, me):
                rows.append(row)
        measure_code(self, repo, rows)
        rows.sort(key=lambda r: r["created"], reverse=True)
        return {"rows": rows, "total": len(rows), "truncated": len(pulls) >= 50}

    def open_numbers(self, repo, me):
        pulls = self._get("/repos/%s/pulls" % repo, state="open", limit=50)
        return [pr["number"] for pr in pulls]

    def _involves(self, row, me):
        return (row["author"] == me or me in row["req"]
                or any(r["who"] == me for r in row["reviews"])
                or row.get("maintainer_review", False))

    def _row(self, repo, pr, revs):
        reviews, spoke = [], []
        for r in revs:
            state = _review_state(r)
            if state in ("APPROVED", "CHANGES_REQUESTED", "COMMENTED"):
                reviews.append(dict(review_row(r, state), verification=verification_result(r.get("body"))))
                if r.get("submitted_at"):
                    spoke.append({"t": r["submitted_at"], "who": reviews[-1]["who"], "ch": state.lower()})
        spoke.sort(key=lambda s: s["t"])
        req = _pending_req(pr, revs)
        return {
            "n": pr["number"],
            "title": pr["title"],
            "created": (pr.get("created_at") or "")[:10],
            "author": (pr.get("user") or {}).get("login"),
            "labels": [label["name"] for label in pr.get("labels") or []],
            "assignees": logins(pr.get("assignees")),
            "draft": bool(pr.get("draft")),
            "size": (None if pr.get("additions") is None and pr.get("deletions") is None
                     else (pr.get("additions") or 0) + (pr.get("deletions") or 0)),
            "base": (pr.get("base") or {}).get("ref"),
            "base_head": (pr.get("base") or {}).get("sha"),
            "head": (pr.get("head") or {}).get("sha"),
            "incomplete": False,
            "merge": self._merge(pr),
            "decision": decision_from(reviews, req),
            "req": req,
            "reviews": reviews,
            "unresolved": 0,
            "threads": sum(r.get("comments_count") or 0 for r in revs),
            "closes": [dict(c, assignees=None) for c in closes_from_body(pr.get("body"))],
            "last": spoke[-1] if spoke else None,
            "url": pr.get("html_url") or "%s/%s/pulls/%s" % (self.base, repo, pr["number"]),
        }

    CITING = ("pull_ref", "comment_ref")

    def _open_prs_on(self, repo, n):
        """Open PRs whose body or comments cite the issue: this repository's
        by number, any other repository's as {repo, n} — an org's small repos
        close each other's issues. Forgejo has no batch form of this: one
        timeline read per issue."""
        prs, elsewhere = set(), []
        for event in self._get_all("/repos/%s/issues/%s/timeline" % (repo, n)):
            ref = event.get("ref_issue") or {}
            if not (event.get("type") in self.CITING and ref.get("pull_request")
                    and ref.get("state") == "open"):
                continue
            where = (ref.get("repository") or {}).get("full_name") or ""
            if where.lower() == repo.lower():
                prs.add(ref["number"])
            elif where and {"repo": where, "n": ref["number"]} not in elsewhere:
                elsewhere.append({"repo": where, "n": ref["number"]})
        return sorted(prs), elsewhere

    def scope_repos(self, owner):
        """The repositories of `owner` with an open issue or PR, from one
        cross-repo search: listing an organization's repositories needs a
        read:organization token, and a repository with nothing open has
        nothing to show."""
        found = []
        for item in self._get_all("/repos/issues/search", owner=owner, state="open"):
            name = (item.get("repository") or {}).get("full_name")
            if name and name not in found:
                found.append(name)
        return sorted(found, key=str.lower)

    def issues(self, repo):
        issues = self._get_all("/repos/%s/issues" % repo, state="open", type="issues")
        with ThreadPoolExecutor(max_workers=6) as pool:
            cited = list(pool.map(lambda i: self._open_prs_on(repo, i["number"]), issues))
        rows = []
        for issue, (prs, elsewhere) in zip(issues, cited):
            rows.append({
                "n": issue["number"],
                "title": issue["title"],
                "created": (issue.get("created_at") or "")[:10],
                "updated": issue.get("updated_at") or "",
                "author": (issue.get("user") or {}).get("login"),
                "labels": [label["name"] for label in issue.get("labels") or []],
                "assignees": [a["login"] for a in issue.get("assignees") or []],
                "comments": issue.get("comments") or 0,
                "url": issue.get("html_url") or "%s/%s/issues/%s" % (self.base, repo, issue["number"]),
                "prs": prs,
                "prs_elsewhere": elsewhere,
                "refs": refs_from_body(issue.get("body")),
            })
        rows.sort(key=lambda r: r["created"], reverse=True)
        return {"rows": rows, "total": len(rows), "truncated": False}

    MERGED_PAGES = 2         # the 100 most recently updated closed PRs

    def pull_links(self, repo):
        def closed(page):
            return self._get("/repos/%s/pulls" % repo, state="closed",
                             sort="recentupdate", page=page, limit=PAGE) or []

        # each closed page costs seconds on a large repository: read together
        with ThreadPoolExecutor(max_workers=1 + self.MERGED_PAGES) as pool:
            opened = pool.submit(self._get_all, "/repos/%s/pulls" % repo, state="open")
            pages = list(pool.map(closed, range(1, self.MERGED_PAGES + 1)))
            return {"open": [link_row(pr) for pr in opened.result()],
                    "merged": [link_row(pr) for page in pages for pr in page
                               if pr.get("merged")]}

    # ---- per-item reads (gw) -------------------------------------------
    #
    # Forgejo's REST v1 mirrors GitHub's on pulls and issues: same endpoint
    # names, same field names for what matters here. What it lacks is the
    # linked-issue list, resolved at merge time from the body's keywords —
    # so `closes` is read from the body and says so.

    def api(self, endpoint, method="GET", fields=None):
        body = self._request("/" + endpoint.lstrip("/"), method=method, fields=fields)
        return json.loads(body) if body.strip() else None

    @staticmethod
    def _merge(pr):
        """`mergeable` is false on every WIP pull request, conflicts or not,
        so a draft's merge state is unknown until it leaves draft."""
        if pr.get("merged"):
            return "MERGED"
        mergeable = pr.get("mergeable")
        if mergeable:
            return "CLEAN"
        return "DIRTY" if mergeable is False and not pr.get("draft") else "UNKNOWN"

    def pulls(self, repo, state="open"):
        pulls = self._get_all("/repos/%s/pulls" % repo, state=state, sort="recentupdate")
        pulls.sort(key=lambda pr: pr.get("created_at") or "", reverse=True)
        return [brief_row(pr) for pr in pulls]

    def _reviews(self, revs):
        states = [(r, _review_state(r)) for r in revs]
        out = [review_row(r, state) for r, state in states if state in REVIEW_STATES]
        out.sort(key=lambda r: r["on"])
        return out

    def pr_reviews(self, repo, n):
        return self._reviews(self._get_all("/repos/%s/pulls/%s/reviews" % (repo, n)))

    def pr_detail(self, repo, n):
        pr = self._get("/repos/%s/pulls/%s" % (repo, n))
        revs = self._get_all("/repos/%s/pulls/%s/reviews" % (repo, n))
        row = detail_row(pr, self._reviews(revs), self._merge(pr),
                         closes_from_body(pr.get("body")))
        row["req"] = _pending_req(pr, revs)
        return row

    def pr_diff(self, repo, n):
        return self._get_text("/repos/%s/pulls/%s.diff" % (repo, n))

    def pr_files(self, repo, n, patch=False):
        rows = [file_row(f, patch) for f in self._get_all("/repos/%s/pulls/%s/files" % (repo, n))]
        if patch:
            patches = diff_patches(self.pr_diff(repo, n))
            for row in rows:
                row["patch"] = patches.get(row["path"])
        return rows

    def pr_snapshot(self, repo, n):
        """Several reads where GitHub takes one: the review comments hang off
        each review, and come back as threads by the line they sit on."""
        with ThreadPoolExecutor(max_workers=4) as pool:
            pull = pool.submit(self._get, "/repos/%s/pulls/%s" % (repo, n))
            reviews = pool.submit(self._get_all, "/repos/%s/pulls/%s/reviews" % (repo, n))
            comments = pool.submit(self._get, "/repos/%s/issues/%s/comments" % (repo, n))
            pr, revs, comments = pull.result(), reviews.result(), comments.result() or []
            inline = list(pool.map(
                lambda r: self._get("/repos/%s/pulls/%s/reviews/%s/comments" % (repo, n, r["id"])) or [],
                [r for r in revs if r.get("comments_count")]))
            closes = closes_from_body(pr.get("body"))
            issues = list(pool.map(
                lambda c: self.issue_detail(c.get("repo") or repo, c["issue"]), closes))
            checks = pool.submit(self.checks, repo, pr["head"]["sha"]).result()

        def said(item, t="created_at"):
            return {"who": login(item.get("user")), "t": item.get(t),
                    "body": item.get("body") or "", "url": item.get("html_url")}

        threads = {}
        for c in sorted((c for page in inline for c in page), key=lambda c: c.get("created_at") or ""):
            line = c.get("position") or c.get("original_position")
            thread = threads.setdefault((c.get("path"), line), {
                "resolved": None, "path": c.get("path"), "line": line, "comments": []})
            if "resolver" in c:
                thread["resolved"] = bool(thread["resolved"] or c["resolver"])
            thread["comments"].append(dict(said(c), id=c.get("id")))
        detail = detail_row(pr, self._reviews(revs), self._merge(pr), closes)
        keep = ("n", "title", "body", "state", "draft", "author", "assignees", "labels",
                "base", "head", "merge", "decision", "url")
        return dict({key: detail[key] for key in keep}, **{
            "created": pr.get("created_at"), "updated": pr.get("updated_at"),
            "req": _pending_req(pr, revs),
            "reviews": [dict(said(r, "submitted_at"), state=state, commit=r.get("commit_id"))
                        for r, state in ((r, _review_state(r)) for r in revs)
                        if state in REVIEW_STATES],
            "comments": [said(c) for c in comments],
            "threads": list(threads.values()),
            "closes": [{"issue": i["n"], "title": i["title"], "body": i["body"],
                        "author": i["author"], "assignees": i["assignees"], "url": i["url"]}
                       for i in issues],
            "checks": {"state": checks["state"], "items": [
                {"name": name, "status": state, "conclusion": None, "url": None}
                for state, key in (("failure", "failing"), ("pending", "pending"))
                for name in checks[key]]},
            "incomplete": [],
        })

    def pr_requests(self, repo, n):
        return [{"who": login(e.get("assignee")), "t": e.get("created_at"), "by": login(e.get("user"))}
                for e in self._get_all("/repos/%s/issues/%s/timeline" % (repo, n))
                if e.get("type") == "review_request" and not e.get("removed_assignee")]

    def file_at(self, repo, path, ref):
        return self._get_text("/repos/%s/raw/%s?ref=%s"
                              % (repo, urllib.parse.quote(path), urllib.parse.quote(ref, safe="")))

    def checks(self, repo, ref):
        """The latest status of each context. A `warning` did not fail."""
        found = self._get("/repos/%s/commits/%s/status" % (repo, urllib.parse.quote(ref, safe=""))) or {}
        return checks_state([(row["context"], {"success": "success", "warning": "success",
                                               "skipped": "success", "pending": "pending"}
                              .get(row["status"], "failure")) for row in found.get("statuses") or []])

    def issue_detail(self, repo, n):
        return issue_row(self._get("/repos/%s/issues/%s" % (repo, n)),
                         self._get("/repos/%s/issues/%s/comments" % (repo, n)) or [])

    # ---- writes (gw) ---------------------------------------------------
    #
    # Forgejo takes labels by id, marks a draft with a title prefix instead
    # of a flag, and replaces the assignee list on PATCH instead of adding.

    def issue_create(self, repo, title, body):
        issue = self._send("POST", "/repos/%s/issues" % repo, {"title": title, "body": body})
        return {"n": issue["number"], "url": issue["html_url"]}

    def pr_create(self, repo, title, body, head, base, draft=False):
        if draft and not title.startswith(DRAFT_PREFIX):
            title = DRAFT_PREFIX + title
        pr = self._send("POST", "/repos/%s/pulls" % repo,
                        {"title": title, "body": body, "head": head, "base": base})
        return {"n": pr["number"], "url": pr["html_url"]}

    def add_assignees(self, repo, n, who, pull=False):
        kind = "pulls" if pull else "issues"
        current = logins(self._get("/repos/%s/%s/%s" % (repo, kind, n)).get("assignees"))
        self._send("PATCH", "/repos/%s/%s/%s" % (repo, kind, n),
                   {"assignees": current + [w for w in who if w not in current]})

    def _labels(self, repo):
        """The repository's labels and, where they can be read, its
        organization's: an issue carries either. A user-owned repository has
        no organization (404), and a token without read:organization is not
        shown them (403): neither is an error."""
        found = self._get_all("/repos/%s/labels" % repo)
        try:
            found += self._get_all("/orgs/%s/labels" % repo.split("/", 1)[0])
        except RuntimeError as exc:
            if not any("HTTP %s" % code in str(exc) for code in (403, 404)):
                raise
        return found

    def labels(self, repo):
        return [{"name": label["name"], "description": label.get("description") or ""}
                for label in self._labels(repo)]

    def _label_ids(self, repo, names):
        ids = {label["name"]: label["id"] for label in self._labels(repo)}
        missing = [name for name in names if name not in ids]
        if missing:
            raise RuntimeError("labels not defined in %s: %s" % (repo, ", ".join(missing)))
        return [ids[name] for name in names]

    def add_labels(self, repo, n, names):
        self._send("POST", "/repos/%s/issues/%s/labels" % (repo, n),
                   {"labels": self._label_ids(repo, names)})

    def remove_label(self, repo, n, name):
        ids = {label["name"]: label["id"]
               for label in self._get("/repos/%s/issues/%s/labels" % (repo, n)) or []}
        if name in ids:
            self._send("DELETE", "/repos/%s/issues/%s/labels/%s"
                       % (repo, n, ids[name]), None)

    def milestones(self, repo, state="open"):
        return milestone_order(milestone_row(m, "id") for m in
                               self._get_all("/repos/%s/milestones" % repo, state=state))

    def milestone_items(self, repo, milestone):
        def items(kind):
            return [{"n": i["number"], "title": i["title"]} for i in
                    self._get_all("/repos/%s/issues" % repo, state="open", type=kind,
                                  milestones=milestone["title"])]
        return {"issues": items("issues"), "pulls": items("pulls")}

    def milestone_create(self, repo, title, description):
        return milestone_row(self._send("POST", "/repos/%s/milestones" % repo,
                                        {"title": title, "description": description}), "id")

    def milestone_update(self, repo, milestone_id, title=None, state=None):
        fields = {key: value for key, value in (("title", title), ("state", state)) if value}
        return milestone_row(self._send("PATCH", "/repos/%s/milestones/%s" % (repo, milestone_id),
                                        fields), "id")

    def set_milestone(self, repo, n, milestone_id):
        self._send("PATCH", "/repos/%s/issues/%s" % (repo, n), {"milestone": milestone_id or 0})

    def add_reviewers(self, repo, n, who):
        self._send("POST", "/repos/%s/pulls/%s/requested_reviewers" % (repo, n), {"reviewers": list(who)})

    def remove_reviewers(self, repo, n, who):
        self._send("DELETE", "/repos/%s/pulls/%s/requested_reviewers" % (repo, n), {"reviewers": list(who)})

    def merge(self, repo, n, method="merge", delete_branch=False):
        self._send("POST", "/repos/%s/pulls/%s/merge" % (repo, n),
                   {"Do": method, "delete_branch_after_merge": bool(delete_branch)})
        return self.pr_detail(repo, n)

    def comment(self, repo, n, body):
        made = self._send("POST", "/repos/%s/issues/%s/comments" % (repo, n), {"body": body})
        return {"url": made["html_url"]}

    def comment_edit_last(self, repo, n, body):
        last = last_comment_of(self._get("/repos/%s/issues/%s/comments" % (repo, n)), self.whoami())
        made = self._send("PATCH", "/repos/%s/issues/comments/%s" % (repo, last), {"body": body})
        return {"url": made["html_url"]}

    def issue_close(self, repo, n, body):
        made = self.comment(repo, n, body)
        self._send("PATCH", "/repos/%s/issues/%s" % (repo, n), {"state": "closed"})
        return made

    def pr_close(self, repo, n, body):
        made = self.comment(repo, n, body)
        self._send("PATCH", "/repos/%s/pulls/%s" % (repo, n), {"state": "closed"})
        return made

    def review(self, repo, n, event, body, commit):
        made = self._send("POST", "/repos/%s/pulls/%s/reviews" % (repo, n), {
            "event": {"approve": "APPROVED", "changes": "REQUEST_CHANGES"}[event],
            "commit_id": commit, "body": body or ""})
        return {"url": (made or {}).get("html_url")}

    def label_ensure(self, repo, name, color, description):
        if name not in {label["name"] for label in self._get_all("/repos/%s/labels" % repo)}:
            self._send("POST", "/repos/%s/labels" % repo,
                       {"name": name, "color": "#" + color.lstrip("#"), "description": description})

    def collaborators(self, repo):
        """`/collaborators` lists explicit collaborators only, not the members
        of the owning organization; `/reviewers` is who can be asked."""
        return logins(self._get("/repos/%s/reviewers" % repo))
