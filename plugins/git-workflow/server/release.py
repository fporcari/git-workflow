"""The release, computed and remembered — not rebuilt by a model.

    plan     what the milestone and the `release` label put in the next
             release, what stays out and why, which PRs would conflict and
             with which other, the milestone issues no PR covers, and the
             user's own open PRs nobody put in
    entry    where a PR the user opens goes: in the next release, unless he
             holds it
    status   between the build and the merge, and again after it: did an
             included PR or the base move, and is what an open PR holds
             really on the default branch
    ledger   the release in progress: its items, their sessions, branches and
             PRs, and the step it reached. It lives in a file, so a compacted
             chat or a new session goes on from there

Both reads use the clone as fetched; `fetch` brings the heads in. Nothing here
merges, pushes or writes on the service.
"""

import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from fnmatch import fnmatch
from pathlib import Path

import deskstate
import safejson

LABEL = "release"
VERIFY_LABEL = "needs-verification"
BRANCH = re.compile(r"^release_\d{10}$")
TRAIN = re.compile(r"^release-train: yes$", re.M)
GENERATED = re.compile(r"^release-generated:\s*(.+?)\s*<-\s*(.+?)\s*$", re.M)
PROSE = (".md", ".rst", ".txt", ".adoc")

STEPS = ("plan", "lanes", "build", "tests", "pr", "merge", "deploy", "live", "round")
STATUSES = ("planned", "running", "reported", "checked", "pr", "in", "out", "live", "closed")
OVER = ("live", "closed")
FIELDS = ("milestone", "name", "worktree", "base", "base_sha", "pr", "merge_sha", "step",
          "marker", "keeper")
ITEM_FIELDS = ("status", "kind", "session", "branch", "base", "tip", "pr", "sha", "group", "note")
NUMBERS = ("pr", "group")


def _git(cwd, *args):
    return subprocess.run(("git",) + args, capture_output=True, text=True, cwd=cwd, timeout=120)


def _sha(cwd, ref):
    out = _git(cwd, "rev-parse", "--verify", "-q", "%s^{commit}" % ref)
    return out.stdout.strip() or None


def fetch(cwd, default, numbers):
    refs = ["+refs/heads/%s:refs/remotes/origin/%s" % (default, default)]
    refs += ["+refs/pull/%s/head:refs/remotes/pr/%s" % (n, n) for n in numbers]
    out = _git(cwd, "fetch", "-q", "origin", *refs)
    if out.returncode:
        raise RuntimeError("git fetch failed: %s" % out.stderr.strip()[-300:])


def generated(cwd):
    """The `release-generated: <glob>... <- <command>` lines of CLAUDE.md."""
    path = Path(cwd or ".", "CLAUDE.md")
    if not (cwd and path.exists()):
        return []
    return [{"globs": globs.split(), "command": command}
            for globs, command in GENERATED.findall(path.read_text())]


def _kind(path, rules):
    if any(fnmatch(path, glob) for rule in rules for glob in rule["globs"]):
        return "generated"
    return "prose" if path.lower().endswith(PROSE) else "code"


def previews(cwd, default, heads, rules):
    """{n: {"merge", "conflicts"}} of merging `heads` [(n, sha)] in order into
    origin/<default>. A PR that conflicts is left out of the chain, so the
    next ones are read on top of those that merge cleanly; `with` names the
    PRs of the chain that touch the file, none when the base alone does."""
    out, touched = {}, {}
    tip = _sha(cwd, "origin/%s" % default) if cwd else None
    base = tip
    for n, sha in heads:
        if not (tip and sha and _sha(cwd, sha)):
            out[n] = {"merge": "unknown", "conflicts": []}
            continue
        merged = _git(cwd, "merge-tree", "--write-tree", "--name-only", "--no-messages", tip, sha)
        lines = merged.stdout.split("\n")
        if merged.returncode == 1:
            files = list(dict.fromkeys(line for line in lines[1:] if line))
            out[n] = {"merge": "conflict", "conflicts": [
                {"path": path, "kind": _kind(path, rules),
                 "with": [m for m, paths in touched.items() if path in paths]}
                for path in files]}
            continue
        if merged.returncode:
            out[n] = {"merge": "unknown", "conflicts": []}
            continue
        out[n] = {"merge": "clean", "conflicts": []}
        touched[n] = set(_git(cwd, "diff", "--name-only", "%s...%s" % (base, sha)).stdout.splitlines())
        made = _git(cwd, "-c", "user.name=gw", "-c", "user.email=gw@localhost", "commit-tree",
                    lines[0], "-p", tip, "-p", sha, "-m", "preview #%s" % n)
        tip = made.stdout.strip() or tip
    return out


