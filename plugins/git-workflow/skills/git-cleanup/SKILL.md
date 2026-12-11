---
name: git-cleanup
description: >-
  Tidy a repository's open issues and pull requests before planning on them:
  find the ones already resolved (a merged PR closes the issue, a PR whose
  content is already on its base or whose issues are all closed) and the
  labels that no longer say the truth, show one proposal with the evidence
  for each row, and apply only what the user approves — labels added and
  removed, issues and PRs closed with a comment naming what resolved them.
disable-model-invocation: true
---

# Git cleanup — what is already done, and what the labels say

Resolve `<PLUGIN_ROOT>` and host-specific questions from
`<PLUGIN_ROOT>/refs/runtime.md` before running commands.

Conversation in Italian; everything persisted (comments on issues and PRs)
in English. **NO AI/tool attribution anywhere** — contractual obligation.

A queue that lies costs every reader after it: an issue fixed two releases
ago still gets triaged, a label nobody removed still routes work. This skill
makes the queue true again, and it is the step before choosing what goes in
the next release.

**Autonomy**: reading is free. Every write — a label, a comment, a closing —
waits for the user's answer on the proposal. Never a merge, a push, a branch
deleted, an assignee changed or a title edited.

## Step 0 — The mandate

From the invocation text:

| argument | effect |
|---|---|
| nothing | every open issue and pull request |
| numbers | only those |
| `issue` / `pr` | one side only |
| `deep` | also read, one by one, the issues the facts leave undecided (Step 2) |

## Step 1 — The facts, computed

From the repository checkout:

    git fetch origin --prune
    <PLUGIN_ROOT>/bin/gw cleanup [--issues | --pulls] [N]...

The fetch comes first because the answer reads the clone: what is released
and what a PR still adds are both read against `origin/<branch>` as fetched.
The result is JSON (`server/cleanup.py`):

- `issues[]` — `state` is `fixed` (a merged PR closes it and is on the
  default branch, in `merged_prs`), `in_trial` (merged on another base, not
  released yet), `open_pr` or `open`.
- `pulls[]` — `state` is `empty` (merging its head would leave the base as
  it is: its content already landed, usually by a squash or through another
  PR), `superseded` (every issue it closes is closed; `closes[].closed_by`
  names the merged PRs that did it) or `open`. `mine` says whether the user
  wrote it; `merge` and `draft` are there for the label rules.
- `labels[]` — every label with its description and how many open issues
  and PRs carry it.
- `label_hints` on every row — `same_group` (two labels of one scoped group,
  such as `wave/T1` and `wave/T2`) and `title_says` (the title names a type,
  such as `[BUG]`, that no label carries).
- `clone: false`, `issues_complete: false` or a small `merged_window` (how
  many merged PRs were read) each narrow what the facts can prove: say so in
  the proposal instead of reading an absence as a no.

Do not recompute any of it, and do not list PRs or issues by hand.

## Step 2 — What the facts cannot settle

**Read every candidate before proposing it.** A candidate is an issue in
`fixed`, a pull request in `empty` or `superseded`. `gw issue view <n>` or
`gw pr view <n>`, and the PR named as evidence:

- An issue still open after a merge that should have closed it was either
  missed by the forge or **reopened on purpose**. A comment after the merge
  saying it still happens makes it a no; so does a body that asks for more
  than the PR did. When in doubt it stays open and the proposal says why.
- A `superseded` PR may carry more than the issues it names. Compare its
  changed files (`gw pr diff <n> --name-only`) with the PR that closed them:
  work the other PR does not have is a reason to keep it, or to ask.
- An `in_trial` issue is never proposed for closing: it waits for the
  release.

**`deep`** — for the issues left in `open` with no PR, run `issue-analyze`
on each (`<PLUGIN_ROOT>/skills/issue-analyze/SKILL.md`) in background
read-only agents, at most four at once (runtime.md, *Background
delegation*). Its `fixed_by` names the merged PR whose change already
resolves the issue, or `null`; only a named PR makes a candidate. Without
`deep`, these issues are not judged, and the report counts them as not
examined.

## Step 3 — The labels

The rules are the repository's, never this skill's. Read them where the
project wrote them: the label descriptions in `labels[]`, CLAUDE.md,
CONTRIBUTING, the issue templates. Then check every row against them and
against the facts:

- **Missing** — a type the title states and no label carries (`title_says`);
  a label the project's rules require on every issue of a kind.
- **Stale** — a state label the facts contradict: a trial or testing label
  on an issue whose fix is released, a blocked label whose blocking question
  is closed, a release-approval label on a draft or on a PR with conflicts,
  a verification label on a merged change.
- **Conflicting** — `same_group`, when the project treats the group as
  exclusive: propose which one stays only if the evidence says which; if not,
  ask.

A label whose meaning no rule states is left alone: propose nothing on a
guess, and list it once at the end as "no rule found". A label the rules
ask for and the repository lacks is a line in the proposal (`gw label
ensure` on approval), never created unasked.

## Step 4 — One proposal

One table for the whole run, issues first, most certain first, numbered:

| # | item | labels | close | evidence |
|---|---|---|---|---|
| 1 | issue #41 Title | − `collaudo` | yes | PR #57 merged on `main` 2 Dec closes it; no comment since |
| 2 | PR #63 Title | | yes | adds nothing to `main`: landed with #70 |
| 3 | issue #12 Title | + `bug` | | title says `[BUG]` |

Under it: the draft of every closing comment (English, one or two lines,
naming the PR or commit), and what was not examined and why. For a pull
request somebody else wrote the row never says close: it carries a drafted
comment for its author instead, and closing it is a separate, explicit
decision of the user.

Ask once for the whole table (runtime.md, *Questions*): the compact form,
`1,3 vai; 2 no`. Rows not named are not touched.

## Step 5 — Apply what was approved

Per approved row, labels first, then the closing:

    gw issue edit <n> [--add-label L]... [--remove-label L]...
    gw pr edit <n> [--add-label L]... [--remove-label L]...
    gw issue close <n> --body "Fixed by #<pr>, merged on <branch>."
    gw pr close <n> --body "<why it is not merged, naming what replaced it>"

`gw pr close` refuses somebody else's PR without `--theirs`: pass it only
when the user said, for that PR, to close it. The branch of a closed PR
stays where it is.

A failure on one row does not stop the others: note it and go on.

## Step 6 — Read back and report

Run `gw cleanup` again on the touched numbers and compare: a closed item is
gone from the list, a label change shows on its row. Report in Italian:
closed, relabelled, declined, failed with the error, not examined. Then
what is left that only a person can decide.
