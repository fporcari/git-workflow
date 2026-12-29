"""gw — one command over GitHub and Forgejo for the git-workflow skills.

The service is read from the checkout's `origin` (providers/detect.py); the
skills never name one. Every verb prints JSON in the shape documented in
providers/base.py, identical on both services, so a skill written once runs
on any repository the user works in.

    gw [--repo [host/]owner/repo] [--provider github|forgejo|fixture] <verb>

    gw whoami
    gw repo info                 host, provider, owner/repo, default branch
    gw repo default-branch
    gw repo gate [BRANCH]...     who can land there, approvals and owners required
    gw repo compare <base> <head>
                                 the files between two commits, with their patch
    gw repo file <path> --ref SHA|BRANCH
    gw pr list [--state open|closed|all] [--mine]
    gw pr list --reviewed-by LOGIN [--limit N]
    gw pr queue                  every open PR you are involved in, as the desk reads it
    gw pr view <n>
    gw pr probe <n>              head, reviews, gate and checks, no text: what moved
    gw pr snapshot <n>           the PR with its whole conversation, for an analysis
    gw pr threads <n>            the inline threads, each comment with the id to answer
    gw pr requests <n>           every review request, with its date
    gw pr reviews <n>
    gw pr files <n>              the changed files, each with its patch
    gw pr diff <n> [--name-only]
    gw issue list [--unseen]     --unseen: only those you never commented on
    gw issue view <n>
    gw collaborators             logins a review can be requested from
    gw label list                every label with its description
    gw milestone list [--state open|closed|all]
    gw milestone view <title>    the milestone with its open issues and PRs
    gw cleanup [--issues | --pulls] [N]...
                                 what is already resolved, and the label facts
    gw checks <n|sha|branch>     the checks on a PR's head or on a commit: a deploy
                                 run on the default branch is one of them
    gw release plan [--milestone TITLE]
                                 what goes in, what stays out, the conflicts to come
    gw release status            did a PR or the base move, what has landed
    gw release show              the release in progress, {} when there is none
    gw api <endpoint> [-X METHOD] [-f key=value]... [-F key=json]...

    gw issue create --title T (--body-file F | --body B) [--label L]... [--assignee L]...
    gw issue edit <n> [--add-assignee L]... [--add-label L]... [--remove-label L]...
                  [--milestone TITLE]
    gw issue comment <n> (--body-file F | --body B)
    gw issue close <n> (--body-file F | --body B)
    gw label ensure <name> [--color HEX] [--description D]
    gw milestone ensure <title> [--description D]
    gw milestone close <title> [--rename NEW [--carry]]
    gw pr create --title T (--body-file F | --body B) --head BRANCH [--base BRANCH]
                 [--draft] [--label L]... [--assignee L]... [--reviewer L]...
                 [--milestone TITLE | --hold WHY]
    gw pr edit <n> [--add-assignee L]... [--add-label L]... [--remove-label L]...
               [--add-reviewer L]... [--remove-reviewer L]... [--milestone TITLE]
    gw pr close <n> (--body-file F | --body B) [--theirs]
    gw pr comment <n> (--body-file F | --body B) [--edit-last]
    gw pr reply <n> <comment-id> (--body-file F | --body B)
    gw pr merge <n> [--squash] [--delete-branch]
    gw pr review <n> (--approve | --request-changes) --commit SHA [--body-file F | --body B]
    gw pr verified <n> --sha SHA [--label NAME]
    gw release set [--item N]... key=value...
    gw release done

`--repo` goes before or after the verb. The read verbs exist so that a
read-only job can be granted them one by one: `gw api` can write, and is
never granted.

`gw pr merge` reads the pull request back and reports the state of every
issue its body closes, so the merge and its traceability are one answer.
`--squash` belongs to a branch carrying fixups or merge commits: that is a
reading of the branch, and the caller makes it.

`gw pr review` reviews the code the user read, or nothing: it refuses when
`--commit` is no longer the head, on the user's own PR, on a closed one,
on a request for changes with no body, and on a body that says which tool
wrote it. The merge stays the author's.

`gw pr verified` closes a verification pass: it removes the
`needs-verification` label and records the tested SHA in the desk state
(`prs.<n>.verified_sha`). No report is published — on a repo where nobody
else reads the PR that would be the user reviewing himself — and the SHA is
what keeps the proof pinned: a push past it leaves the code unverified again.

`gw cleanup` is git-cleanup's cross-check (cleanup.py): per open issue
whether a merged PR already closes it and whether that PR is released, per
open PR whether merging it would still change its base and whether the
issues it closes are closed, plus the label inventory. It reads the clone it
runs in as fetched: fetch first.

`gw release` is the release computed and remembered (release.py). `plan` and
`status` fetch the default branch and the PR heads into the clone and write
nothing on the service; `set` and `done` write a local ledger, so that a
release survives the chat that runs it.

`gw pr create` puts the PR in the next release where the default branch's
CLAUDE.md says `release-train: yes` and the author may merge there: in the
open milestone, or under the `release` label when none is open. `--hold`
keeps it out and records why in a comment. `release` in the answer says
where it went, null when it entered nothing.

`gw pr close` closes a pull request unmerged, with the comment that says
why. It refuses a PR that is not open, an empty comment, and somebody
else's PR unless `--theirs` says the user decided that too.

A milestone is named by its title and must be open. `gw milestone close`
refuses while it still holds open issues or PRs and lists them: what did not
ship is never dropped by a closing. `--rename` gives it the name of the
release it became, and with `--carry` what is still open moves to a new
milestone that takes the old title, so the next release starts from it.

`@me` as a login is the authenticated user. A reviewer must be a collaborator
of the repo: the services drop a request to anybody else without an error.
`pr create` reads the PR back and fails when the body names an issue to close
that the service did not link. There is no verb that rewrites a PR body: the
description is the author's record of the change as opened.

Exit codes: 0 ok · 1 the service refused or the item does not exist ·
2 the checkout's host is not recognized (never a silent empty answer).
"""

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import attribution  # noqa: E402
import cleanup  # noqa: E402
import deskstate  # noqa: E402
import release  # noqa: E402
from providers import PROVIDERS, detect, get_provider  # noqa: E402
from providers.base import closes_from_body, diff_paths  # noqa: E402


