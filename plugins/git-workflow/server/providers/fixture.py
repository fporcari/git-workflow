"""Fixture provider — replays a recorded payload, zero network.

Exists for the test environment: the desk's UI and its HTTP layer can be
exercised, benchmarked and regression-tested at full speed without touching
GitHub. Capture a fresh payload with `python3 tests/capture.py owner/repo`.

    python3 prdesk.py --provider fixture --repo genropy/genropy
"""

import json
import os
import time
from pathlib import Path

from .base import Provider, checks_state, closes_from_body, measure_code, milestone_order

FIXTURE_DIR = Path(__file__).resolve().parents[1] / "tests" / "fixtures"


class FixtureProvider(Provider):
    name = "fixture"

    def __init__(self, host=None):
        super().__init__(host)
        path = os.environ.get("DESK_FIXTURE")
        self.path = Path(path) if path else (FIXTURE_DIR / "genropy.json")
        self.data = json.loads(self.path.read_text())
        # DESK_FIXTURE_LATENCY fakes the provider's real cost, so a benchmark
        # can measure the caching layer without waiting on GitHub.
        self.latency = float(os.environ.get("DESK_FIXTURE_LATENCY") or 0)

    def _sleep(self):
        if self.latency:
            time.sleep(self.latency)

    def whoami(self):
        return self.data.get("me", "fixture-user")

    def _d(self, repo):
        """One repository's payload: a multi-repo fixture keeps them under
        `repos`, keyed by owner/repo; a single-repo one is the payload."""
        if "repos" not in self.data:
            return self.data
        try:
            return self.data["repos"][repo]
        except KeyError:
            raise RuntimeError("fixture has no repository %s" % repo)

    def scope_repos(self, owner):
        repos = self.data.get("repos") or {self.data.get("repo"): None}
        return sorted(r for r in repos if r and r.split("/")[0].lower() == owner.lower())

    def queue(self, repo, me):
        self._sleep()
        rows = []
        for source in self._d(repo)["rows"]:
            row = dict(source, merge=None)
            row.setdefault("assignees", [row["author"]])
            row.setdefault("labels", [])
            row.setdefault("base_head", None)
            row.setdefault("head", None)
            row.setdefault("incomplete", False)
            rows.append(row)
        measure_code(self, repo, rows)
        return {"rows": rows, "total": self._d(repo).get("queue_total", len(rows)),
                "truncated": bool(self._d(repo).get("queue_truncated"))}

    def open_numbers(self, repo, me):
        self._sleep()
        return [row["n"] for row in self._d(repo)["rows"]
                if row.get("state", "OPEN") == "OPEN"]

    def mergestates(self, repo, me):
        self._sleep()
        return {str(row["n"]): row.get("merge") or "UNKNOWN"
                for row in self._d(repo)["rows"] if row.get("author") == self.whoami()}

    def analysis_probe(self, repo, n):
        row = next((row for row in self._d(repo)["rows"] if row["n"] == n), None)
        if not row:
            return None
        return {
            "fresh": True, "head": row.get("head"),
            "base_head": row.get("base_head"), "merge": row.get("merge"),
            "decision": row.get("decision"), "requests": row.get("req") or [],
            "reviews": row.get("reviews") or [],
            "threads": row.get("threads", 0),
            "unresolved": row.get("unresolved", 0),
            "incomplete": row.get("incomplete", False),
            "checks": {"state": row.get("checks_state"), "items": []},
        }

    def issues(self, repo):
        self._sleep()
        rows = [dict(row) for row in self._d(repo)["issues"]]
        return {"rows": rows, "total": self._d(repo).get("issues_total", len(rows)),
                "truncated": bool(self._d(repo).get("issues_truncated"))}

    def default_branch(self, repo):
        return self._d(repo).get("default_branch") or "main"

    def gates(self, repo, me, bases):
        self._sleep()
        recorded = self._d(repo).get("gates") or {}
        return {b: recorded[b] for b in bases if b in recorded}

    def remote_branches(self, cwd, repo=None):
        return self._d(repo).get("branches") or []

    def issue_relations(self, repo, me):
        self._sleep()
        return self._d(repo).get("issue_relations") or {
            "commented": [], "assigned": [], "complete": True}

    def pull_links(self, repo):
        self._sleep()
        return self._d(repo).get("pull_links") or {"open": [], "merged": []}

    # ---- per-item reads (gw): recorded under pr_details / issue_details /
    # diffs / api, keyed by number or endpoint; a PR without a recorded
    # detail is synthesized from its queue row so every fixture serves gw.

    def pulls(self, repo, state="open"):
        rows = [row for row in self.data["rows"]
                if state == "all" or row.get("state", "OPEN") == state.upper()]
        return [{"n": r["n"], "title": r["title"], "author": r["author"],
                 "draft": r.get("draft", False), "base": r.get("base"), "head": r.get("head_ref"),
                 "created": r["created"], "updated": r.get("updated"),
                 "labels": r.get("labels") or [], "assignees": r.get("assignees") or [r["author"]],
                 "req": r.get("req") or [], "url": r.get("url")} for r in rows]

    def pr_detail(self, repo, n):
        recorded = (self.data.get("pr_details") or {}).get(str(n))
        if recorded:
            return recorded
        row = next((row for row in self.data["rows"] if row["n"] == n), None)
        if not row:
            raise RuntimeError("fixture has no PR %s" % n)
        reviews = row.get("reviews") or []
        return {"n": n, "title": row["title"], "body": row.get("summary") or "",
                "state": row.get("state") or "open",
                "draft": row.get("draft", False), "author": row["author"],
                "assignees": row.get("assignees") or [row["author"]],
                "labels": row.get("labels") or [], "created": row["created"], "updated": None,
                "base": {"ref": row.get("base"), "sha": row.get("base_head")},
                "head": {"ref": row.get("head_ref"), "sha": row.get("head")},
                "merge": row.get("merge") or "UNKNOWN",
                "decision": row.get("decision"), "req": row.get("req") or [],
                "reviews": reviews,
                "closes": [{"issue": c["issue"], "source": "provider"} for c in row.get("closes") or []],
                "comments": row.get("threads", 0), "url": row.get("url")}

    def pr_reviews(self, repo, n):
        return self.pr_detail(repo, n)["reviews"]

    def checks(self, repo, ref):
        return (self.data.get("checks") or {}).get(ref) or checks_state([])

    def pr_files(self, repo, n, patch=False):
        row = next((r for r in self._d(repo)["rows"] if r["n"] == n), {})
        if "files" not in row:
            raise RuntimeError("fixture has no files for PR %s" % n)
        return row["files"]

    def _recorded(self, key, name):
        found = self.data.get(key) or {}
        if str(name) not in found:
            raise RuntimeError("fixture has no %s for %s" % (key, name))
        return found[str(name)]

    def pr_snapshot(self, repo, n):
        return self._recorded("snapshots", n)

    def pr_requests(self, repo, n):
        return self._recorded("requests", n)

    def reviewed_by(self, repo, who, limit=60):
        return self._recorded("reviewed_by", who)[:limit]

    def compare(self, repo, base, head):
        return self._recorded("compares", "%s...%s" % (base, head))

    def file_at(self, repo, path, ref):
        name = "%s:%s" % (ref, path)
        if name not in (self.data.get("files_at") or {}):
            raise RuntimeError("fixture has no file %s (HTTP 404)" % name)
        return self.data["files_at"][name]

    def pr_diff(self, repo, n):
        diffs = self.data.get("diffs") or {}
        if str(n) not in diffs:
            raise RuntimeError("fixture has no diff for PR %s" % n)
        return diffs[str(n)]

    def issue_detail(self, repo, n):
        recorded = (self.data.get("issue_details") or {}).get(str(n))
        if recorded:
            return recorded
        row = next((row for row in self.data["issues"] if row["n"] == n), None)
        if not row:
            raise RuntimeError("fixture has no issue %s" % n)
        return {"n": n, "title": row["title"], "body": "", "state": row.get("state") or "open",
                "author": row["author"], "assignees": row.get("assignees") or [],
                "labels": row.get("labels") or [], "created": row["created"],
                "updated": row.get("updated"), "url": row.get("url"),
                "milestone": row.get("milestone"), "comments": []}

    # ---- writes (gw): applied to the in-memory payload, so a verb that
    # creates and then reads back sees what it made; nothing is persisted.

    def _next(self, key):
        return max([row["n"] for row in self.data.get(key) or []] + [0]) + 1

    def _url(self, kind, n):
        return "%s/%s/%s" % (self.data["rows"][0]["url"].rsplit("/", 2)[0], kind, n)

    def _item(self, n):
        for row in (self.data.get("rows") or []) + (self.data.get("issues") or []):
            if row["n"] == n:
                return row
        raise RuntimeError("fixture has no item %s" % n)

    def issue_create(self, repo, title, body):
        n = self._next("issues")
        self.data.setdefault("issues", []).append({
            "n": n, "title": title, "author": self.data["me"], "created": "2026-09-09",
            "updated": "2026-09-09", "labels": [], "assignees": [], "comments": 0,
            "url": self._url("issues", n)})
        self.data.setdefault("issue_details", {})[str(n)] = dict(
            self.data["issues"][-1], body=body, state="open", comments=[])
        return {"n": n, "url": self._url("issues", n)}

    def pr_create(self, repo, title, body, head, base, draft=False):
        n = self._next("rows")
        self.data["rows"].append({
            "n": n, "title": title, "author": self.data["me"], "created": "2026-09-09",
            "draft": draft, "base": base, "head_ref": head, "summary": body,
            "labels": [], "assignees": [], "req": [], "reviews": [], "threads": 0,
            "closes": [{"issue": c["issue"]} for c in closes_from_body(body)
                       if not c.get("repo")
                       and any(i["n"] == c["issue"] for i in self.data.get("issues") or [])],
            "url": self._url("pull", n)})
        return {"n": n, "url": self._url("pull", n)}

    def add_assignees(self, repo, n, who, pull=False):
        item = self._item(n)
        item["assignees"] = item.get("assignees", []) + [w for w in who if w not in item.get("assignees", [])]

    def add_labels(self, repo, n, names):
        item = self._item(n)
        item["labels"] = item.get("labels", []) + [x for x in names if x not in item.get("labels", [])]

    def remove_label(self, repo, n, name):
        item = self._item(n)
        item["labels"] = [x for x in item.get("labels") or [] if x != name]

    def labels(self, repo):
        return [label if isinstance(label, dict) else {"name": label, "description": ""}
                for label in self.data.get("labels") or []]

    def milestones(self, repo, state="open"):
        return milestone_order(dict(m) for m in self.data.get("milestones") or []
                               if state == "all" or m["state"] == state)

    def milestone_items(self, repo, milestone):
        def items(key):
            return [{"n": row["n"], "title": row["title"]} for row in self.data.get(key) or []
                    if row.get("milestone") == milestone["title"]
                    and (row.get("state") or "open").lower() == "open"]
        return {"issues": items("issues"), "pulls": items("rows")}

    def milestone_create(self, repo, title, description):
        made = {"id": self._next_milestone(), "title": title, "description": description,
                "state": "open", "open": 0, "closed": 0, "due": None}
        self.data.setdefault("milestones", []).append(made)
        return dict(made)

    def _next_milestone(self):
        return max([m["id"] for m in self.data.get("milestones") or []] + [0]) + 1

    def milestone_update(self, repo, milestone_id, title=None, state=None):
        row = next(m for m in self.data["milestones"] if m["id"] == milestone_id)
        for item in (self.data.get("rows") or []) + (self.data.get("issues") or []):
            if title and item.get("milestone") == row["title"]:
                item["milestone"] = title
        row.update({key: value for key, value in (("title", title), ("state", state)) if value})
        return dict(row)

    def set_milestone(self, repo, n, milestone_id):
        titles = {m["id"]: m["title"] for m in self.data.get("milestones") or []}
        self._item(n)["milestone"] = titles[milestone_id] if milestone_id else None

    def add_reviewers(self, repo, n, who):
        item = self._item(n)
        item["req"] = item.get("req", []) + [w for w in who if w not in item.get("req", [])]

    def remove_reviewers(self, repo, n, who):
        item = self._item(n)
        item["req"] = [w for w in item.get("req") or [] if w not in who]

    def merge(self, repo, n, method="merge", delete_branch=False):
        item = self._item(n)
        item["state"], item["merge"] = "merged", "MERGED"
        self.data.setdefault("merges", []).append(
            {"n": n, "method": method, "delete_branch": delete_branch})
        detail = self.pr_detail(repo, n)
        for closed in detail["closes"]:
            self._close(closed["issue"])
        return detail

    def _close(self, n):
        recorded = (self.data.get("issue_details") or {}).get(str(n))
        if recorded:
            recorded["state"] = "closed"
        for issue in self.data.get("issues") or []:
            if issue["n"] == n:
                issue["state"] = "closed"

    def issue_close(self, repo, n, body):
        self._close(n)
        self.data.setdefault("closed_issues", []).append({"n": n, "body": body})
        return {"url": "%s#close" % self._item(n).get("url")}

    def pr_close(self, repo, n, body):
        self._item(n)["state"] = "closed"
        self.data.setdefault("closed_prs", []).append({"n": n, "body": body})
        return {"url": "%s#close" % self._item(n).get("url")}

    def review(self, repo, n, event, body, commit):
        self.data.setdefault("posted_reviews", []).append(
            {"n": n, "event": event, "body": body, "commit": commit})
        return {"url": "%s#review" % self._item(n).get("url")}

    def comment(self, repo, n, body):
        self._item(n)
        made = self.data.setdefault("comments", [])
        made.append({"n": n, "who": self.data["me"], "body": body})
        return {"url": "%s#comment-%s" % (self._url("issues", n), len(made))}

    def comment_edit_last(self, repo, n, body):
        made = [c for c in self.data.get("comments") or []
                if c["n"] == n and c["who"] == self.data["me"]]
        if not made:
            raise RuntimeError("%s has no comment there to edit" % self.data["me"])
        made[-1]["body"] = body
        return {"url": "%s#comment" % self._url("issues", n)}

    def thread_reply(self, repo, n, comment_id, body):
        self.data.setdefault("replies", []).append({"n": n, "to": comment_id, "body": body})
        return {"url": "%s#reply" % self._item(n).get("url")}

    def label_ensure(self, repo, name, color, description):
        labels = self.data.setdefault("labels", [])
        if name not in labels:
            labels.append(name)

    def collaborators(self, repo):
        return self.data.get("collaborators") or [self.data["me"]]

    def api(self, endpoint, method="GET", fields=None):
        recorded = self.data.get("api") or {}
        key = "%s %s" % (method, endpoint.lstrip("/"))
        if key not in recorded:
            raise RuntimeError("fixture has no recorded call %r" % key)
        return recorded[key]
