"""Provider contract.

Every provider normalizes its hosting service into the same two shapes, so the
verdict engine and the UI never know which service they are talking to.

PR row (the pr-triage skill's rows.json shape). `merge` may be None on a
provider whose merge state is a separate phase — see mergestates() below:
    n, title, created (YYYY-MM-DD), author, labels [names], assignees [logins],
    draft (bool),
    base, base_head (base commit oid), head (commit oid), incomplete (bool),
    merge (CLEAN|DIRTY|BLOCKED|UNSTABLE|UNKNOWN), decision
    (APPROVED|CHANGES_REQUESTED|REVIEW_REQUIRED|None),
    req [logins], reviews [{who, state, on, commit, has_text, verification}], unresolved (int),
    threads (int),
    closes [{issue, assignees}], last {t, who, ch} | None, url

Issue row:
    n, title, created, author, labels [names], assignees [logins],
    comments (int), url

The `gw` CLI adds per-item reads, same shape on every service:

PR detail:
    n, title, body, state (open|closed|merged), draft, author, assignees,
    labels, created, updated, base {ref, sha}, head {ref, sha},
    merge (CLEAN|DIRTY|BLOCKED|UNSTABLE|BEHIND|UNKNOWN),
    merge_commit (None until merged),
    decision (derived from the reviews, see decision_from),
    req [logins], reviews [{who, state, on, commit, has_text}],
    closes [{issue, source}] (source: provider|body), milestone (title or None),
    comments (int), url

Issue detail:
    n, title, body, state, author, assignees, labels, created, updated, url,
    milestone (title or None), comments [{who, t, body}]

PR snapshot, everything an analysis reads in one go:
    n, title, body, state, draft, author, assignees, labels, created, updated,
    base {ref, sha}, head {ref, sha}, merge, decision, req [logins], url,
    reviews [{who, state, t, commit, body, url}], comments [{who, t, body, url}],
    threads [{resolved (None when the service does not say), path, line,
              comments [{id, who, t, body, url}]}],
    closes [{issue, title, body, author, assignees, url}],
    checks {state, items [{name, status, conclusion, url}]},
    incomplete [names of the lists a page limit cut short]

Writes (gw issue create / pr create / edit / comment / review, label ensure)
return {n, url} for a new item, {url} for a comment or a review; labels, assignees and reviewers
are added after creation through the add_* methods, one path on every service.
"""

import re
from concurrent.futures import ThreadPoolExecutor

import issuecheck
import verdicts