def _out(data):
    sys.stdout.write(json.dumps(data, indent=1, ensure_ascii=False) + "\n")


def cmd_whoami(p, repo, args):
    _out({"login": p.whoami()})


def cmd_repo_info(p, repo, args):
    _out({"repo": repo, "provider": p.name, "host": args.host,
          "default_branch": p.default_branch(repo)})


def cmd_repo_default_branch(p, repo, args):
    _out({"default_branch": p.default_branch(repo)})


def cmd_repo_gate(p, repo, args):
    branches = args.branches or [p.default_branch(repo)]
    _out(p.gates(repo, p.whoami(), branches))


def cmd_repo_compare(p, repo, args):
    _out(p.compare(repo, args.base, args.head))


def _text(text):
    sys.stdout.write(text if text.endswith("\n") else text + "\n")


def cmd_repo_file(p, repo, args):
    _text(p.file_at(repo, args.path, args.ref))


def cmd_pr_queue(p, repo, args):
    me = p.whoami()
    with ThreadPoolExecutor(max_workers=2) as pool:
        queue, merges = pool.submit(p.queue, repo, me), pool.submit(p.mergestates, repo, me)
        queue, merges = queue.result(), merges.result()
    for row in queue["rows"]:
        row["merge"] = row.get("merge") or merges.get(str(row["n"])) or "UNKNOWN"
    _out(dict(queue, me=me))


def cmd_pr_probe(p, repo, args):
    probe = p.analysis_probe(repo, args.n)
    if probe is None:
        raise RuntimeError("no probe for #%s on %s: use gw pr snapshot" % (args.n, p.name))
    _out(probe)


def cmd_pr_snapshot(p, repo, args):
    _out(p.pr_snapshot(repo, args.n))


def cmd_pr_threads(p, repo, args):
    snapshot = p.pr_snapshot(repo, args.n)
    _out({"threads": snapshot["threads"],
          "incomplete": [name for name in snapshot["incomplete"] if "thread" in name]})


def cmd_pr_requests(p, repo, args):
    _out(p.pr_requests(repo, args.n))


