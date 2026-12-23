"""GitHub provider — shells out to the authenticated `gh` CLI.

Two measured facts shape this file (reproduce them with tests/bench.py):

1. The search itself is cheap (`issueCount` alone answers in 0.7s). What
   costs is resolving the NODES — the nested reviews/threads/closes
   connections, per PR. So the way to be fast is to resolve each PR once.
   `involves:<me>` is a superset of author, assignee, commenter, mentions,
   review-requested and reviewed-by (verified: the union of all six is
   exactly the involves set), so ONE search replaces the four the desk used
   to run, and no PR is resolved twice.

2. `mergeStateStatus` is the single expensive field: GitHub computes a test
   merge per PR, and asking for it costs more than the whole rest of the
   query (5.4s for 35 PRs vs 4.3s for 51 PRs without it). Widening the
   parallelism does not help — eight concurrent searches on one token
   measure SLOWER than four (7.8s vs 4.9s), and aliases inside one document
   resolve serially (7.8s).

Hence the two-phase read: `queue()` returns the rows without merge state,
and `mergestates()` fills it in a second call the desk runs behind the
browser. The verdict engine only reads `merge` for the user's own PRs, so
that is the only search phase two needs.
"""

import json
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote

import gate as gatelib

from .base import (Provider, REVIEW_STATES, brief_row, checks_state, detail_row, file_row,
                   issue_row, last_comment_of, link_row, login, logins,
                   measure_code, milestone_order, milestone_row, review_row,
                   verification_result)

GQL = Path(__file__).resolve().parents[1] / "gql"


def _gh(*args, timeout=90, stdin=None):
    try:
        out = subprocess.run(("gh",) + args, capture_output=True, text=True, timeout=timeout,
                             input=stdin)
    except subprocess.TimeoutExpired:
        raise RuntimeError("gh %s timed out after %ss" % (args[0], timeout))
    except FileNotFoundError:
        raise RuntimeError("gh is not installed or not in PATH")
    if out.returncode:
        raise RuntimeError("gh %s failed: %s" % (args[0], out.stderr.strip()[:400]))
    return out.stdout


SUMMARY_CHARS = 420
# a login after @, not the domain half of an e-mail address
MENTION = re.compile(r"(?<![\w@])@([A-Za-z0-9][A-Za-z0-9-]{0,38})")


def _size(additions, deletions):
    return None if additions is None and deletions is None else (additions or 0) + (deletions or 0)


def _mentions(text):
    return sorted(set(MENTION.findall(text or "")))


def _last_comment(issue):
    """The latest comment on a closed-by issue, in the `last` shape."""
    nodes = (issue.get("comments") or {}).get("nodes") or []
    if not nodes or not (nodes[-1].get("author") or {}).get("login"):
        return None
    c = nodes[-1]
    return {"t": c["createdAt"], "who": c["author"]["login"], "ch": "comment",
            "mentions": _mentions(c.get("bodyText"))}


