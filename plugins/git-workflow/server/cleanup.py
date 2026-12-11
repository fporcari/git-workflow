"""The cleanup cross-check, computed — not re-derived by a model.

git-cleanup asks of every open issue and pull request whether it is already
resolved and whether its labels still say the truth. Most of the first
question is data:

    is the issue already fixed?        a merged PR closes it, on the default
                                       branch or on a base already released
    is it only waiting for a release?  the same PR, not yet on the default
    does the PR still add anything?    merging its head into its base leaves
                                       the base's tree as it is
    is the PR superseded?              every issue it closes is closed

and so are the label facts a rule can be checked against: the inventory with
its descriptions, two labels of one scoped group on the same item, a title
that names a type no label carries.

What stays with the model is what a lookup cannot settle: whether an issue
somebody reopened after the merge is really fixed, and which label the
repository's own rules ask for.
"""

import re
import subprocess
from concurrent.futures import ThreadPoolExecutor

import issuecheck
from verdicts import issue_type

SCOPED = re.compile(r"^(.+?[/:])\S")


def _git(cwd, *args):
    return subprocess.run(("git",) + args, capture_output=True, text=True,
                          cwd=cwd, timeout=60)


def adds_nothing(cwd, base, head_sha):
    """Whether merging `head_sha` into origin/<base> would change nothing:
    the one reading of "already on the base" that survives a squash, where
    `git cherry` and the three-dot diff both still show the change. None
    when the clone cannot say: no clone, a head it does not have (a fork),
    a git without `merge-tree --write-tree`."""
    if not (cwd and base and head_sha):
        return None
    base_ref = "origin/%s" % base
    for ref in (base_ref, head_sha):
        if _git(cwd, "cat-file", "-e", "%s^{commit}" % ref).returncode:
            return None
    merged = _git(cwd, "merge-tree", "--write-tree", base_ref, head_sha)
    if merged.returncode == 1:
        return False
    if merged.returncode:
        return None
    tree = _git(cwd, "rev-parse", "%s^{tree}" % base_ref).stdout.strip()
    return merged.stdout.split()[0] == tree


def _merged_by_issue(issue_rows, links, default):
    merged = {}
    for pr in links.get("merged") or []:
        for closes in pr.get("closes") or []:
            if not closes.get("repo"):
                merged.setdefault(closes["issue"], {})[pr["n"]] = {
                    "n": pr["n"], "base": pr.get("base"),
                    "released": pr.get("base") == default or bool(pr.get("released"))}
    for row in issue_rows:
        for pr in row.get("merged_prs") or []:
            merged.setdefault(row["n"], {}).setdefault(pr["n"], {
                "n": pr["n"], "base": pr.get("base"),
                "released": pr.get("base") == default})
    return {n: sorted(prs.values(), key=lambda pr: pr["n"]) for n, prs in merged.items()}


def _label_hints(labels, title):
    groups = {}
    for name in labels:
        scoped = SCOPED.match(name)
        if scoped:
            groups.setdefault(scoped.group(1), []).append(name)
    said = issue_type([], title)
    return {"same_group": sorted(names for names in groups.values() if len(names) > 1),
            "title_says": said if said != "UNCLASSIFIED"
            and issue_type(labels, "") == "UNCLASSIFIED" else None}


def issue_facts(issue_rows, links, default):
    """One row per open issue: `state` is fixed (a merged PR closes it and is
    on the default branch), in_trial (merged, not released), open_pr or open."""
    merged = _merged_by_issue(issue_rows, links, default)
    closing = {}
    for pr in links.get("open") or []:
        for closes in pr.get("closes") or []:
            if not closes.get("repo"):
                closing.setdefault(closes["issue"], set()).add(pr["n"])
    rows = []
    for row in issue_rows:
        prs = merged.get(row["n"]) or []
        open_prs = sorted(closing.get(row["n"], set()) | set(row.get("prs") or []))
        if any(pr["released"] for pr in prs):
            state = "fixed"
        elif prs:
            state = "in_trial"
        else:
            state = "open_pr" if open_prs else "open"
        rows.append({"n": row["n"], "title": row["title"], "author": row.get("author"),
                     "assignees": row.get("assignees") or [],
                     "labels": row.get("labels") or [], "updated": row.get("updated"),
                     "url": row.get("url"), "state": state, "merged_prs": prs,
                     "open_prs": open_prs,
                     "label_hints": _label_hints(row.get("labels") or [], row["title"])})
    return rows