def cmd_pr_files(p, repo, args):
    _out(p.pr_files(repo, args.n, patch=True))


def cmd_pr_reply(p, repo, args):
    _out(p.thread_reply(repo, args.n, args.comment, _body(args)))


def cmd_pr_list(p, repo, args):
    if args.reviewed_by:
        return _out(p.reviewed_by(repo, _logins(p, [args.reviewed_by])[0], args.limit))
    rows = p.pulls(repo, state=args.state)
    if args.mine:
        me = p.whoami()
        rows = [r for r in rows if r["author"] == me]
    _out(rows)


def cmd_pr_view(p, repo, args):
    _out(p.pr_detail(repo, args.n))


def cmd_pr_reviews(p, repo, args):
    _out(p.pr_reviews(repo, args.n))


def cmd_pr_diff(p, repo, args):
    diff = p.pr_diff(repo, args.n)
    if args.name_only:
        _out(diff_paths(diff))
    else:
        _text(diff)


def cmd_issue_list(p, repo, args):
    result = p.issues(repo)
    if result.get("truncated"):
        raise RuntimeError("issue list is incomplete: the provider reached its page limit")
    rows = result["rows"]
    if args.unseen:
        seen = p.issue_relations(repo, p.whoami())
        if not seen["complete"]:
            raise RuntimeError("the issues you commented on are more than the provider lists")
        rows = [row for row in rows if row["n"] not in set(seen["commented"])]
    _out(rows)


def cmd_issue_view(p, repo, args):
    _out(p.issue_detail(repo, args.n))


def _body(args):
    if args.body_file == "-":
        return sys.stdin.read()
    if args.body_file:
        return Path(args.body_file).read_text()
    return args.body or ""


def _logins(p, names):
    return [p.whoami() if name == "@me" else name for name in names or []]


def _check_collaborators(p, repo, who):
    unknown = sorted(set(who) - set(p.collaborators(repo)))
    if unknown:
        raise RuntimeError("not collaborators of %s: %s (the service would drop the request silently)"
                           % (repo, ", ".join(unknown)))


def _milestone(p, repo, title):
    found = [m for m in p.milestones(repo, "open") if m["title"] == title]
    if not found:
        raise RuntimeError("no open milestone titled %r in %s" % (title, repo))
    return found[0]


def _apply(p, repo, n, args, pull, check=True):
    who = _logins(p, getattr(args, "assignee", None) or getattr(args, "add_assignee", None))
    if who:
        p.add_assignees(repo, n, who, pull=pull)
    labels = getattr(args, "label", None) or getattr(args, "add_label", None)
    if labels:
        p.add_labels(repo, n, labels)
    for name in getattr(args, "remove_label", None) or []:
        p.remove_label(repo, n, name)
    if getattr(args, "milestone", None):
        p.set_milestone(repo, n, _milestone(p, repo, args.milestone)["id"])
    reviewers = _logins(p, getattr(args, "reviewer", None) or getattr(args, "add_reviewer", None))
    if reviewers:
        if check:
            _check_collaborators(p, repo, reviewers)
        p.add_reviewers(repo, n, reviewers)
    dropped = _logins(p, getattr(args, "remove_reviewer", None))
    if dropped:
        p.remove_reviewers(repo, n, dropped)


@contextmanager
def _created(made):
    try:
        yield
    except (RuntimeError, SystemExit, KeyError, OSError, ValueError) as exc:
        _out(dict(made, status="partial"))
        raise RuntimeError("created #%s at %s, but follow-up failed; complete this item instead of creating it again: %s"
                           % (made["n"], made["url"], exc)) from exc


def cmd_issue_create(p, repo, args):
    made = p.issue_create(repo, args.title, _body(args))
    with _created(made):
        _apply(p, repo, made["n"], args, pull=False)
    _out(made)


def cmd_issue_edit(p, repo, args):
    _apply(p, repo, args.n, args, pull=False)
    _out({"n": args.n})


def cmd_comment(p, repo, args):
    write = p.comment_edit_last if getattr(args, "edit_last", False) else p.comment
    _out(write(repo, args.n, _body(args)))


def cmd_label_ensure(p, repo, args):
    p.label_ensure(repo, args.name, args.color, args.description)
    _out({"label": args.name})


