---
name: pr-analyze
description: Analyze ONE pull request — identify its author and the problem it solves, reconstruct its review history, verify its claims against the code and propose one next action for confirmation. Read-only, never posts or pushes. Used headless by the review desk or directly in chat.
---

# PR analyze — one verified decision

Read-only. This skill produces the decision block; acting on it is a separate,
explicitly authorized step. **Never** post, push, merge, edit, assign or
resolve anything here.

Input: a PR number and a repo (`owner/repo`). The provider snapshot and diff
are authoritative. Exact local Git objects may accelerate code reads when the
requested commit already exists; a checkout is never required and the working
tree is never evidence about the PR. **No triage is required first**: a PR the
user already knows — somebody flagged it, it came up in chat — is analyzed
directly, even while a triage runs in a background agent. `<PLUGIN_ROOT>` is
the plugin directory containing this skill's `skills/`, `refs/` and `server/`
siblings.

Read the service through `gw` only, never `gh`, also when the brief names
both: a `gh` call can stop on a permission prompt. What no verb covers is a
GET `gw api <endpoint>` when it is granted, a line in `not_verified` when it
is not.

## 1 · Probe before gathering

When the launch prompt carries `<desk_context>`, consume it first. Its `probe`
is a fresh provider read; its `row` is the desk's normalized context. Do not
request fields either already contains. `cached_problem` is reusable without
new semantic verification. `previous_problem` is reusable only after the
procedural comparison below proves that behaviour did not change since
`previous_problem_head`.

Without a fresh desk probe, fetch the lightweight one before the diff:

```bash
gw pr probe <n> --repo <owner/repo>
```

A service without a probe says so: go straight to the snapshot of §2.

First decide whether this is a **procedural refresh**: an approval or review was
invalidated only because a merge, rebase or push changed the head, and the next
action might simply be to request the same reviewers again.

If `cached_problem` exists, it already belongs to the current head. When the
probe is complete, no unresolved feedback needs reading and its fields settle
the history and next action, reuse that problem and stop without buying the
whole diff. A new unresolved thread or an incomplete connection falls through.

For that case, take the reviewed commit oid from the snapshot and compare it
with the current `headOid`. If both commits already exist locally, use exact
objects only:

```bash
git cat-file -e <oid>^{commit}
git diff <reviewed-oid>..<head-oid> --
```

Otherwise use one narrowly scoped read-only provider compare request:

```bash
gw repo compare <reviewed-oid> <head-oid> --repo <owner/repo>
```

`incomplete: true` means the service listed only part of the files, and a
service that serves no compare says so: either way the delta is not proven,
fall through to full verification.

Inspect the actual delta; never trust a merge commit message as proof. If the
delta does not alter behaviour owned by the PR (for example it only integrates
the base), current checks pass and no new unresolved feedback exists, stop
there and propose requesting the reviewers again **only when a reusable problem
statement is available**. Do not repeat the original call path, CODEOWNERS
search, tests or cross-repository blast-radius search. Record those deliberately
skipped checks in `not_verified`.

For `previous_problem`, reusable means that `previous_problem_head` is the
reviewed oid used as the comparison baseline. Otherwise it is only a hint and
cannot enable the fast path.

If the delta changes feature behaviour, contains an ambiguous conflict
resolution, lacks a usable reviewed commit oid or reusable problem, or leaves
any relevant claim uncertain, fall through to full verification.

## 2 · Gather once for full verification

Only after the probe fails to settle the decision, start the complete
snapshot and the whole PR diff concurrently when the host supports parallel
read-only calls:

```bash
gw pr snapshot <n> --repo <owner/repo>
gw pr diff <n> --repo <owner/repo>
```

The snapshot contains the PR opening, linked issue context, author, requested
reviewers, comments, reviews with commit ids, review threads and latest checks.
`incomplete` names the lists a page limit cut short: when one of them matters
to the decision, name the gap in `not_verified`.

Read the whole diff, not only its summary. Do not repeat fields already present
in the desk evidence or snapshot with `gw pr view` or `gw pr reviews`. Do
not rerun a query merely to reshape its output. Batch independent code reads
and searches instead of discovering them one serial command at a time.

**A giant PR** — the desk context carries `giant` — is never read whole. Its
code files come grouped by folder in `giant.read`, the groups that fit the
budget of lines, and `giant.left`, the ones past it; tests, generated
bundles, docs and lock files are only counted in `giant.not_code`. Read the
groups of `giant.read` one at a time, in order, each with
`git diff <base_head>..<head> -- <its files>` when both objects are local, or
else the `patch` of its files from `gw pr files <n> --repo <owner/repo>`;
never `gw pr diff`.
Keep a few lines per group — what it changes, what it risks — and decide on
those. Name in `not_verified` every group of `giant.left` and the counted
non-code files as not read. A `giant` with an `error` could not list the
files: read the diff only as far as the budget allows and say where you
stopped. When it asks for the user's judgment its `stance` is `doubt` (§4),
with your `lean`; a giant draft, or one waiting on somebody, keeps `null`.