def _verdict(detail, default, checks):
    """(state, reasons): `out` is not up to the user here, `ask` is."""
    if detail["base"]["ref"] != default:
        return "out", ["its base is %s, not %s" % (detail["base"]["ref"], default)]
    if detail.get("draft"):
        return "out", ["still a draft"]
    reasons = []
    if detail.get("decision") == "CHANGES_REQUESTED":
        latest = {r["who"]: r["state"] for r in detail["reviews"]
                  if r["state"] in ("APPROVED", "CHANGES_REQUESTED")}
        reasons.append("changes requested by %s" % ", ".join(sorted(
            who for who, state in latest.items() if state == "CHANGES_REQUESTED")))
    if checks["state"] == "failure":
        reasons.append("checks failing: %s" % ", ".join(checks["failing"]))
    return ("ask" if reasons else "in"), reasons


def _pick_milestone(provider, repo, title):
    rows = provider.milestones(repo, "open")
    if title:
        rows = [m for m in rows if m["title"] == title]
        if not rows:
            raise RuntimeError("no open milestone titled %r in %s" % (title, repo))
    if len(rows) > 1:
        raise RuntimeError("several open milestones, name one with --milestone: %s"
                           % ", ".join(repr(m["title"]) for m in rows))
    return rows[0] if rows else None


def on_train(provider, repo, default):
    """Whether the CLAUDE.md of the default branch says `release-train: yes`."""
    try:
        return bool(TRAIN.search(provider.file_at(repo, "CLAUDE.md", default)))
    except RuntimeError as exc:
        if "HTTP 404" in str(exc):
            return False
        raise


def entry(provider, repo, base, head):
    """{"milestone": title} or {"label": LABEL}: how a PR about to be opened
    enters the next release. None when it does not by itself: no release
    train, another base, the release PR, or an author who may not merge into
    the default branch, whose PRs wait for the one who may."""
    default = provider.default_branch(repo)
    if base != default or BRANCH.match(head) or not on_train(provider, repo, default):
        return None
    if not provider.can_land(repo, provider.whoami(), default):
        return None
    picked = _pick_milestone(provider, repo, None)
    return {"milestone": picked["title"]} if picked else {"label": LABEL}


def plan(provider, repo, cwd=None, milestone=None):
    default = provider.default_branch(repo)
    picked = _pick_milestone(provider, repo, milestone)
    items = provider.milestone_items(repo, picked) if picked else {"issues": [], "pulls": []}
    inside = {row["n"] for row in items["pulls"]}
    briefs = provider.pulls(repo, "open")
    chosen = sorted((row for row in briefs if row["n"] in inside or LABEL in row["labels"]),
                    key=lambda row: row["n"])
    if cwd:
        fetch(cwd, default, [row["n"] for row in chosen])

    def read(row):
        detail = provider.pr_detail(repo, row["n"])
        return detail, provider.checks(repo, detail["head"]["sha"])

    with ThreadPoolExecutor(max_workers=6) as pool:
        read_rows = list(pool.map(read, chosen))
    me, rules, pulls = provider.whoami(), generated(cwd), []
    for detail, checks in read_rows:
        state, reasons = _verdict(detail, default, checks)
        pulls.append({
            "n": detail["n"], "title": detail["title"], "author": detail["author"],
            "mine": detail["author"] == me, "url": detail.get("url"),
            "head": detail["head"], "from": [name for name, yes in (
                ("milestone", detail["n"] in inside), ("label", LABEL in detail["labels"])) if yes],
            "state": state, "reasons": reasons, "checks": checks["state"],
            "for_the_tester": VERIFY_LABEL in detail["labels"],
            "closes": [c["issue"] for c in detail["closes"] if not c.get("repo")]})
    seen = previews(cwd, default, [(row["n"], row["head"]["sha"]) for row in pulls
                                   if row["state"] != "out"], rules)
    for row in pulls:
        row.update(seen.get(row["n"]) or {"merge": None, "conflicts": []})
    covered = {n for row in pulls if row["state"] != "out" for n in row["closes"]}
    return {"repo": repo, "default": default, "clone": bool(cwd),
            "base_sha": _sha(cwd, "origin/%s" % default) if cwd else None,
            "milestone": picked["title"] if picked else None,
            "open_release": [{"n": row["n"], "head": row["head"], "url": row.get("url")}
                             for row in briefs if BRANCH.match(row["head"] or "")
                             and row["base"] == default],
            "generated": rules, "pulls": pulls,
            "left_out": [{key: row.get(key) for key in
                          ("n", "title", "base", "head", "draft", "created", "url")}
                         for row in briefs if row["author"] == me and row not in chosen
                         and not BRANCH.match(row["head"] or "")],
            "uncovered": [row for row in items["issues"] if row["n"] not in covered],
            "ledger": show(repo) or None}