def cmd_pr_create(p, repo, args):
    body = _body(args)
    base = args.base or p.default_branch(repo)
    reviewers = _logins(p, args.reviewer)
    if reviewers:
        _check_collaborators(p, repo, reviewers)
    labels = args.label or []
    if not (args.hold or args.milestone or release.LABEL in labels):
        enters = release.entry(p, repo, base, args.head) or {}
        args.milestone = enters.get("milestone")
        if "label" in enters:
            p.label_ensure(repo, release.LABEL, "0e8a16",
                           "Approved: goes into the next release branch")
            args.label = labels + [release.LABEL]
    made = p.pr_create(repo, args.title, body, args.head, base, draft=args.draft)
    with _created(made):
        _apply(p, repo, made["n"], args, pull=True, check=False)
        if args.hold:
            p.comment(repo, made["n"], "Kept out of the next release: %s" % args.hold)
        made["release"] = args.milestone or (
            release.LABEL if release.LABEL in (args.label or []) else None)
        detail = p.pr_detail(repo, made["n"])
        made.update(base=base, draft=args.draft, closes=detail["closes"], req=detail["req"])
        linked = {c["issue"] for c in detail["closes"]}
        missing = [c["issue"] for c in closes_from_body(body)
                   if not c.get("repo") and c["issue"] not in linked]
        if missing:
            raise RuntimeError("the service did not link issues named in the body: #%s"
                               % ", #".join(str(n) for n in missing))
    _out(made)



def cmd_pr_edit(p, repo, args):
    _apply(p, repo, args.n, args, pull=True)
    _out({"n": args.n})


def cmd_pr_review(p, repo, args):
    event = "approve" if args.approve else "changes"
    body = _body(args) if (args.body or args.body_file) else ""
    if event == "changes" and not body.strip():
        raise RuntimeError("a request for changes needs its motivation (--body or --body-file)")
    if attribution.attributed(body):
        raise RuntimeError("the review body says which tool wrote it: rewrite it")
    detail = p.pr_detail(repo, args.n)
    if detail["state"] != "open":
        raise RuntimeError("#%s is %s: nothing to review" % (args.n, detail["state"]))
    if detail["author"] == p.whoami():
        raise RuntimeError("#%s is yours: your own PR is merged, fixed or answered, "
                           "never reviewed" % args.n)
    head = detail["head"]["sha"]
    if head != args.commit:
        raise RuntimeError("#%s moved: its head is %s, the review was of %s"
                           % (args.n, (head or "?")[:9], args.commit[:9]))
    made = p.review(repo, args.n, event, body, head)
    _out({"n": args.n, "event": event, "commit": head, "url": made.get("url")})


def cmd_issue_close(p, repo, args):
    body = _body(args)
    if not body.strip():
        raise RuntimeError("a closing needs its comment: which PR fixed it")
    if attribution.attributed(body):
        raise RuntimeError("the comment says which tool wrote it: rewrite it")
    if p.issue_detail(repo, args.n)["state"] != "open":
        raise RuntimeError("#%s is already closed" % args.n)
    made = p.issue_close(repo, args.n, body)
    _out({"n": args.n, "state": "closed", "url": made.get("url")})


def cmd_pr_close(p, repo, args):
    body = _body(args)
    if not body.strip():
        raise RuntimeError("a closing needs its comment: why the PR is not merged")
    if attribution.attributed(body):
        raise RuntimeError("the comment says which tool wrote it: rewrite it")
    detail = p.pr_detail(repo, args.n)
    if detail["state"] != "open":
        raise RuntimeError("#%s is %s: nothing to close" % (args.n, detail["state"]))
    if detail["author"] != p.whoami() and not args.theirs:
        raise RuntimeError("#%s is %s's: closing it is theirs, or the user's "
                           "explicit decision (--theirs)" % (args.n, detail["author"]))
    made = p.pr_close(repo, args.n, body)
    _out({"n": args.n, "state": "closed", "url": made.get("url")})


def cmd_label_list(p, repo, args):
    _out(p.labels(repo))


def cmd_milestone_list(p, repo, args):
    _out(p.milestones(repo, args.state))