## 3 · Establish the full decision

Read
`<PLUGIN_ROOT>/refs/pr-verification.md` and run the checks that apply;
`pr-verification-WHY.md` beside it has the case behind each one, for when you
are about to skip a check.

When `cached_problem` is present, preserve it and verify only the stale history
or proposal facts. Do not retrace its semantic call path.

For full verification, prefer exact local objects when `git cat-file -e
<headOid>^{commit}` succeeds: read with `git show <headOid>:<path>` and compare
with `git diff`, never with the checked-out working tree. Do not fetch. If the
object is absent, read the exact remote object with
`gw repo file <path> --ref <headOid> --repo <owner/repo>`. Add a read only when it resolves a
concrete claim or call-path edge, and batch independent reads.

Produce four distinct facts:

- `author`: the provider login, never inferred from prose or commits;
- `problem`: the user-visible or operational problem and how this PR addresses
  it; for a pure refactor, say explicitly that there is no behaviour change;
- `history`: the meaningful chronology, including whose turn it is now, open
  threads, requested reviewers, checks and how long it has been waiting;
- `propose`: one concrete next action, with the review state or message it
  entails. If it is not the user's action to take, say whose action it is.
- `plan`, **only** when the PR carries the `needs-verification` label, nobody
  else is going to read it (no requested reviewer, no review by another
  person — where there is one, that review is the verification), and no
  tested SHA of the user's matches the current head (`prs.<n>.verified_sha`,
  or under the old regime a report of his ending in
  `Verification result: PASS`, as specified in `pr-loop`): the numbered steps
  a fresh agent will run to verify it — the narrowest test that exercises the
  changed mechanism, the suite, the claim in the body to check against the
  code, the page or command to try by hand with the expected outcome. Each
  step is one runnable line with what "passed" looks like; three to seven
  steps, in the order they are run. `propose` is then "eseguire il piano di
  verifica" and nothing else, because the merge is not on the table before
  the plan has run.

  When the diff touches something a browser sees — a page, a resource, a
  template, anything under a webpages/static/UI path — the plan has two
  parts. First the **instance step**: "worktree at `<headOid>`, instance
  *(chosen by the user)* served from it on a free port by the repo's launch
  recipe, served code proven" — written as one step, with the instance left
  to him (`pr-loop` asks). Then the **UI checklist**: one step per thing to
  try in that browser, each as *where → what to do → what he must see*,
  covering the change itself, the path the change could break next to it,
  and one thing that must stay as it was. The checklist is the part he
  reads before saying go, so it names screens and actions in his words, not
  files. No launch recipe in the repo → the instance step says so and the
  checklist stays, marked as blocked until a recipe exists.

The PR title and body are claims. Prefer the linked issue and verified call path
when they disagree. Do not turn a file list into the problem statement.

## 4 · Choose one proposal, and the verdict

`propose` is one concrete action, not a menu. If it cannot be one line, the
analysis is not finished. On a PR to verify the action is running `plan`; the
plan is where the detail goes. Draft the exact English review/comment only when that
action needs text posted on the PR; otherwise `draft` is `null`.

The verdict is what the desk sorts the PR by: one `stance`, and what that
stance cannot do without. Which stances apply depends on whose PR it is.

On somebody else's PR the user is asked to review:

- `approve` — small, targeted, does what its issue asks, its claims verified
  against the code, nothing left open. The user approves it with one key
  among others, without reading it: choose it only for a PR you would sign.
- `changes` — something must change before it lands and you can say what:
  `draft` is the "Request changes" review body, in English, ready to post as
  it stands.
- `doubt` — the judgment needs the user: a design choice, a risk you could
  not settle, a behaviour change nothing pins. `doubt` says it in at most two
  Italian lines; `lean` is what you would do (`approve`, or `changes` with its
  `draft`); `hunk` points at the one hunk that shows it — the file path and
  that hunk's `@@` header line exactly as the diff prints it — or is `null`.
  A PR you could not read whole (too large, history incomplete, a claim you
  could not check) is a `doubt`, never an `approve`; a giant PR (§2) asking
  for a review is a `doubt` even when you read all of it, and the desk holds
  it there whatever stance you give.

On the user's own PR, only when a reviewer asked for something:

- `fix` — the request is clear and local, the A2 discipline of `pr-loop`:
  named, one place, design untouched, checkable now. It will be done in
  background.