def pull_facts(details, open_issues, links, me, cwd, complete=True):
    """One row per open PR: `state` is empty (merging it changes nothing),
    superseded (every issue it closes is closed) or open. `complete` False
    means the issue list was cut short, and an issue missing from it is not
    known to be closed."""
    closed_by = {}
    for pr in links.get("merged") or []:
        for closes in pr.get("closes") or []:
            if not closes.get("repo"):
                closed_by.setdefault(closes["issue"], []).append(pr["n"])
    rows = []
    for detail in details:
        closes = [{"issue": c["issue"],
                   "state": "open" if c["issue"] in open_issues
                   else "closed" if complete else "unknown",
                   "closed_by": sorted(set(closed_by.get(c["issue"]) or []) - {detail["n"]})}
                  for c in detail.get("closes") or [] if not c.get("repo")]
        empty = adds_nothing(cwd, detail["base"]["ref"], detail["head"]["sha"])
        if empty:
            state = "empty"
        elif closes and all(c["state"] == "closed" for c in closes):
            state = "superseded"
        else:
            state = "open"
        rows.append({"n": detail["n"], "title": detail["title"], "author": detail["author"],
                     "mine": detail["author"] == me, "draft": detail.get("draft", False),
                     "base": detail["base"]["ref"], "head": detail["head"]["ref"],
                     "assignees": detail.get("assignees") or [],
                     "labels": detail.get("labels") or [], "updated": detail.get("updated"),
                     "url": detail.get("url"), "merge": detail.get("merge"),
                     "state": state, "adds_nothing": empty, "closes": closes,
                     "label_hints": _label_hints(detail.get("labels") or [], detail["title"])})
    return rows


def label_inventory(labels, issues, pulls):
    """Every label of the repository with its description and how many open
    issues and PRs carry it; a label met on an item and not in the list (one
    of the organization) is there too, with no description."""
    known = {label["name"]: label.get("description") or "" for label in labels}
    for row in issues + pulls:
        for name in row["labels"]:
            known.setdefault(name, "")
    return [{"name": name, "description": known[name],
             "issues": sum(name in row["labels"] for row in issues),
             "pulls": sum(name in row["labels"] for row in pulls)}
            for name in sorted(known, key=str.lower)]


def collect(provider, repo, cwd=None, only=None, numbers=None):
    """The facts of one repository. `only` is "issues" or "pulls" to read one
    side; `numbers` keeps the rows named. `cwd` is a clone of the repository,
    fetched by the caller: without it nothing says what is released or empty."""
    default, me = provider.default_branch(repo), provider.whoami()
    listed = provider.issues(repo)
    links = issuecheck.mark_released(cwd, provider.pull_links(repo), default)
    pulls = []
    if only != "issues":
        briefs = provider.pulls(repo, "open")
        with ThreadPoolExecutor(max_workers=6) as pool:
            details = list(pool.map(lambda pr: provider.pr_detail(repo, pr["n"]), briefs))
        links = dict(links, open=(links.get("open") or []) + details)
        pulls = pull_facts(details, {row["n"] for row in listed["rows"]}, links, me, cwd,
                           complete=not listed.get("truncated"))
    issues = [] if only == "pulls" else issue_facts(listed["rows"], links, default)
    labels = label_inventory(provider.labels(repo), issues, pulls)
    if numbers:
        issues = [row for row in issues if row["n"] in numbers]
        pulls = [row for row in pulls if row["n"] in numbers]
    return {"repo": repo, "default": default, "me": me, "clone": bool(cwd),
            "issues_complete": not listed.get("truncated"),
            "merged_window": len(links.get("merged") or []),
            "labels": labels, "issues": issues, "pulls": pulls}