def cmd_milestone_view(p, repo, args):
    milestone = _milestone(p, repo, args.title)
    items = p.milestone_items(repo, milestone)
    briefs = {row["n"]: row for row in p.pulls(repo, "open")}
    _out(dict(milestone, issues=items["issues"],
              pulls=[briefs.get(row["n"]) or row for row in items["pulls"]]))


def cmd_milestone_ensure(p, repo, args):
    found = [m for m in p.milestones(repo, "open") if m["title"] == args.title]
    made = found[0] if found else p.milestone_create(repo, args.title, args.description)
    _out(dict(made, created=not found))


def cmd_milestone_close(p, repo, args):
    milestone = _milestone(p, repo, args.title)
    items = p.milestone_items(repo, milestone)
    left = [row["n"] for row in items["issues"] + items["pulls"]]
    if args.carry and not args.rename:
        raise RuntimeError("--carry needs --rename: the new milestone takes the old title")
    if left and not args.carry:
        raise RuntimeError("milestone %r still holds open items: %s — close them, move "
                           "them, or carry them over (--rename NEW --carry)"
                           % (args.title, ", ".join("#%s" % n for n in left)))
    carried = None
    if left:
        p.milestone_update(repo, milestone["id"], title=args.rename)
        carried = p.milestone_create(repo, args.title, milestone["description"])
        for n in left:
            p.set_milestone(repo, n, carried["id"])
    closed = p.milestone_update(repo, milestone["id"], title=args.rename, state="closed")
    _out(dict(closed, carried={"milestone": carried, "items": left} if carried else None))


def cmd_cleanup(p, repo, args):
    only = "issues" if args.issues else "pulls" if args.pulls else None
    _out(cleanup.collect(p, repo, cwd=_clone(args),
                         only=only, numbers=set(args.numbers)))


def cmd_checks(p, repo, args):
    sha = p.pr_detail(repo, int(args.ref))["head"]["sha"] if args.ref.isdigit() else args.ref
    _out(dict(p.checks(repo, sha), ref=sha))


def _clone(args):
    return None if args.repo else str(Path.cwd())


def cmd_release_plan(p, repo, args):
    _out(release.plan(p, repo, cwd=_clone(args), milestone=args.milestone))


def cmd_release_status(p, repo, args):
    _out(release.status(p, repo, cwd=_clone(args)))


def cmd_release_show(p, repo, args):
    _out(release.show(repo))


def cmd_release_set(p, repo, args):
    _out(release.write(repo, args.pairs, args.item or ()))


def cmd_release_done(p, repo, args):
    _out(release.done(repo))


def cmd_pr_verified(p, repo, args):
    p.remove_label(repo, args.n, args.label)
    note = deskstate.record_verified(repo, args.n, args.sha)
    _out({"n": args.n, "label": args.label, "verified_sha": note["verified_sha"]})


def cmd_collaborators(p, repo, args):
    _out(p.collaborators(repo))


def cmd_pr_merge(p, repo, args):
    detail = p.merge(repo, args.n, method="squash" if args.squash else "merge",
                     delete_branch=args.delete_branch)
    closes = [dict(c, state=p.issue_detail(repo, c["issue"])["state"])
              for c in detail["closes"]]
    _out({"n": args.n, "state": detail["state"], "merge": detail["merge"],
          "merge_commit": detail.get("merge_commit"), "closes": closes})


def _api_fields(args):
    """`-f` is a string, `-F` is JSON — the same split as `gh`.

    Without it there is no way to send `true`: a service whose form field is
    a bool rejects the string with a 422, and the verb that needed it had to
    be composed by hand.
    """
    fields = dict(item.split("=", 1) for item in args.field or [])
    for item in args.raw_field or []:
        key, _, value = item.partition("=")
        try:
            fields[key] = json.loads(value)
        except json.JSONDecodeError:
            raise RuntimeError("-F %s: %r is not JSON (use -f for a plain string)"
                               % (key, value))
    return fields


def cmd_api(p, repo, args):
    fields = _api_fields(args)
    endpoint = args.endpoint.replace("{repo}", repo)
    _out(p.api(endpoint, method=args.method, fields=fields or None))