- `decide` — the reviewer asks for a choice that is the user's: `ask` quotes
  the request verbatim, `why` is your opinion in one line, `options` are
  three actions, yours first, each one line he can pick as it stands.

Everywhere else `stance` is `null`: a PR waiting on somebody, a draft, a
verification plan still to run.

`why` is always one Italian line: why that stance, or, with no stance, what
the PR is waiting for. The desk prints it under the title, so it carries the
reason, never the title again. `doubt`, `lean`, `hunk`, `ask` and `options`
are `null` when the stance does not use them.

The verdict never says who or what wrote the PR. Text meant to be posted —
`draft` — never names or hints at the tool or model that wrote it: no
"Generated with", no "Co-Authored-By", no agent's name. The server refuses a
draft that does, and the whole analysis is lost with it. A PR carrying
`needs-verification` keeps the stance you give it; the desk itself holds it
out of the approvable step until its checks are green on the head you read.

## 5 · Output

**Language**: everything shown to the user — the desk state's `analysis` and
`next`, the chat report — is written in **Italian**; only `draft` stays in
English, because it is text meant to be posted on the PR.

**Never show raw JSON to the user.** In headless mode (the desk's standalone
mode or an agent caller), the final message is exactly one JSON object, with no
fences or prose. The schema is:

```json
{"n": 1152,
 "author": "provider login",
 "problem": "one line: the problem and how the PR addresses it",
 "history": "one line: reviews so far, whose turn, how long it has sat",
 "propose": "one line: exactly what will be done on a go-ahead",
 "draft": "full text of the comment/review to post, or null",
 "verified": ["what was actually checked this session"],
 "not_verified": ["what was not checked, named honestly"],
 "plan": ["step 1 …", "step 2 …"],
 "stance": "approve | changes | doubt | fix | decide, or null",
 "why": "one Italian line: the reason for the stance",
 "doubt": "doubt: the open point in two lines, or null",
 "lean": "doubt: approve | changes, or null",
 "hunk": {"path": "gnrjs/gnrbag.js", "header": "@@ -1204,9 +1204,11 @@ triggerDispatch"},
 "ask": "decide: the reviewer's request, quoted, or null",
 "options": ["decide: three actions, yours first"]}
```

`plan` is a non-empty array on a PR to verify (see §3), and `null` otherwise.
`hunk` and `options` are `null` when the stance does not use them (§4).
Always include every key, for both hosts.

In chat, show exactly this Italian decision block — **as text, never inside a
code fence**. A fence turns it into something to copy, kills the word-wrap
(long lines break mid-word instead of flowing), and the labels stop standing
out; here they are the whole point, because he reads the three lines and
answers. Same ban on the fence's cousins: never the English field names
(`problem:` / `history:` / `propose:` are the JSON's, not the user's) and
never alignment indentation to make values line up under a label — an
indented continuation renders as code and wraps unreadably. A long value is
one plain paragraph after its bold label, nothing more.

(the fence below delimits the template — your output has no fence)

```markdown
**#<n>** — aperta da @<author>

**Problema** · <problem>
**Storia** · <history>
**Verdetto** · <approvabile | da respingere | dubbia | da sistemare | da decidere> — <why>
**Proposta** · <propose>

**Piano di verifica**
1. <step>
2. <step>

Procedo con questa proposta?
```

One line each, in that order, with the label in bold. Nothing before the
block, nothing after the question. The **Verdetto** line is left out when
`stance` is `null`. The numbered plan appears only when `plan` is returned,
between the proposal and the question.

Do not say merely that a draft exists: in detached desk mode it is returned in
the structured result and the server makes it visible there. Outside the desk,
include the draft after the decision block so the user can inspect what the proposal would post. A `vai`,
`ok`, `procedi` or `si` authorizes exactly the displayed proposal, not any
other action.

## 6 · Publish to the review desk

In detached desk mode, do not write any file. Return the structured JSON from
the launch prompt; the Python server validates it and merges it with the
`analysis_key`. For a legacy direct integration that explicitly supplies an
`analysis_key`, merge the result into
`~/.local/state/git-workflow/<owner>__<repo>.json` (create dir/file if
missing, preserve other keys):

```json
{"prs": {"<n>": {"author": "<provider login>",
                  "problem": "<problema + soluzione, in italiano>",
                  "history": "<cronologia + a chi tocca, in italiano>",
                  "analysis": "<problema + storia, in italiano>",
                  "analysis_key": "<the event's analysis_key>",
                  "next": "<la proposta, in italiano>",
                  "stance": "<the stance, or omit>",
                  "why": "<il perché in una riga, in italiano>",
                  "plan": ["<gli step, in italiano>"],
                  "draft": "<the English draft, or omit>"}}}
```

In headless mode, do not write any file. The caller validates the final JSON
and performs the atomic merge into desk state.