def _summary(body):
    """The opening of the PR's own description, trimmed.

    This is the cheap answer to "what is this PR FOR": the author already
    wrote it. Asking a model to paraphrase 52 titles was the expensive way to
    learn something the payload could carry — `bodyText` costs nothing
    measurable on the search (within run-to-run noise), and trimming it here
    keeps the 211 KB of full descriptions off the wire.
    """
    text = " ".join((body or "").split())
    if not text:
        return None
    if len(text) <= SUMMARY_CHARS:
        return text
    cut = text[:SUMMARY_CHARS]
    stop = max(cut.rfind(". "), cut.rfind("; "))
    return (cut[:stop + 1] if stop > SUMMARY_CHARS // 2 else cut.rstrip()) + " …"


def _graphql(doc, timeout=90, **variables):
    args = ["api", "graphql", "-F", "query=@%s" % (GQL / doc)]
    for key, value in variables.items():
        args += ["-F" if isinstance(value, int) else "-f",
                 "%s=%s" % (key, value)]
    return json.loads(_gh(*args, timeout=timeout))["data"]


def _open_prs_on(issue, repo):
    """Open PRs of this repository that close the issue or merely cite it."""
    linked = {pr["number"] for pr in issue["closedByPullRequestsReferences"]["nodes"]
              if pr.get("state", "OPEN") == "OPEN"}
    for event in issue["timelineItems"]["nodes"]:
        source = (event or {}).get("source") or {}
        if (source.get("state") == "OPEN"
                and ((source.get("repository") or {}).get("nameWithOwner") or "").lower()
                == repo.lower()):
            linked.add(source["number"])
    return sorted(linked)


def _merged_prs_on(issue):
    """Merged PRs that close the issue: GitHub lists them with the open ones."""
    return [{"n": pr["number"], "base": pr.get("baseRefName")}
            for pr in issue["closedByPullRequestsReferences"]["nodes"]
            if pr.get("state") == "MERGED"]


class GitHubProvider(Provider):
    name = "github"

    @classmethod
    def hosts(cls):
        return ["github.com"]

    def whoami(self):
        return _gh("api", "user", "--jq", ".login").strip()

    def queue(self, repo, me):
        q = "repo:%s is:open is:pr involves:%s" % (repo, me)
        search = _graphql("pr_core.graphql", q=q)["search"]
        nodes = [node for node in search["nodes"]
                 if node and node.get("state", "OPEN") == "OPEN"]
        rows = measure_code(self, repo, [self._row(repo, node) for node in nodes])
        rows.sort(key=lambda r: r["created"], reverse=True)
        total = search["issueCount"] - (len(search["nodes"]) - len(nodes))
        return {"rows": rows, "total": max(len(rows), total),
                "truncated": search["pageInfo"]["hasNextPage"]}

    def open_numbers(self, repo, me):
        q = "repo:%s is:open is:pr involves:%s" % (repo, me)
        nodes = _graphql("pr_membership.graphql", q=q)["search"]["nodes"]
        return [node["number"] for node in nodes
                if node and node.get("state") == "OPEN"]

    def mergestates(self, repo, me):
        """Phase two: the expensive field, for the user's own PRs only."""
        q = "repo:%s is:open is:pr author:%s" % (repo, me)
        nodes = _graphql("pr_mergestate.graphql", q=q)["search"]["nodes"]
        return {str(n["number"]): n["mergeStateStatus"] for n in nodes if n}

    def analysis_probe(self, repo, n):
        owner, name = repo.split("/", 1)
        pr = _graphql("pr_probe.graphql", timeout=10, owner=owner, name=name,
                      number=n)["repository"]["pullRequest"]
        if not pr:
            return None
        checks = (((pr.get("commits") or {}).get("nodes") or [{}])[0]
                  .get("commit") or {}).get("statusCheckRollup") or {}
        contexts = (checks.get("contexts") or {}).get("nodes") or []
        items = []
        for item in contexts:
            items.append({
                "name": item.get("name") or item.get("context"),
                "status": item.get("status") or item.get("state"),
                "conclusion": item.get("conclusion"),
            })
        threads = pr.get("reviewThreads") or {}
        return {
            "fresh": True,
            "head": pr.get("headRefOid"),
            "base_head": pr.get("baseRefOid"),
            "merge": pr.get("mergeStateStatus"),
            "decision": pr.get("reviewDecision"),
            "labels": [label["name"] for label in (pr.get("labels") or {}).get("nodes") or []],
            "requests": [
                ((node.get("requestedReviewer") or {}).get("login") or
                 (node.get("requestedReviewer") or {}).get("slug"))
                for node in (pr.get("reviewRequests") or {}).get("nodes") or []
                if node.get("requestedReviewer")],
            "reviews": [{
                "who": (item.get("author") or {}).get("login"),
                "state": item.get("state"),
                "submitted": item.get("submittedAt"),
                "commit": (item.get("commit") or {}).get("oid"),
                "verification": verification_result(item.get("bodyText")),
                "has_text": bool((item.get("bodyText") or "").strip()),
            } for item in (pr.get("reviews") or {}).get("nodes") or []],
            "threads": threads.get("totalCount", 0),
            "unresolved": sum(not item.get("isResolved")
                              for item in threads.get("nodes") or []),
            "incomplete": any((
                (pr.get("labels") or {}).get("pageInfo", {}).get("hasNextPage"),
                (pr.get("reviewRequests") or {}).get("pageInfo", {}).get("hasNextPage"),
                (pr.get("reviews") or {}).get("pageInfo", {}).get("hasPreviousPage"),
                threads.get("pageInfo", {}).get("hasNextPage"),
                (checks.get("contexts") or {}).get("pageInfo", {}).get("hasNextPage"),
            )),
            "checks": {"state": checks.get("state"), "items": items},
        }

    def _row(self, repo, node):
        spoke = []
        for c in node["comments"]["nodes"]:
            spoke.append({"t": c["createdAt"], "who": c["author"]["login"], "ch": "comment",
                          "mentions": _mentions(c.get("bodyText"))})
        reviews = []
        for r in node["reviews"]["nodes"]:
            who = (r.get("author") or {}).get("login")
            reviews.append({"who": who, "state": r["state"],
                            "on": r["submittedAt"][:10],
                            "commit": (r.get("commit") or {}).get("oid"),
                            "verification": verification_result(r.get("bodyText")),
                            "has_text": bool((r.get("bodyText") or "").strip())})
            spoke.append({"t": r["submittedAt"], "who": who, "ch": r["state"].lower()})
        unresolved = 0
        for th in node["reviewThreads"]["nodes"]:
            if not th["isResolved"]:
                unresolved += 1
            for c in th["comments"]["nodes"]:
                spoke.append({"t": c["createdAt"], "who": c["author"]["login"], "ch": "inline"})
        spoke = sorted((s for s in spoke if s["t"]), key=lambda s: s["t"])
        return {
            "n": node["number"],
            "title": node["title"],
            "created": node["createdAt"][:10],
            "author": (node.get("author") or {}).get("login") or "ghost",
            "labels": [label["name"] for label in (node.get("labels") or {}).get("nodes") or []],
            "assignees": [a["login"] for a in node["assignees"]["nodes"]],
            "draft": node["isDraft"],
            "size": _size(node.get("additions"), node.get("deletions")),
            "base": node["baseRefName"],
            "base_head": node.get("baseRefOid"),
            "head": node.get("headRefOid"),
            "incomplete": any((
                (node.get("labels") or {}).get("pageInfo", {}).get("hasNextPage"),
                node["assignees"]["pageInfo"]["hasNextPage"],
                node["reviewRequests"]["pageInfo"]["hasNextPage"],
                node["reviews"]["pageInfo"]["hasPreviousPage"],
                node["reviewThreads"]["pageInfo"]["hasNextPage"],
                node["closingIssuesReferences"]["pageInfo"]["hasNextPage"],
            )),
            "merge": None,
            "decision": node["reviewDecision"],
            "req": [r["requestedReviewer"]["login"]
                    for r in node["reviewRequests"]["nodes"]
                    if r.get("requestedReviewer") and r["requestedReviewer"].get("login")],
            "reviews": reviews,
            "unresolved": unresolved,
            "threads": len(node["reviewThreads"]["nodes"]),
            "closes": [{"issue": c["number"], "title": c.get("title"),
                        "assignees": [a["login"] for a in c["assignees"]["nodes"]],
                        "last": _last_comment(c)}
                       for c in node["closingIssuesReferences"]["nodes"]],
            "summary": _summary(node.get("bodyText")),
            "last": spoke[-1] if spoke else None,
            "url": "https://github.com/%s/pull/%s" % (repo, node["number"]),
        }

    def default_branch(self, repo):
        return _gh("repo", "view", repo, "--json", "defaultBranchRef",
                   "--jq", ".defaultBranchRef.name").strip() or "main"

    def gates(self, repo, me, bases):
        return gatelib.read_all(repo, me, bases)

    ISSUE_REL = ("query($q:String!){search(type:ISSUE,first:100,query:$q){"
                 "pageInfo{hasNextPage} nodes{...on Issue{number}}}}")

    def _issue_numbers(self, repo, qualifier):
        raw = _gh("api", "graphql", "-f", "query=%s" % self.ISSUE_REL,
                  "-f", "q=repo:%s is:issue is:open %s" % (repo, qualifier))
        search = json.loads(raw)["data"]["search"]
        return ([n["number"] for n in search["nodes"] if n],
                not search["pageInfo"]["hasNextPage"])

    def issue_relations(self, repo, me):
        with ThreadPoolExecutor(max_workers=2) as pool:
            seen = pool.submit(self._issue_numbers, repo, "commenter:%s" % me)
            mine = pool.submit(self._issue_numbers, repo, "assignee:%s" % me)
            commented, complete = seen.result()
            assigned, _ = mine.result()
        return {"commented": commented, "assigned": assigned, "complete": complete}

    ISSUE_PAGES = 4          # 400 issues; beyond that the desk says so

    def issues(self, repo):
        owner, name = repo.split("/", 1)
        nodes, cursor, total, more = [], None, 0, False
        for _ in range(self.ISSUE_PAGES):
            args = {"o": owner, "r": name}
            if cursor:
                args["after"] = cursor
            page = _graphql("issues.graphql", **args)["repository"]["issues"]
            nodes += [n for n in page["nodes"] if n]
            total = page["totalCount"]
            more = page["pageInfo"]["hasNextPage"]
            cursor = page["pageInfo"]["endCursor"]
            if not more:
                break
        rows = []
        for issue in nodes:
            rows.append({
                "n": issue["number"],
                "title": issue["title"],
                "created": issue["createdAt"][:10],
                "updated": issue["updatedAt"],
                "author": (issue.get("author") or {}).get("login") or "ghost",
                "labels": [label["name"] for label in issue["labels"]["nodes"]],
                "assignees": [a["login"] for a in issue["assignees"]["nodes"]],
                "comments": issue["comments"]["totalCount"],
                "url": issue["url"],
                "prs": _open_prs_on(issue, repo),
                "merged_prs": _merged_prs_on(issue),
            })
        rows.sort(key=lambda r: r["created"], reverse=True)
        return {"rows": rows, "total": total, "truncated": more}

    def pull_links(self, repo):
        """Body keywords on both lists: closedByPullRequestsReferences is
        already on every issue row for the open PRs, and a merge on a
        non-default base links nothing."""
        with ThreadPoolExecutor(max_workers=2) as pool:
            opened = pool.submit(self._rest, "repos/%s/pulls?state=open&per_page=100" % repo,
                                 paginate=True)
            closed = pool.submit(self._rest, "repos/%s/pulls?state=closed&per_page=100"
                                 "&sort=updated&direction=desc" % repo)
            return {"open": [link_row(pr) for pr in opened.result()],
                    "merged": [link_row(pr) for pr in closed.result() or []
                               if pr.get("merged_at")]}

    # ---- per-item reads (gw) -------------------------------------------
    #
    # REST for the item itself: `requested_reviewers`, `labels`,
    # `mergeable_state` and the reviews' `commit_id` are all there, and the
    # same endpoints exist on Forgejo with the same names. GraphQL only for
    # what REST does not have — the linked issues.

    CLOSES_GQL = ("query($owner:String!,$name:String!,$number:Int!,$endCursor:String){"
                  "repository(owner:$owner,name:$name){pullRequest(number:$number){"
                  "closingIssuesReferences(first:100,after:$endCursor){"
                  "pageInfo{hasNextPage endCursor} nodes{number}}}}}")

    def _rest(self, endpoint, method="GET", fields=None, paginate=False, body=None):
        args = ["api", endpoint, "-X", method]
        for key, value in (fields or {}).items():
            args += ["-f", "%s=%s" % (key, value)]
        if paginate:
            args += ["--paginate", "--slurp"]
        if body is not None:
            args += ["--input", "-"]
        out = _gh(*args, **({"stdin": json.dumps(body)} if body is not None else {}))
        data = json.loads(out) if out.strip() else None
        return [item for page in data or [] for item in page] if paginate else data

    def api(self, endpoint, method="GET", fields=None):
        return self._rest(endpoint, method, fields)

    def scope_repos(self, owner):
        """The repositories of `owner` with an open issue or PR, from the
        search API: the qualifier is org: or user: by the owner's type."""
        kind = _gh("api", "users/%s" % owner, "--jq", ".type").strip()
        qualifier = "org" if kind == "Organization" else "user"
        out = _gh("api", "-X", "GET", "search/issues", "-f",
                  "q=%s:%s is:open archived:false" % (qualifier, owner),
                  "-f", "per_page=100", "--paginate", "--jq", ".items[].repository_url")
        found = {url.rsplit("/repos/", 1)[-1] for url in out.split() if "/repos/" in url}
        return sorted(found, key=str.lower)

    @staticmethod
    def _merge(pr):
        if pr.get("merged"):
            return "MERGED"
        state = (pr.get("mergeable_state") or "unknown").upper()
        return state if state in ("CLEAN", "DIRTY", "BLOCKED", "UNSTABLE", "BEHIND") else "UNKNOWN"

    def pulls(self, repo, state="open"):
        pulls = self._rest("repos/%s/pulls?state=%s&per_page=100&sort=created&direction=desc"
                           % (repo, state), paginate=True)
        return [brief_row(pr) for pr in pulls]

    def pr_reviews(self, repo, n):
        reviews = self._rest("repos/%s/pulls/%s/reviews?per_page=100" % (repo, n), paginate=True)
        return [review_row(r, r.get("state", "")) for r in reviews if r.get("state") in REVIEW_STATES]

    def _closes(self, repo, n):
        owner, name = repo.split("/", 1)
        raw = _gh("api", "graphql", "-f", "query=%s" % self.CLOSES_GQL,
                  "-f", "owner=%s" % owner, "-f", "name=%s" % name, "-F", "number=%s" % n,
                  "--paginate", "--slurp")
        return [{"issue": node["number"], "source": "provider"}
                for page in json.loads(raw)
                for node in page["data"]["repository"]["pullRequest"]["closingIssuesReferences"]["nodes"]]

    def pr_detail(self, repo, n):
        pr = self._rest("repos/%s/pulls/%s" % (repo, n))
        return detail_row(pr, self.pr_reviews(repo, n), self._merge(pr), self._closes(repo, n))

    def pr_diff(self, repo, n):
        return _gh("pr", "diff", str(n), "--repo", repo)

    def pr_files(self, repo, n, patch=False):
        return [file_row(f, patch) for f in
                self._rest("repos/%s/pulls/%s/files?per_page=100" % (repo, n), paginate=True)]

    def pr_snapshot(self, repo, n):
        owner, name = repo.split("/", 1)
        pr = _graphql("pr_analysis.graphql", owner=owner, name=name,
                      number=n)["repository"]["pullRequest"]
        if not pr:
            raise RuntimeError("no PR %s in %s" % (n, repo))
        cut = set()

        def nodes(owner_node, key, label=None):
            found = (owner_node or {}).get(key) or {}
            if (found.get("pageInfo") or {}).get("hasNextPage"):
                cut.add(label or key)
            return [node for node in found.get("nodes") or [] if node]

        def said(node, t="createdAt"):
            return {"who": login(node.get("author")), "t": node.get(t),
                    "body": node.get("bodyText") or "", "url": node.get("url")}

        threads = []
        for thread in nodes(pr, "reviewThreads", "threads"):
            comments = nodes(thread, "comments", "thread comments")
            first = comments[0] if comments else {}
            threads.append({"resolved": thread.get("isResolved"), "path": first.get("path"),
                            "line": first.get("line"),
                            "comments": [dict(said(c), id=c.get("databaseId")) for c in comments]})
        commit = ((nodes(pr, "commits") or [{}])[0].get("commit") or {})
        rollup = commit.get("statusCheckRollup") or {}
        return {
            "n": pr["number"], "title": pr["title"], "body": pr.get("bodyText") or "",
            "state": (pr.get("state") or "").lower(), "draft": pr["isDraft"],
            "author": login(pr.get("author")),
            "assignees": [a["login"] for a in nodes(pr, "assignees")],
            "labels": [label["name"] for label in nodes(pr, "labels")],
            "created": pr["createdAt"], "updated": pr["updatedAt"],
            "base": {"ref": pr["baseRefName"], "sha": pr.get("baseRefOid")},
            "head": {"ref": pr["headRefName"], "sha": pr["headRefOid"]},
            "merge": pr["mergeStateStatus"], "decision": pr["reviewDecision"],
            "req": [who.get("login") or who.get("slug") for who in
                    (r.get("requestedReviewer") for r in nodes(pr, "reviewRequests", "req")) if who],
            "url": pr["url"],
            "reviews": [dict(said(r, "submittedAt"), state=r["state"],
                             commit=(r.get("commit") or {}).get("oid"))
                        for r in nodes(pr, "reviews")],
            "comments": [said(c) for c in nodes(pr, "comments")],
            "threads": threads,
            "closes": [{"issue": i["number"], "title": i["title"], "body": i.get("bodyText") or "",
                        "author": login(i.get("author")),
                        "assignees": [a["login"] for a in nodes(i, "assignees", "issue assignees")],
                        "url": i["url"]} for i in nodes(pr, "closingIssuesReferences", "closes")],
            "checks": {"state": rollup.get("state"), "items": [
                {"name": c.get("name") or c.get("context"), "status": c.get("status") or c.get("state"),
                 "conclusion": c.get("conclusion"), "url": c.get("detailsUrl") or c.get("targetUrl")}
                for c in nodes(rollup, "contexts", "checks")]},
            "incomplete": sorted(cut),
        }

    def pr_requests(self, repo, n):
        events = self._rest("repos/%s/issues/%s/timeline?per_page=100" % (repo, n), paginate=True)
        return [{"who": (login(e.get("requested_reviewer"))
                         or (e.get("requested_team") or {}).get("slug")),
                 "t": e.get("created_at"), "by": login(e.get("review_requester") or e.get("actor"))}
                for e in events if e.get("event") == "review_requested"]

    def reviewed_by(self, repo, who, limit=60):
        found = self._rest("search/issues", fields={
            "q": "repo:%s is:pr reviewed-by:%s" % (repo, who),
            "sort": "updated", "order": "desc", "per_page": min(limit, 100)})
        return [{"n": pr["number"], "title": pr["title"],
                 "state": "merged" if (pr.get("pull_request") or {}).get("merged_at") else pr["state"],
                 "created": pr["created_at"][:10], "updated": pr["updated_at"]}
                for pr in found["items"]]

    COMPARE_FILES = 300      # the service lists no more, on any page

    def compare(self, repo, base, head):
        found = self._rest("repos/%s/compare/%s...%s"
                           % (repo, quote(base, safe=""), quote(head, safe="")))
        files = [file_row(f, patch=True) for f in found.get("files") or []]
        return {"files": files, "incomplete": len(files) >= self.COMPARE_FILES}

    def file_at(self, repo, path, ref):
        return _gh("api", "repos/%s/contents/%s?ref=%s" % (repo, quote(path), quote(ref, safe="")),
                   "-X", "GET", "-H", "Accept: application/vnd.github.raw+json")

    PASSED = ("success", "neutral", "skipped")

    def checks(self, repo, ref):
        ref = quote(ref, safe="")
        runs = self._rest("repos/%s/commits/%s/check-runs?per_page=100" % (repo, ref))["check_runs"]
        statuses = self._rest("repos/%s/commits/%s/status?per_page=100" % (repo, ref))["statuses"]
        return checks_state(
            [(run["name"], "pending" if run["status"] != "completed"
              else "success" if run["conclusion"] in self.PASSED else "failure") for run in runs]
            + [(row["context"], {"success": "success", "pending": "pending"}.get(row["state"], "failure"))
               for row in statuses])

    def issue_detail(self, repo, n):
        return issue_row(self._rest("repos/%s/issues/%s" % (repo, n)),
                         self._rest("repos/%s/issues/%s/comments?per_page=100" % (repo, n), paginate=True))

    # ---- writes (gw) ---------------------------------------------------

    def issue_create(self, repo, title, body):
        issue = self._rest("repos/%s/issues" % repo, "POST", body={"title": title, "body": body})
        return {"n": issue["number"], "url": issue["html_url"]}

    def pr_create(self, repo, title, body, head, base, draft=False):
        pr = self._rest("repos/%s/pulls" % repo, "POST",
                        body={"title": title, "body": body, "head": head, "base": base, "draft": draft})
        return {"n": pr["number"], "url": pr["html_url"]}

    def add_assignees(self, repo, n, who, pull=False):
        self._rest("repos/%s/issues/%s/assignees" % (repo, n), "POST", body={"assignees": list(who)})

    def add_labels(self, repo, n, names):
        self._rest("repos/%s/issues/%s/labels" % (repo, n), "POST", body={"labels": list(names)})

    def remove_label(self, repo, n, name):
        try:
            self._rest("repos/%s/issues/%s/labels/%s"
                       % (repo, n, quote(name, safe="")), "DELETE")
        except RuntimeError as exc:
            if "404" not in str(exc):
                raise

    def labels(self, repo):
        return [{"name": label["name"], "description": label.get("description") or ""}
                for label in self._rest("repos/%s/labels?per_page=100" % repo, paginate=True)]

    def milestones(self, repo, state="open"):
        return milestone_order(milestone_row(m, "number") for m in self._rest(
            "repos/%s/milestones?state=%s&per_page=100" % (repo, state), paginate=True))

    def milestone_items(self, repo, milestone):
        found = self._rest("repos/%s/issues?milestone=%s&state=open&per_page=100"
                           % (repo, milestone["id"]), paginate=True)
        rows = {"issues": [], "pulls": []}
        for item in found:
            rows["pulls" if "pull_request" in item else "issues"].append(
                {"n": item["number"], "title": item["title"]})
        return rows

    def milestone_create(self, repo, title, description):
        return milestone_row(self._rest("repos/%s/milestones" % repo, "POST",
                                        body={"title": title, "description": description}),
                             "number")

    def milestone_update(self, repo, milestone_id, title=None, state=None):
        body = {key: value for key, value in (("title", title), ("state", state)) if value}
        return milestone_row(self._rest("repos/%s/milestones/%s" % (repo, milestone_id), "PATCH",
                                        body=body), "number")

    def set_milestone(self, repo, n, milestone_id):
        self._rest("repos/%s/issues/%s" % (repo, n), "PATCH", body={"milestone": milestone_id})

    def add_reviewers(self, repo, n, who):
        self._rest("repos/%s/pulls/%s/requested_reviewers" % (repo, n), "POST",
                   body={"reviewers": list(who)})

    def remove_reviewers(self, repo, n, who):
        self._rest("repos/%s/pulls/%s/requested_reviewers" % (repo, n), "DELETE",
                   body={"reviewers": list(who)})

    def merge(self, repo, n, method="merge", delete_branch=False):
        args = ["pr", "merge", str(n), "--repo", repo, "--%s" % method]
        if delete_branch:
            args.append("--delete-branch")
        _gh(*args)
        return self.pr_detail(repo, n)

    def comment(self, repo, n, body):
        made = self._rest("repos/%s/issues/%s/comments" % (repo, n), "POST", body={"body": body})
        return {"url": made["html_url"]}

    def comment_edit_last(self, repo, n, body):
        last = last_comment_of(self._rest("repos/%s/issues/%s/comments?per_page=100" % (repo, n),
                                          paginate=True), self.whoami())
        made = self._rest("repos/%s/issues/comments/%s" % (repo, last), "PATCH", body={"body": body})
        return {"url": made["html_url"]}

    def thread_reply(self, repo, n, comment_id, body):
        made = self._rest("repos/%s/pulls/%s/comments/%s/replies" % (repo, n, comment_id), "POST",
                          body={"body": body})
        return {"url": made["html_url"]}

    def issue_close(self, repo, n, body):
        made = self.comment(repo, n, body)
        self._rest("repos/%s/issues/%s" % (repo, n), "PATCH",
                   body={"state": "closed", "state_reason": "completed"})
        return made

    def pr_close(self, repo, n, body):
        made = self.comment(repo, n, body)
        self._rest("repos/%s/pulls/%s" % (repo, n), "PATCH", body={"state": "closed"})
        return made

    def review(self, repo, n, event, body, commit):
        made = self._rest("repos/%s/pulls/%s/reviews" % (repo, n), "POST", body={
            "event": {"approve": "APPROVE", "changes": "REQUEST_CHANGES"}[event],
            "commit_id": commit, "body": body or ""})
        return {"url": made.get("html_url")}

    def label_ensure(self, repo, name, color, description):
        try:
            self._rest("repos/%s/labels/%s" % (repo, quote(name, safe="")))
        except RuntimeError:
            self._rest("repos/%s/labels" % repo, "POST",
                       body={"name": name, "color": color.lstrip("#"), "description": description})

    def collaborators(self, repo):
        return logins(self._rest("repos/%s/collaborators?per_page=100" % repo, paginate=True))