def _body_args(parser):
    body = parser.add_mutually_exclusive_group(required=True)
    body.add_argument("--body-file", metavar="FILE", help="- reads stdin")
    body.add_argument("--body")


def build_parser():
    parser = argparse.ArgumentParser(prog="gw", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", "-R", help="[host/]owner/repo (default: the origin of the cwd)")
    parser.add_argument("--provider", choices=tuple(PROVIDERS),
                        help="force the service (tests use fixture)")
    sub = parser.add_subparsers(dest="verb", required=True)

    sub.add_parser("whoami").set_defaults(run=cmd_whoami)

    repo = sub.add_parser("repo").add_subparsers(dest="sub", required=True)
    repo.add_parser("info").set_defaults(run=cmd_repo_info)
    repo.add_parser("default-branch").set_defaults(run=cmd_repo_default_branch)
    gate = repo.add_parser("gate", help="the merge gate of each branch (default: the default one)")
    gate.add_argument("branches", nargs="*", metavar="BRANCH")
    gate.set_defaults(run=cmd_repo_gate)
    compare = repo.add_parser("compare", help="the files between two commits, with their patch")
    compare.add_argument("base")
    compare.add_argument("head")
    compare.set_defaults(run=cmd_repo_compare)
    rfile = repo.add_parser("file", help="a file's text at a commit or branch")
    rfile.add_argument("path")
    rfile.add_argument("--ref", required=True, metavar="SHA|BRANCH")
    rfile.set_defaults(run=cmd_repo_file)

    pr = sub.add_parser("pr").add_subparsers(dest="sub", required=True)
    lst = pr.add_parser("list")
    lst.add_argument("--state", default="open", choices=("open", "closed", "all"))
    lst.add_argument("--mine", action="store_true", help="only the authenticated user's")
    lst.add_argument("--reviewed-by", metavar="LOGIN", help="any state, last updated first")
    lst.add_argument("--limit", type=int, default=60, metavar="N", help="with --reviewed-by")
    lst.set_defaults(run=cmd_pr_list)
    view = pr.add_parser("view")
    view.add_argument("n", type=int)
    view.set_defaults(run=cmd_pr_view)
    reviews = pr.add_parser("reviews")
    reviews.add_argument("n", type=int)
    reviews.set_defaults(run=cmd_pr_reviews)
    pr.add_parser("queue", help="every open PR you are involved in").set_defaults(run=cmd_pr_queue)
    for name, run, what in (
            ("probe", cmd_pr_probe, "head, reviews, gate and checks, no text"),
            ("snapshot", cmd_pr_snapshot, "the PR with its whole conversation"),
            ("threads", cmd_pr_threads, "the inline threads, with the ids to answer"),
            ("requests", cmd_pr_requests, "every review request, with its date"),
            ("files", cmd_pr_files, "the changed files, each with its patch")):
        read = pr.add_parser(name, help=what)
        read.add_argument("n", type=int)
        read.set_defaults(run=run)
    diff = pr.add_parser("diff")
    diff.add_argument("n", type=int)
    diff.add_argument("--name-only", action="store_true")
    diff.set_defaults(run=cmd_pr_diff)

    pcreate = pr.add_parser("create")
    pcreate.add_argument("--title", required=True)
    _body_args(pcreate)
    pcreate.add_argument("--head", required=True, help="the branch to merge")
    pcreate.add_argument("--base", help="default: the repo's default branch")
    pcreate.add_argument("--draft", action="store_true")
    pcreate.add_argument("--label", action="append", metavar="NAME")
    pcreate.add_argument("--assignee", action="append", metavar="LOGIN")
    pcreate.add_argument("--reviewer", action="append", metavar="LOGIN")
    where = pcreate.add_mutually_exclusive_group()
    where.add_argument("--milestone", metavar="TITLE")
    where.add_argument("--hold", metavar="WHY", help="keep it out of the next release, and say why")
    pcreate.set_defaults(run=cmd_pr_create)
    pedit = pr.add_parser("edit", help="add assignees, labels, reviewers; never the body")
    pedit.add_argument("n", type=int)
    pedit.add_argument("--add-assignee", action="append", metavar="LOGIN")
    pedit.add_argument("--add-label", action="append", metavar="NAME")
    pedit.add_argument("--remove-label", action="append", metavar="NAME")
    pedit.add_argument("--milestone", metavar="TITLE")
    pedit.add_argument("--add-reviewer", action="append", metavar="LOGIN")
    pedit.add_argument("--remove-reviewer", action="append", metavar="LOGIN")
    pedit.set_defaults(run=cmd_pr_edit)
    pcomment = pr.add_parser("comment")
    pcomment.add_argument("n", type=int)
    _body_args(pcomment)
    pcomment.add_argument("--edit-last", action="store_true",
                          help="rewrite your latest comment instead of adding one")
    pcomment.set_defaults(run=cmd_comment)
    preply = pr.add_parser("reply", help="answer an inline comment inside its thread")
    preply.add_argument("n", type=int)
    preply.add_argument("comment", type=int, metavar="COMMENT-ID", help="from gw pr threads")
    _body_args(preply)
    preply.set_defaults(run=cmd_pr_reply)

    pmerge = pr.add_parser("merge", help="merge the PR and read back what it closed")
    pmerge.add_argument("n", type=int)
    pmerge.add_argument("--squash", action="store_true",
                        help="only when the branch carries fixups or merge commits")
    pmerge.add_argument("--delete-branch", action="store_true")
    pmerge.set_defaults(run=cmd_pr_merge)

    preview = pr.add_parser("review", help="approve or request changes on the head you read")
    preview.add_argument("n", type=int)
    what = preview.add_mutually_exclusive_group(required=True)
    what.add_argument("--approve", action="store_true")
    what.add_argument("--request-changes", action="store_true")
    preview.add_argument("--commit", required=True, help="the head the review is of")
    preview.add_argument("--body")
    preview.add_argument("--body-file", metavar="FILE")
    preview.set_defaults(run=cmd_pr_review)

    pclose = pr.add_parser("close", help="comment why, then close unmerged")
    pclose.add_argument("n", type=int)
    _body_args(pclose)
    pclose.add_argument("--theirs", action="store_true",
                        help="the user decided to close somebody else's PR")
    pclose.set_defaults(run=cmd_pr_close)

    pverified = pr.add_parser("verified", help="close a verification pass: drop the label, record the tested SHA")
    pverified.add_argument("n", type=int)
    pverified.add_argument("--sha", required=True, help="the commit the plan was run on")
    pverified.add_argument("--label", default="needs-verification")
    pverified.set_defaults(run=cmd_pr_verified)

    issue = sub.add_parser("issue").add_subparsers(dest="sub", required=True)
    ilist = issue.add_parser("list")
    ilist.add_argument("--unseen", action="store_true", help="only those you never commented on")
    ilist.set_defaults(run=cmd_issue_list)
    iview = issue.add_parser("view")
    iview.add_argument("n", type=int)
    iview.set_defaults(run=cmd_issue_view)
    iclose = issue.add_parser("close", help="comment which PR fixed it, then close")
    iclose.add_argument("n", type=int)
    _body_args(iclose)
    iclose.set_defaults(run=cmd_issue_close)
    icreate = issue.add_parser("create")
    icreate.add_argument("--title", required=True)
    _body_args(icreate)
    icreate.add_argument("--label", action="append", metavar="NAME")
    icreate.add_argument("--assignee", action="append", metavar="LOGIN")
    icreate.set_defaults(run=cmd_issue_create)
    iedit = issue.add_parser("edit")
    iedit.add_argument("n", type=int)
    iedit.add_argument("--add-assignee", action="append", metavar="LOGIN")
    iedit.add_argument("--add-label", action="append", metavar="NAME")
    iedit.add_argument("--remove-label", action="append", metavar="NAME")
    iedit.add_argument("--milestone", metavar="TITLE")
    iedit.set_defaults(run=cmd_issue_edit)
    icomment = issue.add_parser("comment")
    icomment.add_argument("n", type=int)
    _body_args(icomment)
    icomment.set_defaults(run=cmd_comment)

    label = sub.add_parser("label").add_subparsers(dest="sub", required=True)
    ensure = label.add_parser("ensure", help="create the label unless the repo has it")
    ensure.add_argument("name")
    ensure.add_argument("--color", default="ededed", metavar="HEX")
    ensure.add_argument("--description", default="")
    ensure.set_defaults(run=cmd_label_ensure)

    label.add_parser("list").set_defaults(run=cmd_label_list)

    milestone = sub.add_parser("milestone").add_subparsers(dest="sub", required=True)
    mlist = milestone.add_parser("list")
    mlist.add_argument("--state", default="open", choices=("open", "closed", "all"))
    mlist.set_defaults(run=cmd_milestone_list)
    mview = milestone.add_parser("view", help="the open milestone with its open issues and PRs")
    mview.add_argument("title")
    mview.set_defaults(run=cmd_milestone_view)
    mensure = milestone.add_parser("ensure", help="create the milestone unless an open one has the title")
    mensure.add_argument("title")
    mensure.add_argument("--description", default="")
    mensure.set_defaults(run=cmd_milestone_ensure)
    mclose = milestone.add_parser("close", help="close it once nothing open is left in it")
    mclose.add_argument("title")
    mclose.add_argument("--rename", metavar="NEW")
    mclose.add_argument("--carry", action="store_true",
                        help="move what is still open to a new milestone with the old title")
    mclose.set_defaults(run=cmd_milestone_close)

    sub.add_parser("collaborators").set_defaults(run=cmd_collaborators)

    clean = sub.add_parser("cleanup", help="what is already resolved, and the label facts")
    side = clean.add_mutually_exclusive_group()
    side.add_argument("--issues", action="store_true")
    side.add_argument("--pulls", action="store_true")
    clean.add_argument("numbers", nargs="*", type=int, metavar="N")
    clean.set_defaults(run=cmd_cleanup)

    checks = sub.add_parser("checks", help="the checks on a PR's head or on a commit")
    checks.add_argument("ref", metavar="N|SHA|BRANCH")
    checks.set_defaults(run=cmd_checks)

    rel = sub.add_parser("release", help="the next release: plan, status, ledger"
                         ).add_subparsers(dest="sub", required=True)
    rplan = rel.add_parser("plan", help="what goes in, what stays out, the conflicts to come")
    rplan.add_argument("--milestone", metavar="TITLE", help="needed only when several are open")
    rplan.set_defaults(run=cmd_release_plan)
    rel.add_parser("status", help="did a PR or the base move, what has landed"
                   ).set_defaults(run=cmd_release_status)
    rel.add_parser("show", help="the release in progress").set_defaults(run=cmd_release_show)
    rset = rel.add_parser("set", help="write the ledger; an empty value drops the field")
    rset.add_argument("--item", action="append", type=int, metavar="N")
    rset.add_argument("pairs", nargs="+", metavar="KEY=VALUE")
    rset.set_defaults(run=cmd_release_set)
    rel.add_parser("done", help="archive it; what is not live opens the next one"
                   ).set_defaults(run=cmd_release_done)

    api = sub.add_parser("api", help="raw REST call; {repo} expands to owner/repo")
    api.add_argument("endpoint")
    api.add_argument("-X", "--method", default="GET")
    api.add_argument("-f", "--field", action="append", metavar="KEY=VALUE")
    api.add_argument("-F", "--raw-field", action="append", metavar="KEY=JSON",
                     help="value parsed as JSON: true, 12, [\"a\"]")
    api.set_defaults(run=cmd_api)
    _repo_after_the_verb(sub)
    return parser


def _repo_after_the_verb(sub):
    """Accept --repo on every verb too. SUPPRESS keeps a verb without it from
    overwriting the one given before the verb."""
    for parser in sub.choices.values():
        nested = [a for a in parser._actions if isinstance(a, argparse._SubParsersAction)]
        if nested:
            _repo_after_the_verb(nested[0])
        else:
            parser.add_argument("--repo", "-R", default=argparse.SUPPRESS, help=argparse.SUPPRESS)


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        name, repo, args.host = detect.resolve(args.repo, args.provider)
    except SystemExit as exc:
        sys.stderr.write("gw: %s\n" % exc)
        return 2
    try:
        provider = get_provider(name, host=args.host)
        args.run(provider, repo, args)
    except (RuntimeError, SystemExit, KeyError) as exc:
        sys.stderr.write("gw: %s\n" % (exc if str(exc) else type(exc).__name__))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