def _on(cwd, sha, ref):
    if not (cwd and sha and _sha(cwd, sha) and _sha(cwd, ref)):
        return None
    return _git(cwd, "merge-base", "--is-ancestor", sha, ref).returncode == 0


def status(provider, repo, cwd=None):
    """The release in the ledger against the service, now. `moved` is a head
    that is not the one built; `landed` whether all it holds is on the default
    branch, null when the clone cannot say."""
    ledger = show(repo)
    if not ledger:
        raise RuntimeError("no release in progress for %s" % repo)
    default = provider.default_branch(repo)
    items = [(int(n), item) for n, item in (ledger.get("items") or {}).items()
             if item.get("sha")]
    if cwd:
        fetch(cwd, default, [n for n, _ in items])
    with ThreadPoolExecutor(max_workers=6) as pool:
        details = list(pool.map(lambda pair: provider.pr_detail(repo, pair[0]), items))
    pulls = []
    for (n, item), detail in zip(items, details):
        head = detail["head"]["sha"]
        pulls.append({"n": n, "state": detail["state"], "built": item["sha"], "head": head,
                      "moved": not head.startswith(item["sha"]),
                      "landed": _on(cwd, head, "origin/%s" % default)})
    base_sha = _sha(cwd, "origin/%s" % default) if cwd else None
    release = None
    if ledger.get("pr"):
        detail = provider.pr_detail(repo, ledger["pr"])
        release = {"n": detail["n"], "state": detail["state"], "merge": detail["merge"],
                   "head": detail["head"]["sha"],
                   "checks": provider.checks(repo, detail["head"]["sha"])}
    return {"name": ledger.get("name"), "step": ledger.get("step"), "release": release,
            "base_moved": None if not (base_sha and ledger.get("base_sha"))
            else base_sha != ledger["base_sha"], "base_sha": base_sha,
            "pulls": sorted(pulls, key=lambda row: row["n"])}


# ---- the ledger ---------------------------------------------------------

def path(repo):
    return deskstate.STATE_DIR / "releases" / ("%s.json" % repo.replace("/", "__"))


def show(repo):
    """The release in progress, {} when there is none."""
    return safejson.read(path(repo)).get("current") or {}


def _parsed(pairs, allowed):
    values = {}
    for pair in pairs:
        key, sep, value = pair.partition("=")
        if not sep or key not in allowed:
            raise RuntimeError("%r: expected one of %s, as key=value" % (pair, ", ".join(allowed)))
        if key in NUMBERS and value:
            if not value.lstrip("#").isdigit():
                raise RuntimeError("%s takes a number, not %r" % (key, value))
            value = int(value.lstrip("#"))
        for name, known in (("step", STEPS), ("status", STATUSES)):
            if key == name and value not in known:
                raise RuntimeError("%s is one of %s, not %r" % (name, ", ".join(known), value))
        values[key] = value
    return values


def write(repo, pairs, items=()):
    """Set fields of the release, or of each of `items`; an empty value drops
    the field. The first write opens the ledger."""
    values = _parsed(pairs, ITEM_FIELDS if items else FIELDS)
    now = datetime.now().astimezone().isoformat(timespec="seconds")

    def change(state):
        current = state.setdefault("current", {})
        current.setdefault("opened", now)
        current["updated"] = now
        rows = [current.setdefault("items", {}).setdefault(str(n), {}) for n in items] or [current]
        for row in rows:
            row.update(values)
            for key in [key for key, value in row.items() if value == ""]:
                del row[key]
        return current

    return safejson.update(path(repo), change, indent=1)


def done(repo):
    """Archive the release. An item not live yet opens the next ledger."""
    def change(state):
        current = state.get("current")
        if not current:
            raise RuntimeError("no release in progress for %s" % repo)
        items = current.get("items") or {}
        left = {n: {key: value for key, value in item.items() if key != "sha"}
                for n, item in items.items() if item.get("status") not in OVER}
        closed = dict(current, items={n: i for n, i in items.items() if n not in left},
                      closed=datetime.now().astimezone().isoformat(timespec="seconds"))
        state["past"] = ([closed] + (state.get("past") or []))[:20]
        state["current"] = {"opened": closed["closed"], "updated": closed["closed"],
                            "milestone": current.get("milestone"), "step": "lanes",
                            "items": left} if left else {}
        return {"archived": closed.get("name"), "left": sorted(int(n) for n in left)}

    return safejson.update(path(repo), change, indent=1)