REPO_REF = r"(?:([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+))?#(\d+)\b"
CLOSES = re.compile(r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s*:?\s*" + REPO_REF, re.I)
REFS = re.compile(r"(?<![\w/#.-])" + REPO_REF)
REVIEW_STATES = ("APPROVED", "CHANGES_REQUESTED", "COMMENTED", "DISMISSED")


def _unique_refs(pattern, text):
    seen = []
    for repo, number in pattern.findall(text or ""):
        ref = (repo or None, int(number))
        if ref not in seen:
            seen.append(ref)
    return seen


def closes_from_body(body):
    """The issues a PR body says it closes — what a service without a
    linked-issues API (Forgejo) resolves at merge time from these keywords.
    `repo` is there only for an issue of another repository (owner/repo#n)."""
    return [dict({"issue": n, "source": "body"}, **({"repo": repo} if repo else {}))
            for repo, n in _unique_refs(CLOSES, body)]


def refs_from_body(body):
    """Every #n and owner/repo#n a body cites, in order, once each:
    {"n", "repo"}, `repo` None for this repository."""
    return [{"repo": repo, "n": n} for repo, n in _unique_refs(REFS, body)]


def decision_from(reviews, requests):
    """One rule for every service: the latest review of each person counts,
    a standing CHANGES_REQUESTED blocks, otherwise any APPROVED approves,
    otherwise a pending request or a mere comment leaves the review required."""
    latest = {}
    for review in reviews:
        if review.get("state") in ("APPROVED", "CHANGES_REQUESTED"):
            latest[review.get("who")] = review["state"]
    if "CHANGES_REQUESTED" in latest.values():
        return "CHANGES_REQUESTED"
    if "APPROVED" in latest.values():
        return "APPROVED"
    return "REVIEW_REQUIRED" if (reviews or requests) else None


class Provider:
    name = "base"

    def __init__(self, host=None):
        """`host` is the git host of the checkout, for services that run on
        more than one; a provider bound to one instance may ignore it."""
        self.host = host

    @classmethod
    def hosts(cls):
        """The git hosts this provider serves, lowercase. Detection picks the
        first provider whose list holds the origin's host; [] is never
        detected, only forced with --provider."""
        return []

    def whoami(self):
        raise NotImplementedError

    def queue(self, repo, me):
        """Open PRs the user is involved in.

        Returns {"rows": [...], "total": int, "truncated": bool} — the count
        is reported so a page cap never drops PRs silently.
        """
        raise NotImplementedError

    def scope_repos(self, owner):
        """The repositories of an organization (or user) that have an open
        issue or PR, as 'owner/repo' — what an org-wide desk reads."""
        raise NotImplementedError("%s has no org-wide search" % self.name)

    def open_numbers(self, repo, me):
        """Cheap authoritative membership for the user's open PR queue.

        Providers may override this when their detailed queue is expensive.
        The default keeps the contract correct for smaller providers.
        """
        return [row["n"] for row in self.queue(repo, me)["rows"]]

    def mergestates(self, repo, me):
        """Phase two, for providers where the merge state is expensive:
        {"<number>": "CLEAN"|"DIRTY"|...} for the user's own PRs. An empty
        dict means phase one already carried it."""
        return {}

    def analysis_probe(self, repo, n):
        """Fresh, lightweight facts used before a full PR analysis.

        Providers without a cheap detail endpoint return None; the analysis
        then follows its complete verification path.
        """
        return None

    def issues(self, repo):
        """Open issues, newest first.

        Returns {"rows": [...], "total": int, "truncated": bool} — same
        promise as queue(): a page cap is reported, never hidden.

        A row carries `updated`, the last activity on the issue: it is what
        tells a dated analysis apart from one the issue has moved past.
        """
        raise NotImplementedError

    def merge_command(self, repo, n):
        """The exact CLI command that merges the PR — handed to the user,
        never executed by the desk.

        One command for every service, because `gw pr merge` is one verb for
        every service: a command carrying a service's own token was something
        the user could not paste without leaking it. `--squash` is left off:
        it belongs to a branch carrying fixups or merge commits, which is a
        reading of the branch, not a property of the provider.
        """
        return "gw pr merge %s --repo %s --delete-branch" % (n, repo)

    def default_branch(self, repo):
        """The branch a PR targets unless told otherwise — the one base whose
        gate is worth reading before the queue has even arrived."""
        return "main"

    def gates(self, repo, me, bases):
        """The merge gate of each base branch (see gate.py for the shape).
        An empty dict means this service exposes no protection to read, and
        the verdicts fall back to their field-only reading."""
        return {}

    def can_land(self, repo, me, branch):
        """Whether the user may merge into the branch; None when the service
        does not say."""
        return (self.gates(repo, me, [branch]).get(branch) or {}).get("can_land")

    def remote_branches(self, cwd, repo=None):
        """Every branch on the remote — how the desk knows somebody already
        started an issue. Repo-local, so the default is git itself, and a
        repository with no local clone (cwd None) has none to read."""
        return issuecheck.remote_branches(cwd) if cwd else []

    def issue_relations(self, repo, me):
        """Which open issues the user has already commented on, and which
        are assigned to him — two cheap searches that decide what a model
        has to read. `complete` is False when a page cap cut them short."""
        return {"commented": [], "assigned": [], "complete": True}

    def pull_links(self, repo):
        """Which PRs close which issues, beyond the user's own queue:
        {"open": [link], "merged": [link]}, a link being
        {n, base, merge_commit, closes [{issue, repo?}]}. `open` is every
        open PR of the repository, `merged` the recently updated merged ones
        — a repository that merges on a branch other than the default keeps
        the issue open until the release, and only these say why."""
        return {"open": [], "merged": []}

    # ---- per-item reads, the gw CLI's verbs ---------------------------

    def pulls(self, repo, state="open"):
        """Every PR in `state`, newest first, as brief rows:
        n, title, author, draft, base, head, created, updated, labels,
        assignees, req, url."""
        raise NotImplementedError

    def pr_detail(self, repo, n):
        """One PR, the shape documented at the top of this file."""
        raise NotImplementedError

    def pr_reviews(self, repo, n):
        """[{who, state, on, commit, has_text}], oldest first. `commit` is
        the head the review was given on: an approval on another commit is
        not an approval of this one."""
        raise NotImplementedError

    def pr_diff(self, repo, n):
        """The unified diff as text."""
        raise NotImplementedError

    def pr_files(self, repo, n, patch=False):
        """[{path, additions, deletions}], one per changed file; with `patch`
        each also carries `status` and `patch` (None for a binary file, or
        where the service serves none)."""
        raise NotImplementedError

    def pr_snapshot(self, repo, n):
        """The PR with its whole conversation, the shape documented at the
        top of this file."""
        raise NotImplementedError

    def pr_requests(self, repo, n):
        """Every review request ever made on the PR, oldest first:
        [{who, t, by}]. `req` says who is still asked, this says since when."""
        raise NotImplementedError

    def reviewed_by(self, repo, who, limit=60):
        """The PRs `who` has reviewed, last updated first:
        [{n, title, state, created, updated}]."""
        raise NotImplementedError("%s cannot list the PRs somebody reviewed" % self.name)

    def compare(self, repo, base, head):
        """{"files": [as pr_files with patch], "incomplete": bool} between two
        commits, from their merge base."""
        raise NotImplementedError("%s serves no compare with patches: use git diff on "
                                  "the local objects" % self.name)

    def file_at(self, repo, path, ref):
        """The text of a file at a commit or branch."""
        raise NotImplementedError

    def checks(self, repo, ref):
        """The checks on a commit: {"state": success|failure|pending|None,
        "failing": [names], "pending": [names]}; None when it has none."""
        raise NotImplementedError

    def issue_detail(self, repo, n):
        """One issue with its comments, the shape documented at the top."""
        raise NotImplementedError

    def api(self, endpoint, method="GET", fields=None):
        """Raw passthrough to the service's REST API, endpoint relative to
        its API root. For what the verbs do not carry — never for writes
        the verbs exist for."""
        raise NotImplementedError

    # ---- writes, the gw CLI's verbs -----------------------------------

    def issue_create(self, repo, title, body):
        """{n, url} of the new issue."""
        raise NotImplementedError

    def pr_create(self, repo, title, body, head, base, draft=False):
        """{n, url} of the new pull request from branch `head` into `base`."""
        raise NotImplementedError

    def add_assignees(self, repo, n, who, pull=False):
        raise NotImplementedError

    def add_labels(self, repo, n, names):
        raise NotImplementedError

    def remove_label(self, repo, n, name):
        """Drop one label. Silent when the item does not carry it."""
        raise NotImplementedError

    def labels(self, repo):
        """[{name, description}] of every label an item of the repo can
        carry, the organization's included where the service has them."""
        raise NotImplementedError

    def milestones(self, repo, state="open"):
        """[{id, title, description, state, open, closed, due}], the one due
        first on top, then the oldest. `id` is what the service addresses it
        by: GitHub's number, Forgejo's id."""
        raise NotImplementedError

    def milestone_items(self, repo, milestone):
        """The open items of a milestone row: {"issues": [{n, title}],
        "pulls": [{n, title}]}."""
        raise NotImplementedError

    def milestone_create(self, repo, title, description):
        """The new milestone's row."""
        raise NotImplementedError

    def milestone_update(self, repo, milestone_id, title=None, state=None):
        """Rename and/or close (`state` "closed") a milestone; its row."""
        raise NotImplementedError

    def set_milestone(self, repo, n, milestone_id):
        """Put issue or pull request `n` in a milestone; None takes it out."""
        raise NotImplementedError

    def add_reviewers(self, repo, n, who):
        raise NotImplementedError

    def remove_reviewers(self, repo, n, who):
        """Withdraw a review request."""
        raise NotImplementedError

    def merge(self, repo, n, method="merge", delete_branch=False):
        """Merge the pull request and return its detail read back.

        `method` is "merge" or "squash"; the caller decides, having read
        whether the branch carries fixups or merge commits. Reading the PR
        back is the point: a merge nobody verified is how a queue grows a
        row that everybody believes is gone.
        """
        raise NotImplementedError

    def comment(self, repo, n, body):
        """{url} of the new comment on issue or pull request `n`."""
        raise NotImplementedError

    def comment_edit_last(self, repo, n, body):
        """Rewrite the authenticated user's latest comment on `n`; {url}."""
        raise NotImplementedError

    def thread_reply(self, repo, n, comment_id, body):
        """Answer an inline comment inside its own thread; {url}."""
        raise NotImplementedError("%s has no reply to an inline comment: use gw pr comment"
                                  % self.name)

    def issue_close(self, repo, n, body):
        """Comment `body` on issue `n`, then close it as completed. {url} of
        the comment."""
        raise NotImplementedError

    def pr_close(self, repo, n, body):
        """Comment `body` on pull request `n`, then close it unmerged. {url}
        of the comment. The branch stays: deleting it is its author's."""
        raise NotImplementedError

    def review(self, repo, n, event, body, commit):
        """Submit a review of pull request `n` on `commit`: `event` is
        "approve" or "changes". {url} of the review. The caller has checked
        that `commit` is still the head: a review is of the code it read."""
        raise NotImplementedError

    def label_ensure(self, repo, name, color, description):
        """Create the label unless the repo has it. Idempotent."""
        raise NotImplementedError

    def collaborators(self, repo):
        """Logins with access to the repo: a review request to anybody else
        is dropped by the service without an error."""
        raise NotImplementedError


def login(user):
    return (user or {}).get("login")


def logins(users):
    return [u["login"] for u in users or [] if u]


def review_row(review, state):
    """A review in the REST shape GitHub and Forgejo share, with `state`
    already normalized by the provider."""
    return {"who": login(review.get("user")), "state": state,
            "on": (review.get("submitted_at") or "")[:10],
            "commit": review.get("commit_id"),
            "has_text": bool((review.get("body") or "").strip())}


def file_row(f, patch=False):
    """A changed file in the REST shape GitHub and Forgejo share."""
    row = {"path": f["filename"], "additions": f.get("additions"), "deletions": f.get("deletions")}
    return dict(row, status=f.get("status"), patch=f.get("patch")) if patch else row


def last_comment_of(comments, me):
    """The id of `me`'s latest comment, from the shared REST shape."""
    mine = [c for c in comments or [] if login(c.get("user")) == me]
    if not mine:
        raise RuntimeError("%s has no comment there to edit" % me)
    return max(mine, key=lambda c: c.get("created_at") or "")["id"]


def milestone_row(milestone, key):
    """A milestone in the REST shape GitHub and Forgejo share; `key` is the
    field the service addresses it by."""
    return {"id": milestone[key], "title": milestone["title"],
            "description": milestone.get("description") or "",
            "state": milestone.get("state"),
            "open": milestone.get("open_issues") or 0,
            "closed": milestone.get("closed_issues") or 0,
            "due": (milestone.get("due_on") or "")[:10] or None}


def checks_state(outcomes):
    """checks() from (name, outcome) pairs, the outcome already one of
    success, failure and pending."""
    named = {want: sorted({name for name, got in outcomes if got == want})
             for want in ("failure", "pending")}
    state = ("failure" if named["failure"] else "pending" if named["pending"]
             else "success" if outcomes else None)
    return {"state": state, "failing": named["failure"], "pending": named["pending"]}


def milestone_title(item):
    return (item.get("milestone") or {}).get("title")


def milestone_order(rows):
    return sorted(rows, key=lambda m: (m["due"] is None, m["due"] or "", m["id"]))


def brief_row(pr):
    return {
        "n": pr["number"], "title": pr["title"],
        "author": login(pr.get("user")), "draft": bool(pr.get("draft")),
        "base": (pr.get("base") or {}).get("ref"),
        "head": (pr.get("head") or {}).get("ref"),
        "created": (pr.get("created_at") or "")[:10],
        "updated": pr.get("updated_at"),
        "labels": [label["name"] for label in pr.get("labels") or []],
        "assignees": logins(pr.get("assignees")),
        "req": logins(pr.get("requested_reviewers")),
        "milestone": milestone_title(pr),
        "url": pr.get("html_url"),
    }


def detail_row(pr, reviews, merge, closes):
    """The PR detail documented above; the provider supplies what differs
    between services: the merge state and where `closes` comes from."""
    brief = brief_row(pr)
    return dict(brief, **{
        "body": pr.get("body") or "",
        "state": "merged" if pr.get("merged") else pr.get("state"),
        "base": {"ref": pr["base"]["ref"], "sha": pr["base"]["sha"]},
        "head": {"ref": pr["head"]["ref"], "sha": pr["head"]["sha"]},
        "merge": merge,
        "merge_commit": pr.get("merge_commit_sha") if pr.get("merged") else None,
        "decision": decision_from(reviews, brief["req"]),
        "reviews": reviews,
        "closes": closes,
        "comments": (pr.get("comments") or 0) + (pr.get("review_comments") or 0),
    })


def link_row(pr):
    """A PR as pull_links() reports it, from the REST shape GitHub and
    Forgejo share."""
    return {"n": pr["number"], "base": (pr.get("base") or {}).get("ref"),
            "merge_commit": pr.get("merge_commit_sha"),
            "closes": closes_from_body(pr.get("body"))}


def issue_row(issue, comments):
    return {
        "n": issue["number"], "title": issue["title"], "body": issue.get("body") or "",
        "state": issue.get("state"), "author": login(issue.get("user")),
        "assignees": logins(issue.get("assignees")),
        "labels": [label["name"] for label in issue.get("labels") or []],
        "created": issue.get("created_at"), "updated": issue.get("updated_at"),
        "url": issue.get("html_url"), "milestone": milestone_title(issue),
        "comments": [{"who": login(c.get("user")), "t": c.get("created_at"),
                      "body": c.get("body") or ""} for c in comments],
    }


def diff_paths(diff):
    """The files a unified diff touches, in order, once each."""
    paths = []
    for line in (diff or "").splitlines():
        if line.startswith("diff --git "):
            path = line.split(" b/", 1)[-1]
            if path not in paths:
                paths.append(path)
    return paths


def diff_patches(diff):
    """{path: its hunks} of a unified diff, as GitHub's file list carries them."""
    out = {}
    for chunk in ("\n" + (diff or "")).split("\ndiff --git ")[1:]:
        head, mark, hunks = chunk.partition("\n@@")
        if mark:
            out[head.splitlines()[0].split(" b/", 1)[-1]] = "@@" + hunks
    return out


def verification_result(body):
    line = (body or "").strip().splitlines()
    if not line:
        return None
    for result in ("PASS", "FAIL", "BLOCKED"):
        if line[-1] == "Verification result: " + result:
            return result
    return None


def measure_code(provider, repo, rows):
    """`code_size` on the rows whose whole change is over the giant
    threshold: one file listing each, only for those. A listing that fails
    leaves the whole size to count."""
    big = [row for row in rows if (row.get("size") or 0) > verdicts.GIANT_LINES]

    def one(row):
        try:
            row["code_size"] = verdicts.code_lines(provider.pr_files(repo, row["n"]))
        except Exception:
            row["code_size"] = None

    if big:
        with ThreadPoolExecutor(max_workers=min(8, len(big))) as pool:
            list(pool.map(one, big))
    return rows
